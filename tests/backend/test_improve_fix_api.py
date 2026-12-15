import pytest

from glyph.persistence.db import Database


@pytest.mark.asyncio
async def test_fix_endpoint_dispatches(tmp_path, monkeypatch):
    from glyph import server
    from glyph.knowledge.improve import Proposal, ProposalStore

    code = tmp_path / "code"; code.mkdir()
    pdir = tmp_path / "app" / "p1"; pdir.mkdir(parents=True)
    ProposalStore(str(pdir)).save([Proposal(
        id="p1", category="bugfix", area="a.py", title="t", rationale="r", planned_change="c",
        tier="verifiable", source={"tool": "ruff", "rule_id": "F401", "file": "a.py", "line": 1,
        "severity": "low"}, est_risk="low", status="proposed")])

    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P", root_dir=str(code))
    server.app.state.db = db
    server.app.state.engine = None                     # fake_dispatch ignores it
    monkeypatch.setattr(server, "project_dir", lambda pid: str(tmp_path / "app" / pid))

    async def fake_dispatch(db_, eng, pid, prop, *, run_command):
        return {"ok": True, "session_id": "sX", "status": "in_progress"}
    monkeypatch.setattr(server, "dispatch_fix_run", fake_dispatch)

    res = await server.fix_proposal("p1", "p1")
    assert res["ok"] is True and res["session_id"] == "sX"
