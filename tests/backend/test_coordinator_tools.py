"""What the coordinator may do to a running plan, and the code that keeps it honest (spec
2026-10-02 §2, §6): the same validation a planner's write gets, a check at the instant of the
write, limits per task and per walk, and no way to mark anything done."""
import pytest

from glyph.agent.coordinator_tools import (ADDED_BY, PER_TASK_ACTIONS, CoordinatorHooks,
                                           CoordinatorState, not_editable, plan_tools)
from glyph.builtin.tools import TaskDecomposeTool, TaskWriteArgs, TaskWriteTool
from glyph.knowledge.blueprint import BlueprintStore, TaskNode


class _FakeDB:
    def __init__(self, on_read=None):
        self.on_read = on_read

    async def get_session(self, sid):
        if self.on_read is not None:
            self.on_read()
        return {"id": sid, "working_dir": ""}


def _wired(tool, fd, db=None):
    tool.db, tool.session_id, tool.fallback_dir = db or _FakeDB(), "s1", fd
    return tool


def _setup(tmp_path, *, tasks=2, db=None, **hooks):
    fd = str(tmp_path / "g")
    store = BlueprintStore(fd)
    store.write_node("s1", TaskNode(id="root", title="root", children=["a", "b"]))
    store.write_node("s1", TaskNode(id="a", title="Summary", parent="root", body="old body"))
    store.write_node("s1", TaskNode(id="b", title="Checkout", parent="root"))
    seen, changed = [], []
    state = CoordinatorState(store, "s1", tasks=tasks, hooks=CoordinatorHooks(
        emit=seen.append, status_changed=lambda nid, st: changed.append((nid, st)), **hooks))
    tools = {t.name: t for t in plan_tools(state, _wired(TaskWriteTool(), fd, db),
                                           _wired(TaskDecomposeTool(), fd, db))}
    return store, state, tools, seen, changed


async def _call(tools, name, **args):
    t = tools[name]
    return await t.run(t.args_model(**args))


def _notes(seen):
    return [e.message for e in seen if getattr(e, "type", "") == "notice"]


async def test_the_tools_are_these_and_none_marks_a_task_done(tmp_path):
    store, state, tools, seen, _ = _setup(tmp_path)
    assert set(tools) == {"task_report", "plan_add_task", "plan_revise_task", "plan_split_task",
                          "plan_cancel_task", "ask_person", "stop_plan"}
    for name in tools:
        assert "status" not in tools[name].args_model.model_fields, name
    await _call(tools, "plan_revise_task", id="a", instruction="x")
    await _call(tools, "plan_split_task", id="b", children=[{"id": "b1", "title": "B1"}])
    await _call(tools, "plan_cancel_task", id="b1", reason="not needed")
    assert all(n.status != "done" for n in store.list_nodes("s1"))


async def test_add_writes_a_todo_task_marked_as_the_coordinators(tmp_path):
    store, state, tools, seen, _ = _setup(tmp_path)
    res = await _call(tools, "plan_add_task", id="03b-fix-path", title="Move the summary to lib/",
                      acceptance="lib/summary.py exists", body="Move it.",
                      checks=[{"type": "command", "cmd": "test -f lib/summary.py"}])
    assert res == {"ok": True, "id": "03b-fix-path"}
    n = store.get_node("s1", "03b-fix-path")
    assert n.status == "todo" and n.added_by == ADDED_BY and n.checks[0]["cmd"] == "test -f lib/summary.py"
    assert state.walk_used == 1
    assert _notes(seen) == ["🧭 Glyph added a task to the plan: 'Move the summary to lib/' (03b-fix-path)."]


async def test_add_refuses_an_id_that_is_taken(tmp_path):
    store, state, tools, seen, _ = _setup(tmp_path)
    res = await _call(tools, "plan_add_task", id="a", title="Other")
    assert res["ok"] is False and "ids are unique" in res["error"]
    assert store.get_node("s1", "a").title == "Summary" and state.walk_used == 0


