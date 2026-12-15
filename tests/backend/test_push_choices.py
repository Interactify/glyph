"""The person's four push choices (2026-10-09): a stuck run needs you, a plan awaiting review says
so, an unattended run is quiet unless it fails or needs you, and the phone port is never handed out."""
import asyncio
import tempfile
import unittest.mock
from pathlib import Path

import pytest

import glyph.agent.engine as engine_mod
from glyph import server
from glyph.agent.engine import Engine
from glyph.knowledge.store import KnowledgeStore
from glyph.persistence.db import Database
from glyph.phone.push import payload_for
from glyph.tools.base import ToolRegistry


@pytest.fixture
def pushes(monkeypatch):
    got: list[tuple] = []

    async def rec(kind, session_id, project_id, prompt_kind=""):
        got.append((kind, session_id, project_id, prompt_kind))
    monkeypatch.setattr(server, "_push_all", rec)
    return got


def _engine(tmp: Path, db) -> Engine:
    e = Engine(db=db, llm_factory=lambda m=None: object(),
               registry_factory=lambda store=None, disabled=None: ToolRegistry([]),
               store_factory=lambda pid: KnowledgeStore(str(tmp / "g"), str(tmp / f"p_{pid}")),
               broadcast=lambda d: None)
    e.on_run_end = server._push_on_run_end
    return e


async def _answers(task, llm, registry, store, emit, **kw):
    emit(engine_mod.ev.AssistantMessageComplete(content="done"))
    return [{"role": "user", "content": task}, {"role": "assistant", "content": "done"}]


async def _run(run_task=_answers, *, unattended=False, force_skill=None):
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        db = await Database.connect(str(tmp / "t.db"))
        try:
            await db.create_project("p1", "P")
            await db.create_session("s1", "p1", "S")
            with unittest.mock.patch.object(engine_mod, "run_task", run_task):
                e = _engine(tmp, db)
                if unattended:
                    await e.set_unattended("s1", True)
                e.start()
                await e.enqueue("s1", "p1", "go", force_skill=force_skill)
                await e.resume(); await e.queue_idle()
                await asyncio.gather(*list(e._run_end_tasks))
            return e
        finally:
            await db.close()


@pytest.fixture
def no_card(monkeypatch):
    async def none(sid):
        return []
    monkeypatch.setattr(server, "_pending_prompts", none)


@pytest.fixture
def a_card(monkeypatch):
    async def one(sid):
        return [{"id": "b1", "type": "blocked_task", "session_id": sid}]
    monkeypatch.setattr(server, "_pending_prompts", one)


# ---- the body texts -----------------------------------------------------------------------

@pytest.mark.parametrize("prompt,body", [
    ("stuck", "Is stuck — T"),
    ("plan_review", "Plan ready for review — T"),
])
def test_new_body_texts(prompt, body):
    assert payload_for("needs_you", "P", "T", "s", "p", "", prompt)["body"] == body


# ---- C1: a stuck run needs the person ------------------------------------------------------

async def _ended(status, *, stopped=False, unattended=False, reason=""):
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        db = await Database.connect(str(tmp / "t.db"))
        try:
            await db.create_project("p1", "P")
            await db.create_session("s1", "p1", "S")
            e = _engine(tmp, db)
            if unattended:
                await e.set_unattended("s1", True)
            e._run_ended("s1", "p1", status, stopped=stopped, reason=reason)
            await asyncio.gather(*list(e._run_end_tasks))
        finally:
            await db.close()


async def test_a_blocked_end_without_a_card_is_stuck(pushes, no_card):
    await _ended("blocked")
    assert pushes == [("needs_you", "s1", "p1", "stuck")]


async def test_a_blocked_end_with_a_card_adds_nothing(pushes, a_card):
    await _ended("blocked")
    assert pushes == []


async def test_a_stopped_blocked_end_pushes_nothing(pushes, no_card):
    await _ended("blocked", stopped=True)
    assert pushes == []


async def test_paused_and_stopped_statuses_push_nothing(pushes, no_card):
    await _ended("paused")
    await _ended("stopped")
    assert pushes == []


