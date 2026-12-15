"""Recording a finished investigation onto the proposal and the inbox."""
import json

from glyph.improve.finalize import finalize_explore, finalize_fix
from glyph.knowledge.improve import Proposal, ProposalStore


def _write_proposal(tmp_path, monkeypatch, **source):
    proposal = {"id": "prop-1", "category": "security", "area": "backend", "title": "Bump lodash",
                "rationale": "r", "planned_change": "c", "tier": "verifiable", "est_risk": "low",
                "status": "proposed", "source": {**source}}
    pdir = tmp_path / "pdata"
    (pdir / "improve").mkdir(parents=True)
    (pdir / "improve" / "proposals.json").write_text(json.dumps({"proposals": [proposal]}), encoding="utf-8")
    import glyph.improve.finalize as finalize_mod
    monkeypatch.setattr(finalize_mod, "project_dir", lambda pid: str(pdir))
    return pdir


async def _explore_session(db, text):
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "Explore", kind="explore", proposal_id="prop-1")
    await db.add_message("m1", "s1", "assistant", text)
    return "s1"


async def test_a_confirmed_premise_lands_on_the_proposal_and_raises_one_notification(db, tmp_path,
                                                                                     monkeypatch):
    pdir = _write_proposal(tmp_path, monkeypatch)
    await _explore_session(db, 'EXPLORE_REPORT\n{"premise_holds": true, '
                              '"premise_note": "confirmed by reading the code", '
                              '"touches": ["backend/glyph/server.py"], '
                              '"success_criteria": "a test hitting the route unauthenticated expects 401", '
                              '"recommendation": "proceed"}')

    out = await finalize_explore(db, "s1")

    assert out["status"] == "reported"
    assert out["premise_holds"] is True
    proposal = next(p for p in ProposalStore(str(pdir)).load() if p.id == "prop-1")
    assert proposal.source["explore"]["premise_holds"] is True
    assert proposal.source["explore"]["success_criteria"].startswith("a test hitting")
    assert proposal.source["explore"]["touches"] == ["backend/glyph/server.py"]
    assert proposal.status == "proposed", "an investigation reports; it does not change the proposal's status"

    notes = await db.list_notifications()
    mine = [n for n in notes if "Bump lodash" in n["title"]]
    assert len(mine) == 1, "exactly one notification per investigation"


async def test_a_premise_that_does_not_hold_is_recorded_and_says_so(db, tmp_path, monkeypatch):
    pdir = _write_proposal(tmp_path, monkeypatch)
    await _explore_session(db, 'EXPLORE_REPORT\n{"premise_holds": false, '
                              '"premise_note": "this code path was removed last month"}')

    out = await finalize_explore(db, "s1")

    assert out["status"] == "reported"
    assert out["premise_holds"] is False
    proposal = next(p for p in ProposalStore(str(pdir)).load() if p.id == "prop-1")
    assert proposal.source["explore"]["premise_holds"] is False
    notes = await db.list_notifications()
    title = next(n["title"] for n in notes if "Bump lodash" in n["title"])
    assert "premise" in title.lower()


async def test_an_unreadable_investigation_is_never_recorded_as_a_confirmed_premise(db, tmp_path,
                                                                                    monkeypatch):
    pdir = _write_proposal(tmp_path, monkeypatch)
    await _explore_session(db, "Seems plausible to me.")

    out = await finalize_explore(db, "s1")

    assert out["status"] == "unparseable"
    proposal = next(p for p in ProposalStore(str(pdir)).load() if p.id == "prop-1")
    assert proposal.source["explore"]["status"] == "unparseable"


async def test_a_non_explore_session_is_ignored(db, tmp_path, monkeypatch):
    _write_proposal(tmp_path, monkeypatch)
    await db.create_project("p1", "P")
    await db.create_session("s2", "p1", "Fix", proposal_id="prop-1")
    assert await finalize_explore(db, "s2") is None


