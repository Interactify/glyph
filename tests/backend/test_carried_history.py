"""The next run starts from what the last one saw.

Run N+1's prompt used to be user and assistant prose only. A claim and the evidence behind it were
split at every run boundary: the claim stayed, the tool call that would show whether it was ever
checked was gone. With the snapshot, the history is what the model last held, then whatever prose
was written after it (a run that crashed before its snapshot, an old session)."""
import json

import pytest

from glyph.agent.carried import history_from
from glyph.agent.engine import Engine
from glyph.agent.llm import AssistantTurn
from glyph.agent.loop import run_agent
from glyph.builtin.tools import RecallTool
from glyph.persistence.db import Database
from glyph.tools.base import ToolRegistry

CALL = {"role": "assistant", "content": "", "tool_calls": [
    {"id": "c1", "type": "function", "function": {"name": "shell", "arguments": '{"command": "phpunit"}'}}]}
RESULT = {"role": "tool", "tool_call_id": "c1", "content": '{"ok": true, "exit_code": 0, "stdout": "98 passed"}'}
SNAP = {"messages": [{"role": "user", "content": "run tests"}, CALL, RESULT,
                     {"role": "assistant", "content": "98 green"}], "runs": [0]}


@pytest.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "db.sqlite"))
    await d.create_project("p1", "Media", root_dir="")
    await d.create_session("s1", "p1", "Session")
    try:
        yield d
    finally:
        await d.close()


def _engine(db):
    eng = Engine.__new__(Engine)
    eng.db = db
    eng._llm_settings = {}
    eng.broadcast = lambda *_a, **_k: None
    return eng


async def _history(db, budget=300_000):
    return await _engine(db)._build_history("s1", None, limit=1_048_576, model="m", large=True,
                                            budget=budget)


async def _snapshot(db, covers_seq):
    await db.set_session_context("s1", SNAP, answered_user_id="u1", covers_seq=covers_seq)


async def test_next_run_sees_what_the_last_one_saw(db):
    await db.add_message("u1", "s1", "user", "run tests", seq=1)
    await _snapshot(db, covers_seq=1)
    await db.add_message("a1", "s1", "assistant", "98 green", seq=5)      # persisted after the snapshot
    await db.add_message("u2", "s1", "user", "next", seq=6)               # the current task

    history = await _history(db)
    assert history == SNAP["messages"]


async def test_message_level_prefix_invariant(db):
    await db.add_message("u1", "s1", "user", "run tests", seq=1)
    await _snapshot(db, covers_seq=1)
    await db.add_message("u2", "s1", "user", "second", seq=6)
    await db.add_message("a2", "s1", "assistant", "second answer", seq=7)
    await db.add_message("u3", "s1", "user", "third", seq=8)
    history = await _history(db)
    assert history[:len(SNAP["messages"])] == SNAP["messages"]


async def test_an_interjection_is_not_duplicated(db):
    await db.add_message("u1", "s1", "user", "run tests", seq=1)
    await db.add_message("u1b", "s1", "user", "also check X", seq=3)     # said while it worked
    snap = {"messages": SNAP["messages"][:3] + [{"role": "user", "content": "also check X"}]
            + SNAP["messages"][3:], "runs": [0]}
    await db.set_session_context("s1", snap, answered_user_id="u1", covers_seq=4)
    await db.add_message("u2", "s1", "user", "next", seq=6)
    history = await _history(db)
    assert sum(1 for m in history if m.get("content") == "also check X") == 1


async def test_a_run_without_a_snapshot_keeps_its_prose(db):
    await db.add_message("u1", "s1", "user", "run tests", seq=1)
    await _snapshot(db, covers_seq=1)
    await db.add_message("a1", "s1", "assistant", "98 green", seq=5)
    await db.add_message("u2", "s1", "user", "second", seq=6)            # this run crashed: no snapshot
    await db.add_message("a2", "s1", "assistant", "second answer", seq=7)
    await db.add_message("u3", "s1", "user", "third", seq=8)
    history = await _history(db)
    assert history[-2:] == [{"role": "user", "content": "second"},
                            {"role": "assistant", "content": "second answer"}]
    assert sum(1 for m in history if m.get("content") == "98 green") == 1