async def test_add_refuses_a_parent_that_is_done_or_running_underneath(tmp_path):
    store, state, tools, seen, _ = _setup(tmp_path)
    store.set_status("s1", "a", "in_progress")
    res = await _call(tools, "plan_add_task", id="c", title="C", parent="root")
    assert res["ok"] is False and "tasks running under it (a)" in res["error"]
    store.set_status("s1", "b", "done")
    res = await _call(tools, "plan_add_task", id="c", title="C", parent="b")
    assert res["ok"] is False and "is done" in res["error"]
    assert store.get_node("s1", "c") is None


async def test_revise_puts_a_blocked_task_back_in_line_with_the_instruction(tmp_path):
    store, state, tools, seen, changed = _setup(tmp_path)
    store.set_status("s1", "a", "blocked")
    res = await _call(tools, "plan_revise_task", id="a", instruction="Put summary.py in lib/.",
                      acceptance="lib/summary.py exists")
    assert res == {"ok": True, "id": "a", "status": "todo"}
    a = store.get_node("s1", "a")
    assert a.status == "todo" and a.retry_note == "Put summary.py in lib/."
    assert a.title == "Summary" and a.body == "old body" and a.parent == "root"
    assert a.acceptance == "lib/summary.py exists"
    assert ("a", "todo") in changed and state.per_task["a"] == 1
    assert _notes(seen) == ["🧭 Glyph rewrote task 'Summary' (a) and put it back in line: "
                            "Put summary.py in lib/."]


@pytest.mark.parametrize("status", ["in_progress", "done", "cancelled"])
async def test_revise_refuses_a_running_finished_or_cancelled_task(tmp_path, status):
    store, state, tools, seen, _ = _setup(tmp_path)
    store.set_status("s1", "a", status)
    res = await _call(tools, "plan_revise_task", id="a", instruction="x", body="new")
    assert res["ok"] is False
    assert store.get_node("s1", "a").body == "old body" and state.walk_used == 0


async def test_a_task_that_starts_while_the_revise_is_written_is_left_alone(tmp_path):
    # Review Focus 2: todo when the turn read it, running by the time the write lands — a wave
    # launched it while the write was awaiting the database.
    holder = {}
    db = _FakeDB(on_read=lambda: holder["store"].set_status("s1", "a", "in_progress"))
    store, state, tools, seen, _ = _setup(tmp_path, db=db)
    holder["store"] = store
    res = await _call(tools, "plan_revise_task", id="a", instruction="x", body="new body")
    assert res["ok"] is False and "running right now" in res["error"]
    a = store.get_node("s1", "a")
    assert a.status == "in_progress" and a.body == "old body"
    assert state.walk_used == 0 and _notes(seen) == []


async def test_a_task_is_revised_or_split_at_most_twice(tmp_path):
    store, state, tools, seen, _ = _setup(tmp_path, tasks=5)
    for _ in range(PER_TASK_ACTIONS):
        assert (await _call(tools, "plan_revise_task", id="a", instruction="again"))["ok"] is True
    res = await _call(tools, "plan_split_task", id="a", children=[{"id": "a1", "title": "A1"}])
    assert res["ok"] is False and "ask the person" in res["error"]
    assert store.get_node("s1", "a").children == []


async def test_a_walk_has_at_most_three_actions_per_task(tmp_path):
    store, state, tools, seen, _ = _setup(tmp_path, tasks=1)
    for i in range(3):
        assert (await _call(tools, "plan_add_task", id=f"x{i}", title=f"X{i}"))["ok"] is True
    res = await _call(tools, "plan_add_task", id="x3", title="X3")
    assert res["ok"] is False and "all 3 of its plan actions" in res["error"]
    assert store.get_node("s1", "x3") is None


async def test_split_marks_the_pieces_and_counts_against_the_task(tmp_path):
    store, state, tools, seen, changed = _setup(tmp_path)
    store.set_status("s1", "a", "blocked")
    res = await _call(tools, "plan_split_task", id="a",
                      children=[{"id": "a1", "title": "Write summary.py"},
                                {"id": "a2", "title": "Test it"}])
    assert res["ok"] is True and res["added"] == ["a1", "a2"]
    assert [store.get_node("s1", c).added_by for c in ("a1", "a2")] == [ADDED_BY, ADDED_BY]
    assert store.get_node("s1", "a").status == "todo" and ("a", "todo") in changed
    assert state.per_task["a"] == 1
    assert store.next_leaf("s1").id == "a1"


