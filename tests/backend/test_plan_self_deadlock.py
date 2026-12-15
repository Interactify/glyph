"""A chat turn that asks for a plan must hand the work to the queue, not wait on it.

Observed 2026-10-13, session 23d42a01 (IPTV project, GLM-5.3-Flash): the chat turn called
`plan_from_here`, which queues a plan-task run for the SAME session — behind the turn that called
it, so it cannot start until that turn ends. The tool's note ("it appears in the Plan tab when it is
ready") had the model poll with `sleep` + `task_next` for three minutes, waiting on itself. It then
called `plan_run` with no tree on disk, which was accepted and queued a third item for the session;
the model gave up and built everything itself, and the two queued items would have planned and run
the same work over again. `/api/queue` listed the session three times, each row "running".

What holds now, in code: a planning tool that succeeds ENDS the turn after its tool round; `plan_run`
is refused while there is no tree or a plan is still being written; the queue never holds two of the
same plan-writing run; and each queue row is its own item, with its own label and status."""
import asyncio
import json

import pytest_asyncio

from glyph.agent.engine import Engine
from glyph.agent.llm import AssistantTurn, ToolCall
from glyph.builtin.plan_chat_tools import (PlanFromHereTool, PlanProjectTool, PlanRunTool,
                                           SetPhaseStopsTool)
from glyph.knowledge.blueprint import BlueprintStore, TaskNode
from glyph.knowledge.store import KnowledgeStore
from glyph.persistence.db import Database
from glyph.tools.base import ToolRegistry
from glyph.tools.shell import ShellTool


@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    try:
        yield d
    finally:
        await d.close()


def _registry_factory(store=None, disabled=None, project_id=None):
    disabled = disabled or set()
    tools = [ShellTool(), PlanFromHereTool(), PlanRunTool(), PlanProjectTool(), SetPhaseStopsTool()]
    return ToolRegistry([t for t in tools if t.name not in disabled])


def _engine(db, tmp_path, llm):
    return Engine(
        db=db,
        llm_factory=lambda model=None: llm,
        registry_factory=_registry_factory,
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / f"p_{pid}")),
        broadcast=lambda b: None,
    )


class _The23d42Model:
    """Replays session 23d42: asked for a plan, it calls `plan_from_here` and `plan_run` in one
    round; given the floor again WITH tools, it would go on to build the work itself (a shell
    call) — the exact thing that made the queued plan a duplicate. Asked with no tools, it says
    one closing line. It pauses the queue on its first call, so what the chat turn left queued is
    still there to be counted when the turn ends."""

    def __init__(self):
        self.engine = None
        self.calls: list[list] = []        # the tool schemas each call was offered
        self.rounds_with_tools = 0

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        self.calls.append(list(tools or []))
        if len(self.calls) == 1 and self.engine is not None:
            await self.engine.pause()
        if not tools:
            return AssistantTurn(content="Planen bliver skrevet, når dette svar slutter.",
                                 tool_calls=[])
        self.rounds_with_tools += 1
        if self.rounds_with_tools == 1:
            return AssistantTurn(content="", tool_calls=[
                ToolCall("c1", "plan_from_here", json.dumps({"quote": "lav en plan for det"})),
                ToolCall("c2", "plan_run", json.dumps({"quote": "lav en plan for det"})),
            ])
        # 23d42's next move: "Plan-flowet svarer ikke, så jeg tager selv styringen".
        return AssistantTurn(content="", tool_calls=[
            ToolCall(f"b{self.rounds_with_tools}", "shell",
                     json.dumps({"command": "echo building it myself"}))])


def _results(events_rows, name):
    return [e for e in events_rows if e.get("tool") == name]


async def test_the_23d42_sequence_ends_the_turn_refuses_the_run_and_queues_one_item(db, tmp_path):
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "IPTV")
    llm = _The23d42Model()
    engine = _engine(db, tmp_path, llm)
    llm.engine = engine
    engine.start()

    await engine.enqueue("s1", "p1", "lav en plan for det vi har aftalt")
    await engine.resume()
    # The chat turn ends (the model paused the queue), leaving what it queued behind.
    for _ in range(500):
        if not engine._running and llm.calls:
            break
        await asyncio.sleep(0.01)
    assert not engine._running, "the chat turn never ended"

    # The turn ENDED after the planning round: one round with tools, then a closing reply asked
    # with none. It never got the floor back to build the work itself.
    assert llm.rounds_with_tools == 1, f"the turn went on after plan_from_here: {llm.rounds_with_tools} rounds"
    assert llm.calls[1] == [], "the closing reply must be asked with no tools to call"
    msgs = await db.get_messages("s1")
    assert any(m["role"] == "assistant" and "Planen bliver skrevet" in m["content"] for m in msgs)

    # plan_run was refused: no tree yet, and the plan is still being written.
    events = await db.get_tool_events("s1")
    runs = _results(events, "plan_run")
    assert runs, events
    run_res = json.loads(runs[-1].get("result_json") or "{}")
    assert run_res.get("ok") is False, run_res
    assert "still being written" in run_res.get("error", ""), run_res

    # Exactly one item waits for the session: the plan-task run. No execute_plan behind it.
    pending = [w for w in engine._pending if w.session_id == "s1"]
    assert [(w.run_mode, w.force_skill) for w in pending] == [("normal", "plan-task")], pending
    snap = await engine.queue_snapshot()
    rows = [i for i in snap["items"] if i["session_id"] == "s1"]
    assert len(rows) == 1 and rows[0]["status"] == "queued" and rows[0]["label"] == "plan-task", rows
    await engine.stop()


