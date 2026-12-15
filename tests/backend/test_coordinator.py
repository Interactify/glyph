"""One voice holds the walk (spec 2026-10-02 §2): a code-made RUN STATE, one bounded agent turn, and
its word said once — as a lead note, or as the answer when the person spoke. A turn that fails says
so once and changes nothing."""
import asyncio

from glyph.agent import events as ev
from glyph.agent.coordinator import (MAX_TOOL_CALLS, Coordinator, Event, agent_turn, read_only_tools,
                                     run_state, walk_line)
from glyph.agent.coordinator_tools import (CoordinatorHooks, CoordinatorState, PlanAddTaskTool,
                                           StopPlanTool, TaskReportTool)
from glyph.agent.interject import Interjection, pending_question
from glyph.agent.report import parse_report, with_facts
from glyph.knowledge.blueprint import BlueprintStore, TaskNode

REPORTED = ("Wrote summary.py.\n\nREPORT\noutcome: partly done\n"
            "validation: ran python3 -m unittest -q, 7 passed\n"
            "blockers: the check looks for lib/summary.py\nfollow-ups: none")


def _store(tmp_path):
    s = BlueprintStore(str(tmp_path / "g"))
    s.write_node("s1", TaskNode(id="m", title="Milestone", children=["a", "b"]))
    s.write_node("s1", TaskNode(id="a", title="Summary", parent="m"))
    s.write_node("s1", TaskNode(id="b", title="Checkout", parent="m"))
    return s


def test_run_state_carries_the_record_the_event_and_the_limits(tmp_path):
    s = _store(tmp_path)
    a = s.get_node("s1", "a")
    a.status = "blocked"
    a.report = with_facts(parse_report(REPORTED), changes={"shop": ["summary.py"]},
                          checks=[{"name": "lib/summary.py exists", "passed": False}],
                          verdict="rejected", reason="lib/summary.py is missing")
    s.write_node("s1", a)
    state = CoordinatorState(s, "s1", tasks=2)
    state.per_task["a"] = 1
    text = run_state(state, goal="A shop library.", said="Is the summary done?",
                     event=Event(kind="blocked", node_id="a", title="Summary",
                                 detail="lib/summary.py is missing"))
    assert text.startswith("RUN STATE")
    assert "## The goal\nA shop library." in text
    assert "- [todo] m — Milestone (milestone — settles when its tasks do)" in text
    assert "  - [blocked] a — Summary" in text
    assert "  - [todo] b — Checkout (waits for its turn: #2 in the walk)" in text
    assert 'Task a "Summary" — blocked.' in text
    assert "outcome: partly done" in text
    assert "changes (read off git): shop: summary.py" in text
    assert "lib/summary.py exists failed" in text
    assert "You have revised or split this task 1 time(s) this run (limit 2)." in text
    assert "## The person said (since the last boundary)\nIs the summary done?" in text
    assert "Plan actions left this run: 6 of 6." in text


def test_the_end_state_names_what_is_still_waiting_on_the_person(tmp_path):
    # Review Focus 5.
    s = _store(tmp_path)
    s.set_status("s1", "a", "blocked")
    state = CoordinatorState(s, "s1", tasks=2)
    state.carded = {"a"}
    state.open_questions = ["Should summary.py live in lib/? (on task 'a')"]
    text = run_state(state, goal="g", said="",
                     event=Event(kind="end", detail=walk_line({"done": ["b"], "blocked": ["a"]})))
    assert ("The walk has ended: no task is left that can run without the person. "
            "Done this walk: 1; blocked: 1.") in text
    assert "## Waiting on the person (a decision card is open)\n- a — Summary" in text
    assert ("## Questions you asked the person that are still open\n"
            "- Should summary.py live in lib/? (on task 'a')") in text


def _coord(tmp_path, run_turn, *, said=(), timeout_s=None, should_stop=None, tools=None):
    s = _store(tmp_path)
    seen: list = []
    state = CoordinatorState(s, "s1", tasks=2, hooks=CoordinatorHooks(emit=seen.append))
    box = Interjection()
    for q in said:
        box.put(q)
    co = Coordinator(state=state, goal="g", emit=seen.append, run_turn=run_turn,
                     tools=tools or (lambda st: [TaskReportTool(st), StopPlanTool(st)]),
                     take_said=lambda: pending_question(box) or "", put_back_said=box.put_back,
                     should_stop=should_stop, timeout_s=timeout_s)
    return co, state, box, seen