async def test_cancel_settles_a_task_with_its_reason(tmp_path):
    store, state, tools, seen, changed = _setup(tmp_path)
    res = await _call(tools, "plan_cancel_task", id="b", reason="Nothing needs a checkout yet.")
    assert res == {"ok": True, "id": "b", "status": "cancelled"}
    b = store.get_node("s1", "b")
    assert b.status == "cancelled" and b.cancel_reason == "Nothing needs a checkout yet."
    assert ("b", "cancelled") in changed
    assert _notes(seen) == ["🧭 Glyph cancelled 'Checkout' (b): Nothing needs a checkout yet."]


async def test_cancel_needs_a_reason_and_refuses_a_milestone(tmp_path):
    store, state, tools, seen, _ = _setup(tmp_path)
    assert (await _call(tools, "plan_cancel_task", id="b", reason="  "))["ok"] is False
    res = await _call(tools, "plan_cancel_task", id="root", reason="all of it")
    assert res["ok"] is False and "milestone" in res["error"]
    assert store.get_node("s1", "root").status == "todo"


async def test_ask_person_raises_the_card_for_a_blocked_task(tmp_path):
    raised = []

    async def raise_card(node, question):
        raised.append((node.id, question))
        return True

    store, state, tools, seen, _ = _setup(tmp_path, raise_card=raise_card)
    store.set_status("s1", "a", "blocked")
    res = await _call(tools, "ask_person", question="Should summary.py live in lib/?",
                      options=["lib/", "next to cart.py"], task_id="a")
    assert res == {"ok": True, "asked": "decision card", "task_id": "a"}
    assert raised == [("a", "Should summary.py live in lib/?\nOptions: lib/ / next to cart.py")]
    assert state.carded == {"a"} and _notes(seen) == []
    assert state.open_questions == ["Should summary.py live in lib/? (on task 'a')"]


async def test_ask_person_without_a_task_asks_in_the_conversation(tmp_path):
    told = []

    async def notify(title, detail):
        told.append((title, detail))

    store, state, tools, seen, _ = _setup(tmp_path, notify=notify)
    res = await _call(tools, "ask_person", question="Keep the old API?")
    assert res == {"ok": True, "asked": "in the conversation"}
    # An assistant message, so the conversation's history holds it (final review I4) — and only
    # that: a Notice beside it would show the question twice.
    assert [e.content for e in seen if getattr(e, "type", "") == "assistant_message_complete"] == [
        "❓ Keep the old API?"]
    assert _notes(seen) == []
    assert told == [("Glyph has a question", "Keep the old API?")]
    assert state.open_questions == ["Keep the old API?"]


async def test_nobody_to_ask_in_an_unattended_run(tmp_path):
    store, state, tools, seen, _ = _setup(tmp_path, unattended=lambda: True)
    res = await _call(tools, "ask_person", question="Keep the old API?")
    assert res["ok"] is False and "nobody is watching" in res["error"]


async def test_stop_plan_stops_and_nothing_changes_after(tmp_path):
    store, state, tools, seen, _ = _setup(tmp_path)
    res = await _call(tools, "stop_plan", reason="the brief changed under the run")
    assert res["ok"] is True and state.halted is True
    assert state.halt_reason == "the brief changed under the run"
    res = await _call(tools, "plan_add_task", id="c", title="C")
    assert res["ok"] is False and "stopping" in res["error"]


async def test_task_report_reads_the_stored_report(tmp_path):
    store, state, tools, seen, _ = _setup(tmp_path)
    a = store.get_node("s1", "a")
    a.report = {"outcome": "blocked", "blockers": "no lib/ folder"}
    store.write_node("s1", a)
    res = await _call(tools, "task_report", id="a")
    assert res["ok"] is True and res["report"] == {"outcome": "blocked", "blockers": "no lib/ folder"}
    assert res["status"] == "todo" and res["title"] == "Summary"
    assert (await _call(tools, "task_report", id="zz"))["ok"] is False


