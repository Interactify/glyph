"""A run that delivered its answer is not failed by its own bookkeeping.

2026-09-23: two benchmark runs delivered their full answer and were then marked `error`. The server
kept running while its checkout switched to a branch that deleted `glyph.agent.offers`, and a lazy
import of it in the end-of-run tail raised. The raise left `_run`, and the worker marked a run that
had already answered as failed.

Every step after the answer now fails on its own: a traceback, a note naming the step, and the run's
status stays the run's. A run that fails BEFORE its answer is still an error, exactly as before.
"""
import sys
import tempfile
import unittest.mock
from pathlib import Path

import pytest

import glyph.agent.engine as engine_mod
from glyph.agent.engine import Engine
from glyph.knowledge.store import KnowledgeStore
from glyph.persistence.db import Database
from glyph.tools.base import ToolRegistry

ANSWER = "Here is the whole answer."


def _boom(*a, **kw):
    raise RuntimeError("tail step exploded")


async def _aboom(*a, **kw):
    raise RuntimeError("tail step exploded")


def _break_report(monkeypatch):
    monkeypatch.setattr(Engine, "_report_outstanding_work", _aboom)


def _break_browsers(monkeypatch):
    monkeypatch.setattr(Engine, "_end_of_run", _aboom)


def _break_reflection(monkeypatch):
    monkeypatch.setattr(Engine, "_schedule_reflection", _boom)


def _break_status_write(monkeypatch):
    """The session's own status write — a tail step like any other, and the worker must not then
    write `error` over a run that answered."""
    real = Database.set_session_status

    async def failing(self, sid, status):
        if status == "done" and sid == "s1":
            raise RuntimeError("tail step exploded")
        return await real(self, sid, status)
    monkeypatch.setattr(Database, "set_session_status", failing)


def _break_plan_guard(monkeypatch):
    import glyph.agent.plan_guard as pg
    monkeypatch.setattr(pg, "needs_plan_nudge", _boom)


def _break_a_lazy_import(monkeypatch):
    """The incident itself: a module the tail imports lazily is gone from disk."""
    monkeypatch.setitem(sys.modules, "glyph.agent.plan_guard", None)


#: step named in the note -> (how to break it, what the note must say went wrong)
STEPS = {
    "the git report": (_break_report, "tail step exploded"),
    "closing the run's browsers": (_break_browsers, "tail step exploded"),
    "scheduling the reflection": (_break_reflection, "tail step exploded"),
    "the scope nudge": (_break_a_lazy_import, "glyph.agent.plan_guard"),
    "the planning nudge": (_break_plan_guard, "tail step exploded"),
}


async def _engine(tmp_path, db, seen, **kw):
    return Engine(db=db, llm_factory=lambda m=None: object(),
                  registry_factory=lambda store=None, disabled=None: ToolRegistry([]),
                  store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"),
                                                           str(tmp_path / f"p_{pid}")),
                  broadcast=seen.append, **kw)


async def _answering_run_task(task, llm, registry, store, emit, **kw):
    emit(engine_mod.ev.AssistantMessageComplete(content=ANSWER))
    # a tool was used, so the reflection tail is due
    return [{"role": "user", "content": task}, {"role": "tool", "content": "ok"},
            {"role": "assistant", "content": ANSWER}]


@pytest.mark.parametrize("step", list(STEPS))
async def test_a_tail_step_that_raises_does_not_fail_a_delivered_run(step, monkeypatch):
    with tempfile.TemporaryDirectory() as td:
        tmp_path = Path(td)
        db = await Database.connect(str(tmp_path / "t.db"))
        try:
            await db.create_project("p1", "P")
            await db.create_session("s1", "p1", "S")
            await db.create_session("s2", "p1", "S2")
            seen: list = []
            with unittest.mock.patch.object(engine_mod, "run_task", _answering_run_task):
                e = await _engine(tmp_path, db, seen, reflect_enabled=lambda: True)
                STEPS[step][0](monkeypatch)
                e.start()
                await e.enqueue("s1", "p1", "answer me")
                await e.resume(); await e.queue_idle()
                monkeypatch.undo()           # the next item runs on a healthy engine
                await e.enqueue("s2", "p1", "and me")
                await e.queue_idle()

            assert (await db.get_session("s1"))["status"] == "done", step
            notes = [m["content"] for m in await db.get_messages("s1") if m["role"] == "note"]
            assert any(step in n and STEPS[step][1] in n for n in notes), (step, notes)
            assert not [n for n in await db.list_notifications() if n.get("title") == "Run failed"]
            # the worker is still serving: the next item ran to its end
            assert (await db.get_session("s2"))["status"] == "done"
            assert any(m["content"] == ANSWER for m in await db.get_messages("s2"))
        finally:
            await db.close()


