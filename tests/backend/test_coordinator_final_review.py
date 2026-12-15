"""The final whole-branch review of the coordinator (feat/coordinator): what it found, pinned. Every
line shown to the person or to a model must be true to the record."""
import asyncio
import json

import pytest

from glyph import config
from glyph.agent import coordinator as co
from glyph.agent import events as ev
from glyph.agent.llm import AssistantTurn
from glyph.knowledge.blueprint import TaskNode
from tests.backend.test_the_coordinator_in_a_run import (LEAF_SAYS, _call, _Leaf, _rows,
                                                         _the_coordinator, _walk)


# ── I3: a chain of context splits has a bottom ───────────────────────────────────────────────────

class _OutgrowsDeep(_Leaf):
    """'Task deep' always outgrows its context; the decomposer answers with two pieces; every other
    task finishes."""

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None,
                       **kw):
        first = next((str(m.get("content") or "") for m in messages if m.get("role") == "user"), "")
        if first.startswith("Split this blocked task"):
            self.prompts.append(first)
            return AssistantTurn(content=json.dumps([
                {"id": "piece-1", "title": "Piece one", "body": "", "acceptance": "", "checks": []},
                {"id": "piece-2", "title": "Piece two", "body": "", "acceptance": "", "checks": []}]),
                tool_calls=[], usage={})
        out = await super().complete(messages, tools, on_token, on_reasoning, should_stop, **kw)
        if "Task deep" in first:
            return AssistantTurn(content=config.SPLIT_SENTINEL + " context budget reached",
                                 tool_calls=[], usage={})
        return out


def _splits_on(e) -> None:
    e.auto_decompose_enabled = lambda: True


def _chain(levels: int) -> list[TaskNode]:
    """root → x1 → … → x<levels>, each x produced by a context split; the last is the leaf."""
    nodes = [TaskNode(id="root", title="root", children=["x1"])]
    for i in range(1, levels + 1):
        last = i == levels
        nodes.append(TaskNode(id=f"x{i}", title="Task deep" if last else f"Level {i}",
                              parent="root" if i == 1 else f"x{i - 1}",
                              children=[] if last else [f"x{i + 1}"], added_by="context split"))
    return nodes


async def test_a_split_chain_at_its_limit_blocks_and_says_why(db, tmp_path, monkeypatch):
    from glyph.agent.engine import MAX_CONTEXT_SPLIT_DEPTH
    assert MAX_CONTEXT_SPLIT_DEPTH == 3
    seen_by_the_coordinator: list[str] = []

    async def decide(task, registry):
        seen_by_the_coordinator.append(task)
        return ""

    _the_coordinator(monkeypatch, decide)
    leaf = _OutgrowsDeep()
    eng, bp, seen, _ = await _walk(db, tmp_path, monkeypatch, leaf=leaf, tree=_chain(3),
                                   on_engine=_splits_on)
    deep = bp.get_node("s1", "x3")
    assert deep.status == "blocked" and deep.children == []
    assert not any(p.startswith("Split this blocked task") for p in leaf.prompts), "not split again"
    why = "too large for one context, and already split 3 levels deep"
    assert why in (deep.report or {}).get("reason", ""), deep.report
    assert any(why in t for t in seen_by_the_coordinator), "the coordinator hears the truth too"
    assert not any("decompose the remaining work" in t for t in seen_by_the_coordinator
                   if 'Task x3 "Task deep" — blocked.' in t)


async def test_one_level_below_the_limit_still_splits_and_marks_its_pieces(db, tmp_path, monkeypatch):
    async def decide(task, registry):
        return ""

    _the_coordinator(monkeypatch, decide)
    leaf = _OutgrowsDeep()
    eng, bp, seen, _ = await _walk(db, tmp_path, monkeypatch, leaf=leaf, tree=_chain(2),
                                   on_engine=_splits_on)
    deep = bp.get_node("s1", "x2")
    assert deep.children == ["piece-1", "piece-2"]
    assert all(bp.get_node("s1", c).added_by == "context split" for c in deep.children)
    assert all(bp.get_node("s1", c).status == "done" for c in deep.children)


def test_split_depth_counts_only_context_split_ancestors(tmp_path):
    from glyph.knowledge.blueprint import BlueprintStore, context_split_depth
    s = BlueprintStore(str(tmp_path / "p"))
    for n in [TaskNode(id="r", title="r", children=["a"]),
              TaskNode(id="a", title="a", parent="r", children=["b"], added_by="context split"),
              TaskNode(id="b", title="b", parent="a", children=["c"], added_by="coordinator"),
              TaskNode(id="c", title="c", parent="b", added_by="context split")]:
        s.write_node("s1", n)
    assert context_split_depth(s, "s1", s.get_node("s1", "c")) == 2
    assert context_split_depth(s, "s1", s.get_node("s1", "r")) == 0


