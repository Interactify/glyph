"""Showing the picture: a tool the model fetches on request, and a read-only route for the Overview.

The tool reads the picture with claim ids and every leg's status; it fits the loop's per-result cap
and says what it cut. The route returns the stored picture at once, starts ONE background reading
when the sources changed, and never answers a failure with a 500 — a failure is a leg that says so.
"""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from glyph import plugins
from glyph.business import picture as bp
from glyph.plugins import RunFacts
from glyph.tools.business_picture import BusinessPictureTool, BusinessPictureArgs

from tests.backend.test_business_picture import _commit, _d, _no_gh, _repo, two  # noqa: F401
from tests.backend.test_business_picture_claims import FakeLLM
from tests.backend.test_release_gap import _engine_run


# ---- the plugin -------------------------------------------------------------------------------------

def test_plugin_active_with_one_repository_and_absent_with_none():
    by = {p.name: p for p in plugins.PLUGINS}
    plugin = by["business_picture"]
    assert plugin.on_request == ("business_picture",) and plugin.absent_when_off
    assert plugin.tools(None, RunFacts(parts=1)) == []
    assert "business_picture" in [p.name for p in plugins.active(RunFacts(parts=1))]
    assert "business_picture" in [p.name for p in plugins.active(RunFacts(has_root=True))]
    assert "business_picture" not in [p.name for p in plugins.active(RunFacts(parts=0))]
    assert "business_picture" in plugins.gated_off(RunFacts(parts=0))
    assert "business_picture" not in plugins.gated_off(RunFacts(parts=1))
    assert plugin.why_inactive(RunFacts()) == "the project has no repository"


async def test_early_facts_see_a_root_dir_without_parts(db, tmp_path):
    from glyph.plugins.facts import early_facts
    await db.create_project("pr", "P", root_dir=str(tmp_path))
    f = await early_facts(db, project_id="pr")
    assert f.parts == 0 and f.has_root is True


async def test_the_engine_wires_the_tool_with_one_part(db, tmp_path, monkeypatch):
    built, store, eng = await _engine_run(db, tmp_path, monkeypatch, parts=1)
    tool = built[0].get("business_picture")
    assert tool is not None
    assert tool.db is db and tool.project_id == "p1"
    assert tool.project_dir == str(store.project_dir)
    assert callable(tool.extraction_llm) and tool.context_limit() == eng.context_limit
    assert tool.unattended() is False


async def test_with_no_repository_the_tool_is_absent(db, tmp_path, monkeypatch):
    built, _store, _eng = await _engine_run(db, tmp_path, monkeypatch, parts=0)
    assert built and built[0].get("business_picture") is None


# ---- the tool --------------------------------------------------------------------------------------

async def _tool(db, parts, gdir, *, limit=0) -> BusinessPictureTool:
    await db.create_project("p1", "Acme")
    for p in parts:
        await db.create_part("p1", p["name"], p["root_dir"])
    t = BusinessPictureTool()
    t.db, t.project_id, t.project_dir = db, "p1", gdir
    t.context_limit = (lambda: limit) if limit else None
    return t


async def test_tool_reads_the_picture_with_claim_ids_and_leg_status(db, two):
    parts, gdir = two
    t = await _tool(db, parts, gdir)
    out = await t.run(BusinessPictureArgs())
    assert out["ok"] is True
    assert out["website"]["part"] == "acme-site"
    assert set(out["legs"]) == {"website", "product", "record", "said", "web"}
    assert out["legs"]["web"]["status"] == "not_run" and out["legs"]["web"]["why"]
    promise = out["claims"]["promise"][0]
    assert promise["id"].startswith("c-") and promise["quote"] and promise["source"].startswith("acme-site/")
    assert "Cite claim ids" in out["note"] and "Nothing outside these claims" in out["note"]
    ids = [c["id"] for rows in out["claims"].values() for c in rows]
    assert len(ids) == len(set(ids))


async def test_tool_result_fits_the_budget_and_says_what_was_cut(db, two):
    parts, gdir = two
    api = Path(parts[1]["root_dir"])
    for i in range(40):
        _commit(api, f"src/f{i}.txt", str(i), f"feat: a shipped thing number {i} with a long title", _d(2))
    t = await _tool(db, parts, gdir, limit=1)             # the smallest cap: 2000 characters
    out = await t.run(BusinessPictureArgs())
    assert len(json.dumps(out, ensure_ascii=False)) <= 2000 - 300
    assert out["cut"]["shipped"] > 0
    assert f"{out['cut']['shipped']} shipped" in out["note"]


