"""What the coordinator may do to a running plan — and the code that keeps it honest.

Spec 2026-10-02 §2 and §6. Every plan action goes through the validation a planner's write gets
(`task_write`, `task_decompose`), plus what a planner never needed because nothing ran while it
planned: a running, finished or cancelled task is never changed, nor a milestone with work running
under it, nor a task of the milestone fix loop; ids are unique; and every action is bounded — at most
PER_TASK_ACTIONS revisions or splits of one task, and WALK_ACTIONS_PER_TASK × tasks plan actions per
walk. No tool here marks a task done: only judging does.

The "may this task be changed" check is made again at the instant of the write, with no await
between it and the write (`TaskWriteTool.guard`, `TaskDecomposeTool.guard`): in wave mode other
leaves launch while the coordinator thinks."""
from __future__ import annotations

import copy
import time
import traceback
from dataclasses import dataclass
from typing import Awaitable, Callable

from pydantic import BaseModel, Field

from glyph.agent import events as ev
from glyph.builtin.tools import TaskDecomposeArgs, TaskWriteArgs
from glyph.knowledge.blueprint import SETTLED
from glyph.tools.base import MALFORMED_TOOL_CALL, Tool

PER_TASK_ACTIONS = 2
WALK_ACTIONS_PER_TASK = 3
#: Questions one coordinator turn may put to the person. A turn's tools are built for that turn
#: (`plan_tools`), so the count is the AskPersonTool's own.
ASKS_PER_TURN = 2
EDITABLE = ("todo", "blocked")
ADDED_BY = "coordinator"
_LOG_KEY = "coordinator_actions"
_LOG_CAP = 500


@dataclass
class CoordinatorHooks:
    """What the tools reach outside the tree through — the engine's, wired per walk."""
    emit: Callable[[object], None] = lambda e: None
    status_changed: Callable[[str, str], None] = lambda nid, st: None
    #: async (node, question) -> bool: the BlockedTask decision card; False when nobody can be asked.
    raise_card: Callable[[object, str], Awaitable[bool]] | None = None
    #: async (title, detail) -> None: the inbox.
    notify: Callable[[str, str], Awaitable[None]] | None = None
    unattended: Callable[[], bool] = lambda: False


class CoordinatorState:
    """One walk's coordinator: its limits, what it did, what it asked, and whether it stopped."""

    def __init__(self, store, slug: str, tasks: int, hooks: CoordinatorHooks | None = None):
        self.store, self.slug = store, slug
        self.hooks = hooks or CoordinatorHooks()
        self.walk_cap = WALK_ACTIONS_PER_TASK * max(1, int(tasks))
        self.walk_used = 0
        self.per_task: dict[str, int] = {}
        self.halted = False
        self.halt_reason = ""
        self.ended = False                      # the walk is over: its end turn only summarizes
        self.open_questions: list[str] = []
        self.carded: set[str] = set()           # tasks with a decision card raised this walk
        self.actions: list[dict] = []
        self.notes: list[str] = []
        #: Why each blocked task was failing when it was revised: {cause: [task ids]}. A rewrite that
        #: left the cause in place changed nothing, and a cause shared by tasks is the plan's.
        self.revised_causes: dict[str, list[str]] = {}

    def walk_left(self) -> int:
        return max(0, self.walk_cap - self.walk_used)

    def refusal(self, node_id: str = "", *, per_task: bool = False) -> str:
        if self.halted:
            return "the plan is stopping — nothing more is changed in this run"
        if self.ended:
            return "the walk has ended — nothing more is changed in it; say what is left instead"
        if self.walk_used >= self.walk_cap:
            return (f"this run has used all {self.walk_cap} of its plan actions — leave the plan as "
                    "it is, or ask the person (ask_person)")
        if per_task and self.per_task.get(node_id, 0) >= PER_TASK_ACTIONS:
            return (f"task '{node_id}' has already been revised or split {PER_TASK_ACTIONS} times in "
                    "this run, the most it may be — ask the person (ask_person) instead")
        return ""

    def record(self, action: str, node_id: str, detail: str, *, status_before: str,
               counts: bool, per_task: bool = False) -> None:
        if counts:
            self.walk_used += 1
        if per_task:
            self.per_task[node_id] = self.per_task.get(node_id, 0) + 1
        entry = {"at": round(time.time(), 3), "action": action, "task": node_id,
                 "detail": " ".join((detail or "").split())[:300], "status_before": status_before}
        self.actions.append(entry)
        try:
            log = list(self.store.get_plan_record(self.slug).get(_LOG_KEY) or [])
            log.append(entry)
            self.store.set_plan_record(self.slug, _LOG_KEY, log[-_LOG_CAP:])
        except Exception:
            # The audit log must never be the reason an action fails — but a record that could not
            # be written is said, never dropped in silence (the action stays on `self.actions`).
            traceback.print_exc()

    def remember_note(self, text: str) -> None:
        t = " ".join((text or "").split())
        if t:
            self.notes = (self.notes + [t[:600]])[-6:]


