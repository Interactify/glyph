"""A run nobody is watching must never stop to ask.

Autopilot exists to work through a board while the user is elsewhere. Every human-in-the-loop gate
in the engine — the risky-command approval, the write-outside-the-project prompt, `clarify`, a
proposed plan, a blocked task, the verifier's escalation — waits INDEFINITELY by design, because a
person may be in a meeting. In an unattended run there is no person, so each of those waits is the
whole shift stopping until someone happens to look.
"""
import asyncio

import pytest

from glyph.agent.approval import ApprovalManager
from glyph.agent.engine import UNATTENDED_GATES, unattended_decision


def _mgr(unattended_ids=("s1",)):
    return ApprovalManager(unattended=lambda sid: sid in unattended_ids)


async def _answer(mgr, prompt_type, session_id="s1"):
    mgr.note_prompt({"id": "a1", "session_id": session_id, "type": prompt_type})
    return await asyncio.wait_for(mgr.request("a1"), timeout=0.5)


# --- the backstop: no prompt for an unattended session may ever be awaited --------------------

async def test_an_unattended_sessions_approval_is_answered_without_waiting():
    assert await _answer(_mgr(), "approval_requested") is True


async def test_an_attended_sessions_approval_still_waits_for_the_user():
    mgr = _mgr()
    mgr.note_prompt({"id": "a1", "session_id": "someone-is-here", "type": "approval_requested"})
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(mgr.request("a1"), timeout=0.05)


@pytest.mark.parametrize("prompt_type,check", [
    ("clarify_requested", lambda a: isinstance(a, str) and a.strip()),
    ("blocked_task", lambda a: a == {"action": "skip"}),
    ("verify_escalation", lambda a: a == "stop"),
    ("password_requested", lambda a: a == ""),
])
async def test_every_prompt_type_gets_an_answer_its_caller_can_use(prompt_type, check):
    """Each caller unpacks a different shape. A blanket False would make `clarify` return the
    string "False", approve nothing, and read as a denial where the honest answer is 'nobody is
    here' — so the answer is per prompt type."""
    assert check(await _answer(_mgr(), prompt_type))


async def test_an_unattended_prompt_leaves_nothing_pending():
    mgr = _mgr()
    await _answer(mgr, "approval_requested")
    assert mgr.pending() == [], "a prompt answered by the backstop must not sit in the refresh list"


async def test_a_prompt_we_cannot_attribute_still_waits():
    """`request` reads the session off the payload `note_prompt` recorded. Without one there is no
    way to know whose run this is, and guessing 'unattended' would auto-answer a real user's
    prompt. Unknown means attended."""
    mgr = _mgr()
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(mgr.request("never-noted"), timeout=0.05)


async def test_without_an_unattended_predicate_nothing_changes():
    mgr = ApprovalManager()
    mgr.note_prompt({"id": "a1", "session_id": "s1", "type": "approval_requested"})
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(mgr.request("a1"), timeout=0.05)


# --- what each gate decides, and why ----------------------------------------------------------

def test_a_risky_command_is_approved_when_no_one_is_watching():
    allow, said = unattended_decision("shell")
    assert allow is True and "no one" in said.lower()
    assert unattended_decision("python")[0] is True


def test_writing_outside_the_repository_is_refused_when_no_one_is_watching():
    """The one gate that does NOT become a yes. Approving it unattended is how three fixes for one
    repository ended up committed in another; refusing costs a tool error, not a stalled shift."""
    allow, said = unattended_decision("files_outside")
    assert allow is False
    assert "repository" in said.lower()


def test_an_untrusted_mcp_server_is_refused_when_no_one_is_watching():
    assert unattended_decision("mcp")[0] is False


def test_an_unknown_gate_is_refused_rather_than_guessed():
    allow, said = unattended_decision("something-new")
    assert allow is False and said


def test_every_gate_explains_itself():
    assert all(said.strip() for _allow, said in UNATTENDED_GATES.values())


# --- the flag itself: set where the work starts, durable across a restart ----------------------

import pytest_asyncio                                                      # noqa: E402
from glyph.persistence.db import Database                                  # noqa: E402