def _says(text):
    async def run_turn(task, registry, emit, history):
        emit(ev.AssistantMessageComplete(content=text))
    return run_turn


async def test_a_settle_turn_says_its_word_as_a_lead_note(tmp_path):
    co, state, box, seen = _coord(tmp_path, _says("On course."))
    assert await co.turn(Event(kind="done", node_id="a", title="Summary")) is False
    notes = [e for e in seen if getattr(e, "type", "") == "lead_note"]
    assert [(n.comment, n.outcome, n.task, n.halt) for n in notes] == [("On course.", "done", "Summary", False)]
    assert state.notes == ["On course."]


async def test_an_answer_to_the_person_is_an_assistant_message(tmp_path):
    asked = []

    async def run_turn(task, registry, emit, history):
        asked.append(task)
        emit(ev.AssistantMessageComplete(content="One of two is done."))

    co, state, box, seen = _coord(tmp_path, run_turn, said=["How is it going?"])
    await co.turn(Event(kind="message"))
    assert "How is it going?" in asked[0]
    assert [e.content for e in seen if getattr(e, "type", "") == "assistant_message_complete"] == [
        "One of two is done."]
    assert not [e for e in seen if getattr(e, "type", "") == "lead_note"]
    assert not box


async def test_no_message_waiting_means_no_turn(tmp_path):
    ran = []

    async def run_turn(task, registry, emit, history):
        ran.append(task)

    co, *_ = _coord(tmp_path, run_turn)
    await co.turn(Event(kind="message"))
    assert ran == []


async def test_a_turn_that_times_out_says_so_once_and_gives_the_question_back(tmp_path):
    # Review Focus 1.
    async def run_turn(task, registry, emit, history):
        await asyncio.sleep(5)

    co, state, box, seen = _coord(tmp_path, run_turn, said=["Hello?"], timeout_s=0.05)
    assert await co.turn(Event(kind="done", node_id="a", title="Summary")) is False
    notices = [e.message for e in seen if getattr(e, "type", "") == "notice"]
    # Fix round 1 ruling: the person's message was taken and put back, so the Notice says so.
    assert notices == ["⚠ Glyph could not look over 'Summary' (it took longer than 0.05 s) — the "
                       "plan carries on; your message is kept and will be answered at the next "
                       "boundary."]
    assert pending_question(box) == "Hello?"


async def test_a_turn_that_raises_says_so_once_and_the_walk_goes_on(tmp_path):
    async def run_turn(task, registry, emit, history):
        raise RuntimeError("the model server went away")

    co, state, box, seen = _coord(tmp_path, run_turn)
    assert await co.turn(Event(kind="done", node_id="a", title="Summary")) is False
    notices = [e.message for e in seen if getattr(e, "type", "") == "notice"]
    assert notices == ["⚠ Glyph could not look over 'Summary' (RuntimeError: the model server went "
                       "away) — the plan carries on."]


async def test_a_turn_has_at_most_twelve_tool_calls(tmp_path):
    results = []

    async def run_turn(task, registry, emit, history):
        t = registry.get("task_report")
        for _ in range(MAX_TOOL_CALLS + 1):
            results.append(await t.run(t.args_model(id="a")))

    co, *_ = _coord(tmp_path, run_turn)
    await co.turn(Event(kind="done", node_id="a", title="Summary"))
    assert all(r["ok"] for r in results[:MAX_TOOL_CALLS])
    assert results[-1] == {"ok": False, "error": ("this turn has used its 12 tool calls — stop calling "
                                                  "tools and say what happened and what you did")}


async def test_stop_plan_in_a_turn_halts_and_the_note_says_so(tmp_path):
    async def run_turn(task, registry, emit, history):
        t = registry.get("stop_plan")
        await t.run(t.args_model(reason="the same check failed three times"))
        emit(ev.AssistantMessageComplete(content="Stopping: the same check failed three times."))

    co, state, box, seen = _coord(tmp_path, run_turn)
    assert await co.turn(Event(kind="blocked", node_id="a", title="Summary")) is True
    assert co.halted is True
    assert [n.halt for n in seen if getattr(n, "type", "") == "lead_note"] == [True]


