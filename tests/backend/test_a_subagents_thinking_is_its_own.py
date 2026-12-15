"""A sub-agent's thought and notices are marked as its own, like its steps and its report.

_persist marks the tool event and the assistant message with the delegation they belong to, and
writes the `thought` row — flushed from the very same tool_call_start event — unmarked. Measured on
the real database: one session held 2,582 thought rows, every one of them unmarked, while only 144
messages carried the mark. With the sub-agent's steps now behind its own thread, those thoughts
were what was left of the flood in the conversation.
"""
import uuid

from glyph.agent import events as ev
from glyph.agent.engine import Engine
from glyph.persistence.db import Database


def _eng(db):
    e = Engine.__new__(Engine)
    e.db = db
    return e


async def _session():
    d = await Database.connect(":memory:")
    await d.create_project("p1", "P")
    await d.create_session("s1", "p1", "T")
    return d


async def test_a_thought_a_subagent_had_belongs_to_that_subagent():
    d = await _session()
    await _eng(d)._persist("s1", [
        ev.AssistantToken(delta="jeg kigger lige på filen", delegation_id="d1"),
        ev.ToolCallStart(id="t1", tool="read_file", args_raw="{}", delegation_id="d1"),
        ev.ToolCallResult(id="t1", tool="read_file", ok=True, summary="", result={}, delegation_id="d1"),
    ])
    row = next(r for r in await d.get_messages("s1") if r["role"] == "thought")
    assert row["delegation_id"] == "d1"


async def test_the_orchestrators_own_thought_stays_unmarked():
    d = await _session()
    await _eng(d)._persist("s1", [
        ev.AssistantToken(delta="jeg planlægger"),
        ev.ToolCallStart(id="t1", tool="shell", args_raw="{}"),
        ev.ToolCallResult(id="t1", tool="shell", ok=True, summary="", result={}),
    ])
    row = next(r for r in await d.get_messages("s1") if r["role"] == "thought")
    assert row["delegation_id"] is None


async def test_a_subagents_thought_is_not_in_the_conversation_but_is_in_its_thread():
    d = await _session()
    await d.add_delegation("d1", "s1", None, "Opgave", seq=await d.next_seq("s1"))
    await _eng(d)._persist("s1", [
        ev.AssistantToken(delta="jeg kigger lige på filen", delegation_id="d1"),
        ev.ToolCallStart(id="t1", tool="read_file", args_raw="{}", delegation_id="d1"),
        ev.ToolCallResult(id="t1", tool="read_file", ok=True, summary="", result={}, delegation_id="d1"),
    ])
    assert not any(i.get("content", "").startswith("jeg kigger")
                   for i in await d.get_timeline("s1") if i["kind"] == "message")
    assert any(i.get("content", "").startswith("jeg kigger")
               for i in await d.get_delegation_thread("d1") if i["kind"] == "message")


async def test_a_notice_a_subagent_raised_is_its_own_too():
    d = await _session()
    await _eng(d)._persist("s1", [ev.Notice(message="🔍 Verificerer…", delegation_id="d1")])
    row = next(r for r in await d.get_messages("s1") if r["role"] == "note")
    assert row["delegation_id"] == "d1"


async def test_a_plan_leaf_labels_its_sub_agent_with_the_leafs_title():
    """The prompt a leaf hands its sub-agent opens with an orientation block shared by every leaf.
    Ninety-five rows all reading the same first paragraph is not a thread anybody can follow — the
    line has to carry node.title, which the leaf already has.

    A wiring guard, deliberately narrow: three features this week were shipped dead at exactly this
    seam, where every unit below passes and nothing connects them. It reads the source with
    whitespace normalised, so reformatting or renaming a local does not break it; what it asserts is
    that the leaf's title reaches BOTH the stored row and the live event, which is the pair that
    makes the line read the same before and after a reload. The behaviour either side of the wire is
    covered for real in test_the_record_stays_reachable.py.
    """
    import inspect
    import re
    from glyph.agent import engine as eng_mod

    src = re.sub(r"\s+", " ", inspect.getsource(eng_mod.Engine._run))
    assert "title=node.title" in src, "the leaf must hand its title to the delegation"
    assert re.search(r"add_delegation\([^)]*title=title", src), "and it must be stored"
    assert re.search(r"DelegationStarted\([^)]*task=title or subtask", src), \
        "the live event needs the same label, or the row reads differently before and after reload"


async def test_thoughts_already_written_unmarked_are_claimed_by_their_own_tool_call():
    """2,582 of them exist on one real session.

    Claimed only where the row at N+1 CONTINUES a delegation that was already running. The wider
    "whatever is at N+1" rule also swept up the orchestrator's own sentence explaining why it was
    delegating — its `delegate` tool_call_start flushes the thought, and that tool's RESULT is not
    written until the sub-agent has finished, so N+1 there is the sub-agent's first event. See
    test_the_record_stays_reachable.py for that case."""
    d = await _session()
    await d.add_delegation("d1", "s1", None, "Opgave", seq=1)
    await d.add_tool_event("t0", "s1", "shell", "{}", "{}", True, delegation_id="d1", seq=4)
    await d.add_message("m1", "s1", "thought", "subagenten tænker", seq=5)
    await d.add_tool_event("t1", "s1", "read_file", "{}", "{}", True, delegation_id="d1", seq=6)
    await d.add_message("m2", "s1", "thought", "orkestratoren tænker", seq=7)
    await d.add_tool_event("t2", "s1", "shell", "{}", "{}", True, seq=8)

    await d.backfill_delegated_thoughts()

    rows = {r["id"]: r["delegation_id"] for r in await d.get_messages("s1")}
    assert rows["m1"] == "d1"
    assert rows["m2"] is None


async def test_the_backfill_leaves_everything_else_alone():
    d = await _session()
    await d.add_message("u1", "s1", "user", "gør det", seq=1)
    await d.add_tool_event("t1", "s1", "read_file", "{}", "{}", True, delegation_id="d1", seq=2)
    await d.add_message("a1", "s1", "assistant", "svar", seq=3)
    await d.add_tool_event("t2", "s1", "shell", "{}", "{}", True, delegation_id="d1", seq=4)

    await d.backfill_delegated_thoughts()

    rows = {r["id"]: r["delegation_id"] for r in await d.get_messages("s1")}
    assert rows["u1"] is None, "a user's own words are never a sub-agent's"
    assert rows["a1"] is None, "an assistant row is marked at write time or not at all"