async def test_plan_run_is_refused_on_a_session_with_no_tree(db, tmp_path):
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "one")
    engine = _engine(db, tmp_path, llm=None)
    res = await engine.request_plan_run("s1", "kør planen")
    assert res["ok"] is False and "no task tree" in res["error"], res
    assert not engine._pending


async def test_plan_run_is_refused_while_a_plan_is_being_written(db, tmp_path):
    """Even with a tree on disk (an earlier plan): a plan-writing run still waiting will replace or
    extend it, so running now would run the wrong plan."""
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "one")
    engine = _engine(db, tmp_path, llm=None)
    BlueprintStore(str(tmp_path / "p_p1")).write_node("s1", TaskNode(id="t1", title="root"))
    await engine.enqueue("s1", "p1", "plan it", force_skill="plan-task")
    res = await engine.request_plan_run("s1", "kør planen")
    assert res["ok"] is False and "still being written" in res["error"], res
    assert [w.run_mode for w in engine._pending] == ["normal"]


async def test_plan_run_still_queues_a_real_tree(db, tmp_path):
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "one")
    engine = _engine(db, tmp_path, llm=None)
    BlueprintStore(str(tmp_path / "p_p1")).write_node("s1", TaskNode(id="t1", title="root"))
    res = await engine.request_plan_run("s1", "kør planen")
    assert res["ok"] is True, res
    assert [w.run_mode for w in engine._pending] == ["execute_plan"]


async def test_a_second_plan_writing_run_for_a_session_is_refused(db, tmp_path):
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "one")
    engine = _engine(db, tmp_path, llm=None)
    assert await engine.enqueue("s1", "p1", "plan it", force_skill="plan-task") is True
    before = len(await db.get_messages("s1"))
    assert await engine.enqueue("s1", "p1", "plan it", force_skill="plan-task") is False
    assert len(engine._pending) == 1
    # Refused before anything was written: no second "plan it" in the transcript.
    assert len(await db.get_messages("s1")) == before


async def test_a_second_message_merges_into_the_one_already_waiting(db, tmp_path):
    """Two queued normal runs for one session would each answer the whole conversation, and the
    first would see the second message as history it never answered. One run answers both."""
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "one")
    engine = _engine(db, tmp_path, llm=None)
    assert await engine.enqueue("s1", "p1", "first") is True
    assert await engine.enqueue("s1", "p1", "second", attachments=["a1"]) is True
    pending = [w for w in engine._pending if w.session_id == "s1"]
    assert len(pending) == 1
    # The run's task is the latest message; the first is in the history it is built from.
    assert pending[0].text == "second" and pending[0].attachments == ["a1"]
    users = [m["content"] for m in await db.get_messages("s1") if m["role"] == "user"]
    assert users == ["first", "second"]


async def test_queue_rows_are_items_with_their_own_label_status_and_id(db, tmp_path):
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "one")
    engine = _engine(db, tmp_path, llm=None)
    BlueprintStore(str(tmp_path / "p_p1")).write_node("s1", TaskNode(id="t1", title="root"))
    await engine.enqueue("s1", "p1", "a question")
    await engine.enqueue("s1", "p1", "Execute the plan.", run_mode="execute_plan")
    # The session's own status says nothing about which of its items runs.
    await db.set_session_status("s1", "running")
    snap = await engine.queue_snapshot()
    rows = [i for i in snap["items"] if i["session_id"] == "s1"]
    assert [r["label"] for r in rows] == ["chat", "run plan"], rows
    assert [r["status"] for r in rows] == ["queued", "queued"], rows
    assert len({r["item_id"] for r in rows}) == 2, rows

    # Removing one row removes THAT item, not the first one for the session.
    assert await engine.remove("s1", item_id=rows[1]["item_id"]) is True
    assert [w.run_mode for w in engine._pending] == ["normal"]
    persisted = await db.list_queue_items()
    assert [r["run_mode"] for r in persisted] == ["normal"], persisted

    # No item id: every item of the session goes (deleting a session).
    await engine.enqueue("s1", "p1", "Execute the plan.", run_mode="execute_plan")
    assert await engine.remove("s1") is True
    assert not engine._pending and not await db.list_queue_items()