@pytest_asyncio.fixture
async def sdb(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    try:
        yield d
    finally:
        await d.close()


class _Engine:
    """The two engine methods the dispatchers use, over a real database."""
    def __init__(self, db):
        self.db, self._unattended = db, set()

    async def set_unattended(self, session_id, enabled):
        (self._unattended.add if enabled else self._unattended.discard)(session_id)
        await self.db.set_unattended(session_id, enabled)

    def is_unattended(self, session_id):
        return session_id in self._unattended

    async def enqueue(self, *a, **k):
        pass


async def test_a_session_is_attended_unless_it_says_otherwise(sdb):
    await sdb.create_project("p1", "P")
    await sdb.create_session("s1", "p1", "t")
    assert await sdb.unattended_session_ids() == set()


async def test_the_mark_survives_a_restart(sdb):
    """A shift that outlives a server restart must not come back as one that stops to ask — the
    in-memory set is rebuilt from this."""
    await sdb.create_project("p1", "P")
    await sdb.create_session("s1", "p1", "t")
    await sdb.set_unattended("s1", True)
    assert await sdb.unattended_session_ids() == {"s1"}
    await sdb.set_unattended("s1", False)
    assert await sdb.unattended_session_ids() == set()


# --- the wire: autopilot's own dispatch is what marks a run unattended -------------------------

async def test_autopilot_dispatches_its_fixes_unattended(tmp_path, monkeypatch):
    """The whole feature hangs off this one argument. Without it every gate below still waits, and
    the shift stops at the first risky command."""
    from glyph import server
    from glyph.knowledge.improve import Proposal, ProposalStore

    pdir = tmp_path / "p"; pdir.mkdir()
    root = tmp_path / "repo"; root.mkdir()
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P")
    server.app.state.db = db
    server.app.state.engine = _Engine(db)
    monkeypatch.setattr(server, "project_dir", lambda pid: str(pdir))
    ProposalStore(str(pdir)).save([Proposal(
        id="1", category="dependencies", area="package.json", title="t", rationale="r",
        planned_change="c", tier="verifiable", source={}, est_risk="low", status="proposed")])

    async def no_issue(*a, **k):
        return None
    monkeypatch.setattr(server, "_ensure_work_issue", no_issue)

    seen = {}

    async def fake_fix(db_, engine_, project_id, proposal_id, **kw):
        seen.update(kw)
        return {"ok": True, "session_id": "s1", "status": "in_progress"}
    monkeypatch.setattr("glyph.improve.dispatch.dispatch_fix_run", fake_fix)

    _pick, dispatch, *_rest = server._autopilot_deps("p1", str(root))
    out = await dispatch({"id": "1", "category": "dependencies", "title": "t"})

    assert out["ok"] is True
    assert seen.get("unattended") is True
    await db.close()


async def test_a_hand_pressed_fix_is_still_attended(tmp_path, monkeypatch):
    """The Fix button on the board means a person is right there. Answering their prompts for them
    would be taking a decision they came to make."""
    import inspect
    from glyph.improve.dispatch import dispatch_fix_run
    assert inspect.signature(dispatch_fix_run).parameters["unattended"].default is False


async def test_a_self_repair_retry_inherits_the_mark(tmp_path, monkeypatch):
    """The gate rejects, the loop re-dispatches. If the retry came back attended, the shift would
    stop on the repair rather than on the fix — the same halt, one step later."""
    from glyph.knowledge.improve import Proposal, ProposalStore
    from glyph.improve.finalize import finalize_fix
    import glyph.improve.finalize as f

    pdir = tmp_path / "app"; pdir.mkdir()
    ProposalStore(str(pdir)).save([Proposal(
        id="p1", category="bugfix", area="a.py", title="t", rationale="r", planned_change="c",
        tier="verifiable", source={"orig_branch": "", "base_ref": "abc123"},
        est_risk="low", status="in_progress")])
    monkeypatch.setattr(f, "project_dir", lambda pid: str(pdir))

    async def fail_eval(wd, prop, **kw):
        return {"passed": False, "reason": "gate failed", "checks": {"build": False},
                "failures": {"build": "boom"}, "diff_stat": ""}
    monkeypatch.setattr(f, "evaluate_fix", fail_eval)

    seen = {}

    async def fake_dispatch(db, engine, project_id, proposal_id, **kw):
        seen.update(kw)
        return {"ok": True, "session_id": "s2", "status": "in_progress"}
    monkeypatch.setattr("glyph.improve.dispatch.dispatch_fix_run", fake_dispatch)

    from tests.backend.test_improve_finalize import FakeDB

    engine = type("E", (), {"is_unattended": staticmethod(lambda sid: sid == "s1")})()
    await finalize_fix(FakeDB("p1", "p1"), "s1", str(tmp_path / "code"),
                       run_command=_norc, engine=engine, max_attempts=2)
    assert seen.get("unattended") is True


async def _norc(argv, cwd):
    return ""