async def test_old_session_without_snapshot_is_unchanged(db):
    await db.add_message("u1", "s1", "user", "one", seq=1)
    await db.add_message("a1", "s1", "assistant", "one answered", seq=2)
    await db.add_message("u2", "s1", "user", "two", seq=3)
    assert await _history(db) == [{"role": "user", "content": "one"},
                                  {"role": "assistant", "content": "one answered"}]


async def test_a_small_budget_ignores_the_snapshot(db):
    await db.add_message("u1", "s1", "user", "run tests", seq=1)
    await _snapshot(db, covers_seq=1)
    await db.add_message("a1", "s1", "assistant", "98 green", seq=5)
    await db.add_message("u2", "s1", "user", "next", seq=6)
    history = await _history(db, budget=38_400)
    assert not any(m.get("role") == "tool" for m in history)


def test_history_from_drops_the_current_task():
    rows = [{"id": "u2", "role": "user", "content": "next", "seq": 6, "delegation_id": None}]
    assert history_from(SNAP, rows, covers_seq=1) == SNAP["messages"]


class _Once:
    def __init__(self):
        self.tools = None

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        if self.tools is None:
            self.tools = [t["function"]["name"] for t in (tools or [])]
        return AssistantTurn(content="done", tool_calls=[], usage={})


async def test_recall_is_exposed_when_history_holds_a_pointer():
    pointed = {"role": "tool", "tool_call_id": "c1",
               "content": 'phpunit (98 passed)  [full output saved — call recall("c1") to retrieve it]'}
    llm = _Once()
    reg = ToolRegistry([RecallTool()], core=[])          # hidden, as the engine's registry has it
    await run_agent("q", llm, reg, lambda e: None, history=[{"role": "user", "content": "run"}, CALL, pointed],
                    context_limit=300_000, model="m", max_steps=3)
    assert "recall" in llm.tools


async def _tool(db, id, seq, cmd="phpunit", exit_code=0, delegation_id=None):
    await db.add_tool_event(id, "s1", "shell", json.dumps({"command": cmd}),
                            json.dumps({"ok": exit_code == 0, "exit_code": exit_code, "stdout": "98 passed"}),
                            exit_code == 0, seq=seq, delegation_id=delegation_id)


async def test_small_model_history_marks_what_was_run(db):
    """A 38k model keeps prose history — its own output fills its window in one run — but each
    reply that rested on tool calls now says which, from the tool log."""
    await db.add_message("u1", "s1", "user", "run tests", seq=1)
    await _tool(db, "t1", 2)
    await _tool(db, "t2", 3, delegation_id="d1")            # a sub-agent's call is not the reply's
    await db.add_message("a1", "s1", "assistant", "98 green", seq=4)
    await db.add_message("u2", "s1", "user", "next", seq=5)
    history = await _history(db, budget=38_400)
    assert history[:2] == [{"role": "user", "content": "run tests"}, {"role": "assistant", "content": "98 green"}]
    assert history[2]["role"] == "user" and history[2]["content"].startswith("[tool log for the reply above]")
    assert 'recall("t1")' in history[2]["content"] and "t2" not in history[2]["content"]
    assert len(history) == 3


async def test_small_model_reply_with_no_tools_gets_no_log(db):
    await db.add_message("u1", "s1", "user", "hi", seq=1)
    await db.add_message("a1", "s1", "assistant", "hello", seq=2)
    await db.add_message("u2", "s1", "user", "next", seq=3)
    assert await _history(db, budget=38_400) == [{"role": "user", "content": "hi"},
                                                 {"role": "assistant", "content": "hello"}]


async def test_a_long_tool_log_is_capped(db):
    await db.add_message("u1", "s1", "user", "do it", seq=1)
    for i in range(20):
        await _tool(db, f"t{i}", 2 + i, cmd=f"step {i}")
    await db.add_message("a1", "s1", "assistant", "done", seq=40)
    await db.add_message("u2", "s1", "user", "next", seq=41)
    log = (await _history(db, budget=38_400))[2]["content"]
    assert log.count('recall("') == 12 and "… and 8 more" in log