# ── I4: a question asked in the chat is part of the conversation ───────────────────────────────────

async def test_a_question_asked_in_the_chat_reaches_the_conversation_history(db, tmp_path, monkeypatch):
    from glyph.agent.approval import ApprovalManager

    async def decide(task, registry):
        if 'Task a "Task a" — done.' in task:
            await _call(registry, "ask_person", question="Should the API keep the old names?",
                        options=["keep", "rename"])
        return ""

    _the_coordinator(monkeypatch, decide)
    eng, bp, seen, _ = await _walk(db, tmp_path, monkeypatch, approvals=ApprovalManager())
    asked = "❓ Should the API keep the old names?\nOptions: keep / rename"
    history = await eng._build_history("s1", None, 100_000)
    assert {"role": "assistant", "content": asked} in history
    # One visible line: the assistant row, and no Notice saying the same thing again.
    assert (await _rows(db, "assistant")).count(asked) == 1
    assert not any("Should the API keep the old names?" in n for n in await _rows(db, "note"))


# ── M1: a message that passed the check as the walk ended still reaches someone ──────────────────

async def test_a_message_whose_plan_ended_during_its_own_write_is_queued_not_boxed(db):
    from glyph.agent.engine import Engine
    eng = Engine.__new__(Engine)
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    eng.db = db
    eng._plan_sessions = {"s1"}
    eng._plan_held = set()
    queued: list = []

    async def enqueue(sid, pid, text, **kw):
        queued.append((sid, text, kw))
        return True
    eng.enqueue = enqueue
    _write = db.add_message

    async def add_message(*a, **kw):
        eng._plan_sessions.discard("s1")       # the walk's finally runs during this await
        return await _write(*a, **kw)
    db.add_message = add_message

    took = await eng.user_said("s1", "p1", "Are we there yet?")
    assert took is False
    assert queued == [("s1", "Are we there yet?", {"recorded": True})]
    assert not getattr(eng, "_interject", {}).get("s1"), "nothing left in a mailbox nobody reads"
    assert [m["content"] for m in await db.get_messages("s1") if m["role"] == "user"] == [
        "Are we there yet?"], "written once, not again by the queue"


# ── M7: a Stop during a failing end turn queues nothing ───────────────────────────────────────────

async def test_a_stop_during_an_end_turn_that_fails_queues_no_follow_up(db, tmp_path, monkeypatch):
    runs: list = []
    holder: dict = {}

    def on_engine(e):
        holder["eng"] = e
        orig = e._run

        async def _run(item):
            runs.append((item.run_mode, item.text))
            return await orig(item)
        e._run = _run

    async def decide(task, registry):
        if 'Task b "Task b" — done.' in task:
            await holder["eng"].user_said("s1", "p1", "Hvordan går det?")
        if "## The person said" in task and "The walk has ended" in task:
            holder["eng"].request_stop("s1")
            raise RuntimeError("the model fell over")
        return ""

    _the_coordinator(monkeypatch, decide)
    await _walk(db, tmp_path, monkeypatch, on_engine=on_engine)
    assert runs == [("execute_plan", "Execute the plan.")], "Stop means stop: no follow-up run"
    notes = await _rows(db, "note")
    assert not any("answered as a request of its own" in n for n in notes), notes


# ── Residual R2: the sentinel is code's, never shown ──────────────────────────────────────────────

async def test_a_split_limit_block_is_said_without_the_sentinel(db, tmp_path, monkeypatch):
    from glyph.agent.approval import ApprovalManager
    told: list[str] = []

    async def decide(task, registry):
        told.append(task)
        return ""

    _the_coordinator(monkeypatch, decide)
    eng, bp, seen, _ = await _walk(db, tmp_path, monkeypatch, leaf=_OutgrowsDeep(), tree=_chain(3),
                                   on_engine=_splits_on, approvals=ApprovalManager())
    why = "too large for one context, and already split 3 levels deep"
    notes = await _rows(db, "note")
    assert f"🚧 Task 'Task deep' is blocked: {why} — it is not split again" in notes, notes
    assert not any(config.SPLIT_SENTINEL in n for n in notes), notes
    assert not any(config.SPLIT_SENTINEL in t for t in told if "Task x3" in t)
    deep = bp.get_node("s1", "x3")
    assert config.SPLIT_SENTINEL not in json.dumps(deep.report, ensure_ascii=False)
    cards = [e for e in seen if isinstance(e, dict) and e.get("type") == "blocked_task"]
    assert cards and all(config.SPLIT_SENTINEL not in (c.get("feedback") or "") for c in cards), cards
    inbox = [n for n in await db.list_notifications() if n["title"] == "Blocked: Task deep"]
    assert inbox and config.SPLIT_SENTINEL not in inbox[0]["body"]