async def test_findings_come_from_the_last_assistant_message_not_a_later_row(db, tmp_path, monkeypatch):
    """This table also holds UI-only rows (thought/note/learned). Taking 'the last row' rather than
    the last assistant row would let a stray note swallow the real verdict."""
    _write_proposal(tmp_path, monkeypatch)
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "Explore", kind="explore", proposal_id="prop-1")
    await db.add_message("m1", "s1", "assistant",
                         'EXPLORE_REPORT\n{"premise_holds": true, "premise_note": "n", "touches": [], '
                         '"success_criteria": "s", "recommendation": "proceed"}')
    await db.add_message("m2", "s1", "thought", "reconsidering, no output here")

    out = await finalize_explore(db, "s1")
    assert out["status"] == "reported"
    assert out["premise_holds"] is True


async def test_a_proposal_that_vanished_mid_investigation_is_ignored(db, tmp_path, monkeypatch):
    pdir = tmp_path / "pdata"
    (pdir / "improve").mkdir(parents=True)
    (pdir / "improve" / "proposals.json").write_text(json.dumps({"proposals": []}), encoding="utf-8")
    import glyph.improve.finalize as finalize_mod
    monkeypatch.setattr(finalize_mod, "project_dir", lambda pid: str(pdir))
    await _explore_session(db, 'EXPLORE_REPORT\n{"premise_holds": true}')
    assert await finalize_explore(db, "s1") is None


# --- finalize_fix must not treat an explore session as a fix run -----------------------------------

async def test_finalize_fix_ignores_an_explore_session(db, tmp_path, monkeypatch):
    """An explore session carries the proposal id it is investigating — same as a review session
    carries the id of the fix it reviews. Without this guard finalize_fix would run the whole
    deterministic gate on a run that changed nothing and overwrite the proposal's real status."""
    import glyph.improve.finalize as finalize_mod

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "Explore", kind="explore", proposal_id="prop-1")

    pdir = tmp_path / "proj"
    ProposalStore(str(pdir)).save([Proposal(
        id="prop-1", category="reliability", area="backend", title="t", rationale="r",
        planned_change="p", tier="verifiable", source={"base_ref": "abc1234"}, est_risk="low",
        status="proposed",
    )])
    monkeypatch.setattr(finalize_mod, "project_dir", lambda pid: str(pdir))

    async def run_command(args, cwd):
        raise AssertionError("finalize_fix must return before touching git on an explore session")

    assert await finalize_fix(db, "s1", str(tmp_path), run_command=run_command) is None


_ANSWER = ('EXPLORE_REPORT\n{"premise_holds": true, "premise_note": "yes", '
           '"touches": ["a.js"], "success_criteria": "x", "recommendation": "proceed"}')


async def test_an_investigation_that_dirtied_the_checkout_is_reported(db, tmp_path, monkeypatch):
    """An investigation may now run commands, and "it has no reason to write" is an instruction,
    not a mechanism. So measure it: a tree left dirty is said out loud here, rather than found
    later by a shift refusing to start over changes nobody can explain."""
    pdir = _write_proposal(tmp_path, monkeypatch)
    await _explore_session(db, _ANSWER)

    async def dirty(argv, cwd):
        return " M scratch.txt\n" if argv[:3] == ["git", "status", "--porcelain"] else ""

    report = await finalize_explore(db, "s1", str(tmp_path), run_command=dirty)
    assert report["left_dirty"] == ["scratch.txt"]
    proposal = next(p for p in ProposalStore(str(pdir)).load() if p.id == "prop-1")
    assert proposal.source["explore"]["left_dirty"] == ["scratch.txt"]
    notes = await db.list_notifications()
    assert any("left uncommitted changes behind" in (n.get("body") or "") for n in notes)


async def test_a_clean_investigation_says_nothing_about_it(db, tmp_path, monkeypatch):
    _write_proposal(tmp_path, monkeypatch)
    await _explore_session(db, _ANSWER)

    async def clean(argv, cwd):
        return ""

    report = await finalize_explore(db, "s1", str(tmp_path), run_command=clean)
    assert "left_dirty" not in report
