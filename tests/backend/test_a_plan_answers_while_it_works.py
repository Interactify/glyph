"""A message is answered while the task runs, as soon as the server has a free slot.

IPTV, 2026-10-13: a message typed during task t6 waited for t6 to settle — eleven minutes, while the
main model's server had three of its four slots free. The walk now watches the mailbox while tasks
run; when a message waits and a slot is free, the coordinator answers at once, beside the running
task. With no free slot, the boundary still answers it."""
import asyncio
import time

from glyph import model_servers as ms
from glyph.agent.plan_executor import execute_plan
from glyph.knowledge.blueprint import BlueprintStore, TaskNode


def _tree(tmp_path, ids=("a",)):
    s = BlueprintStore(str(tmp_path / "p"))
    s.write_node("s1", TaskNode(id="root", title="root", children=list(ids)))
    for i in ids:
        s.write_node("s1", TaskNode(id=i, title=f"Task {i}", parent="root"))
    return s


async def _walk(store, run_leaf, on_message, message_ready):
    async def verify_leaf(node, result):
        return (True, "")

    async def on_blocked(node, fb):
        return "skip"

    return await execute_plan(store, "s1", run_leaf, verify_leaf, on_blocked, lambda *a: None,
                              on_message=on_message, message_ready=message_ready)


async def test_a_message_is_answered_while_the_task_still_runs(tmp_path):
    running, release = asyncio.Event(), asyncio.Event()
    said = {"waiting": True}
    log = []

    async def run_leaf(node, feedback="", escalate=False):
        running.set()
        async with asyncio.timeout(5):
            await release.wait()               # only an answer DURING the task releases it
        log.append("leaf done")
        return (f"d-{node.id}", "built")

    async def on_message():
        if said["waiting"] and running.is_set() and not release.is_set():
            said["waiting"] = False
            log.append("answered")
            release.set()
        return False

    res = await _walk(_tree(tmp_path), run_leaf, on_message, lambda: said["waiting"])
    assert log[:2] == ["answered", "leaf done"]
    assert res["complete"] is True


async def test_no_free_slot_waits_for_the_boundary(tmp_path):
    log = []
    said = {"waiting": True}

    async def run_leaf(node, feedback="", escalate=False):
        await asyncio.sleep(0.8)               # longer than the watcher's tick
        log.append("leaf done")
        return (f"d-{node.id}", "built")

    async def on_message():
        if said["waiting"] and log:            # asked once the leaf settled
            said["waiting"] = False
            log.append("answered")
        elif said["waiting"]:
            log.append("asked before the leaf finished")
        return False

    await _walk(_tree(tmp_path), run_leaf, on_message, lambda: False)   # never a free slot
    assert "answered" in log
    assert log.index("leaf done") < log.index("answered")
    # The boundary BEFORE the first task asks too — before anything runs, which is not mid-task.
    assert log.count("asked before the leaf finished") <= 1


async def test_a_stop_from_an_answer_halts_at_the_next_boundary(tmp_path):
    ran = []
    said = {"waiting": True}

    async def run_leaf(node, feedback="", escalate=False):
        ran.append(node.id)
        await asyncio.sleep(0.8)
        return (f"d-{node.id}", "built")

    async def on_message():
        if said["waiting"] and ran:
            said["waiting"] = False
            return True                        # the coordinator, answering, stopped the plan
        return False

    res = await _walk(_tree(tmp_path, ("a", "b")), run_leaf, on_message, lambda: said["waiting"])
    assert ran == ["a"], "a stop said while 'a' ran must keep 'b' from starting"
    assert res["halted"] is True


def test_reply_slots_count_this_runs_work_and_every_other_run(monkeypatch):
    """GLM, parallel 4: a plan with three leaves running leaves one slot for the reply — its
    orchestrator is idle while they run, and the reply is its own call. A fourth leaf, or another
    run's sequence, takes the last one."""
    import contextvars
    s = ms.ModelServer("srv", "S", "http://srv.invalid/v1", "", 4)
    monkeypatch.setattr(ms, "configured_parallel", lambda server: 4)

    def inside(leaves, other=False):
        other_tok = contextvars.copy_context().run(ms.SERVER_LOAD.register_run, s) if other else None
        token = ms.SERVER_LOAD.register_run(s)           # this run's orchestrator
        held = [ms.SERVER_LOAD.branch(s) for _ in range(leaves)]
        try:
            for h in held:
                h.__enter__()
            return ms.reply_slots(s)
        finally:
            for h in held:
                h.__exit__(None, None, None)
            ms.SERVER_LOAD.release(token)
            if other_tok is not None:
                ms.SERVER_LOAD.release(other_tok)
    assert contextvars.copy_context().run(inside, 3) == 1
    assert contextvars.copy_context().run(inside, 4) == 0
    assert contextvars.copy_context().run(inside, 3, True) == 0
    monkeypatch.setattr(ms, "configured_parallel", lambda server: 1)
    assert contextvars.copy_context().run(inside, 1) == 0, "parallel 1 with a leaf running: none"
    assert ms.reply_slots(None) == 0 and ms.reply_slots(object()) == 0


async def test_a_message_during_an_answer_is_answered_next(tmp_path):
    """The watcher and a boundary may both ask at once: turns never overlap, and the message that
    arrived during the first answer is the second answer's — not dropped, not answered twice."""
    from glyph.agent import events as ev
    from glyph.agent.coordinator import Coordinator, Event
    from glyph.agent.coordinator_tools import CoordinatorHooks, CoordinatorState, TaskReportTool
    from glyph.agent.interject import Interjection, pending_question

    s = _tree(tmp_path, ("a",))
    seen, said_to, live = [], [], {"n": 0, "max": 0}
    box = Interjection()
    state = CoordinatorState(s, "s1", tasks=1, hooks=CoordinatorHooks(emit=seen.append))

    async def run_turn(task, registry, emit, history):
        live["n"] += 1
        live["max"] = max(live["max"], live["n"])
        said_to.append(task.split("## The person said (since the last boundary)\n")[-1].split("\n")[0])
        if len(said_to) == 1:
            box.put("Og den anden ting?")            # arrives while the first answer is given
        await asyncio.sleep(0.05)
        emit(ev.AssistantMessageComplete(content=f"Svar {len(said_to)}."))
        live["n"] -= 1

    co = Coordinator(state=state, goal="g", emit=seen.append, run_turn=run_turn,
                     tools=lambda st: [TaskReportTool(st)],
                     take_said=lambda: pending_question(box) or "", put_back_said=box.put_back,
                     settle_said=box.settle)
    box.put("Hvordan går det?")
    await asyncio.gather(co.turn(Event(kind="message")), co.turn(Event(kind="message")))
    await co.turn(Event(kind="message"))
    assert live["max"] == 1, "two answers ran at once"
    assert said_to == ["Hvordan går det?", "Og den anden ting?"]
    assert not box


async def test_an_answer_that_fails_is_not_retried_every_tick(tmp_path):
    """C2: a turn that cannot answer gives the message back; the watcher must not ask again every
    half second for the whole task — once per message, then the boundary."""
    attempts = []

    async def run_leaf(node, feedback="", escalate=False):
        await asyncio.sleep(2.0)
        return (f"d-{node.id}", "built")

    async def on_message():
        attempts.append(time.monotonic())
        return False                             # could not answer; the message stays waiting

    await _walk(_tree(tmp_path), run_leaf, on_message, lambda: 1)   # the same message all along
    during = [a for a in attempts[1:-1]]         # not the boundary before, nor the one after
    assert len(during) <= 1, f"{len(during)} attempts during one task"
