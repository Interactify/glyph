"""The two review routes."""
import json

import glyph.server as server
from glyph.knowledge.improve import ProposalStore
from glyph.persistence.db import Database


async def _setup(tmp_path, monkeypatch, source):
    """One delivered proposal on disk, with server.app.state wired to a real db."""
    proposal = {"id": "prop-1", "category": "security", "area": "backend", "title": "Bump lodash",
                "rationale": "r", "planned_change": "c", "tier": "verifiable", "est_risk": "low",
                "status": "delivered", "source": source}
    pdir = tmp_path / "pdata"
    (pdir / "improve").mkdir(parents=True)
    (pdir / "improve" / "proposals.json").write_text(json.dumps({"proposals": [proposal]}),
                                                       encoding="utf-8")
    monkeypatch.setattr(server, "project_dir", lambda pid: str(pdir))
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P", root_dir=str(tmp_path))
    server.app.state.db = db
    server.app.state.engine = None          # the dispatchers are faked; nothing touches it
    return pdir, db


async def test_review_route_calls_the_dispatcher(tmp_path, monkeypatch):
    _, db = await _setup(tmp_path, monkeypatch, {"base_ref": "abc"})
    try:
        seen = {}

        async def fake_dispatch(db_, engine, project_id, proposal_id, *, run_command):
            seen["proposal_id"] = proposal_id
            return {"ok": True, "session_id": "sess-1", "error": ""}

        monkeypatch.setattr(server, "dispatch_review_run", fake_dispatch)
        result = await server.review_proposal("p1", "prop-1")
        assert result["session_id"] == "sess-1"
        assert seen["proposal_id"] == "prop-1"
    finally:
        await db.close()


_PASSING_LAST_GATE = {"reason": "all checks passed", "checks": {"build": True, "tests": True},
                     "failures": {}, "diff_stat": "1 file changed"}


def _delivered_source(**extra):
    """A delivered proposal ALWAYS carries `last_gate` — finalize.py stamps it on a passing gate too,
    not just a rejection, because it's the evidence of what verified the fix. Any fixture without it
    exercises a state no real delivered proposal is ever in."""
    return {"base_ref": "abc", "last_gate": _PASSING_LAST_GATE, **extra}


async def test_fix_findings_feeds_the_findings_back_as_repair_feedback(tmp_path, monkeypatch):
    """Pressing Fix findings must hand the fix run the actual findings — otherwise it re-derives
    them, or worse, fixes something else. It must also not let the proposal's PASSING `last_gate`
    (present on every delivered proposal) get turned into stale, self-contradictory feedback by
    `dispatch_fix_run`'s unconditional last_gate -> repair_feedback conversion."""
    pdir, db = await _setup(tmp_path, monkeypatch, _delivered_source(review={
        "status": "findings",
        "findings": [{"severity": "critical", "file": "b.py", "line": 9,
                      "what": "unawaited coroutine", "why": "silent no-op"}],
        "session_id": "rev-1"}))
    try:
        async def fake_fix(db_, engine, project_id, proposal_id, *, run_command, self_repair=False):
            return {"ok": True, "session_id": "fix-2", "status": "in_progress"}

        monkeypatch.setattr(server, "dispatch_fix_run", fake_fix)
        result = await server.fix_review_findings("p1", "prop-1")
        assert result["ok"] is True

        proposal = next(p for p in ProposalStore(str(pdir)).load() if p.id == "prop-1")
        feedback = proposal.source["repair_feedback"]
        assert "unawaited coroutine" in feedback
        assert "b.py:9" in feedback
        assert "last_gate" not in proposal.source
        # The findings have been CONSUMED. Left on the proposal they would outlive the code they
        # describe: the board would keep listing them against a change that has since moved, and
        # keep offering "Fix findings" — inviting a second fix of what is already being fixed.
        assert "review" not in proposal.source
    finally:
        await db.close()


async def test_fix_findings_keeps_the_findings_when_the_dispatch_is_refused(tmp_path, monkeypatch):
    """Nothing was consumed if no run started. Dropping them anyway would destroy the only record
    of what the reviewer found, with no way to get it back short of running the review again."""
    pdir, db = await _setup(tmp_path, monkeypatch, _delivered_source(review={
        "status": "findings",
        "findings": [{"severity": "critical", "file": "b.py", "line": 9, "what": "w", "why": "y"}],
        "session_id": "rev-1"}))
    try:
        async def fake_fix_refuses(db_, engine, project_id, proposal_id, *, run_command,
                                   self_repair=False):
            return {"ok": False, "session_id": None, "status": "dirty", "error": "dirty tree"}

        monkeypatch.setattr(server, "dispatch_fix_run", fake_fix_refuses)
        await server.fix_review_findings("p1", "prop-1")

        proposal = next(p for p in ProposalStore(str(pdir)).load() if p.id == "prop-1")
        assert proposal.source["review"]["findings"][0]["file"] == "b.py"
    finally:
        await db.close()


async def test_fix_findings_refuses_when_there_is_nothing_to_fix(tmp_path, monkeypatch):
    _, db = await _setup(tmp_path, monkeypatch,
                         _delivered_source(review={"status": "clean", "findings": []}))
    try:
        result = await server.fix_review_findings("p1", "prop-1")
        assert result["ok"] is False
    finally:
        await db.close()


async def test_fix_findings_restores_last_gate_when_dispatch_refuses(tmp_path, monkeypatch):
    """If `dispatch_fix_run` refuses (dirty tree, no verification, already running, ...) it never
    reaches the point where it would have restored `last_gate` on its own — the route must put the
    delivered proposal's gate evidence back rather than leaving it silently gone."""
    pdir, db = await _setup(tmp_path, monkeypatch, _delivered_source(review={
        "status": "findings",
        "findings": [{"severity": "important", "file": "a.py", "line": 3, "what": "x", "why": "y"}],
        "session_id": "rev-1"}))
    try:
        async def fake_fix_refuses(db_, engine, project_id, proposal_id, *, run_command,
                                   self_repair=False):
            return {"ok": False, "session_id": None, "status": "dirty", "error": "dirty tree"}

        monkeypatch.setattr(server, "dispatch_fix_run", fake_fix_refuses)
        result = await server.fix_review_findings("p1", "prop-1")
        assert result["ok"] is False

        proposal = next(p for p in ProposalStore(str(pdir)).load() if p.id == "prop-1")
        assert proposal.source["last_gate"] == _PASSING_LAST_GATE
    finally:
        await db.close()
