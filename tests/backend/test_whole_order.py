"""Ordered cross-repository change — every intermediate state started and tested, never inferred."""
import asyncio
from pathlib import Path

import pytest

from glyph.knowledge.gaps import GapStore
from glyph.tools.whole_system import order_record, run_order
from glyph.whole.order import order_parts, union_edges
from glyph.whole.span import PartSpan
from tests.backend.whole_fixtures import (Commands, api_server, commit, git, leftover,
                                          marker_for, seam_script, seam_yaml, site_main, smoke,
                                          snapshot, system)

V2 = "/api/v2/jobs"


def _branch(tmp_path, *names):
    for n in names:
        git(tmp_path / n, "checkout", "-q", "-b", "feature")


async def _order(tmp_path, parts, **kw):
    return await run_order("p1", parts, project_dir=str(tmp_path / "pdir"), line="main",
                           smoke=smoke, run_command=Commands(), **kw)


def _verdicts(res):
    return [s["verdict"] for s in res["states"]]


def _site_moves_to(tmp_path, path):
    commit(tmp_path / "site", {"main.py": site_main((path,)), "seam_jobs.py": seam_script(path),
                               ".glyph/seams/jobs.yaml": seam_yaml("jobs list", f"GET {path}",
                                                                   "seam_jobs.py")}, "move")


async def test_an_additive_change_puts_the_producer_first_and_every_state_is_deployable(tmp_path):
    parts = system(tmp_path, stand_in=True)
    _branch(tmp_path, "api", "site")
    commit(tmp_path / "api", {"server.py": api_server(("/api/jobs", V2))}, "add v2")
    _site_moves_to(tmp_path, V2)
    res = await _order(tmp_path, parts)
    assert [s["parts"] for s in res["steps"]] == [["api"], ["site"]]
    assert res["steps"][1]["because"] == ["api produces GET /api/v2/jobs, which site consumes"]
    assert _verdicts(res) == ["deployable", "deployable", "deployable"]
    assert res["deploy_plan"] == [["api"], ["site"]]
    assert res["evidence"] is True and res["change_broken"] is False
    assert res["verdict"] == ("Deploy api, then site: each step keeps the system working "
                              "(1 seam test proven to cross, 0 checks).")
    assert leftover(marker_for(tmp_path)) == []


async def test_a_rename_is_joint_and_says_add_first(tmp_path):
    parts = system(tmp_path, stand_in=True)
    _branch(tmp_path, "api", "site")
    commit(tmp_path / "api", {"server.py": api_server((V2,))}, "rename")
    _site_moves_to(tmp_path, V2)
    res = await _order(tmp_path, parts)
    assert [s["parts"] for s in res["steps"]] == [["api"], ["site"]]
    assert _verdicts(res) == ["deployable", "not_deployable", "deployable"]
    assert res["states"][1]["failed"] == ["'jobs list'"]
    assert "404" in res["states"][1]["output"]
    assert res["deploy_plan"] == [["api", "site"]]
    assert "add first" in res["verdict"]
    assert "with api alone, 'jobs list' fails" in res["verdict"]


async def test_a_broken_change_is_not_an_ordering_problem(tmp_path):
    parts = system(tmp_path, stand_in=True)
    _branch(tmp_path, "api")
    commit(tmp_path / "api", {"server.py": api_server(("/api/jobs",), '{"jobs": "broken"}')})
    res = await _order(tmp_path, parts)
    assert _verdicts(res) == ["deployable", "not_deployable"]
    assert res["change_broken"] is True
    assert res["verdict"].startswith("The change itself does not work: with every changed part at "
                                     "its tip, 'jobs list' fails")