async def test_the_tool_unwired_says_so():
    out = await BusinessPictureTool().run(BusinessPictureArgs())
    assert out["ok"] is False


# ---- the route --------------------------------------------------------------------------------------

def _client(monkeypatch, tmp_path, llm=None):
    from glyph import server
    monkeypatch.setattr(server, "_picture_means", lambda: (llm, None))
    return server


def _wait_idle(client, pid, *, tries=200):
    for _ in range(tries):
        body = client.get(f"/api/projects/{pid}/picture").json()
        if not body["updating"]:
            return body
        time.sleep(0.05)
    raise AssertionError("the picture never finished updating")


def test_get_picture_when_stale_computes_once_in_the_background(monkeypatch, tmp_path, two):
    parts, _gdir = two
    server = _client(monkeypatch, tmp_path)
    calls = []
    real = bp.ensure_picture

    async def slow_ensure(*a, **kw):
        calls.append(1)
        await asyncio.sleep(0.3)
        return await real(*a, **kw)
    monkeypatch.setattr(bp, "ensure_picture", slow_ensure)
    with TestClient(server.app) as client:
        pid = client.post("/api/projects", json={"name": "Acme"}).json()["id"]
        for p in parts:
            client.post(f"/api/projects/{pid}/parts", json={"name": p["name"], "root_dir": p["root_dir"]})
        first = client.get(f"/api/projects/{pid}/picture").json()
        second = client.get(f"/api/projects/{pid}/picture").json()
        assert first["stale"] and first["updating"] and second["updating"]
        assert first["legs"] == {}                        # nothing read yet: shown as it is
        done = _wait_idle(client, pid)
        assert len(calls) == 1
        assert done["stale"] is False
        assert done["legs"]["website"]["status"] == "ok"
        again = client.get(f"/api/projects/{pid}/picture").json()
        assert again["updating"] is False and len(calls) == 1


def test_get_picture_on_a_failed_extraction_returns_failed_not_500(monkeypatch, tmp_path, two):
    parts, _gdir = two
    server = _client(monkeypatch, tmp_path, llm=FakeLLM(raises=RuntimeError("boom")))
    with TestClient(server.app) as client:
        pid = client.post("/api/projects", json={"name": "Acme"}).json()["id"]
        for p in parts:
            client.post(f"/api/projects/{pid}/parts", json={"name": p["name"], "root_dir": p["root_dir"]})
        r = client.get(f"/api/projects/{pid}/picture")
        assert r.status_code == 200
        done = _wait_idle(client, pid)
        assert done["legs"]["website"]["status"] == "failed"
        assert "model error" in done["legs"]["website"]["why"]
        assert [c for c in done["claims"] if c["side"] == "promise"]


def test_a_crashing_reading_lands_as_failed_legs(monkeypatch, tmp_path, two):
    parts, _gdir = two
    server = _client(monkeypatch, tmp_path)

    async def broken(*a, **kw):
        raise RuntimeError("disk on fire")
    monkeypatch.setattr(bp, "ensure_picture", broken)
    with TestClient(server.app) as client:
        pid = client.post("/api/projects", json={"name": "Acme"}).json()["id"]
        for p in parts:
            client.post(f"/api/projects/{pid}/parts", json={"name": p["name"], "root_dir": p["root_dir"]})
        assert client.get(f"/api/projects/{pid}/picture").status_code == 200
        done = _wait_idle(client, pid)
        assert {v["status"] for v in done["legs"].values()} == {"failed"}
        assert "disk on fire" in done["legs"]["website"]["why"]


def test_a_project_with_no_repository_reads_an_empty_picture(monkeypatch, tmp_path):
    server = _client(monkeypatch, tmp_path)
    with TestClient(server.app) as client:
        pid = client.post("/api/projects", json={"name": "Empty"}).json()["id"]
        body = client.get(f"/api/projects/{pid}/picture").json()
        assert body["ok"] and body["has_repository"] is False and body["updating"] is False
        assert client.get("/api/projects/nope/picture").status_code == 404