async def test_run_plan_still_works_while_the_writer_asks_to_start(db, tmp_path):
    """A plan-task run offers "Shall I start on it?" from INSIDE the run. The tree is written by
    then, and Run plan pressed meanwhile must queue it, not be refused as still being written."""
    from glyph.agent.engine import WorkItem
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "one")
    engine = _engine(db, tmp_path, llm=None)
    writer = WorkItem("s1", "p1", "plan it", force_skill="plan-task", queued_seq=1)
    engine._running = {"p1": writer}
    res = await engine.request_plan_run("s1", "kør planen")
    assert res["ok"] is False and "still being written" in res["error"], res   # nothing on disk yet
    BlueprintStore(str(tmp_path / "p_p1")).write_node("s1", TaskNode(id="t1", title="root"))
    res = await engine.request_plan_run("s1", "kør planen")
    assert res["ok"] is True, res
    assert [w.run_mode for w in engine._pending] == ["execute_plan"]


async def test_a_closing_reply_that_reaches_for_a_tool_becomes_the_fixed_line():
    """The loop alone decides the turn is over: a closing call that still asks for a tool runs
    nothing, and the person reads the fixed line instead."""
    from glyph.agent.loop import HANDED_OFF_MSG, run_agent

    ran = []

    class _Model:
        def __init__(self):
            self.n = 0

        async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
            self.n += 1
            if self.n == 1:
                return AssistantTurn(content="", tool_calls=[
                    ToolCall("c1", "plan_from_here", json.dumps({"quote": "planlæg det"}))])
            return AssistantTurn(content="", tool_calls=[
                ToolCall("c2", "shell", json.dumps({"command": "sleep 30"}))])

    tool = PlanFromHereTool()
    tool.session_id = "s1"

    async def start(text, force_skill):
        ran.append(force_skill)
        return {"ok": True}
    tool.start_plan_task = start
    events = []
    model = _Model()
    await run_agent("planlæg det", model, ToolRegistry([ShellTool(), tool]), _Emit(events))
    assert ran == ["plan-task"] and model.n == 2
    finals = [e for e in events if getattr(e, "type", "") == "assistant_message_complete"]
    assert finals and finals[-1].content == HANDED_OFF_MSG
    assert not [e for e in events if getattr(e, "type", "") == "tool_call_result"
                and getattr(e, "tool", "") == "shell"]


async def test_a_closing_line_that_describes_a_plan_not_yet_written_becomes_the_fixed_line():
    """98947f0d, 2026-11-07: asked for its closing line, GLM-5.3-Flash wrote "Opgavetræet er
    blevet oprettet ud fra DEV_PLAN.md (WP1-WP7 med test-gates) og ligger nu klar" — before the
    planner had started. The tree it then wrote covered WP1 and WP2. A closing line names nothing
    the tool's own note did not: what the plan holds is not known when it is said."""
    from glyph.agent.loop import HANDED_OFF_MSG, run_agent

    class _Model:
        def __init__(self):
            self.n = 0

        async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
            self.n += 1
            if self.n == 1:
                return AssistantTurn(content="", tool_calls=[
                    ToolCall("c1", "plan_from_here", json.dumps({"quote": "planlæg det"}))])
            return AssistantTurn(content=(
                "Opgavetræet er blevet oprettet ud fra DEV_PLAN.md (WP1-WP7 med test-gates) og "
                "ligger nu klar i Plan-fanen."), tool_calls=[])

    tool = PlanFromHereTool()
    tool.session_id = "s1"

    async def start(text, force_skill):
        return {"ok": True}
    tool.start_plan_task = start
    events = []
    await run_agent("planlæg det", _Model(), ToolRegistry([tool]), _Emit(events))
    finals = [e for e in events if getattr(e, "type", "") == "assistant_message_complete"]
    assert finals and finals[-1].content == HANDED_OFF_MSG, finals[-1].content


async def test_a_closing_line_in_the_persons_language_that_adds_nothing_is_kept():
    from glyph.agent.loop import run_agent

    said = "Planen bliver skrevet, når dette svar slutter — du finder den i Plan-fanen."

    class _Model:
        def __init__(self):
            self.n = 0

        async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
            self.n += 1
            if self.n == 1:
                return AssistantTurn(content="", tool_calls=[
                    ToolCall("c1", "plan_from_here", json.dumps({"quote": "planlæg det"}))])
            return AssistantTurn(content=said, tool_calls=[])

    tool = PlanFromHereTool()
    tool.session_id = "s1"

    async def start(text, force_skill):
        return {"ok": True}
    tool.start_plan_task = start
    events = []
    await run_agent("planlæg det", _Model(), ToolRegistry([tool]), _Emit(events))
    finals = [e for e in events if getattr(e, "type", "") == "assistant_message_complete"]
    assert finals and finals[-1].content == said


class _Emit:
    def __init__(self, sink):
        self.sink = sink

    def __call__(self, event):
        self.sink.append(event)

    def release(self):
        pass
