import asyncio
import json
import pytest

from glyph.persistence.db import Database
from glyph.knowledge.improve import Proposal, ProposalStore
from glyph.agent.locks import RepoLocks


def _prop(pid, cat="bugfix", status="proposed", source=None):
    return Proposal(id=pid, category=cat, area="a.py", title="t", rationale="r", planned_change="c",
                    tier="verifiable",
                    source=source or {"tool": "ruff", "rule_id": "F401", "file": "a.py", "line": 1, "severity": "low"},
                    est_risk="low", status=status)


@pytest.mark.asyncio
async def test_fix_all_dispatches_non_manual_only(tmp_path, monkeypatch):
    from glyph import server
    pdir = tmp_path / "app" / "p1"; pdir.mkdir(parents=True)
    ProposalStore(str(pdir)).save([_prop("1", "bugfix"), _prop("2", "security"), _prop("3", "dependencies")])
    db = await Database.connect(str(tmp_path / "db.sqlite")); await db.create_project("p1", "P", root_dir=str(tmp_path))
    await db.set_improve_autonomy("p1", "security", "manual")     # must be skipped
    server.app.state.db = db; server.app.state.engine = None
    monkeypatch.setattr(server, "project_dir", lambda pid: str(tmp_path / "app" / pid))

    seen = []

    async def fake_dispatch(db_, eng, pid, prop, *, run_command):
        seen.append(prop); return {"ok": True, "session_id": "s", "status": "in_progress"}
    monkeypatch.setattr(server, "dispatch_fix_run", fake_dispatch)

    res = await server.fix_all("p1", server.FixAll(categories=["bugfix", "security", "dependencies"]))
    assert res["dispatched"] == 2 and set(seen) == {"1", "3"}     # security (manual) skipped


@pytest.mark.asyncio
async def test_auto_category_dispatches_on_scan(tmp_path, monkeypatch):
    from glyph import server
    code = tmp_path / "code"; code.mkdir()
    (code / "pyproject.toml").write_text(""); (code / "a.py").write_text("import os\n")
    pdir = tmp_path / "app" / "p1"; pdir.mkdir(parents=True)
    db = await Database.connect(str(tmp_path / "db.sqlite")); await db.create_project("p1", "P", root_dir=str(code))
    await db.set_improve_autonomy("p1", "bugfix", "auto")
    server.app.state.db = db; server.app.state.engine = None
    monkeypatch.setattr(server, "project_dir", lambda pid: str(tmp_path / "app" / pid))

    async def fake_rc(argv, cwd):
        if argv and argv[0] == "ruff":
            return json.dumps([{"code": "F401", "message": "m", "filename": str(code / "a.py"),
                                "location": {"row": 1, "column": 1}}])
        return ""
    monkeypatch.setattr(server, "_run_command", fake_rc)

    seen = []

    async def fake_dispatch(db_, eng, pid, prop, *, run_command):
        seen.append(prop); return {"ok": True, "session_id": "s", "status": "in_progress"}
    monkeypatch.setattr(server, "dispatch_fix_run", fake_dispatch)

    res = await server.improve_scan("p1", server.ImproveScan(categories=["bugfix"]))
    assert res["auto_dispatched"] == 1 and len(seen) == 1


@pytest.mark.asyncio
async def test_merge_endpoint_marks_merged(tmp_path, monkeypatch):
    from glyph import server
    pdir = tmp_path / "app" / "p1"; pdir.mkdir(parents=True)
    ProposalStore(str(pdir)).save([_prop("1", status="delivered",
        source={"base_ref": "b", "orig_branch": "main", "fix_branch": "improve/x"})])
    db = await Database.connect(str(tmp_path / "db.sqlite")); await db.create_project("p1", "P", root_dir=str(tmp_path))
    server.app.state.db = db
    server.app.state.engine = type("E", (), {"repo_locks": RepoLocks()})()
    monkeypatch.setattr(server, "project_dir", lambda pid: str(tmp_path / "app" / pid))

    async def fake_rc(argv, cwd):
        if argv[:2] == ["git", "rev-parse"]:
            return "main\n"                             # checkout landed on orig
        if argv[:3] == ["git", "rev-list", "--count"]:
            return "0\n"                                # fix reachable from HEAD
        return ""                                       # clean status, no unmerged → clean merge
    monkeypatch.setattr(server, "_run_command", fake_rc)

    res = await server.merge_proposal("p1", "1")
    assert res["ok"] is True and res["status"] == "merged"
    assert ProposalStore(str(pdir)).load()[0].status == "merged"


@pytest.mark.asyncio
async def test_merge_refused_while_a_fix_is_in_progress(tmp_path, monkeypatch):
    from glyph import server
    pdir = tmp_path / "app" / "p1"; pdir.mkdir(parents=True)
    ProposalStore(str(pdir)).save([
        _prop("1", status="delivered", source={"base_ref": "b", "orig_branch": "main", "fix_branch": "improve/x"}),
        _prop("2", "security", status="in_progress"),        # another fix still running in the same tree
    ])
    db = await Database.connect(str(tmp_path / "db.sqlite")); await db.create_project("p1", "P", root_dir=str(tmp_path))
    server.app.state.db = db
    monkeypatch.setattr(server, "project_dir", lambda pid: str(tmp_path / "app" / pid))

    merged_called = {"n": 0}

    async def fake_rc(argv, cwd):
        merged_called["n"] += 1                              # would run if we didn't refuse
        return ""
    monkeypatch.setattr(server, "_run_command", fake_rc)

    res = await server.merge_proposal("p1", "1")
    assert res["ok"] is False and "running" in res["error"]
    assert ProposalStore(str(pdir)).load()[0].status == "delivered"   # not merged
    assert merged_called["n"] == 0                           # no git commands ran


@pytest.mark.asyncio
async def test_diff_endpoint_returns_diff(tmp_path, monkeypatch):
    from glyph import server
    pdir = tmp_path / "app" / "p1"; pdir.mkdir(parents=True)
    ProposalStore(str(pdir)).save([_prop("1", status="delivered",
        source={"base_ref": "b", "orig_branch": "main", "fix_branch": "improve/x"})])
    db = await Database.connect(str(tmp_path / "db.sqlite")); await db.create_project("p1", "P", root_dir=str(tmp_path))
    server.app.state.db = db
    monkeypatch.setattr(server, "project_dir", lambda pid: str(tmp_path / "app" / pid))

    async def fake_rc(argv, cwd):
        return "diff text +fixed"
    monkeypatch.setattr(server, "_run_command", fake_rc)

    res = await server.proposal_diff("p1", "1")
    assert res["ok"] is True and "fixed" in res["diff"]
