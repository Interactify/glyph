"""A reset must stop this project's work before it deletes the rows that work is writing to. The
engine is the only thing that knows which sessions are in flight, so it has to be able to say."""
import asyncio

import pytest_asyncio

from glyph.agent.engine import Engine, WorkItem
from glyph.persistence.db import Database
from glyph.tools.base import ToolRegistry


class _HangingLLM:
    """Blocks forever inside .complete() so a scheduled reflection task stays genuinely 'live' —
    still executing, not yet at the point where it would write anything to disk — until the test
    cancels it. Stands in for the real LLM call `_reflect()` awaits before curator writes a skill
    or a memory line."""

    reached = False

    async def complete(self, *args, **kwargs):
        self.reached = True
        await asyncio.sleep(999)


class _FakeStore:
    """What `reflect_and_save` reads before its LLM call. Without `read_memory` the reflection died
    on an AttributeError before reaching the LLM, and these tests stayed green only because
    `asyncio.wait_for` started it one loop turn late."""

    def list_skills(self):
        return []

    def read_memory(self):
        return {}

    project_memory_enabled = True


@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    try:
        yield d
    finally:
        await d.close()


def _engine(db):
    return Engine(
        db=db,
        llm_factory=lambda model=None: None,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([]),
        store_factory=lambda pid: None,
        broadcast=lambda e: None,
    )


async def test_names_the_running_session_and_the_queued_ones(db):
    engine = _engine(db)
    engine._running = {"p1": WorkItem("s0", "p1", "running task")}
    engine._pending = [WorkItem("s1", "p1", "queued task"), WorkItem("s2", "p1", "another")]
    assert engine.project_session_ids("p1") == ["s0", "s1", "s2"]


async def test_leaves_another_projects_work_alone(db):
    engine = _engine(db)
    engine._running = {"p2": WorkItem("s0", "p2", "someone else's run")}
    engine._pending = [WorkItem("s1", "p1", "ours"), WorkItem("s2", "p2", "theirs")]
    assert engine.project_session_ids("p1") == ["s1"]


async def test_an_idle_engine_names_nothing(db):
    assert _engine(db).project_session_ids("p1") == []


async def test_a_session_named_twice_is_deduped_keeping_running_first(db):
    """enqueue() has no guard against queuing a follow-up message for a session that is already
    running (POST /api/sessions/{id}/tasks reaches it with no such check) — so the same session id
    can legitimately be both `_running` and in `_pending` at once. The reset endpoint must not be
    handed the same id twice."""
    engine = _engine(db)
    engine._running = {"p1": WorkItem("s0", "p1", "running task")}
    engine._pending = [WorkItem("s0", "p1", "follow-up sent while s0 was still running"),
                       WorkItem("s1", "p1", "queued")]
    assert engine.project_session_ids("p1") == ["s0", "s1"]


async def test_a_finished_runs_background_reflection_is_visible_by_project(db):
    """The run behind this reflection already left `_running`/`_pending` (it is over, marked done) —
    but `_schedule_reflection` fired a background task that is still executing and about to write
    into the project's directory. `project_session_ids` alone misses this entirely; a reset needs a
    second way to see it."""
    engine = _engine(db)
    hang = _HangingLLM()
    engine._schedule_reflection([{"role": "user", "content": "x"}], _FakeStore(), hang, hang,
                                "s0", "p1", work_dir="")
    await asyncio.sleep(0)  # let the task start and block inside llm.complete
    assert hang.reached

    assert engine.project_session_ids("p1") == []  # the run itself is over
    assert engine.project_background_session_ids("p1") == ["s0"]  # but the reflection is still live

    await engine.cancel_project_background("p1")  # tear it down cleanly so the test doesn't leak it
    assert engine.project_background_session_ids("p1") == []


async def test_cancel_project_background_leaves_other_projects_alone(db):
    engine = _engine(db)
    hang1, hang2 = _HangingLLM(), _HangingLLM()
    engine._schedule_reflection([{"role": "user", "content": "x"}], _FakeStore(), hang1, hang1,
                                "s1", "p1", work_dir="")
    engine._schedule_reflection([{"role": "user", "content": "y"}], _FakeStore(), hang2, hang2,
                                "s2", "p2", work_dir="")
    await asyncio.sleep(0)
    assert hang1.reached and hang2.reached

    await engine.cancel_project_background("p1")

    assert engine.project_background_session_ids("p1") == []
    assert engine.project_background_session_ids("p2") == ["s2"]  # untouched

    await engine.cancel_project_background("p2")  # tidy up so nothing leaks past the test


async def test_names_the_currently_running_session_only(db):
    """A reset must not wait on a merely PENDING session the same way it waits on the running one —
    nothing dequeues a pending item on its own, so a wait scoped to `project_session_ids` (running +
    queued) would time out even when nothing of the project is actually executing. This is the
    narrower, running-only check that makes that distinction possible."""
    engine = _engine(db)
    engine._running = {"p1": WorkItem("s0", "p1", "running task")}
    engine._pending = [WorkItem("s1", "p1", "queued, not running")]
    assert engine.project_running_session_id("p1") == "s0"


async def test_a_merely_queued_session_is_not_named_as_running(db):
    engine = _engine(db)
    engine._pending = [WorkItem("s1", "p1", "queued, not running")]
    assert engine.project_running_session_id("p1") is None


async def test_another_projects_running_session_is_not_named(db):
    engine = _engine(db)
    engine._running = {"p2": WorkItem("s0", "p2", "someone else's run")}
    assert engine.project_running_session_id("p1") is None


async def test_an_idle_engine_names_no_running_session(db):
    assert _engine(db).project_running_session_id("p1") is None