async def test_a_failure_already_red_at_the_base_is_not_charged(tmp_path):
    parts = system(tmp_path, stand_in=True)
    commit(tmp_path / "site", {".glyph/seams/red.yaml":
                               seam_yaml("always red", "GET /api/jobs", "-c 'import sys; sys.exit(1)'")})
    _branch(tmp_path, "api", "site")
    commit(tmp_path / "api", {"server.py": api_server(("/api/jobs", V2))}, "add v2")
    _site_moves_to(tmp_path, V2)
    res = await _order(tmp_path, parts)
    assert _verdicts(res) == ["not_deployable", "deployable", "deployable"]
    assert res["states"][1]["inherited"] == ["'always red'"]
    assert res["deploy_plan"] == [["api"], ["site"]]
    assert "Already failing at the base, not charged to any step: 'always red'." in res["verdict"]


async def test_nothing_run_is_not_measured_never_deployable(tmp_path):
    parts = system(tmp_path, stand_in=True)
    commit(tmp_path / "site", {".glyph/seams/jobs.yaml": None})
    _branch(tmp_path, "api")
    commit(tmp_path / "api", {"server.py": api_server(("/api/jobs", V2))})
    res = await _order(tmp_path, parts)
    assert _verdicts(res) == ["not_measured", "not_measured"]
    assert "no test crosses any seam and no changed part has checks" in res["states"][1]["reason"]
    assert res["verdict"].startswith("Step 1 could not be measured: no test crosses any seam")
    rows = [(g.kind, g.subject) for g in GapStore(tmp_path / "pdir").open()]
    assert ("state_not_measured", "api") in rows


async def test_no_seam_evidence_says_the_order_is_unproven(tmp_path):
    parts = system(tmp_path, stand_in=True)
    _branch(tmp_path, "api", "site")
    commit(tmp_path / "api", {"NOTES.md": "api notes\n"})
    commit(tmp_path / "site", {"NOTES.md": "site notes\n"})
    res = await _order(tmp_path, parts)
    assert res["evidence"] is False
    assert [s["parts"] for s in res["steps"]] == [["api"], ["site"]]
    assert _verdicts(res) == ["deployable", "deployable", "deployable"]
    assert "rests on no seam evidence" in res["verdict"]


async def test_a_removed_seam_still_orders_the_steps(tmp_path):
    parts = system(tmp_path, stand_in=True)
    commit(tmp_path / "api", {"server.py": api_server(("/api/jobs", "/api/old"))}, "old too")
    commit(tmp_path / "site", {"main.py": site_main(("/api/jobs", "/api/old")),
                               "seam_old.py": seam_script("/api/old"),
                               ".glyph/seams/old.yaml": seam_yaml("old", "GET /api/old",
                                                                  "seam_old.py")}, "old too")
    _branch(tmp_path, "api", "site")
    commit(tmp_path / "api", {"server.py": api_server(("/api/jobs",))}, "remove old")
    commit(tmp_path / "site", {"main.py": site_main(("/api/jobs",)), "seam_old.py": None,
                               ".glyph/seams/old.yaml": None}, "stop using old")
    res = await _order(tmp_path, parts)
    # the live scan no longer sees /api/old at all; only the base scan orders the two
    assert res["evidence"] is True
    assert [s["parts"] for s in res["steps"]] == [["site"], ["api"]]
    assert res["steps"][1]["because"] == ["site stops using GET /api/old, which api removes"]
    assert _verdicts(res) == ["deployable", "deployable", "deployable"]
    assert res["deploy_plan"] == [["site"], ["api"]]


def test_order_parts_collapses_a_cycle_into_one_joint_step():
    span = {p: PartSpan(part=p, root="", files=[f"{p}.py"], examined=True) for p in ("a", "b", "c")}

    def edge(label, prod, cons):
        return {"kind": "http", "method": "GET", "canonical": label, "new": True,
                "producers": [{"part": prod, "file": f"{prod}.py"}],
                "consumers": [{"part": cons, "file": f"{cons}.py"}]}

    steps, evidence = order_parts(span, [edge("/x", "a", "b"), edge("/y", "b", "a"),
                                         edge("/z", "b", "c")], ["c", "b", "a"])
    assert evidence is True
    assert [(s.parts, s.joint) for s in steps] == [(["b", "a"], True), (["c"], False)]
    assert steps[0].because[0] == "b and a each consume what the other changed"
    # a seam that exists before and after never makes a cycle: the first to order a pair wins
    weak = [{**e, "new": False} for e in (edge("/x", "a", "b"), edge("/y", "b", "a"))]
    steps, _ = order_parts(span, weak, ["a", "b", "c"])
    assert [(s.parts, s.joint) for s in steps] == [(["a"], False), (["b"], False), (["c"], False)]
    none, ev = order_parts(span, [], ["c", "a", "b"])
    assert [s.parts for s in none] == [["c"], ["a"], ["b"]] and ev is False
    assert union_edges({"edges": [edge("/old", "a", "b")]}, {"edges": []})[0]["removed"] is True