async def test_a_message_that_arrives_during_a_turn_waits_for_the_next_one(tmp_path):
    # Review Focus 4.
    box_ref = {}
    asked = []

    async def run_turn(task, registry, emit, history):
        asked.append(task)
        if len(asked) == 1:
            box_ref["box"].put("And the tests?")          # typed while this turn thinks
        emit(ev.AssistantMessageComplete(content="Noted."))

    co, state, box, seen = _coord(tmp_path, run_turn)
    box_ref["box"] = box
    await co.turn(Event(kind="done", node_id="a", title="Summary"))
    assert "And the tests?" not in asked[0]
    assert bool(box) is True, "not lost, and not taken by the turn that was already running"
    await co.turn(Event(kind="message"))
    assert "And the tests?" in asked[1]
    assert not box


async def test_nothing_is_asked_after_a_stop(tmp_path):
    ran = []

    async def run_turn(task, registry, emit, history):
        ran.append(task)

    co, *_ = _coord(tmp_path, run_turn, should_stop=lambda: True)
    assert await co.turn(Event(kind="done", node_id="a", title="Summary")) is False
    assert ran == []


async def test_after_the_walk_ended_nothing_in_the_plan_changes(tmp_path):
    out = {}

    async def run_turn(task, registry, emit, history):
        add, stop = registry.get("plan_add_task"), registry.get("stop_plan")
        out["add"] = await add.run(add.args_model(id="c", title="C"))
        out["stop"] = await stop.run(stop.args_model(reason="late"))

    co, state, box, seen = _coord(
        tmp_path, run_turn,
        tools=lambda st: [PlanAddTaskTool(st, writer=None), StopPlanTool(st)])
    await co.turn(Event(kind="end", detail="The walk has ended: every task is settled."))
    assert out["add"]["ok"] is False and "walk has ended" in out["add"]["error"]
    assert out["stop"]["ok"] is False and state.halted is False


async def test_the_read_tools_cannot_write(tmp_path):
    (tmp_path / "w").mkdir()
    tools = read_only_tools(work_dir=str(tmp_path / "w"), part_roots=[], db=None, session_id="s1")
    assert [t.name for t in tools] == ["files", "code_search", "delegation_read"]
    files = tools[0]
    res = await files.run(files.args_model(action="write", path="x.txt", content="no"))
    assert res["ok"] is False and not (tmp_path / "w" / "x.txt").exists()


async def test_the_real_agent_turn_calls_tools_and_ends_in_a_note(tmp_path):
    from glyph.agent.llm import AssistantTurn, ToolCall

    calls = []

    class _Model:
        model = "m"

        async def complete(self, messages, tools, on_token=None, on_reasoning=None,
                           should_stop=None, **kw):
            calls.append({"messages": messages, "tools": tools})
            if len(calls) == 1:
                return AssistantTurn(content="", tool_calls=[
                    ToolCall(id="c1", name="task_report", arguments='{"id": "a"}')], usage={})
            return AssistantTurn(content="Nothing needs to change.", tool_calls=[], usage={})

    run = agent_turn(llm=_Model(), model="m", context_limit=32000)
    co, state, box, seen = _coord(tmp_path, run)
    await co.turn(Event(kind="done", node_id="a", title="Summary"))
    assert [t["function"]["name"] for t in calls[0]["tools"]] == ["task_report", "stop_plan"]
    # the tool's answer reached the model (as a tool message, or a <tool_response> turn)
    assert any('"status": "todo"' in str(m.get("content")) for m in calls[1]["messages"])
    assert [n.comment for n in seen if getattr(n, "type", "") == "lead_note"] == [
        "Nothing needs to change."]


def test_progress_leaves_a_cancelled_task_out_of_the_count(tmp_path):
    # A cancelled task is finished but not done: neither done nor open, and said on its own.
    s = _store(tmp_path)
    s.write_node("s1", TaskNode(id="c", title="Coupons", parent="m"))
    s.set_status("s1", "a", "done")
    c = s.get_node("s1", "c")
    c.cancel_reason = "the shop has no coupons"
    s.write_node("s1", c)
    s.set_status("s1", "c", "cancelled")
    text = run_state(CoordinatorState(s, "s1", tasks=3), goal="g", said="", event=Event(kind="message"))
    assert "Progress: 1 of 2 tasks done; 1 cancelled (not counted)." in text
    assert "  - [cancelled] c — Coupons [cancelled: the shop has no coupons]" in text