def _descendants(store, slug: str, node) -> list:
    out, todo, seen = [], list(node.children or []), {node.id}
    while todo:
        cid = todo.pop()
        if cid in seen:
            continue
        seen.add(cid)
        n = store.get_node(slug, cid)
        if n is None:
            continue
        out.append(n)
        todo.extend(n.children or [])
    return out


def not_editable(store, slug: str, node) -> str:
    """"" when the coordinator may change `node` now; otherwise why not. `node` is read at THIS
    instant (or None)."""
    if node is None:
        return "there is no such task"
    if node.status == "in_progress":
        return f"task '{node.id}' is running right now — a running task is never changed"
    if node.status == "done":
        return (f"task '{node.id}' is done — finished work is never changed; add a new task for "
                "what is left")
    if node.status == "cancelled":
        return f"task '{node.id}' is cancelled"
    if node.status not in EDITABLE:
        return f"task '{node.id}' is {node.status}"
    if node.fix_for:
        return (f"task '{node.id}' belongs to the fix loop of milestone '{node.fix_for}' — that "
                "loop decides it")
    if node.children:
        under = _descendants(store, slug, node)
        running = sorted(d.id for d in under if d.status == "in_progress")
        if running:
            return (f"'{node.id}' is a milestone with tasks running under it ({', '.join(running)}) "
                    "— it is not changed while they run")
        # Its promise is being made to hold by the engine's fix loop: rewriting it would rewrite the
        # open fix task and start the loop's round count over (task_write's promise rules).
        fixing = sorted(d.id for d in under if d.fix_for == node.id and d.status not in SETTLED)
        if fixing:
            return (f"'{node.id}' is a milestone whose fix loop is still working on it "
                    f"({', '.join(fixing)}) — that loop decides it")
    return ""


def _a_reason(text) -> str:
    """`text` as a reason, or "" when it is none: a report's `blockers: none` says nothing stopped
    the task — it is not why it failed."""
    t = " ".join(str(text or "").split())
    return "" if t.strip(" .").lower() in ("", "none", "n/a") else t


def _short(text: str, cap: int = 200) -> str:
    t = " ".join((text or "").split())
    return t if len(t) <= cap else t[:cap - 1].rstrip() + "…"


async def _guarded(tool, guard, args) -> dict:
    """Run `tool` with `guard` checked at the instant of its write. On a copy made for this one call
    (same wiring): the shared instance never carries a guard, so two calls in flight cannot clear or
    swap each other's."""
    one = copy.copy(tool)
    one.guard = guard
    return await one.run(args)


class _CoordTool(Tool):
    def __init__(self, state: CoordinatorState):
        self.state = state


class TaskReportArgs(BaseModel):
    id: str = Field(..., description="Any task id.")


class TaskReportTool(_CoordTool):
    name = "task_report"
    description = ("Read any task's stored completion report, status, check results and why it was "
                   "cancelled. Read-only.")
    args_model = TaskReportArgs

    async def run(self, args: TaskReportArgs) -> dict:
        st = self.state
        n = st.store.get_node(st.slug, (args.id or "").strip())
        if n is None:
            return {"ok": False, "error": f"no task '{args.id}'"}
        return {"ok": True, "id": n.id, "title": n.title, "status": n.status, "report": n.report or {},
                "check_results": [{"name": r.get("name"), "passed": r.get("passed"),
                                   "output": str(r.get("output") or "")[-400:]}
                                  for r in (n.check_results or [])],
                "delegation_id": n.delegation_id or "", "cancel_reason": n.cancel_reason,
                "added_by": n.added_by}