def _phases(*seq):
    """`_project_build_phase` answering `seq` in turn, the last one for good."""
    calls = list(seq)

    async def phase(self, item, store, advance=False):
        p = calls.pop(0) if len(calls) > 1 else calls[0]
        return p, ("R1 is not covered" if p == "stuck" else ""), False
    return phase


async def test_a_project_build_that_gives_up_is_stuck(pushes, no_card, monkeypatch):
    monkeypatch.setattr(Engine, "_project_build_phase", _phases("stuck"))

    async def never(*a, **kw):
        raise AssertionError("the stuck short-circuit runs no model")
    await _run(never, force_skill="project-build")
    assert pushes == [("needs_you", "s1", "p1", "stuck")]


async def test_a_stopped_project_build_short_circuit_pushes_nothing(pushes, no_card, monkeypatch):
    monkeypatch.setattr(Engine, "_project_build_phase", _phases("stuck"))
    orig = Engine._warn_if_code_changed

    async def stop_first(self, item, emit):
        self.request_stop(item.session_id)       # the person pressed Stop as the run began
        return await orig(self, item, emit)
    monkeypatch.setattr(Engine, "_warn_if_code_changed", stop_first)
    await _run(_answers, force_skill="project-build")
    assert pushes == []


async def test_the_attempt_that_trips_the_cap_is_stuck_not_done(pushes, no_card, monkeypatch):
    monkeypatch.setattr(Engine, "_project_build_phase", _phases("tree", "stuck"))
    await _run(_answers, force_skill="project-build")
    assert pushes == [("needs_you", "s1", "p1", "stuck")]


# ---- C2: a plan awaiting the person's review says so ---------------------------------------

async def test_a_planning_run_that_leaves_a_ready_plan_asks_for_review(pushes, no_card, monkeypatch):
    monkeypatch.setattr(Engine, "_project_build_phase", _phases("tree", "ready"))
    await _run(_answers, force_skill="project-build")
    assert pushes == [("needs_you", "s1", "p1", "plan_review")]


async def test_a_ready_plan_short_circuit_asks_for_review(pushes, no_card, monkeypatch):
    monkeypatch.setattr(Engine, "_project_build_phase", _phases("ready"))
    await _run(_answers, force_skill="project-build")
    assert pushes == [("needs_you", "s1", "p1", "plan_review")]


async def test_a_planning_run_whose_phase_did_not_reach_ready_is_just_done(pushes, no_card,
                                                                            monkeypatch):
    monkeypatch.setattr(Engine, "_project_build_phase", _phases("components", "tree"))
    await _run(_answers, force_skill="project-build")
    assert pushes == [("finished", "s1", "p1", "")]


async def test_a_plan_review_end_with_a_card_adds_nothing(pushes, a_card):
    await _ended("done", reason="plan_review")
    assert pushes == []


# ---- C3: unattended runs are quiet unless they fail or need you ---------------------------

async def test_an_unattended_run_that_finishes_pushes_nothing(pushes, no_card):
    await _run(_answers, unattended=True)
    assert pushes == []


async def test_an_unattended_run_that_fails_pushes_failed(pushes, no_card):
    async def boom(*a, **kw):
        raise RuntimeError("the model broke")
    await _run(boom, unattended=True)
    assert pushes == [("failed", "s1", "p1", "")]


async def test_an_unattended_stuck_run_still_needs_you(pushes, no_card):
    await _ended("blocked", unattended=True)
    assert pushes == [("needs_you", "s1", "p1", "stuck")]


async def test_an_unattended_prompt_still_pushes_needs_you(db, pushes, monkeypatch):
    monkeypatch.setattr(server.hub, "broadcast", lambda d: None)
    monkeypatch.setattr(server.app.state, "db", db, raising=False)
    monkeypatch.setattr(server, "_NEEDS_YOU_SENT", {})
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "one")
    await db.set_unattended("s1", True)
    server.approvals.note_prompt({"id": "u1", "type": "clarify_requested", "session_id": "s1"})
    try:
        await asyncio.gather(*list(server._NEEDS_YOU_TASKS))
        assert pushes == [("needs_you", "s1", "p1", "clarify_requested")]
    finally:
        server.approvals.resolve("u1", None)
        await asyncio.gather(*list(server._NEEDS_YOU_TASKS))