async def test_a_blocked_turn_reads_the_report_as_it_was_when_the_task_settled(tmp_path):
    # A revise clears a task's report. A blocked turn queued behind the turn that revised it still
    # reads what the task reported when it blocked: the event keeps it, taken before any action.
    asked = []
    gate = asyncio.Event()

    async def run_turn(task, registry, emit, history):
        asked.append(task)
        if len(asked) == 1:
            await gate.wait()
            s = co.state.store
            n = s.get_node("s1", "a")
            n.status, n.report = "todo", {}          # what a revise of `a` writes
            s.write_node("s1", n)

    co, state, box, seen = _coord(tmp_path, run_turn)
    a = state.store.get_node("s1", "a")
    a.status = "blocked"
    a.report = parse_report(REPORTED)
    state.store.write_node("s1", a)
    first = asyncio.create_task(co.turn(Event(kind="done", node_id="b", title="Checkout")))
    await asyncio.sleep(0)
    second = asyncio.create_task(co.turn(Event(kind="blocked", node_id="a", title="Summary")))
    await asyncio.sleep(0.01)
    gate.set()
    await asyncio.gather(first, second)
    assert "outcome: partly done" in asked[1]
    assert "It is todo now." in asked[1]


async def test_a_turn_stopped_on_the_way_says_no_word_and_gives_the_question_back(tmp_path):
    stop = {"now": False}

    async def run_turn(task, registry, emit, history):
        stop["now"] = True
        emit(ev.AssistantMessageComplete(content="⏹ Stopped by user."))   # the loop's own line

    co, state, box, seen = _coord(tmp_path, run_turn, said=["Status?"], should_stop=lambda: stop["now"])
    await co.turn(Event(kind="done", node_id="a", title="Summary"))
    assert not [e for e in seen if getattr(e, "type", "") in ("lead_note", "assistant_message_complete")]
    assert pending_question(box) == "Status?"


async def test_the_loops_own_ending_is_not_the_coordinators_word(tmp_path):
    from glyph.agent.loop import NO_RESPONSE_MSG

    co, state, box, seen = _coord(tmp_path, _says(NO_RESPONSE_MSG))
    await co.turn(Event(kind="done", node_id="a", title="Summary"))
    assert not [e for e in seen if getattr(e, "type", "") == "lead_note"]
    assert [e.message for e in seen if getattr(e, "type", "") == "notice"] == [
        "⚠ Glyph could not look over 'Summary' (the model gave no usable answer) — the plan carries on."]
    assert state.notes == []


async def test_a_failed_turn_says_nothing_it_half_wrote(tmp_path):
    async def run_turn(task, registry, emit, history):
        emit(ev.AssistantMessageComplete(content="Let me read the report first."))
        raise RuntimeError("boom")

    co, state, box, seen = _coord(tmp_path, run_turn)
    await co.turn(Event(kind="done", node_id="a", title="Summary"))
    assert not [e for e in seen if getattr(e, "type", "") == "lead_note"]


async def test_every_turn_gets_its_own_tools(tmp_path):
    # ask_person counts its questions on the tool: tools reused across turns would carry the cap over.
    from glyph.agent.coordinator_tools import AskPersonTool

    got = []

    async def run_turn(task, registry, emit, history):
        got.append(registry.get("ask_person"))
        t = registry.get("ask_person")
        for _ in range(2):
            assert (await t.run(t.args_model(question="Which path?")))["ok"]

    co, *_ = _coord(tmp_path, run_turn, tools=lambda st: [AskPersonTool(st)])
    await co.turn(Event(kind="done", node_id="a", title="Summary"))
    await co.turn(Event(kind="done", node_id="b", title="Checkout"))
    assert got[0] is not got[1]


async def test_an_answer_that_fails_says_the_message_is_kept(tmp_path):
    async def run_turn(task, registry, emit, history):
        raise RuntimeError("down")

    co, state, box, seen = _coord(tmp_path, run_turn, said=["Status?"])
    await co.turn(Event(kind="message"))
    assert [e.message for e in seen if getattr(e, "type", "") == "notice"] == [
        "⚠ Glyph could not answer you (RuntimeError: down) — the plan carries on; your message is "
        "kept and will be answered at the next boundary."]
    assert pending_question(box) == "Status?"


