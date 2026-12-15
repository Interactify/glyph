"""Record what a model call actually cost, so the next question about a run is a query.

Diagnosing one dead run took five investigators and still ended "unresolved": nobody could say
which context window that leaf held, because the number is emitted as a ContextUsage event, shown
in the status bar, and stored nowhere. Settings rows carry no timestamps, the learned window had
since been reset, and only the LAST calibration factor per model survives.

The unit is a MODEL call, not a tool call — the turn where the model answers makes no tool call at
all, and that is the largest prompt and the one that dies.

Time is recorded in two halves on purpose. Every LLM call waits on its model server's limiter (one
call at a time by default), so a single duration would mostly measure queueing on a busy run, and "context makes this
model slow" would be indistinguishable from "something else was running". Generation time is paired
with completion tokens for the same reason: a long answer is not expensive context."""
import asyncio

import pytest

from glyph.agent.llm import AssistantTurn, OllamaClient
from glyph.agent.loop import _CTX_CALIB, run_agent
from glyph.persistence.db import Database
from glyph.tools.base import ToolRegistry


# ---- the store ---------------------------------------------------------------------------------

async def test_a_turn_round_trips():
    db = await Database.connect(":memory:")
    await db.add_turn_metric(session_id="s1", delegation_id="d1", model="m", context_limit=150_000,
                             estimate=42_000, calib=1.2, prompt_tokens=48_000,
                             completion_tokens=310, wait_ms=1_200, gen_ms=8_400)
    rows = await db.get_turn_metrics("s1")
    assert len(rows) == 1
    r = rows[0]
    assert (r["delegation_id"], r["model"], r["context_limit"]) == ("d1", "m", 150_000)
    assert (r["estimate"], r["calib"], r["prompt_tokens"]) == (42_000, 1.2, 48_000)
    assert (r["completion_tokens"], r["wait_ms"], r["gen_ms"]) == (310, 1_200, 8_400)
    await db.close()


async def test_turns_come_back_in_the_order_they_happened():
    db = await Database.connect(":memory:")
    for i in range(3):
        await db.add_turn_metric(session_id="s1", delegation_id=None, model="m",
                                 context_limit=1000, estimate=i, calib=1.0, prompt_tokens=i,
                                 completion_tokens=0, wait_ms=0, gen_ms=0)
    assert [r["estimate"] for r in await db.get_turn_metrics("s1")] == [0, 1, 2]
    await db.close()


async def test_another_session_is_not_returned():
    db = await Database.connect(":memory:")
    await db.add_turn_metric(session_id="other", delegation_id=None, model="m", context_limit=1,
                             estimate=1, calib=1.0, prompt_tokens=1, completion_tokens=1,
                             wait_ms=0, gen_ms=0)
    assert await db.get_turn_metrics("s1") == []
    await db.close()


async def test_time_to_first_token_round_trips():
    """ttft_ms splits gen_ms into reading the prompt and writing the answer."""
    db = await Database.connect(":memory:")
    await db.add_turn_metric(session_id="s1", delegation_id=None, model="m", context_limit=1,
                             estimate=1, calib=1.0, prompt_tokens=1, completion_tokens=200,
                             wait_ms=0, gen_ms=9_000, ttft_ms=4_200)
    await db.add_turn_metric(session_id="s1", delegation_id=None, model="m", context_limit=1,
                             estimate=1, calib=1.0, prompt_tokens=1, completion_tokens=2,
                             wait_ms=0, gen_ms=100)
    rows = await db.get_turn_metrics("s1")
    assert [r["ttft_ms"] for r in rows] == [4_200, None], "not measured is NULL, never 0"
    await db.close()