class PlanAddTaskArgs(BaseModel):
    id: str = Field(..., description="A NEW task id (lowercase letters, digits, - or _). Top-level "
                                     "tasks run in id order: pick one that sorts where it should "
                                     "run, e.g. 03b-fix-path.")
    title: str = Field(..., description="Short imperative title.")
    acceptance: str = Field("", description="How the result is judged.")
    checks: list[dict] = Field(default_factory=list, description="Machine checks, as for task_write: "
                               "each {type: command|file_exists|file_contains|http_ok, ...}.")
    parent: str | None = Field(None, description="A todo or blocked task to put it under; omit for a "
                                                 "top-level task.")
    body: str = Field("", description="Full instructions for the sub-agent that will do it.")


class PlanAddTaskTool(_CoordTool):
    name = "plan_add_task"
    description = ("Add a new todo task to the running plan. It is written like a planner's task, "
                   "marked as added by you, and runs when the walk reaches it.")
    args_model = PlanAddTaskArgs

    def __init__(self, state: CoordinatorState, writer):
        super().__init__(state)
        self.writer = writer

    async def run(self, args: PlanAddTaskArgs) -> dict:
        st = self.state
        why = st.refusal()
        if why:
            return {"ok": False, "error": why}
        nid = (args.id or "").strip()
        parent = (args.parent or "").strip() or None
        taken = f"there is already a task '{nid}' — ids are unique; pick a new one"
        # The parent as it was at the instant of the write: a BLOCKED leaf that gains a task is put
        # back in line by it, like a split — so it counts against that task, as a split would.
        at_write: dict = {}

        def guard(now) -> str:
            if now is not None:
                return taken
            if parent is not None:
                p = st.store.get_node(st.slug, parent)
                why_not = not_editable(st.store, st.slug, p)
                if why_not:
                    return f"cannot add under '{parent}': {why_not}"
                if p.status == "blocked":
                    why_not = st.refusal(parent, per_task=True)
                    if why_not:
                        return f"cannot add under '{parent}': {why_not}"
                at_write["parent_status"] = p.status
            return ""

        why = guard(st.store.get_node(st.slug, nid))
        if why:
            return {"ok": False, "error": why}
        at_write.clear()
        res = await _guarded(self.writer, guard, TaskWriteArgs(
            id=nid, title=args.title, acceptance=args.acceptance, parent=parent, body=args.body,
            checks=list(args.checks or [])))
        if not res.get("ok"):
            return res
        fresh = st.store.get_node(st.slug, nid)
        if fresh is not None:
            fresh.added_by = ADDED_BY
            st.store.write_node(st.slug, fresh)
        if parent is not None and at_write.get("parent_status") == "blocked":
            # Its new task carries the work now: back in line, and said, so its card is withdrawn.
            st.store.set_status(st.slug, parent, "todo")
            st.hooks.status_changed(parent, "todo")
            st.per_task[parent] = st.per_task.get(parent, 0) + 1
        st.record("add", nid, args.title, status_before="", counts=True)
        st.hooks.emit(ev.Notice(message=f"🧭 Glyph added a task to the plan: '{args.title}' ({nid})."))
        return {"ok": True, "id": nid}


def _cause(node) -> str:
    """A blocked task's failure, compared loosely: whitespace collapsed, case folded."""
    rep = node.report or {}
    reason = _a_reason(rep.get("reason")) or _a_reason(rep.get("blockers"))
    return " ".join(reason.split()).lower()[:300]


def _same_cause_refusal(st: "CoordinatorState", nid: str, prior) -> str:
    """Refuse a revise when this cause was revised before. On this task it means the last rewrite
    changed nothing; on another task it means the cause is shared — no one task's instructions fix
    it (2026-10-14: nine tasks failed on one `cd` from the wrong folder, each rewritten in turn)."""
    cause = _cause(prior)
    if not cause:
        return ""
    seen = st.revised_causes.get(cause, [])
    if nid in seen:
        return (f"task '{nid}' failed again for the same reason it failed before the last rewrite "
                f"({cause[:160]}) — rewriting it again will not change that. Ask the person "
                "(ask_person) or stop the plan (stop_plan) with the reason")
    if seen:
        return (f"another task ({', '.join(seen)}) was already rewritten for this same failure "
                f"({cause[:160]}) — it is shared, so it is not this task's instructions. Ask the "
                "person (ask_person) or stop the plan (stop_plan) with the reason")
    return ""