async def test_a_cancelled_turn_gives_the_message_back(tmp_path):
    async def run_turn(task, registry, emit, history):
        await asyncio.sleep(5)

    co, state, box, seen = _coord(tmp_path, run_turn, said=["Status?"])
    t = asyncio.create_task(co.turn(Event(kind="message")))
    await asyncio.sleep(0.01)
    t.cancel()
    try:
        await t
    except asyncio.CancelledError:
        pass
    assert pending_question(box) == "Status?"


async def test_a_model_that_cannot_be_reached_is_said_once_and_the_message_kept(tmp_path):
    # run_agent does not raise when the model is unreachable: it emits RunError and returns.
    class _Down:
        model = "m"

        async def complete(self, messages, tools, **kw):
            raise ConnectionRefusedError(61, "Connection refused")

    co, state, box, seen = _coord(tmp_path, agent_turn(llm=_Down(), model="m", context_limit=32000),
                                  said=["How is it going?"])
    await co.turn(Event(kind="message"))
    notices = [e.message for e in seen if getattr(e, "type", "") == "notice"]
    assert len(notices) == 1 and notices[0].startswith("⚠ Glyph could not answer you (")
    assert notices[0].endswith("your message is kept and will be answered at the next boundary.")
    assert not [e for e in seen if getattr(e, "type", "") in ("lead_note", "assistant_message_complete")]
    assert pending_question(box) == "How is it going?"


async def test_a_run_error_drops_whatever_the_turn_said(tmp_path):
    async def run_turn(task, registry, emit, history):
        emit(ev.AssistantMessageComplete(content="Looking at the report."))
        emit(ev.RunError(message="reached max steps (14) without finishing"))

    co, state, box, seen = _coord(tmp_path, run_turn)
    await co.turn(Event(kind="done", node_id="a", title="Summary"))
    assert [e.message for e in seen if getattr(e, "type", "") == "notice"] == [
        "⚠ Glyph could not look over 'Summary' (reached max steps (14) without finishing) — the plan "
        "carries on."]
    assert not [e for e in seen if getattr(e, "type", "") == "lead_note"]


async def test_a_stuck_loop_is_said_as_going_in_circles(tmp_path):
    from glyph.agent.loop import STUCK_LOOP_MSG

    co, state, box, seen = _coord(tmp_path, _says(STUCK_LOOP_MSG))
    await co.turn(Event(kind="done", node_id="a", title="Summary"))
    assert [e.message for e in seen if getattr(e, "type", "") == "notice"] == [
        "⚠ Glyph could not look over 'Summary' (the model went in circles without finishing, and "
        "was stopped) — the plan carries on."]
    assert not [e for e in seen if getattr(e, "type", "") == "lead_note"]


def test_the_cap_wrapper_keeps_what_the_loop_reads_off_a_tool(tmp_path):
    from glyph.agent.coordinator import _Capped
    from glyph.tools.base import Tool

    class _Asks(Tool):
        name, description, args_model = "x", "x", Event
        waits_for_human, runs_a_subagent = True, True

        async def run(self, args):
            return {"ok": True}

    t = _Capped(_Asks(), {"n": 0})
    assert t.waits_for_human is True and t.runs_a_subagent is True


class _Circling:
    """A model that thinks and never acts or answers, until the loop stops it (LOOP_STOP)."""
    model = "m"

    async def complete(self, messages, tools, **kw):
        from glyph.agent.llm import AssistantTurn
        return AssistantTurn(content="", tool_calls=[], usage={}, reasoning="let me think about it")


async def test_a_turn_stuck_in_thought_on_a_message_is_said_once_and_the_message_kept(tmp_path):
    # With no verifier the loop's stuck ending is internal (STUCK_SENTINEL): no RunError, no reply.
    co, state, box, seen = _coord(tmp_path, agent_turn(llm=_Circling(), model="m", context_limit=32000),
                                  said=["How is it going?"])
    await co.turn(Event(kind="message"))
    assert [e.message for e in seen if getattr(e, "type", "") == "notice"] == [
        "⚠ Glyph could not answer you (the model went in circles without finishing, and was stopped) "
        "— the plan carries on; your message is kept and will be answered at the next boundary."]
    assert pending_question(box) == "How is it going?"