async def test_an_old_database_gains_the_ttft_column(tmp_path):
    """A turn_metric table from before the column: connect() adds it, the old row reads NULL."""
    import aiosqlite
    path = str(tmp_path / "old.db")
    async with aiosqlite.connect(path) as conn:
        await conn.execute(
            "CREATE TABLE turn_metric (id TEXT PRIMARY KEY, session_id TEXT NOT NULL, "
            "delegation_id TEXT, model TEXT, context_limit INTEGER, estimate INTEGER, calib REAL, "
            "prompt_tokens INTEGER, completion_tokens INTEGER, wait_ms INTEGER, gen_ms INTEGER, "
            "created_at TEXT DEFAULT (datetime('now')))")
        await conn.execute(
            "INSERT INTO turn_metric (id, session_id, model, completion_tokens, gen_ms) "
            "VALUES ('old', 's1', 'm', 5, 50)")
        await conn.commit()
    db = await Database.connect(path)
    try:
        await db.add_turn_metric(session_id="s1", delegation_id=None, model="m", context_limit=1,
                                 estimate=1, calib=1.0, prompt_tokens=1, completion_tokens=9,
                                 wait_ms=0, gen_ms=900, ttft_ms=300)
        rows = await db.get_turn_metrics("s1")
        assert [(r["id"] == "old", r["ttft_ms"]) for r in rows] == [(True, None), (False, 300)]
    finally:
        await db.close()


# ---- waiting for the limiter is not the model being slow ----------------------------------------

@pytest.fixture
def fresh_model_lock(monkeypatch):
    """The limiter a client with no server of its own waits on: the primary's, one slot. Fresh
    limiters per test, so nothing another test left held can leak in. Returned as a getter: a
    limiter belongs to the event loop it is asked for in, which is the test's."""
    from glyph import model_servers
    monkeypatch.setattr(model_servers, "_limiters", {})
    monkeypatch.setattr(model_servers, "default_server",
                        lambda: model_servers.ModelServer("primary", "Primary", "", "", 1))
    return lambda: model_servers.limiter_for(model_servers.default_server())



async def test_queueing_behind_the_model_lock_is_timed_apart_from_generating(monkeypatch, fresh_model_lock):
    """The trap this exists to avoid. A serial server's limiter queues every LLM call to it, so a
    single wall-clock number would report a call that waited 3s and generated for 0.2s as an
    expensive prompt.

    Deterministic on purpose: the limiter is held by the test, and the call's own work is instant. An
    earlier version raced two sleeping calls and asserted absolute millisecond windows — it passed
    alone and failed inside the full suite, because a loaded machine stretches a sleep. The claim is
    a RELATIONSHIP (time spent queueing is not counted as generating), so that is what is asserted."""
    from glyph.agent import llm as _llm

    async def instant(self, *a, **kw):
        return {"content": "x", "reasoning": "", "tool_calls": [], "finish_reason": "stop",
                "usage": {"prompt": 10, "completion": 1, "prompt_last": 10},
                "looped": False}

    monkeypatch.setattr(_llm.OllamaClient, "_stream_with_load_retry", instant)
    c = OllamaClient("m", base_url="http://127.0.0.1:1/v1", api_key="k")

    limiter = fresh_model_lock()
    await limiter.acquire()
    try:
        blocked = asyncio.create_task(c.complete([{"role": "user", "content": "a"}], []))
        await asyncio.sleep(0.2)                 # it cannot start; every ms here is queueing
        assert not blocked.done()
    finally:
        limiter.release()
    turn = await blocked

    assert turn.usage["wait_ms"] >= 150, "the time it spent queued is recorded as queueing"
    assert turn.usage["gen_ms"] < turn.usage["wait_ms"], (
        "and none of it is charged to generating — otherwise a busy queue reads as a slow model")


async def test_an_uncontended_call_reports_almost_no_wait(monkeypatch, fresh_model_lock):
    from glyph.agent import llm as _llm

    async def quick(self, *a, **kw):
        return {"content": "x", "reasoning": "", "tool_calls": [], "finish_reason": "stop",
                "usage": {"prompt": 5, "completion": 1, "prompt_last": 5},
                "looped": False}

    monkeypatch.setattr(_llm.OllamaClient, "_stream_with_load_retry", quick)
    c = OllamaClient("m", base_url="http://127.0.0.1:1/v1", api_key="k")
    turn = await c.complete([{"role": "user", "content": "a"}], [])
    assert turn.usage["wait_ms"] < 50


# ---- the run hands it over ----------------------------------------------------------------------