class PlanReviseTaskArgs(BaseModel):
    id: str = Field(..., description="A todo or blocked task.")
    instruction: str = Field(..., description="What the next attempt must do differently. A blocked "
                                              "task goes back in line with this as its feedback.")
    title: str | None = Field(None, description="A new title; omit to keep it.")
    body: str | None = Field(None, description="New full instructions; omit to keep them.")
    acceptance: str | None = Field(None, description="A new acceptance; omit to keep it.")
    checks: list[dict] | None = Field(None, description="New machine checks; omit to keep them.")


class PlanReviseTaskTool(_CoordTool):
    name = "plan_revise_task"
    description = ("Rewrite a todo or blocked task — its body, acceptance or checks — with an "
                   "instruction for its next attempt. A blocked task goes back in line.")
    args_model = PlanReviseTaskArgs

    def __init__(self, state: CoordinatorState, writer):
        super().__init__(state)
        self.writer = writer

    async def run(self, args: PlanReviseTaskArgs) -> dict:
        st = self.state
        nid = (args.id or "").strip()
        prior = st.store.get_node(st.slug, nid)
        why = not_editable(st.store, st.slug, prior) or st.refusal(nid, per_task=True)
        if why:
            return {"ok": False, "error": why}
        container = bool(prior.children)
        if container and not (
                (args.title is not None and args.title != prior.title)
                or (args.body is not None and args.body != prior.body)
                or (args.acceptance is not None and args.acceptance != prior.acceptance)
                or (args.checks is not None and list(args.checks) != list(prior.checks or []))):
            # Only a leaf's next attempt reads an instruction. A milestone's promise may be
            # rewritten (a split task can carry a wrong acceptance up into its container); an
            # instruction alone would reach no task and still spend a revision.
            return {"ok": False, "error": (f"'{nid}' is a milestone — an instruction alone reaches no "
                                           "task (only a task's next attempt reads one); change its "
                                           "title, body, acceptance or checks, or revise the tasks "
                                           "under it")}
        was = prior.status
        cause = _cause(prior) if was == "blocked" else ""
        again = _same_cause_refusal(st, nid, prior) if cause else ""
        if again:
            return {"ok": False, "error": again}
        # Why the attempt before failed — only for a task that did fail (blocked), read off its
        # report BEFORE the write: the report belongs to that attempt and does not survive it.
        if was == "blocked":
            rep = prior.report or {}
            failed = (_a_reason(rep.get("reason"))[:600] or _a_reason(rep.get("blockers"))[:600]
                      or "it ended blocked; no reason was recorded")
        else:
            failed = (prior.retry_failed or "").strip()
        res = await _guarded(self.writer, lambda now: not_editable(st.store, st.slug, now),
                             TaskWriteArgs(
                                 id=nid, title=args.title if args.title is not None else prior.title,
                                 acceptance=(args.acceptance if args.acceptance is not None
                                             else prior.acceptance),
                                 interfaces=prior.interfaces, parent=prior.parent,
                                 body=args.body if args.body is not None else prior.body,
                                 checks=(list(args.checks) if args.checks is not None
                                         else list(prior.checks or [])),
                                 components=list(prior.components or []),
                                 covers=list(prior.covers or []), reference=prior.reference or "",
                                 makes_reference=bool(prior.makes_reference), part=prior.part or ""))
        if not res.get("ok"):
            return res
        if cause:
            st.revised_causes.setdefault(cause, []).append(nid)
        fresh = st.store.get_node(st.slug, nid)
        if fresh is not None and not container:
            # A leaf's next attempt reads these; on a milestone nothing would.
            fresh.retry_note = (args.instruction or "").strip()
            fresh.retry_failed = failed
            fresh.report = {}          # a task back in line has no report until it runs again
            st.store.write_node(st.slug, fresh)
        if was != "todo":
            st.hooks.status_changed(nid, "todo")
        st.record("revise", nid, args.instruction, status_before=was, counts=True, per_task=True)
        title = fresh.title if fresh is not None else nid
        st.hooks.emit(ev.Notice(message=(
            f"🧭 Glyph rewrote {'milestone' if container else 'task'} '{title}' ({nid})"
            + (" and put it back in line" if was == "blocked" else "")
            + f": {_short(args.instruction)}")))
        return {"ok": True, "id": nid, "status": "todo"}


