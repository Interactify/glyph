"""The explore route."""
import json

import glyph.server as server
from glyph.knowledge.improve import ProposalStore
from glyph.persistence.db import Database


async def _setup(tmp_path, monkeypatch, source=None):
    proposal = {"id": "prop-1", "category": "security", "area": "backend", "title": "Bump lodash",
                "rationale": "r", "planned_change": "c", "tier": "verifiable", "est_risk": "low",
                "status": "proposed", "source": source or {}}
    pdir = tmp_path / "pdata"
    (pdir / "improve").mkdir(parents=True)
    (pdir / "improve" / "proposals.json").write_text(json.dumps({"proposals": [proposal]}),
                                                       encoding="utf-8")
    monkeypatch.setattr(server, "project_dir", lambda pid: str(pdir))
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P", root_dir=str(tmp_path))
    server.app.state.db = db
    server.app.state.engine = None          # the dispatcher is faked; nothing touches it
    return pdir, db


async def test_explore_route_calls_the_dispatcher(tmp_path, monkeypatch):
    _, db = await _setup(tmp_path, monkeypatch)
    try:
        seen = {}

        async def fake_dispatch(db_, engine, project_id, proposal_id, *, run_command):
            seen["proposal_id"] = proposal_id
            return {"ok": True, "session_id": "sess-1", "error": ""}

        monkeypatch.setattr(server, "dispatch_explore_run", fake_dispatch)
        result = await server.explore_proposal("p1", "prop-1")
        assert result["session_id"] == "sess-1"
        assert seen["proposal_id"] == "prop-1"
    finally:
        await db.close()