async def test_a_settle_turn_stuck_in_thought_is_said_once(tmp_path):
    co, state, box, seen = _coord(tmp_path, agent_turn(llm=_Circling(), model="m", context_limit=32000))
    await co.turn(Event(kind="done", node_id="a", title="Summary"))
    assert [e.message for e in seen if getattr(e, "type", "") == "notice"] == [
        "⚠ Glyph could not look over 'Summary' (the model went in circles without finishing, and was "
        "stopped) — the plan carries on."]
    assert not [e for e in seen if getattr(e, "type", "") == "lead_note"]


async def test_a_turn_that_took_a_message_and_said_nothing_failed(tmp_path):
    async def run_turn(task, registry, emit, history):
        pass

    co, state, box, seen = _coord(tmp_path, run_turn, said=["Status?"])
    await co.turn(Event(kind="done", node_id="a", title="Summary"))
    assert [e.message for e in seen if getattr(e, "type", "") == "notice"] == [
        "⚠ Glyph could not look over 'Summary' (the model ended its turn without an answer) — the plan "
        "carries on; your message is kept and will be answered at the next boundary."]
    assert pending_question(box) == "Status?"


async def test_a_settle_turn_that_says_nothing_and_took_nothing_is_quiet(tmp_path):
    async def run_turn(task, registry, emit, history):
        pass

    co, state, box, seen = _coord(tmp_path, run_turn)
    await co.turn(Event(kind="done", node_id="a", title="Summary"))
    assert [e for e in seen if getattr(e, "type", "") in ("notice", "lead_note")] == []


async def test_a_put_back_that_raises_cannot_lose_the_notice_or_claim_the_message_kept(tmp_path):
    async def run_turn(task, registry, emit, history):
        raise RuntimeError("down")

    co, state, box, seen = _coord(tmp_path, run_turn, said=["Status?"])

    def _broken(text):
        raise OSError("mailbox gone")

    co._put_back = _broken
    await co.turn(Event(kind="message"))
    assert [e.message for e in seen if getattr(e, "type", "") == "notice"] == [
        "⚠ Glyph could not answer you (RuntimeError: down) — the plan carries on."]


# ── Task 5 fix round 1: the end turn's failure is said as the end ────────────────────────────────

def _falls_over():
    async def run_turn(task, registry, emit, history):
        raise RuntimeError("down")
    return run_turn


def _notices(seen):
    return [e.message for e in seen if getattr(e, "type", "") == "notice"]


async def test_a_failed_end_turn_never_says_the_plan_carries_on(tmp_path):
    co, state, box, seen = _coord(tmp_path, _falls_over())
    await co.turn(Event(kind="end", detail="The walk has ended."))
    assert _notices(seen) == ["⚠ Glyph could not look over the end of the walk (RuntimeError: down)."]


async def test_a_message_the_end_turn_could_not_answer_goes_where_the_engine_says(tmp_path):
    co, state, box, seen = _coord(tmp_path, _falls_over(), said=["How did it go?"])
    handed: list[str] = []

    async def after(text):
        handed.append(text)
        return "it is answered as a request of its own"

    co._after_the_end = after
    await co.turn(Event(kind="end", detail="The walk has ended."))
    assert handed == ["How did it go?"] and not box, "handed on, not left in a mailbox nobody reads"
    assert _notices(seen) == ["⚠ Glyph could not look over the end of the walk (RuntimeError: down) — "
                              "it is answered as a request of its own."]


async def test_a_message_the_end_turn_could_not_answer_nor_hand_on_is_said_lost(tmp_path):
    co, state, box, seen = _coord(tmp_path, _falls_over(), said=["How did it go?"])

    async def after(text):
        raise RuntimeError("no queue")

    co._after_the_end = after
    await co.turn(Event(kind="end", detail="The walk has ended."))
    assert _notices(seen) == ["⚠ Glyph could not look over the end of the walk (RuntimeError: down) — "
                              "the plan run has ended and your message was not answered; please send "
                              "it again."]
    assert not any("next boundary" in n or "carries on" in n for n in _notices(seen))


# ── final review M2: a turn that acted and then said nothing usable ───────────────────────────────