class PlanSplitTaskArgs(BaseModel):
    id: str = Field(..., description="A todo or blocked task to split.")
    children: list[dict] = Field(..., description="The smaller tasks it becomes: each "
                                                  "{id, title, acceptance?, body?, checks?}.")


class PlanSplitTaskTool(_CoordTool):
    name = "plan_split_task"
    description = "Split a todo or blocked task into smaller tasks under it."
    args_model = PlanSplitTaskArgs

    def __init__(self, state: CoordinatorState, splitter):
        super().__init__(state)
        self.splitter = splitter

    async def run(self, args: PlanSplitTaskArgs) -> dict:
        st = self.state
        nid = (args.id or "").strip()
        prior = st.store.get_node(st.slug, nid)
        why = not_editable(st.store, st.slug, prior) or st.refusal(nid, per_task=True)
        if why:
            return {"ok": False, "error": why}
        was = prior.status
        res = await _guarded(self.splitter, lambda now: not_editable(st.store, st.slug, now),
                             TaskDecomposeArgs(parent=nid, children=list(args.children or [])))
        if not res.get("ok"):
            return res
        added = list(res.get("added") or [])
        for cid in added:
            c = st.store.get_node(st.slug, cid)
            if c is not None:
                c.added_by = ADDED_BY
                st.store.write_node(st.slug, c)
        if was == "blocked":
            st.store.set_status(st.slug, nid, "todo")     # its pieces carry the work now
            st.hooks.status_changed(nid, "todo")
        st.record("split", nid, ", ".join(added), status_before=was, counts=True, per_task=True)
        st.hooks.emit(ev.Notice(message=(
            f"🧭 Glyph split '{prior.title}' ({nid}) into {len(added)} tasks: {', '.join(added)}.")))
        out = {"ok": True, "id": nid, "added": added}
        if res.get("note"):
            out["note"] = res["note"]
        return out


class PlanCancelTaskArgs(BaseModel):
    id: str = Field(..., description="A todo or blocked task (not a milestone).")
    reason: str = Field(..., description="Why it is not needed or cannot be done — shown to the "
                                         "person.")


class PlanCancelTaskTool(_CoordTool):
    name = "plan_cancel_task"
    description = ("Cancel a todo or blocked task with the reason. It is settled but not done, and "
                   "nothing runs it.")
    args_model = PlanCancelTaskArgs

    async def run(self, args: PlanCancelTaskArgs) -> dict:
        st = self.state
        nid = (args.id or "").strip()
        reason = " ".join((args.reason or "").split())
        if not reason:
            return {"ok": False, "error": "say why it is cancelled — the reason is shown to the person"}
        node = st.store.get_node(st.slug, nid)
        why = not_editable(st.store, st.slug, node) or st.refusal()
        if why:
            return {"ok": False, "error": why}
        if node.children:
            return {"ok": False, "error": f"'{nid}' is a milestone — cancel the tasks under it one by one"}
        was = node.status
        node.cancel_reason = reason                 # no await between the check and these writes
        st.store.write_node(st.slug, node)
        for cid in st.store.set_status(st.slug, nid, "cancelled"):
            cur = st.store.get_node(st.slug, cid)
            st.hooks.status_changed(cid, cur.status if cur is not None else "cancelled")
        st.record("cancel", nid, reason, status_before=was, counts=True)
        st.hooks.emit(ev.Notice(message=f"🧭 Glyph cancelled '{node.title}' ({nid}): {reason}"))
        return {"ok": True, "id": nid, "status": "cancelled"}


