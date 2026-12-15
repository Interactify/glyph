"""A charter must save itself regardless of how the last turn happened to go.

The save used to live inside the self-improvement reflection tail, which is gated on (a) the
self_improve setting and (b) "did this run call a tool". Neither has anything to do with persisting a
charter — and (b) fails EXACTLY the turn that produces one, because writing the charter is pure
synthesis and calls nothing. Observed twice on a real interview: a complete, correctly delimited
charter that was never saved, so the user pasted it in by hand."""
import inspect

import pytest

from glyph.agent.engine import Engine
from glyph.steward.charter import CHARTER_START, CHARTER_END


class _DB:
    def __init__(self, kind):
        self.kind, self.steward, self.goal = kind, {}, None

    async def get_session(self, sid):
        return {"kind": self.kind, "project_id": "p1"}

    async def set_steward(self, project_id, **fields):
        self.steward.setdefault(project_id, {}).update(fields)

    async def set_project_goal(self, project_id, goal):
        self.goal = goal


def _engine(db):
    e = Engine.__new__(Engine)          # no full construction: we only exercise the outcome tail
    e.db = db
    return e


_FINAL = {"role": "assistant",
          "content": f"{CHARTER_START}\nAcme sells payroll to dentists.\n{CHARTER_END}"}


async def test_a_charter_saves_from_a_turn_that_used_no_tools():
    """The regression: a pure-synthesis final turn."""
    db = _DB("charter")
    notices = []
    await _engine(db)._persist_session_outcomes("s1", [{"role": "user", "content": "go"}, _FINAL],
                                                emit=notices.append)
    assert "payroll to dentists" in db.steward["p1"]["charter"]
    assert db.goal == "Acme sells payroll to dentists."
    assert any("Charter saved" in getattr(n, "message", "") for n in notices)   # and the user SEES it


async def test_an_ordinary_session_is_untouched():
    db = _DB("normal")
    await _engine(db)._persist_session_outcomes("s1", [_FINAL])
    assert db.steward == {} and db.goal is None


async def test_a_hook_that_raises_cannot_break_the_run():
    class _Boom(_DB):
        async def get_session(self, sid):
            raise RuntimeError("db gone")
    await _engine(_Boom("charter"))._persist_session_outcomes("s1", [_FINAL])   # must not raise


async def test_it_works_without_an_emitter():
    db = _DB("charter")
    await _engine(db)._persist_session_outcomes("s1", [_FINAL])
    assert db.steward["p1"]["charter"]


def test_the_outcome_tail_is_not_gated_on_reflection():
    """Guard the structure itself: if these move back inside _reflect they silently stop firing."""
    src = inspect.getsource(Engine._persist_session_outcomes)
    assert "maybe_save_charter" in src and "maybe_file_usertest_findings" in src
    reflect = inspect.getsource(Engine._schedule_reflection)
    assert "maybe_save_charter" not in reflect
    assert "maybe_file_usertest_findings" not in reflect
