"""A conversation agent that starts a task of the plan hands the plan to the plan runner.

26/9 (Acme): the agent wrote a 20-task tree, asked "shall I start on task 01?", and on a yes
did the task itself in its own thread — 38 commands, no sub-agent, the task's checks never ran —
then marked it done with task_status. The plan runner is what gives each task a sub-agent, lets its
checks decide, and reads each result and reports."""
from __future__ import annotations

import json

from glyph.agent.llm import AssistantTurn, ToolCall
from glyph.builtin.tools import PLAN_HANDOVER, TaskStatusArgs, TaskStatusTool
from glyph.knowledge.blueprint import BlueprintStore, TaskNode, resolve_blueprint_base


class _Tool(TaskStatusTool):
    """task_status over a store handed in, as the engine's resolution would give it."""

    def __init__(self, store):
        super().__init__()
        self._store = store
        self.session_id = "s1"

    async def _resolve_store(self):
        return self._store


def _tree(tmp_path):
    bp = BlueprintStore(str(tmp_path / "bp"))
    bp.write_node("s1", TaskNode(id="00-root", title="Plan", children=["01-a", "02-b"]))
    bp.write_node("s1", TaskNode(id="01-a", title="A", parent="00-root"))
    bp.write_node("s1", TaskNode(id="02-b", title="B", parent="00-root"))
    return bp


async def test_starting_a_task_hands_the_plan_over_and_changes_nothing(tmp_path):
    bp = _tree(tmp_path)
    asked = []
    t = _Tool(bp)
    t.hand_over = lambda: asked.append(1)
    res = await t.run(TaskStatusArgs(id="01-a", status="in_progress"))
    assert res == {"ok": False, "handed_over": True, "error": PLAN_HANDOVER}
    assert asked == [1]
    assert bp.get_node("s1", "01-a").status == "todo"


async def test_without_a_hand_over_it_sets_the_status_as_before(tmp_path):
    bp = _tree(tmp_path)
    t = _Tool(bp)                                   # the plan runner's own run wires none
    assert (await t.run(TaskStatusArgs(id="01-a", status="in_progress")))["ok"] is True
    assert bp.get_node("s1", "01-a").status == "in_progress"


async def test_other_statuses_are_not_a_start(tmp_path):
    bp = _tree(tmp_path)
    asked = []
    t = _Tool(bp)
    t.hand_over = lambda: asked.append(1)
    assert (await t.run(TaskStatusArgs(id="02-b", status="blocked")))["ok"] is True
    assert asked == []


async def test_a_run_that_starts_a_task_ends_by_starting_the_plan(tmp_path):
    from glyph.agent import engine as engine_mod
    from glyph.tools.base import ToolRegistry
    from tests.backend.test_parallel_delegates import _SeqLLM
    from tests.backend.test_parallel_final_fixes import _engine

    started = []

    def setup(eng):
        def _factory(store, disabled):
            return ToolRegistry([TaskStatusTool()])
        eng.registry_factory = _factory

        async def enqueue(session_id, project_id, text, **kw):
            started.append(kw.get("run_mode"))
        eng.enqueue = enqueue
        eng.plan_is_approved = lambda sid: True
        eng.approve_plan_start = lambda sid: None
        # The tree the run finds, where the engine's task tools resolve it for this session.
        base = resolve_blueprint_base("", str(tmp_path), "s1")
        bp = BlueprintStore(base)
        bp.write_node("s1", TaskNode(id="00-root", title="Plan", children=["01-a"]))
        bp.write_node("s1", TaskNode(id="01-a", title="A", parent="00-root"))

    llm = _SeqLLM([AssistantTurn(content="", tool_calls=[
        ToolCall("c1", "task_status", json.dumps({"id": "01-a", "status": "in_progress"}))])])
    d, events, _ = await _engine(llm, tmp_path, tools=("task_status",), setup=setup)
    notes = [e.get("message") for e in events if e.get("type") == "notice"]
    assert started == ["execute_plan"], (started, notes)