async def test_a_failed_status_write_is_not_overwritten_with_error(monkeypatch):
    """The last tail step is the status write itself. The run decided `done`; a write that failed
    cannot be corrected by writing `error` in its place."""
    with tempfile.TemporaryDirectory() as td:
        tmp_path = Path(td)
        db = await Database.connect(str(tmp_path / "t.db"))
        try:
            await db.create_project("p1", "P")
            await db.create_session("s1", "p1", "S")
            seen: list = []
            with unittest.mock.patch.object(engine_mod, "run_task", _answering_run_task):
                e = await _engine(tmp_path, db, seen)
                _break_status_write(monkeypatch)
                e.start()
                await e.enqueue("s1", "p1", "answer me")
                await e.resume(); await e.queue_idle()
            statuses = [b["status"] for b in seen
                        if b.get("type") == "session_status" and b.get("session_id") == "s1"]
            assert "error" not in statuses, statuses
            notes = [m["content"] for m in await db.get_messages("s1") if m["role"] == "note"]
            assert any("recording the session's status" in n for n in notes), notes
        finally:
            await db.close()


async def test_a_run_that_fails_before_its_answer_is_still_an_error():
    """Cannot fail by construction before the change — this is today's behaviour, pinned so the
    tail's new tolerance never reaches back into the run itself."""
    async def failing_run_task(task, llm, registry, store, emit, **kw):
        raise RuntimeError("the model broke")

    with tempfile.TemporaryDirectory() as td:
        tmp_path = Path(td)
        db = await Database.connect(str(tmp_path / "t.db"))
        try:
            await db.create_project("p1", "P")
            await db.create_session("s1", "p1", "S")
            seen: list = []
            with unittest.mock.patch.object(engine_mod, "run_task", failing_run_task):
                e = await _engine(tmp_path, db, seen)
                e.start()
                await e.enqueue("s1", "p1", "answer me")
                await e.resume(); await e.queue_idle()
            assert (await db.get_session("s1"))["status"] == "error"
            failed = [n for n in await db.list_notifications() if n.get("title") == "Run failed"]
            assert failed and "the model broke" in failed[0]["body"]
        finally:
            await db.close()


# --- A plan run: its wrap-up (milestones, census, notifications) decides its status ------------

from glyph.knowledge.blueprint import TaskNode  # noqa: E402
from tests.backend.test_the_three_open_ends import _run_plan, _unowned_repo  # noqa: E402


async def test_a_plan_whose_milestone_judgement_raises_is_blocked_not_done_or_error(db, tmp_path,
                                                                                   monkeypatch):
    """Every task ran and passed; then judging the milestones raised. Not `error` — the work ran —
    and not `done` either: nobody judged that it holds. `blocked` with a note naming the step, so
    running the plan again judges it."""
    monkeypatch.setattr(Engine, "_milestone_verifier", _boom)
    await _run_plan(db, tmp_path, monkeypatch, prepare=_unowned_repo,
                    nodes=[TaskNode(id="a", title="Say hello", acceptance="Says hello.")],
                    acts={}, judge=lambda nid, acc: (True, "GODKENDT"))
    assert (await db.get_session("s1"))["status"] == "blocked"
    notes = [m["content"] for m in await db.get_messages("s1") if m["role"] == "note"]
    assert any("judging the plan's milestones" in n and "tail step exploded" in n
               for n in notes), notes
    assert not [n for n in await db.list_notifications() if n.get("title") == "Run failed"]


