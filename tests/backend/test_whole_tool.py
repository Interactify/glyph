"""The `whole_system` tool: on request with 2+ repositories, absent with one, blocked in plan mode."""
import argparse

import httpx
from fastapi.testclient import TestClient

from glyph import cli, server
from glyph.agent import engine as engine_mod
from glyph.knowledge.gaps import GapStore
from glyph.tools.whole_system import WholeSystemArgs, WholeSystemTool
from tests.backend.whole_fixtures import Commands, leftover, marker_for, smoke, system


def _client(monkeypatch, tmp_path):
    monkeypatch.setitem(server.LLM_SETTINGS, "github_bot_token", "")
    monkeypatch.setitem(server.LLM_SETTINGS, "image_gen_enabled", False)
    return TestClient(server.app)


def _project_and_session(client):
    pid = client.post("/api/projects", json={"name": "P"}).json()["id"]
    sid = client.post(f"/api/projects/{pid}/sessions", json={"title": "S"}).json()["id"]
    return pid, sid


async def _parts(pid, tmp_path, n, prefix="part"):
    for i in range(n):
        d = tmp_path / f"{prefix}{i}"
        d.mkdir()
        await server.app.state.db.create_part(pid, f"{prefix}{i}", str(d))


async def test_the_tool_is_absent_with_one_repository_and_on_request_with_two(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as client:
        pid, sid = _project_and_session(client)
        await _parts(pid, tmp_path, 1)
        rows = client.get(f"/api/plugins?session_id={sid}").json()["plugins"]
        ws = {r["name"]: r for r in rows}["whole_system"]
        assert ws["active"] is False
        assert ws["reason"] == "the project has 1 repository; starting the whole system needs two"
        assert ws["tools"] == [] and ws["on_request_tools"] == [] and ws["price"] == 0
        facts, reg = await server.app.state.engine.facts_and_registry(sid, track=False)
        assert facts.parts == 1 and reg.get("whole_system") is None

        await _parts(pid, tmp_path, 1, prefix="second")
        rows = client.get(f"/api/plugins?session_id={sid}").json()["plugins"]
        ws = {r["name"]: r for r in rows}["whole_system"]
        assert ws["active"] is True and ws["tools"] == [] and ws["price"] == 0
        assert ws["on_request_tools"] == ["whole_system"] and ws["price_when_fetched"] > 0
        facts, reg = await server.app.state.engine.facts_and_registry(sid, track=False)
        assert facts.parts == 2 and reg.get("whole_system") is not None


def test_plan_mode_blocks_whole_system():
    assert "whole_system" in engine_mod.PLAN_MODE_BLOCKED
    assert "whole_system" not in engine_mod.REVIEW_BLOCKED       # like preview: review may look
    assert "whole_system" not in engine_mod.EXPLORE_BLOCKED


def test_the_args_carry_no_free_text():
    assert set(WholeSystemArgs.model_fields) == {"action"}


async def test_one_repository_is_refused_and_gaps_are_read_only(tmp_path):
    parts = [("api", str(tmp_path))]
    tool = WholeSystemTool(project=lambda: (parts, "p1"))
    tool.project_dir = str(tmp_path / "pdir")
    res = await tool.run(WholeSystemArgs(action="check"))
    assert res["ok"] is False and "one repository" in res["error"]
    GapStore(tool.project_dir).record("no_address", part="api", evidence="x")
    res = await tool.run(WholeSystemArgs(action="gaps"))
    assert res == {"ok": True, "gaps": [{"sentence": "api started but never printed an address, "
                                                     "so no test could reach it.",
                                         "times": 1, "last_seen": res["gaps"][0]["last_seen"],
                                         "evidence": "x"}]}


async def test_the_tool_checks_the_whole_system_and_announces_the_gaps(tmp_path):
    parts = system(tmp_path, stand_in=False)
    tool = WholeSystemTool(project=lambda: (parts, "p1"), run_command=Commands(), smoke=smoke)
    tool.project_dir = str(tmp_path / "pdir")
    from glyph.knowledge.project_facts import ProjectFacts
    from glyph.whole.ask import allow_live
    allow_live(ProjectFacts(tool.project_dir), "said in this test")
    announced = []
    tool.on_gaps_change = announced.append
    tool.unattended = lambda: True                 # nobody watching: never asks
    tool.asker = lambda *a, **k: (_ for _ in ()).throw(AssertionError("asked while unattended"))
    res = await tool.run(WholeSystemArgs(action="check"))
    assert res["ok"] is True
    by = {p["part"]: p["state"] for p in res["parts"]}
    assert by == {"api": "ready", "site": "ready", "worker": "left_out"}
    assert any("Could not start worker" in g for g in res["gaps"])
    assert announced and set(announced) == {"p1"}
    assert leftover(marker_for(tmp_path)) == []


def test_the_check_route_and_cli(monkeypatch, tmp_path, capsys):
    import glyph.tools.whole_system as ws_mod
    seen = {}

    async def fake_run_check(project_id, parts, **kw):
        seen.update(project_id=project_id, asker=kw["asker"], project_dir=kw["project_dir"])
        return {"ok": True, "verdict": "2 parts: a ready, b ready", "parts": [], "left_out": [],
                "problems": [], "gaps": []}

    monkeypatch.setattr(ws_mod, "run_check", fake_run_check)
    with TestClient(server.app) as client:
        pid = client.post("/api/projects", json={"name": "P"}).json()["id"]
        res = client.post(f"/api/projects/{pid}/whole/check").json()
    assert res["verdict"] == "2 parts: a ready, b ready"
    assert seen["asker"] is None and seen["project_dir"] == server.project_dir(pid)

    def handler(request):
        assert request.method == "POST" and request.url.path == "/api/projects/px/whole/check"
        return httpx.Response(200, json={
            "ok": True, "verdict": "2 parts: api ready at http://127.0.0.1:5, worker left out — x",
            "parts": [{"part": "api", "state": "ready",
                       "services": [{"name": "api/web", "state": "ready",
                                     "url": "http://127.0.0.1:5"}]}],
            "left_out": [{"part": "worker", "why": "x"}], "problems": [], "gaps": ["g1"]})

    monkeypatch.setattr(cli, "server_up", lambda: True)
    monkeypatch.setattr(cli, "_client", lambda: httpx.Client(base_url=cli.BASE,
                                                             transport=httpx.MockTransport(handler)))
    capsys.readouterr()                           # the app's own boot lines are not the CLI's
    cli.cmd_system(argparse.Namespace(op="check", project="px"))
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("2 parts: api ready")
    assert out[1].split() == ["api", "ready", "api/web", "ready", "at", "http://127.0.0.1:5"]
    assert out[2] == "left out  worker — x" and out[3] == "gap       g1"
    args = cli.build_parser().parse_args(["system", "check", "--project", "x"])
    assert args.func is cli.cmd_system


async def test_the_engine_wires_the_tool_like_release_gap(db, tmp_path, monkeypatch):
    from tests.backend.test_release_gap import _AnsweringApprovals, _engine_run
    approvals = _AnsweringApprovals()
    announced = []
    built, store, eng = await _engine_run(db, tmp_path, monkeypatch, parts=2, approvals=approvals)
    tool = built[0].get("whole_system")
    assert tool.project_dir == str(store.project_dir)
    assert tool.unattended() is False
    assert await tool.asker("q?", ["a", "b"]) == "part1"
    eng._unattended = {"s1"}
    assert tool.unattended() is True
    assert await tool.asker("q?", ["a", "b"]) == ""          # unattended: nobody is asked
    assert len(approvals.requests) == 1
    eng.broadcast = announced.append
    tool.on_gaps_change("p1")
    assert announced == [{"type": "gaps_updated", "project_id": "p1"}]