async def test_the_persons_checkouts_are_untouched(tmp_path):
    parts = system(tmp_path, stand_in=True)
    _branch(tmp_path, "api", "site")
    commit(tmp_path / "api", {"server.py": api_server(("/api/jobs", V2))}, "add v2")
    _site_moves_to(tmp_path, V2)
    (tmp_path / "site" / "scratch.txt").write_text("the person's own uncommitted file\n")
    before = {n: snapshot(r) for n, r in parts}
    await _order(tmp_path, parts)
    assert {n: snapshot(r) for n, r in parts} == before
    assert not list((tmp_path / "pdir" / "whole").glob("order-*"))     # Glyph's work dir is gone
    for _n, root in parts:
        assert not list(Path(root).glob("state-*")) and not list(Path(root).glob("*.tar"))


async def test_a_part_that_needs_an_uncommitted_file_is_not_measured_and_named(tmp_path):
    parts = system(tmp_path, stand_in=True)
    m = marker_for(tmp_path)
    commit(tmp_path / "worker", {
        ".gitignore": "licence.key\n",
        "fake_worker.py": ("import os, sys, time\n"
                           "if not os.path.exists('licence.key'):\n"
                           "    print('licence.key missing'); sys.exit(1)\n"
                           "print('ready for work', flush=True)\n"
                           "while True: time.sleep(1)\n")}, "needs a key")
    (tmp_path / "worker" / "licence.key").write_text("secret\n")
    _branch(tmp_path, "api")
    commit(tmp_path / "api", {"server.py": api_server(("/api/jobs", V2))}, "add v2")
    res = await _order(tmp_path, parts)
    assert _verdicts(res) == ["not_measured", "not_measured"]
    assert res["verdict"].startswith("Step 1 could not be measured: worker would not start from its "
                                     "committed files alone — licence.key missing")
    rows = [(g.kind, g.subject) for g in GapStore(tmp_path / "pdir").open()]
    assert ("state_not_measured", "api") in rows
    assert leftover(m) == []


async def test_the_record_goes_stale_when_a_part_moves(tmp_path):
    parts = system(tmp_path, stand_in=True, worker=False)
    _branch(tmp_path, "api")
    commit(tmp_path / "api", {"server.py": api_server(("/api/jobs", V2))}, "add v2")
    await _order(tmp_path, parts)
    rec = await order_record("p1", parts, project_dir=str(tmp_path / "pdir"), run_command=Commands())
    assert rec["status"] == "fresh" and rec["line"] == "main"
    assert set(rec["span"]) == {"api", "site"}
    commit(tmp_path / "site", {"NOTES.md": "moved on\n"})
    rec = await order_record("p1", parts, project_dir=str(tmp_path / "pdir"), run_command=Commands())
    assert rec["status"] == "stale"