async def test_a_plan_whose_census_notification_raises_keeps_the_census_verdict(db, tmp_path,
                                                                               monkeypatch):
    """The census found the promised file missing (blocked); filing that raised. The verdict the
    run reached stands."""
    monkeypatch.setattr(Engine, "_notif_source", _aboom)
    await _run_plan(db, tmp_path, monkeypatch, prepare=_unowned_repo,
                    nodes=[TaskNode(id="a", title="Terrain channel",
                                    acceptance="Creates `src/terrain.js`.")],
                    acts={}, judge=lambda nid, acc: (True, "GODKENDT"))
    assert (await db.get_session("s1"))["status"] == "blocked"
    notes = [m["content"] for m in await db.get_messages("s1") if m["role"] == "note"]
    assert any("the delivery census" in n for n in notes), notes


# --- Fix round 1: every step after the answer runs on its own ---------------------------------
#
# The first version absorbed a tail failure and skipped every later step in the same block: a
# crashed scope nudge — the lazy-import incident itself — silently skipped starting the plan the
# run had just written.


async def test_a_failing_scope_nudge_still_starts_the_written_plan(monkeypatch):
    import glyph.agent.plan_guard as pg
    from glyph.knowledge.blueprint import BlueprintStore, resolve_blueprint_base

    with tempfile.TemporaryDirectory() as td:
        tmp_path = Path(td)
        db = await Database.connect(str(tmp_path / "t.db"))
        try:
            await db.create_project("p1", "P")
            await db.create_session("s1", "p1", "S")
            seen: list = []
            e = await _engine(tmp_path, db, seen)
            base = resolve_blueprint_base("", str(e.store_factory("p1").project_dir), "s1")

            async def planning_run_task(task, llm, registry, store, emit, **kw):
                BlueprintStore(base).write_node("s1", TaskNode(id="01", title="Do it"))
                emit(engine_mod.ev.ToolCallResult(id="t1", tool="task_write", ok=True,
                                                  summary="wrote 1 task", result={}))
                emit(engine_mod.ev.AssistantMessageComplete(content=ANSWER))
                return [{"role": "assistant", "content": ANSWER}]

            monkeypatch.setattr(pg, "needs_scope_nudge", _boom)
            started: list = []
            with unittest.mock.patch.object(engine_mod, "run_task", planning_run_task):
                e.start()
                await e.enqueue("s1", "p1", "plan this")

                async def record(sid, pid, text, **kw):
                    started.append(kw.get("run_mode"))
                    return True
                e.enqueue = record
                await e.resume(); await e.queue_idle()

            assert started == ["execute_plan"], "the written plan was not started"
            assert (await db.get_session("s1"))["status"] == "done"
            failed = [m["content"] for m in await db.get_messages("s1")
                      if m["role"] == "note" and "End of run" in m["content"]]
            assert len(failed) == 1 and "the scope nudge" in failed[0], failed
        finally:
            await db.close()


async def test_a_failing_milestone_judgement_still_lets_the_census_run(db, tmp_path, monkeypatch):
    """The census comes after the milestones in the plan's wrap-up; with the milestones broken it
    still finds the promised file missing and says so."""
    monkeypatch.setattr(Engine, "_milestone_verifier", _boom)
    await _run_plan(db, tmp_path, monkeypatch, prepare=_unowned_repo,
                    nodes=[TaskNode(id="a", title="Terrain channel",
                                    acceptance="Creates `src/terrain.js`.")],
                    acts={}, judge=lambda nid, acc: (True, "GODKENDT"))
    assert (await db.get_session("s1"))["status"] == "blocked"
    titles = [n["title"] for n in await db.list_notifications()]
    assert "Plan finished without its deliverable" in titles, titles
    failed = [m["content"] for m in await db.get_messages("s1")
              if m["role"] == "note" and "End of run" in m["content"]]
    assert len(failed) == 1 and "judging the plan's milestones" in failed[0], failed
