"""The engine keeps the live tail honest: open for the run, trimmed only after a write landed,
closed only after the last one did (a flag cleared before the writes land reads as finished
while the database is still empty)."""
import asyncio
import contextlib
import inspect
import re
import tempfile
import unittest.mock
from pathlib import Path

import glyph.agent.engine as engine_mod
from glyph.agent.engine import Engine
from glyph.knowledge.store import KnowledgeStore
from glyph.live import REGISTRY
from glyph.persistence.db import Database
from glyph.tools.base import ToolRegistry


def _hub(seen):
    def broadcast(d):
        REGISTRY.stamp(d)        # what Hub.broadcast does (Task 3)
        seen.append(d)
    return broadcast


async def _engine(tmp_path, db, seen):
    return Engine(db=db, llm_factory=lambda m=None: object(),
                  registry_factory=lambda store=None, disabled=None: ToolRegistry([]),
                  store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / f"p_{pid}")),
                  broadcast=_hub(seen))


async def test_mid_run_the_tail_holds_what_the_database_does_not():
    gate, looked = asyncio.Event(), {}

    async def run_task(task, llm, registry, store, emit, **kw):
        emit(engine_mod.ev.AssistantToken(delta="Hal"))
        emit(engine_mod.ev.AssistantToken(delta="lo"))
        emit(engine_mod.ev.DelegationComplete(id="d0"))       # a flush boundary (should_flush_now)
        for _ in range(200):                                   # let the scheduled flush land
            if REGISTRY.snapshot("s1")["persisted_upto"] > 0:
                break
            await asyncio.sleep(0.01)
        emit(engine_mod.ev.Notice(message="after the flush"))
        looked["snap"] = REGISTRY.snapshot("s1")
        await gate.wait()
        emit(engine_mod.ev.AssistantMessageComplete(content="Hallo"))
        return [{"role": "user", "content": task}, {"role": "assistant", "content": "Hallo"}]

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        db = await Database.connect(str(tmp / "t.db"))
        try:
            await db.create_project("p1", "P"); await db.create_session("s1", "p1", "S")
            seen: list = []
            with unittest.mock.patch.object(engine_mod, "run_task", run_task):
                e = await _engine(tmp, db, seen)
                e.start()
                await e.enqueue("s1", "p1", "hej")
                await e.resume()
                for _ in range(200):
                    if "snap" in looked:
                        break
                    await asyncio.sleep(0.01)
                snap = looked["snap"]
                assert snap["running"] is True
                kinds = [x["type"] for x in snap["tail"]]
                assert "notice" in kinds, "an event after the flush is only in the tail"
                assert "assistant_token" in kinds, "an unfinished answer is not written: still here"
                assert snap["persisted_upto"] > 0, "the flush moved the line"
                gate.set()
                await e.queue_idle()
            end = REGISTRY.snapshot("s1")
            assert end["running"] is False and end["tail"] == []
            assert end["persisted_upto"] >= snap["seq"], "everything the run said is written"
            assert any(m["content"] == "Hallo" for m in await db.get_messages("s1"))
        finally:
            await db.close()


async def _run_one(tmp, run_task, patches=()):
    db = await Database.connect(str(tmp / "t.db"))
    try:
        await db.create_project("p1", "P"); await db.create_session("s1", "p1", "S")
        seen: list = []
        with unittest.mock.patch.object(engine_mod, "run_task", run_task):
            e = await _engine(tmp, db, seen)
            with contextlib.ExitStack() as st:
                for p in patches:
                    st.enter_context(p)
                e.start()
                await e.enqueue("s1", "p1", "hej")
                await e.resume()
                await e.queue_idle()
    finally:
        await db.close()


async def test_a_raise_before_the_run_proper_still_closes_the_tail():
    async def run_task(task, llm, registry, store, emit, **kw):
        return []

    async def boom(self, *a, **k):
        raise RuntimeError("before the run")

    with tempfile.TemporaryDirectory() as td:
        await _run_one(Path(td), run_task,
                       [unittest.mock.patch.object(Engine, "_warn_if_code_changed", boom)])
    assert REGISTRY.snapshot("s1")["running"] is False


async def test_a_failed_write_leaves_the_events_in_the_tail():
    looked = {}
    before = REGISTRY.snapshot("s1")["persisted_upto"]   # the registry outlives a test
    state = {"n": 0}

    async def flaky(self, *a, **k):
        state["n"] += 1
        raise RuntimeError("disk")     # every write fails: nothing may be trimmed

    async def run_task(task, llm, registry, store, emit, **kw):
        emit(engine_mod.ev.Notice(message="kept"))
        emit(engine_mod.ev.DelegationComplete(id="d0"))       # a flush boundary
        for _ in range(200):
            if state["n"] >= 1:
                break
            await asyncio.sleep(0.01)
        # `flaky` raises with no await after counting, so the flush's except has run by now.
        looked["snap"] = REGISTRY.snapshot("s1")
        return [{"role": "user", "content": task}]

    with tempfile.TemporaryDirectory() as td:
        await _run_one(Path(td), run_task, [unittest.mock.patch.object(Engine, "_persist", flaky)])
    assert state["n"] >= 1, "the write was attempted: otherwise nothing here is tested"
    snap = looked["snap"]
    assert snap["persisted_upto"] == before, "a failed write does not move the line"
    assert "notice" in [x["type"] for x in snap["tail"]], "its events are still where a joiner sees them"


async def test_a_flush_and_a_join_never_interleave():
    """The join reads the tail, then the timeline. A flush between the two would put a step in
    neither (trimmed from the tail, not yet read from the database) or in both."""
    lock = REGISTRY.lock("s-lock")
    order: list[str] = []

    async def fake_flush():
        async with lock:
            order.append("flush-start"); await asyncio.sleep(0.02); order.append("flush-end")

    async def fake_join():
        async with lock:
            order.append("join-start"); await asyncio.sleep(0.02); order.append("join-end")

    await asyncio.gather(fake_flush(), fake_join())
    assert order in (["flush-start", "flush-end", "join-start", "join-end"],
                     ["join-start", "join-end", "flush-start", "flush-end"])


def test_the_run_is_wired_to_the_tail():
    """Built and never wired has happened three times in a week. This is the wire."""
    src = re.sub(r"\s+", " ", inspect.getsource(Engine._run))
    assert "_live_view.begin(item.session_id)" in src
    assert "_live_view.lock(item.session_id)" in src
    assert "_live_view.persisted(item.session_id" in src
    i_end = src.find("_live_view.end(item.session_id)")
    i_last_write = src.rfind("await flush_persist()")
    assert i_end > i_last_write > 0, "closed only after the last write is awaited"