class AskPersonArgs(BaseModel):
    question: str = Field(..., description="One plain question for the person.")
    options: list[str] = Field(default_factory=list, description="Answers they might pick, if any.")
    task_id: str = Field("", description="The blocked task the question is about, if any: they get "
                                         "its decision card.")


class AskPersonTool(_CoordTool):
    name = "ask_person"
    description = ("Put a question to the person. It never waits: the plan goes on with other work, "
                   "and their answer reaches you at a later boundary. About a BLOCKED task, name it "
                   "in task_id and they get its decision card (Retry / Break down / Skip / Mark done).")
    args_model = AskPersonArgs

    def __init__(self, state: CoordinatorState):
        super().__init__(state)
        self.asked = 0                  # this turn's questions: the tool is built per turn

    async def run(self, args: AskPersonArgs) -> dict:
        st = self.state
        q = " ".join((args.question or "").split())
        if not q or MALFORMED_TOOL_CALL.search(q):
            return {"ok": False, "error": "ask one plain-language question"}
        if st.hooks.unattended():
            return {"ok": False, "error": ("nobody is watching this run, so nobody can be asked — "
                                           "decide yourself, or leave the task as it is")}
        if self.asked >= ASKS_PER_TURN:
            return {"ok": False, "error": (f"you have already asked the person {ASKS_PER_TURN} "
                                           "questions in this turn — wait for their answers at a "
                                           "later boundary")}
        self.asked += 1
        tid = (args.task_id or "").strip()
        opts = [str(o).strip() for o in (args.options or []) if str(o).strip()][:6]
        text = q + (("\nOptions: " + " / ".join(opts)) if opts else "")
        node = st.store.get_node(st.slug, tid) if tid else None
        if node is not None and node.status == "blocked" and st.hooks.raise_card is not None:
            if await st.hooks.raise_card(node, text):
                st.carded.add(tid)
                st.open_questions.append(f"{q} (on task '{tid}')")
                st.record("ask", tid, q, status_before=node.status, counts=False)
                return {"ok": True, "asked": "decision card", "task_id": tid}
        # An assistant message, as the coordinator's answers to the person are: a `note` row never
        # reaches the conversation's history, so the person's answer, after the walk, came with no
        # question before it. Only this — a Notice beside it would show the question twice.
        st.hooks.emit(ev.AssistantMessageComplete(content=f"❓ {text}"))
        if st.hooks.notify is not None:
            try:
                await st.hooks.notify("Glyph has a question", text[:400])
            except Exception:
                pass
        st.open_questions.append(q)
        st.record("ask", tid, q, status_before=node.status if node is not None else "", counts=False)
        return {"ok": True, "asked": "in the conversation"}


class StopPlanArgs(BaseModel):
    reason: str = Field(..., description="Why the plan should stop — shown to the person.")


class StopPlanTool(_CoordTool):
    name = "stop_plan"
    description = ("Stop the plan: the task running now finishes and is judged, nothing new starts. "
                   "For when going on would waste the person's time or do harm.")
    args_model = StopPlanArgs

    async def run(self, args: StopPlanArgs) -> dict:
        st = self.state
        reason = " ".join((args.reason or "").split())
        if not reason:
            return {"ok": False, "error": "say why the plan stops — the reason is shown to the person"}
        if st.ended:
            return {"ok": False, "error": "the walk has already ended — there is nothing running to stop"}
        st.halted, st.halt_reason = True, reason
        st.record("stop", "", reason, status_before="", counts=False)
        return {"ok": True, "stopping": True}


def plan_tools(state: CoordinatorState, writer, splitter) -> list[Tool]:
    """The coordinator's own tools for ONE turn, over the walk's `state` (which holds the walk's
    limits and record). Build them again for every turn: a turn's own bounds (ASKS_PER_TURN) live on
    the tools. `writer`/`splitter` are a TaskWriteTool and a TaskDecomposeTool wired like the run's
    (db, session, fallback dir, engine, emit); they are never changed — each guarded write runs on a
    copy."""
    return [TaskReportTool(state), PlanAddTaskTool(state, writer), PlanReviseTaskTool(state, writer),
            PlanSplitTaskTool(state, splitter), PlanCancelTaskTool(state), AskPersonTool(state),
            StopPlanTool(state)]