async def test_delivery_status_carries_the_last_order_without_running_it(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    import glyph.whole.run as whole_run
    from glyph import server
    from glyph.whole.order import OrderResult, write_record
    from glyph.whole.span import change_span

    def boom(*a, **k):
        raise AssertionError("the delivery view ran the whole system")

    monkeypatch.setattr(whole_run, "start_whole", boom)
    monkeypatch.setattr(whole_run, "whole_system", boom)
    parts = system(tmp_path, stand_in=True, worker=False)
    with TestClient(server.app) as client:
        pid = client.post("/api/projects", json={"name": "P"}).json()["id"]
        sid = client.post(f"/api/projects/{pid}/sessions", json={"title": "S"}).json()["id"]
        for name, root in parts:
            await server.app.state.db.create_part(pid, name, root)
        res = client.get(f"/api/sessions/{sid}/delivery").json()
        assert res["ok"] is True and "order" not in res          # no record: no field
        span = await change_span(parts, line="", run_command=Commands())
        write_record(server.project_dir(pid), line="", span=span,
                     result=OrderResult(steps=[], states=[], deploy_plan=[["api"], ["site"]],
                                        reasons=["", ""], unproven=[False, False], evidence=True,
                                        change_broken=False, verdict="Deploy api, then site."))
        res = client.get(f"/api/sessions/{sid}/delivery").json()
        assert res["order"] == {"verdict": "Deploy api, then site.",
                                "deploy_plan": [["api"], ["site"]], "status": "fresh"}
        assert [p["part"] for p in res["parts"]] == ["api", "site"]    # existing fields intact
        got = client.get(f"/api/projects/{pid}/whole/order").json()
        assert got["record"]["verdict"] == "Deploy api, then site."


async def test_nothing_outlives_an_order_check(tmp_path):
    marker = marker_for(tmp_path)
    parts = system(tmp_path, stand_in=True)
    _branch(tmp_path, "api", "site")
    commit(tmp_path / "api", {"server.py": api_server(("/api/jobs", V2))}, "add v2")
    _site_moves_to(tmp_path, V2)
    await _order(tmp_path, parts)
    assert leftover(marker) == []

    task = asyncio.create_task(_order(tmp_path, parts))
    for _ in range(200):
        await asyncio.sleep(0.05)
        if any("fake_worker" in ln for ln in leftover(marker)):
            break
    assert leftover(marker), "no state ever started"
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert leftover(marker) == []
    assert not list((tmp_path / "pdir" / "whole").glob("order-*"))


async def test_the_budget_stops_at_the_state_it_reached(tmp_path):
    parts = system(tmp_path, stand_in=True, worker=False)
    _branch(tmp_path, "api")
    commit(tmp_path / "api", {"server.py": api_server(("/api/jobs", V2))}, "add v2")
    reports = []
    res = await _order(tmp_path, parts, budget=0.0, progress=reports.append)
    assert _verdicts(res) == ["not_measured", "not_measured"]
    assert reports == ["state 0/1: the base", "state 1/1: api"]
    assert "ran out of time" in res["states"][1]["reason"]


def test_cli_system_order_and_deliver_print_the_order(monkeypatch, capsys):
    import argparse

    import httpx

    from glyph import cli
    record = {"verdict": "Deploy api, then site: each step keeps the system working.",
              "status": "fresh", "at": "2026-09-25T10:00:00Z",
              "states": [{"k": 0, "verdict": "deployable", "parts_at_tip": [], "failed": [], "reason": ""},
                         {"k": 1, "verdict": "deployable", "parts_at_tip": ["api"], "failed": [],
                          "reason": ""}],
              "deploy_plan": [["api"], ["site"]]}

    def handler(request):
        if request.url.path == "/api/projects/px/whole/order":
            return httpx.Response(200, json={"ok": True, "record": record})
        assert request.url.path == "/api/sessions/s1/delivery"
        return httpx.Response(200, json={"ok": True, "parts": [], "order": {
            "verdict": record["verdict"], "deploy_plan": record["deploy_plan"], "status": "stale"}})

    monkeypatch.setattr(cli, "server_up", lambda: True)
    monkeypatch.setattr(cli, "_client", lambda: httpx.Client(base_url=cli.BASE,
                                                             transport=httpx.MockTransport(handler)))
    cli.cmd_system(argparse.Namespace(op="order", project="px", show=True))
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("Deploy api, then site") and "[fresh," in out[0]
    assert out[1].startswith("state 0  deployable") and out[-1] == "deploy: api → site"
    cli.cmd_deliver(argparse.Namespace(session_id="s1", part=None, issue=False))
    out = capsys.readouterr().out.splitlines()
    assert out[-1].startswith("order (stale): Deploy api, then site") and out[-1].endswith("[api → site]")