def _cancels_then(ending):
    async def run_turn(task, registry, emit, history):
        t = registry.get("plan_cancel_task")
        res = await t.run(t.args_model(id="b", reason="nothing needs it"))
        assert res["ok"], res
        if ending is not None:
            emit(ev.AssistantMessageComplete(content=ending))
    return run_turn


def _cancel_tools(st):
    from glyph.agent.coordinator_tools import PlanCancelTaskTool
    return [TaskReportTool(st), PlanCancelTaskTool(st)]


async def test_a_turn_that_acted_and_ended_empty_says_what_it_did_is_above(tmp_path):
    from glyph.agent.loop import EMPTY_DONE_MSG
    co, state, box, seen = _coord(tmp_path, _cancels_then(EMPTY_DONE_MSG), tools=_cancel_tools)
    await co.turn(Event(kind="done", node_id="a", title="Summary"))
    assert _notices(seen) == [
        "🧭 Glyph cancelled 'Checkout' (b): nothing needs it",
        "⚠ Glyph did not finish its note on 'Summary'; what it did is shown above — the plan "
        "carries on."]


async def test_a_turn_that_acted_took_a_message_and_said_nothing_keeps_it(tmp_path):
    co, state, box, seen = _coord(tmp_path, _cancels_then(None), said=["Status?"],
                                  tools=_cancel_tools)
    await co.turn(Event(kind="message"))
    assert _notices(seen)[-1] == (
        "⚠ Glyph did not finish its answer to you; what it did is shown above — the plan carries "
        "on; your message is kept and will be answered at the next boundary.")
    assert pending_question(box) == "Status?"


async def test_an_end_turn_that_acted_and_ended_empty_says_so_as_the_end(tmp_path):
    from glyph.agent.loop import NO_RESPONSE_MSG
    co, state, box, seen = _coord(tmp_path, _cancels_then(NO_RESPONSE_MSG), tools=_cancel_tools)
    await co.turn(Event(kind="done", node_id="a", title="Summary"))   # acts before the end
    seen.clear()
    co._run_turn = _says(NO_RESPONSE_MSG)
    await co.turn(Event(kind="end", detail="The walk has ended."))
    assert _notices(seen) == ["⚠ Glyph could not look over the end of the walk (the model gave no "
                              "usable answer)."], "no action in THIS turn: the old wording"


# ── final review M3: a timeout never cuts a compaction off halfway ────────────────────────────────

async def test_a_turn_timeout_does_not_cut_the_history_build_off_halfway(tmp_path):
    written: list[str] = []

    async def history():
        # compaction: delete the old rows, THEN write the summary — cut between the two, the old
        # rows are gone and no summary replaces them
        written.append("deleted")
        await asyncio.sleep(0.2)
        written.append("summary")
        return []

    async def run_turn(task, registry, emit, history):
        await asyncio.sleep(5)

    co, state, box, seen = _coord(tmp_path, run_turn, timeout_s=0.05)
    co._history = history
    await co.turn(Event(kind="done", node_id="a", title="Summary"))
    assert _notices(seen) == ["⚠ Glyph could not look over 'Summary' (it took longer than 0.05 s) — "
                              "the plan carries on."], "the turn is still bounded"
    await asyncio.sleep(0.4)
    assert written == ["deleted", "summary"]


# ── final review M4: no revise budget is offered for a task no tool may touch ─────────────────────

def test_run_state_offers_no_revise_budget_for_a_fix_loop_task(tmp_path):
    s = _store(tmp_path)
    s.write_node("s1", TaskNode(id="m", title="Milestone", children=["a", "b", "m-fix-1"]))
    s.write_node("s1", TaskNode(id="m-fix-1", title="Make 'Milestone' hold", parent="m", fix_for="m",
                                status="blocked"))
    state = CoordinatorState(s, "s1", tasks=3)
    text = run_state(state, goal="g", event=Event(kind="blocked", node_id="m-fix-1",
                                                   title="Make 'Milestone' hold"), said="")
    assert "You have revised or split this task" not in text
    assert "fix loop of milestone 'm'" in text
    plain = run_state(state, goal="g", event=Event(kind="blocked", node_id="a", title="Summary"),
                      said="")
    assert "You have revised or split this task 0 time(s) this run (limit 2)." in plain