async def test_the_milestone_fix_loops_tasks_are_not_the_coordinators(tmp_path):
    store, state, tools, seen, _ = _setup(tmp_path)
    store.write_node("s1", TaskNode(id="m-fix-1", title="Make 'M' hold", fix_for="root",
                                    status="blocked"))
    assert "fix loop" in not_editable(store, "s1", store.get_node("s1", "m-fix-1"))
    res = await _call(tools, "plan_cancel_task", id="m-fix-1", reason="x")
    assert res["ok"] is False and store.get_node("s1", "m-fix-1").status == "blocked"


async def test_a_planners_rewrite_keeps_what_the_coordinator_recorded(tmp_path):
    # The same promise: the mark and the instruction stand. The report goes, as it did before the
    # coordinator existed: a rewritten task is not the attempt that report was about.
    fd = str(tmp_path / "g")
    store = BlueprintStore(fd)
    store.write_node("s1", TaskNode(id="a", title="A", added_by=ADDED_BY, retry_note="use lib/",
                                    retry_failed="no lib/ folder", report={"outcome": "blocked"}))
    res = await _wired(TaskWriteTool(), fd).run(TaskWriteArgs(id="a", title="A again"))
    assert res["ok"] is True
    a = store.get_node("s1", "a")
    assert (a.added_by, a.retry_note, a.retry_failed, a.report) == (
        ADDED_BY, "use lib/", "no lib/ folder", {})


async def test_a_planners_rewrite_with_a_new_promise_drops_the_old_instruction(tmp_path):
    fd = str(tmp_path / "g")
    store = BlueprintStore(fd)
    store.write_node("s1", TaskNode(id="a", title="A", acceptance="old", added_by=ADDED_BY,
                                    retry_note="use lib/", retry_failed="no lib/ folder"))
    res = await _wired(TaskWriteTool(), fd).run(TaskWriteArgs(id="a", title="A", acceptance="new"))
    assert res["ok"] is True
    a = store.get_node("s1", "a")
    assert (a.added_by, a.retry_note, a.retry_failed) == (ADDED_BY, "", "")


def test_the_instruction_is_said_once_by_the_attempt_that_reads_it(tmp_path):
    from glyph.agent.engine import settle_revision, take_revision
    store = BlueprintStore(str(tmp_path / "g"))
    store.write_node("s1", TaskNode(id="a", title="A", retry_note="Put it in lib/.",
                                    retry_failed="no lib/ folder"))
    n = store.get_node("s1", "a")
    assert take_revision(store, "s1", n) == ("Put it in lib/.", "no lib/ folder")
    assert take_revision(store, "s1", n) == ("", "")          # a retry of the same attempt
    # Not judged yet: an attempt stopped here leaves the instruction for the next run.
    stored = store.get_node("s1", "a")
    assert (stored.retry_note, stored.retry_failed) == ("Put it in lib/.", "no lib/ folder")
    # Judged: said and answered for — no retry and no later run hears it again.
    again = store.get_node("s1", "a")
    settle_revision(store, "s1", again)
    assert (again.retry_note, again.retry_failed) == ("", "")
    stored = store.get_node("s1", "a")
    assert (stored.retry_note, stored.retry_failed) == ("", "")
    assert take_revision(store, "s1", TaskNode(id="b", title="B")) == ("", "")


@pytest.mark.parametrize("blockers", ["none", "None.", "NONE", "", "  "])
async def test_a_blocked_report_that_names_no_blocker_gives_no_reason(tmp_path, blockers):
    store, state, tools, seen, _ = _setup(tmp_path)
    store.set_status("s1", "a", "blocked")
    a = store.get_node("s1", "a")
    a.report = {"outcome": "blocked", "blockers": blockers}
    store.write_node("s1", a)
    assert (await _call(tools, "plan_revise_task", id="a", instruction="use lib/"))["ok"] is True
    assert store.get_node("s1", "a").retry_failed == "it ended blocked; no reason was recorded"


async def test_a_blocked_report_that_names_its_blocker_gives_it(tmp_path):
    store, state, tools, seen, _ = _setup(tmp_path)
    store.set_status("s1", "a", "blocked")
    a = store.get_node("s1", "a")
    a.report = {"outcome": "blocked", "reason": "none", "blockers": "no lib/ folder to write to"}
    store.write_node("s1", a)
    assert (await _call(tools, "plan_revise_task", id="a", instruction="use lib/"))["ok"] is True
    assert store.get_node("s1", "a").retry_failed == "no lib/ folder to write to"