class _OneTurn:
    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        return AssistantTurn(content="done", tool_calls=[], usage={
            "prompt": 9_000, "prompt_last": 9_000, "completion": 120,
            "wait_ms": 40, "gen_ms": 2_500, "ttft_ms": 1_900})


async def test_the_run_records_the_turn_it_just_made():
    seen = []

    async def record(**kw):
        seen.append(kw)

    _CTX_CALIB["metric-model"] = 1.5
    try:
        await run_agent("t", _OneTurn(), ToolRegistry([]), lambda e: None, max_steps=1,
                        context_limit=150_000, model="metric-model", record_turn=record)
    finally:
        _CTX_CALIB.pop("metric-model", None)

    assert len(seen) == 1
    r = seen[0]
    assert r["model"] == "metric-model" and r["context_limit"] == 150_000
    assert r["prompt_tokens"] == 9_000 and r["completion_tokens"] == 120
    assert r["wait_ms"] == 40 and r["gen_ms"] == 2_500
    assert r["ttft_ms"] == 1_900
    assert r["calib"] == 1.5
    assert r["estimate"] > 0, "what Glyph believed, beside what the server said"


async def test_a_failure_to_record_never_breaks_the_run():
    """Measurement must never be able to kill the thing it measures."""
    async def broken(**kw):
        raise RuntimeError("disk full")

    events = []
    await run_agent("t", _OneTurn(), ToolRegistry([]), events.append, max_steps=1,
                    context_limit=150_000, model="m", record_turn=broken)
    assert any(getattr(e, "type", None) == "assistant_message_complete" for e in events)


# ---- the engine actually wires it ---------------------------------------------------------------

async def test_a_real_run_leaves_rows_behind(db, tmp_path):
    """The guarantee that matters. `record_turn` defaults to None, so a run_agent call site that
    forgets it records nothing and every test above still passes — this project has shipped a
    feature that was dead at the wiring before. So: run the engine for real and look in the table."""
    from glyph.agent.llm import ToolCall
    from glyph.tools.base import ToolRegistry
    from glyph.tools.shell import ShellTool
    from glyph.knowledge.store import KnowledgeStore
    from glyph.agent.engine import Engine
    from glyph.server import LLM_SETTINGS
    import json as _json

    class _Scripted:
        model = "measured-model"

        def __init__(self, turns):
            self.turns, self.calls = turns, 0

        async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
            t = self.turns[min(self.calls, len(self.turns) - 1)]
            self.calls += 1
            return t

        def use_profile(self, name):
            pass

    turns = [
        AssistantTurn(content="", tool_calls=[ToolCall("c1", "shell", _json.dumps({"command": "echo hi"}))],
                      usage={"prompt": 1_200, "prompt_last": 1_200, "completion": 30,
                             "wait_ms": 5, "gen_ms": 900}),
        AssistantTurn(content="done", tool_calls=[],
                      usage={"prompt": 3_400, "prompt_last": 3_400, "completion": 55,
                             "wait_ms": 2, "gen_ms": 1_500, "ttft_ms": 600}),
    ]
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    eng = Engine(db=db, llm_factory=lambda model=None: _Scripted(turns),
                 registry_factory=lambda store=None, disabled=None: ToolRegistry([ShellTool()]),
                 store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
                 broadcast=lambda e: None, llm_settings=LLM_SETTINGS)
    eng.start()
    await eng.enqueue("s1", "p1", "do the thing")
    await eng.queue_idle()

    rows = await db.get_turn_metrics("s1")
    assert len(rows) >= 2, f"a two-turn run recorded {len(rows)} turns"
    assert [r["prompt_tokens"] for r in rows[:2]] == [1_200, 3_400], "in the order they happened"
    assert rows[1]["gen_ms"] == 1_500 and rows[1]["completion_tokens"] == 55
    assert rows[1]["ttft_ms"] == 600 and rows[0]["ttft_ms"] is None, "unmeasured stays NULL"
    assert rows[0]["model"] == "measured-model"
    assert all(r["context_limit"] > 0 and r["estimate"] > 0 for r in rows[:2])