def test_the_revision_is_framed_as_what_happened():
    from glyph.agent.behaviours import coordinator_revision_text
    never_ran = coordinator_revision_text("Put it in lib/.")
    assert never_ran == "Glyph's coordinator revised this task.\nFor this attempt: Put it in lib/."
    assert "FAILED" not in never_ran.upper()
    assert coordinator_revision_text("Put it in lib/.", "no lib/ folder") == (
        "Glyph's coordinator revised this task after its previous attempt failed:\nno lib/ folder\n"
        "For this attempt: Put it in lib/.")


@pytest.mark.parametrize("status", ["done", "cancelled"])
def test_a_settled_task_keeps_no_instruction(tmp_path, status):
    # Mark done, or a cancel: a later Reset must not hand the next attempt a stale instruction.
    store = BlueprintStore(str(tmp_path / "g"))
    store.write_node("s1", TaskNode(id="a", title="A", retry_note="use lib/", retry_failed="x"))
    store.set_status("s1", "a", status)
    store.set_status("s1", "a", "todo")
    a = store.get_node("s1", "a")
    assert (a.retry_note, a.retry_failed) == ("", "")


async def test_a_revised_blocked_task_carries_why_it_failed_not_its_old_report(tmp_path):
    store, state, tools, seen, _ = _setup(tmp_path)
    store.set_status("s1", "a", "blocked")
    a = store.get_node("s1", "a")
    a.report = {"outcome": "blocked", "verdict": "rejected", "reason": "tests fail: no lib/"}
    store.write_node("s1", a)
    assert (await _call(tools, "plan_revise_task", id="a", instruction="use lib/"))["ok"] is True
    a = store.get_node("s1", "a")
    assert a.status == "todo" and a.report == {}
    assert (a.retry_note, a.retry_failed) == ("use lib/", "tests fail: no lib/")


async def test_a_revised_todo_task_that_never_ran_has_no_failure_on_record(tmp_path):
    store, state, tools, seen, _ = _setup(tmp_path)
    assert (await _call(tools, "plan_revise_task", id="b", instruction="use lib/"))["ok"] is True
    b = store.get_node("s1", "b")
    assert (b.retry_note, b.retry_failed) == ("use lib/", "")


async def test_a_milestone_whose_fix_loop_is_open_is_not_revised(tmp_path):
    # Reproduction: revising the milestone's promise rewrote its open fix task and reset its rounds.
    store, state, tools, seen, _ = _setup(tmp_path)
    root = store.get_node("s1", "root")
    root.acceptance, root.fix_rounds, root.children = "old promise", 1, ["a", "b", "m-fix-1"]
    store.write_node("s1", root)
    store.write_node("s1", TaskNode(id="m-fix-1", title="Make 'root' hold", parent="root",
                                    fix_for="root", acceptance="old promise"))
    why = not_editable(store, "s1", store.get_node("s1", "root"))
    assert "fix loop" in why and "m-fix-1" in why
    res = await _call(tools, "plan_revise_task", id="root", instruction="x", acceptance="new promise")
    assert res["ok"] is False and "fix loop" in res["error"]
    assert store.get_node("s1", "m-fix-1").acceptance == "old promise"
    assert store.get_node("s1", "root").fix_rounds == 1 and state.walk_used == 0
    res = await _call(tools, "plan_add_task", id="c", title="C", parent="root")
    assert res["ok"] is False and "fix loop" in res["error"]


async def test_a_milestone_whose_fix_loop_has_settled_can_be_revised(tmp_path):
    store, state, tools, seen, _ = _setup(tmp_path)
    root = store.get_node("s1", "root")
    root.children = ["a", "b", "m-fix-1"]
    store.write_node("s1", root)
    store.write_node("s1", TaskNode(id="m-fix-1", title="Make 'root' hold", parent="root",
                                    fix_for="root", status="done"))
    assert not_editable(store, "s1", store.get_node("s1", "root")) == ""


async def test_an_audit_write_that_fails_says_so(tmp_path, capsys, monkeypatch):
    store, state, tools, seen, _ = _setup(tmp_path)

    def broken(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(store, "set_plan_record", broken)
    assert (await _call(tools, "plan_cancel_task", id="b", reason="not needed"))["ok"] is True
    assert "disk full" in capsys.readouterr().err
    assert state.actions[-1]["action"] == "cancel"


async def test_a_turn_asks_the_person_at_most_twice(tmp_path):
    from glyph.agent.coordinator_tools import ASKS_PER_TURN
    store, state, tools, seen, _ = _setup(tmp_path)
    for i in range(ASKS_PER_TURN):
        assert (await _call(tools, "ask_person", question=f"Q{i}?"))["ok"] is True
    res = await _call(tools, "ask_person", question="One more?")
    assert res["ok"] is False and f"already asked the person {ASKS_PER_TURN} questions" in res["error"]
    assert state.open_questions == [f"Q{i}?" for i in range(ASKS_PER_TURN)]
    # The next turn builds its tools again, and may ask again.
    fd = str(tmp_path / "g")
    nxt = {t.name: t for t in plan_tools(state, _wired(TaskWriteTool(), fd),
                                         _wired(TaskDecomposeTool(), fd))}
    assert (await _call(nxt, "ask_person", question="Later?"))["ok"] is True


async def test_adding_under_a_blocked_task_puts_it_back_in_line_and_says_so(tmp_path):
    store, state, tools, seen, changed = _setup(tmp_path)
    store.set_status("s1", "b", "blocked")
    res = await _call(tools, "plan_add_task", id="b1", title="B1", parent="b")
    assert res["ok"] is True
    assert store.get_node("s1", "b").status == "todo" and ("b", "todo") in changed
    assert state.per_task["b"] == 1 and store.next_leaf("s1").id == "a"


async def test_adding_under_a_blocked_task_counts_against_it(tmp_path):
    store, state, tools, seen, changed = _setup(tmp_path, tasks=5)
    store.set_status("s1", "b", "blocked")
    state.per_task["b"] = PER_TASK_ACTIONS
    res = await _call(tools, "plan_add_task", id="b1", title="B1", parent="b")
    assert res["ok"] is False and "ask the person" in res["error"]
    assert store.get_node("s1", "b1") is None and store.get_node("s1", "b").status == "blocked"


async def test_the_shared_writer_never_carries_a_coordinators_guard(tmp_path):
    seen_guard = []
    holder = {}
    db = _FakeDB(on_read=lambda: seen_guard.append(holder["writer"].guard))
    fd = str(tmp_path / "g")
    store = BlueprintStore(fd)
    store.write_node("s1", TaskNode(id="a", title="A"))
    state = CoordinatorState(store, "s1", tasks=2)
    writer = _wired(TaskWriteTool(), fd, db)
    holder["writer"] = writer
    tools = {t.name: t for t in plan_tools(state, writer, _wired(TaskDecomposeTool(), fd, db))}
    assert (await _call(tools, "plan_revise_task", id="a", instruction="x"))["ok"] is True
    assert seen_guard and all(g is None for g in seen_guard)


async def test_every_action_is_on_the_record(tmp_path):
    store, state, tools, seen, _ = _setup(tmp_path)
    store.set_status("s1", "a", "blocked")
    await _call(tools, "plan_revise_task", id="a", instruction="use lib/")
    await _call(tools, "plan_cancel_task", id="b", reason="not needed")
    log = store.get_plan_record("s1")["coordinator_actions"]
    assert [(e["action"], e["task"], e["status_before"]) for e in log] == [
        ("revise", "a", "blocked"), ("cancel", "b", "todo")]
    assert all(isinstance(e["at"], float) for e in log)


async def test_a_task_that_starts_while_the_split_is_written_is_left_alone(tmp_path):
    # The same instant, through task_decompose's door: nothing is written under a running task.
    holder = {}
    db = _FakeDB(on_read=lambda: holder["store"].set_status("s1", "a", "in_progress"))
    store, state, tools, seen, _ = _setup(tmp_path, db=db)
    holder["store"] = store
    res = await _call(tools, "plan_split_task", id="a", children=[{"id": "a1", "title": "A1"}])
    assert res["ok"] is False and "running right now" in res["error"]
    a = store.get_node("s1", "a")
    assert a.status == "in_progress" and a.children == [] and store.get_node("s1", "a1") is None
    assert state.walk_used == 0 and state.per_task == {} and _notes(seen) == []


async def test_a_parent_whose_task_starts_while_the_add_is_written_takes_nothing(tmp_path):
    holder = {}
    db = _FakeDB(on_read=lambda: holder["store"].set_status("s1", "b", "in_progress"))
    store, state, tools, seen, _ = _setup(tmp_path, db=db)
    holder["store"] = store
    res = await _call(tools, "plan_add_task", id="c", title="C", parent="b")
    assert res["ok"] is False and "cannot add under 'b'" in res["error"]
    assert store.get_node("s1", "c") is None and state.walk_used == 0 and _notes(seen) == []


@pytest.mark.parametrize("tool,args", [
    ("plan_revise_task", {"instruction": "x", "body": "new"}),
    ("plan_split_task", {"children": [{"id": "k1", "title": "K1"}]}),
    ("plan_cancel_task", {"reason": "x"}),
])
async def test_a_milestone_with_work_running_under_it_is_left_alone(tmp_path, tool, args):
    store, state, tools, seen, _ = _setup(tmp_path)
    store.set_status("s1", "a", "in_progress")
    res = await _call(tools, tool, id="root", **args)
    assert res["ok"] is False and "tasks running under it (a)" in res["error"]
    root = store.get_node("s1", "root")
    assert root.children == ["a", "b"] and root.status == "todo" and state.walk_used == 0


@pytest.mark.parametrize("tool,args", [
    ("plan_revise_task", {"instruction": "x", "body": "new"}),
    ("plan_split_task", {"children": [{"id": "k1", "title": "K1"}]}),
])
async def test_the_fix_loop_is_not_revised_or_split_either(tmp_path, tool, args):
    store, state, tools, seen, _ = _setup(tmp_path)
    store.write_node("s1", TaskNode(id="m-fix-1", title="Make 'M' hold", fix_for="root",
                                    status="blocked", body="fix it"))
    res = await _call(tools, tool, id="m-fix-1", **args)
    assert res["ok"] is False and "fix loop" in res["error"]
    n = store.get_node("s1", "m-fix-1")
    assert (n.status, n.body, n.children) == ("blocked", "fix it", [])


async def test_a_cancel_that_settles_a_milestone_announces_it_so_it_is_judged(tmp_path):
    # The rollup is the store's (spec §3); announcing it is what makes the engine judge the
    # milestone (plan_executor's "cancelled" path does the same) — a cancel never skips judging.
    store, state, tools, seen, changed = _setup(tmp_path)
    store.set_status("s1", "a", "done")
    res = await _call(tools, "plan_cancel_task", id="b", reason="not needed")
    assert res["ok"] is True
    assert store.get_node("s1", "root").status == "done"
    assert changed == [("b", "cancelled"), ("root", "done")]


# ── final review M4: an instruction must reach a task that reads it ───────────────────────────────

async def test_revise_refuses_an_instruction_alone_on_a_milestone_and_spends_nothing(tmp_path):
    store, state, tools, seen, _ = _setup(tmp_path)
    res = await _call(tools, "plan_revise_task", id="root", instruction="Do it differently.")
    assert res["ok"] is False
    assert "milestone" in res["error"] and "instruction alone reaches no task" in res["error"]
    assert store.get_node("s1", "root").retry_note == ""
    assert state.per_task == {} and state.walk_used == 0
    # Naming the acceptance it already has changes nothing either.
    res = await _call(tools, "plan_revise_task", id="root", instruction="x",
                      acceptance=store.get_node("s1", "root").acceptance)
    assert res["ok"] is False and state.walk_used == 0


async def test_a_todo_milestones_promise_can_be_revised_and_no_note_is_left(tmp_path):
    # Residual R1: a split task became a container still carrying a wrong acceptance; once its
    # pieces finish, the sweep judges it against that. Rewriting the promise is a legal todo revise.
    store, state, tools, seen, _ = _setup(tmp_path)
    res = await _call(tools, "plan_revise_task", id="root",
                      instruction="The summary lives next to cart.py, not in lib/.",
                      acceptance="summary.py exists next to cart.py and the tests pass.")
    assert res == {"ok": True, "id": "root", "status": "todo"}
    root = store.get_node("s1", "root")
    assert root.acceptance == "summary.py exists next to cart.py and the tests pass."
    assert root.children == ["a", "b"]
    assert root.retry_note == "" and root.retry_failed == ""
    assert state.per_task == {"root": 1} and state.walk_used == 1
    assert _notes(seen)[-1].startswith("🧭 Glyph rewrote milestone '")


async def test_a_milestone_with_a_task_running_under_it_is_still_not_revised(tmp_path):
    store, state, tools, seen, _ = _setup(tmp_path)
    store.set_status("s1", "a", "in_progress")
    res = await _call(tools, "plan_revise_task", id="root", instruction="x", acceptance="new")
    assert res["ok"] is False and "running under it" in res["error"]
    assert store.get_node("s1", "root").acceptance == "" and state.walk_used == 0


# ── final review M5: a cancelled task is settled for the planner's split too ──────────────────────

async def test_task_decompose_refuses_a_cancelled_task(tmp_path):
    fd = str(tmp_path / "g")
    store = BlueprintStore(fd)
    store.write_node("s1", TaskNode(id="a", title="Summary", status="cancelled",
                                    cancel_reason="not needed"))
    tool = _wired(TaskDecomposeTool(), fd)
    res = await tool.run(tool.args_model(parent="a", children=[{"id": "a1", "title": "Piece"}]))
    assert res["ok"] is False and "cancelled" in res["error"]
    a = store.get_node("s1", "a")
    assert a.children == [] and a.status == "cancelled"
    assert store.get_node("s1", "a1") is None


def _block(store, nid, reason):
    store.set_status("s1", nid, "blocked")
    n = store.get_node("s1", nid)
    n.report = {"outcome": "blocked", "verdict": "rejected", "reason": reason}
    store.write_node("s1", n)


CD_FAIL = "✗ command: /bin/bash: line 0: cd: acme-api: No such file or directory"


async def test_a_task_that_fails_again_for_the_same_reason_is_not_rewritten_again(tmp_path):
    """2026-10-14 (docs/experiments/2026-10-lean-harness.md): a rewrite that did not change why the
    task fails changed nothing — a second one is a loop, not a fix. Ask the person instead."""
    store, state, tools, seen, _ = _setup(tmp_path, tasks=5)
    _block(store, "a", CD_FAIL)
    assert (await _call(tools, "plan_revise_task", id="a", instruction="cd elsewhere"))["ok"] is True
    _block(store, "a", CD_FAIL)
    res = await _call(tools, "plan_revise_task", id="a", instruction="cd elsewhere, really")
    assert res["ok"] is False and "same reason" in res["error"] and "ask_person" in res["error"]
    assert store.get_node("s1", "a").status == "blocked" and state.per_task["a"] == 1


async def test_one_cause_already_revised_on_another_task_is_the_plans_not_the_tasks(tmp_path):
    """full-2 rewrote nine tasks that all failed on the same `cd` from the wrong folder: the cause
    was shared, so no task's instructions could fix it."""
    store, state, tools, seen, _ = _setup(tmp_path, tasks=5)
    _block(store, "a", CD_FAIL)
    assert (await _call(tools, "plan_revise_task", id="a", instruction="fix the cd"))["ok"] is True
    _block(store, "b", CD_FAIL + "  ")
    res = await _call(tools, "plan_revise_task", id="b", instruction="fix the cd")
    assert res["ok"] is False and "another task" in res["error"]


async def test_a_different_reason_may_still_be_revised(tmp_path):
    store, state, tools, seen, _ = _setup(tmp_path, tasks=5)
    _block(store, "a", CD_FAIL)
    assert (await _call(tools, "plan_revise_task", id="a", instruction="fix the cd"))["ok"] is True
    _block(store, "a", "tests fail: 3 assertions")
    assert (await _call(tools, "plan_revise_task", id="a", instruction="fix the tests"))["ok"] is True
