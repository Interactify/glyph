"""The coordinator: one voice that holds a running plan (spec 2026-10-02 §2, §4).

At every boundary of the walk — a task settled, a human message waiting, the walk's end — it gets a
code-made RUN STATE and runs ONE bounded agent turn on the conversation's own model: at most
MAX_TOOL_CALLS tool calls, a wall clock, read-only tools plus the plan tools of
agent/coordinator_tools.py. Its final text is said once: as a lead note, or as the answer when the
person spoke. A turn that fails or times out is said once as a Notice and the walk goes on. Plan
actions it made before it failed stay in place — each was already announced by its own tool — and
nothing more is done for it. It replaces the project lead and the answer-only
interjection; code keeps every guarantee (coordinator_tools)."""
from __future__ import annotations

import asyncio
import dataclasses
import traceback
from dataclasses import dataclass

from glyph import config as _cfg
from glyph.agent import events as ev
from glyph.agent.offclock import bounded
from glyph.agent.coordinator_tools import PER_TASK_ACTIONS
from glyph.agent.report import check_word, report_text
from glyph.tools.base import Tool, ToolRegistry

MAX_TOOL_CALLS = 12
#: Orchestration calls outside the agent loop must be time-bounded or they stall silently.
TURN_TIMEOUT_S = 240.0
_GOAL_CAP = 1200
_DETAIL_CAP = 1500

COORDINATOR_SYSTEM = (
    "You coordinate a plan that is being built task by task. Sub-agents do the work; code judges it "
    "— a task is done only when its checks or its verifier say so. You read what each task reports, "
    "keep the plan on course, and tell the person what happened.\n\n"
    "At each boundary you get RUN STATE: the goal, the plan with every task's status, what just "
    "happened with the task's report, and what the person said. Then:\n"
    "- If the plan is on course, call no tools and say so in one short sentence.\n"
    "- If a task is blocked or a report shows the plan is wrong, fix the plan: plan_revise_task (a "
    "todo or blocked task, with an instruction for its next attempt), plan_split_task, "
    "plan_add_task, plan_cancel_task (with the reason). Read before you change: task_report, "
    "delegation_read, files, code_search.\n"
    "- If only the person can decide, ask_person. It never waits; their answer reaches you later.\n"
    "- If going on would waste the person's time or do harm, stop_plan with the reason.\n"
    "You cannot mark a task done, change a task that is running or finished, or skip judging — the "
    "tools refuse. A refusal is the answer: do not try another way around it.\n"
    "Finish with one to three sentences to the person: what happened, and what you did — only what "
    "your tool results show. Write in the language the person writes in."
)


@dataclass
class Event:
    """What the turn is about. kind: done | rescued | blocked | split | message | end.

    `report` is the task's report as it was when it settled — filled by `Coordinator.turn` before it
    waits for the turn before it, which may revise the task (a revise clears the report). None: read
    it off the node when RUN STATE is built."""
    kind: str
    node_id: str = ""
    title: str = ""
    detail: str = ""
    report: dict | None = None


def walk_line(summary: dict) -> str:
    """The walk's end, from the executor's own summary."""
    if summary.get("halted"):
        how = "it ended because the plan was stopped"
    elif summary.get("paused"):
        how = "it paused after a task, as the person asked or a phase ended"
    elif summary.get("complete"):
        how = "every task is settled"
    else:
        how = "no task is left that can run without the person"
    return (f"The walk has ended: {how}. Done this walk: {len(summary.get('done') or [])}; "
            f"blocked: {len(summary.get('blocked') or [])}.")


def _event_text(event: Event, node, state) -> str:
    if event.kind == "message":
        return "Nothing finished: the person said something (below)."
    if event.kind == "end":
        return event.detail or "The walk has ended."
    out = [f'Task {event.node_id} "{event.title}" — {event.kind}.']
    if node is not None and event.kind in ("done", "blocked") and node.status != event.kind:
        out.append(f"It is {node.status} now.")
    if event.detail:
        from glyph.agent.plan_executor import without_sentinel
        out.append("Detail: " + " ".join(without_sentinel(event.detail).split())[:_DETAIL_CAP])
    if event.report is not None:
        rep = event.report
    else:
        rep = (getattr(node, "report", None) or {}) if node is not None else {}
    if rep:
        out.append("Its report:\n" + report_text(rep))
    elif node is not None and node.check_results:
        out.append("Checks: " + "; ".join(check_word(c) for c in node.check_results[:12]))
    if node is not None and node.fix_for:
        # No plan tool may touch it (`not_editable`): a budget for it would invite a refusal.
        out.append(f"It belongs to the fix loop of milestone '{node.fix_for}' — that loop decides "
                   "it; no plan tool changes it.")
    else:
        n = state.per_task.get(event.node_id, 0)
        out.append(f"You have revised or split this task {n} time(s) this run "
                   f"(limit {PER_TASK_ACTIONS}).")
    return "\n".join(out)


def run_state(state, *, goal: str, event: Event, said: str) -> str:
    """The code-built record the turn reads: never a transcript, never the model's own account."""
    store, slug = state.store, state.slug
    nodes = store.list_nodes(slug)
    by_id = {n.id: n for n in nodes}
    order = {n.id: i + 1 for i, n in enumerate(store._leaves_in_order(slug))}
    lines = ["RUN STATE", "", "## The goal", ((goal or "").strip() or "(no brief)")[:_GOAL_CAP], "",
             "## The plan (top-level tasks run in id order; a task's children run in its order)"]
    seen: set[str] = set()

    def walk(n, depth: int) -> None:
        if n.id in seen:
            return
        seen.add(n.id)
        if n.children:
            tail = "milestone — settles when its tasks do"
        elif n.status == "todo":
            tail = f"waits for its turn: #{order.get(n.id, '?')} in the walk"
        else:
            tail = ""
        extra = []
        if n.added_by:
            extra.append(f"added by {n.added_by}")
        if n.status == "cancelled" and n.cancel_reason:
            extra.append("cancelled: " + " ".join(n.cancel_reason.split())[:120])
        lines.append("  " * depth + f"- [{n.status}] {n.id} — {n.title}"
                     + (f" ({tail})" if tail else "") + (f" [{'; '.join(extra)}]" if extra else ""))
        for cid in n.children:
            if cid in by_id:
                walk(by_id[cid], depth + 1)

    for root in nodes:
        if not root.parent or root.parent == root.id or root.parent not in by_id:
            walk(root, 0)
    # A cancelled task is finished but not done: out of the count, and said on its own.
    leaves = [n for n in nodes if not n.children]
    gone = sum(1 for n in leaves if n.status == "cancelled")
    blocked = sum(1 for n in leaves if n.status == "blocked")
    lines.append(f"Progress: {sum(1 for n in leaves if n.status == 'done')} of {len(leaves) - gone} "
                 "tasks done" + (f"; {blocked} blocked" if blocked else "")
                 + (f"; {gone} cancelled (not counted)" if gone else "") + ".")
    lines += ["", "## What just happened", _event_text(event, by_id.get(event.node_id), state)]
    if said:
        lines += ["", "## The person said (since the last boundary)", said]
    if state.actions:
        lines += ["", "## Your last actions this run"] + [
            f"- {a['action']} {a['task'] or '(the plan)'}: {a['detail']}" for a in state.actions[-5:]]
    if state.notes:
        lines += ["", "## What you said at earlier boundaries (do not repeat it)"] + [
            f"- {t[:300]}" for t in state.notes[-3:]]
    waiting = [by_id[i] for i in sorted(state.carded) if i in by_id and by_id[i].status == "blocked"]
    if waiting:
        lines += ["", "## Waiting on the person (a decision card is open)"] + [
            f"- {n.id} — {n.title}" for n in waiting]
    if state.open_questions:
        lines += ["", "## Questions you asked the person that are still open"] + [
            f"- {q}" for q in state.open_questions]
    lines += ["", "## Limits",
              f"Plan actions left this run: {state.walk_left()} of {state.walk_cap}. Each task may be "
              f"revised or split at most {PER_TASK_ACTIONS} times; after that, ask the person."]
    return "\n".join(lines)


class _Capped(Tool):
    """One tool of a coordinator turn, counted: the turn's MAX_TOOL_CALLS is code, not a request.
    What the loop reads off a tool is the inner tool's: `waits_for_human` and `runs_a_subagent` are
    copied, and anything Tool does not declare (`concurrency`, `read_only`, `timeout_s` …) is
    forwarded."""

    def __init__(self, inner: Tool, calls: dict):
        self._inner, self._calls = inner, calls
        self.name, self.description, self.args_model = inner.name, inner.description, inner.args_model
        # Declared on Tool itself, so `__getattr__` never reaches them: copied.
        self.waits_for_human = inner.waits_for_human
        self.runs_a_subagent = inner.runs_a_subagent

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self._inner, name)

    async def run(self, args):
        if self._calls["n"] >= MAX_TOOL_CALLS:
            return {"ok": False, "error": (f"this turn has used its {MAX_TOOL_CALLS} tool calls — stop "
                                           "calling tools and say what happened and what you did")}
        self._calls["n"] += 1
        return await self._inner.run(args)


_CIRCLES = "the model went in circles without finishing, and was stopped"
#: The two endings where the turn simply produced no usable word — not a raise, a timeout, a run
#: error or a loop that went in circles. After plan actions, the turn did work and only its note is
#: missing, and the Notice says that instead of "could not look".
_NO_ANSWER = "the model gave no usable answer"
_SILENT = "the model ended its turn without an answer"


def _settled_build(task: "asyncio.Future") -> None:
    """A history build's failure is printed and retrieved: a build that outlived its turn (which
    timed out) has nobody else to say it, and an unretrieved one is only a warning at exit."""
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        traceback.print_exception(type(exc), exc, exc.__traceback__)


def _not_a_word(text: str) -> str:
    """Why the loop's own ending — no answer, stopped, stuck — is not something the model said, or
    "" for the model's own text."""
    from glyph.agent.loop import EMPTY_DONE_MSG, NO_RESPONSE_MSG, STOPPED_MSG, STUCK_PREFIXES
    t = (text or "").strip()
    if t.startswith(tuple(p.strip() for p in STUCK_PREFIXES)):
        return _CIRCLES
    if t in (NO_RESPONSE_MSG, EMPTY_DONE_MSG, STOPPED_MSG):
        return _NO_ANSWER
    return ""


def read_only_tools(*, work_dir: str, part_roots: list[str], db, session_id: str) -> list[Tool]:
    """What the coordinator reads with: files (read-only, inside the project), code_search across the
    project's parts, delegation_read (a task's full transcript result)."""
    from glyph.builtin.tools import CodeSearchTool, DelegationReadTool, FilesTool

    async def _never(path, action) -> bool:
        return False                     # outside the project: not read, and nobody is asked

    files = FilesTool()
    files.base_dir = work_dir or None
    files.part_roots = list(part_roots or [])
    files.read_only = True
    files.read_only_reason = "The coordinator reads; it never writes files. Change the plan instead."
    files.approver = _never
    search = CodeSearchTool()
    search.cwd = work_dir or None
    search.part_roots = list(part_roots or [])
    reader = DelegationReadTool()
    reader.db, reader.session_id = db, session_id
    return [files, search, reader]


def agent_turn(*, llm, model: str, context_limit: int, record_turn=None, should_stop=None):
    """The real turn: `run_agent` with the coordinator's instruction, its registry and the session's
    compacted history. A module attribute, so a test can put a scripted turn in its place."""
    async def _turn(task, registry, emit, history) -> None:
        from glyph.agent.loop import run_agent
        await run_agent(task, llm, registry, emit, max_steps=MAX_TOOL_CALLS + 2,
                        extra_system=COORDINATOR_SYSTEM, history=history,
                        context_limit=context_limit, model=model, should_stop=should_stop,
                        verify_before_done=False, push_when_asking=False, record_turn=record_turn)
    return _turn


class Coordinator:
    def __init__(self, *, state, goal: str, emit, run_turn, tools, history=None, take_said=None,
                 put_back_said=None, should_stop=None, timeout_s: float | None = None,
                 after_the_end=None, settle_said=None):
        self.state = state
        self.goal = goal or ""
        self._emit = emit
        self._run_turn = run_turn
        # (state) -> list[Tool], called once per turn: a turn's own bounds live on its tools
        # (ASKS_PER_TURN), so it must build them anew each call — `plan_tools` included.
        self._tools = tools
        self._history = history                   # async () -> list[dict]
        self._take_said = take_said               # () -> str: everything said since last boundary
        self._put_back = put_back_said            # (str) -> None
        # () -> None: what the turn took is answered — answered, or turned into a queued request at
        # the end — so it may leave the mailbox for good (agent/interject.py `settle`).
        self._settle_said = settle_said
        self._should_stop = should_stop
        self.timeout_s = timeout_s
        # async (str) -> str: what becomes of a message the END turn could not answer — there is no
        # next boundary to keep it for — returned as the clause its Notice says. Raises or returns
        # "" when nothing could be done with it.
        self._after_the_end = after_the_end
        self._lock = asyncio.Lock()               # turns never overlap

    @property
    def halted(self) -> bool:
        return self.state.halted

    def _stopping(self) -> bool:
        try:
            return bool(self._should_stop is not None and self._should_stop())
        except Exception:
            return False

    def _settle(self) -> None:
        if self._settle_said is not None:
            try:
                self._settle_said()
            except Exception:
                traceback.print_exc()

    async def turn(self, event: Event) -> bool:
        """One boundary. Returns whether the plan should stop. Never raises but on cancel."""
        if self._stopping():
            return self.state.halted              # the person stopped it: nobody comments on the way out
        if event.node_id and event.report is None:
            # Before waiting for the turn ahead of this one: that turn may revise the task.
            try:
                node = self.state.store.get_node(self.state.slug, event.node_id)
                event = dataclasses.replace(event, report=dict(node.report or {}) if node else {})
            except Exception:
                traceback.print_exc()             # the turn still runs; RUN STATE reads the node
        async with self._lock:
            if self._stopping():
                return self.state.halted          # stopped while the turn ahead of this one ran
            said = ""
            if self._take_said is not None:
                try:
                    said = (self._take_said() or "").strip()
                except Exception:
                    said = ""
            if event.kind == "message" and not said:
                return self.state.halted
            if event.kind == "end":
                self.state.ended = True
            task = run_state(self.state, goal=self.goal, event=event, said=said)
            calls = {"n": 0}
            registry = ToolRegistry([_Capped(t, calls) for t in self._tools(self.state)])
            replies: list[str] = []
            errors: list[str] = []
            stuck: list[bool] = []

            def collect(e) -> None:
                kind = getattr(e, "type", None)
                if kind == "assistant_message_complete" and getattr(e, "internal", False):
                    # Without a verifier the loop's stuck ending is internal: no reply, no RunError.
                    if (getattr(e, "content", "") or "").startswith(_cfg.STUCK_SENTINEL):
                        stuck.append(True)
                elif kind == "assistant_message_complete":
                    text = (getattr(e, "content", "") or "").strip()
                    if text:
                        replies.append(text)
                elif kind == "run_error":
                    # run_agent does not raise when the model cannot be reached, the window
                    # overflows or the steps run out: it says so as a RunError and returns.
                    errors.append((getattr(e, "message", "") or "").strip() or "the turn ended in an error")

            limit = self.timeout_s if self.timeout_s is not None else TURN_TIMEOUT_S
            failed = ""
            acted_before = len(self.state.actions)
            # The history build may compact the session — delete the old rows, then write their
            # summary. Cut off between the two by the turn's clock (or a cancel), the rows are gone
            # and nothing replaces them. Shielded: the turn stays bounded, and a build that outlives
            # it finishes on its own.
            build = asyncio.ensure_future(self._history()) if self._history is not None else None
            if build is not None:
                build.add_done_callback(_settled_build)
            try:
                async with bounded(limit):       # not counting a wait at the video gate
                    history = await asyncio.shield(build) if build is not None else []
                    await self._run_turn(task, registry, collect, history)
            except asyncio.CancelledError:
                if said and self._put_back is not None:
                    self._put_back(said)          # the run is going down; the mailbox keeps the message
                raise
            except TimeoutError:
                failed = f"it took longer than {limit:g} s"
            except Exception as exc:
                failed = f"{type(exc).__name__}: {exc}"
            reply = replies[-1] if replies else ""
            if not failed and self._stopping():
                reply = ""                        # stopped on the way: its last line is not an answer
            elif not failed and errors:
                failed = errors[-1]
            elif not failed and stuck:
                failed = _CIRCLES
            elif not failed and reply:
                failed = _not_a_word(reply)
            elif not failed and said:
                failed = _SILENT                  # took a message, said nothing
            if failed:
                reply = ""                        # a turn that fell over has no word, only its Notice
            kept = False
            end_fate = ""
            if said and not reply and event.kind == "end" and failed:
                # The walk is over: there is no next boundary to keep the message for.
                if self._after_the_end is not None:
                    try:
                        end_fate = (await self._after_the_end(said) or "").strip()
                    except Exception:
                        traceback.print_exc()
                        end_fate = ""
                if end_fate:
                    self._settle()                # queued: it is a request of its own now
                end_fate = end_fate or ("the plan run has ended and your message was not answered; "
                                        "please send it again")
            elif said and not reply and self._put_back is not None:
                try:
                    self._put_back(said)          # unanswered: asked again at the next boundary
                    kept = True
                except Exception:
                    traceback.print_exc()         # the Notice still comes, and does not claim it kept
            # It acted — each action already said by its own tool — and only its word is missing:
            # "could not look" would say it did nothing.
            unfinished = failed in (_NO_ANSWER, _SILENT) and len(self.state.actions) > acted_before
            if failed and event.kind == "end":
                # Never "the plan carries on": the walk has ended.
                why = " ".join(failed.split())[:200]
                head = ("⚠ Glyph did not finish its note on the end of the walk; what it did is "
                        "shown above" if unfinished else
                        f"⚠ Glyph could not look over the end of the walk ({why})")
                self._emit(ev.Notice(message=head + (f" — {end_fate}." if end_fate else ".")))
            elif failed:
                why = " ".join(failed.split())[:200]
                tail = ("; your message is kept and will be answered at the next boundary"
                        if kept else "")
                what = f"'{event.title}'" if event.title else "this step"
                if event.kind == "message" and unfinished:
                    msg = ("⚠ Glyph did not finish its answer to you; what it did is shown above — "
                           f"the plan carries on{tail}.")
                elif event.kind == "message":
                    msg = f"⚠ Glyph could not answer you ({why}) — the plan carries on{tail}."
                elif unfinished:
                    msg = (f"⚠ Glyph did not finish its note on {what}; what it did is shown above — "
                           f"the plan carries on{tail}.")
                else:
                    msg = f"⚠ Glyph could not look over {what} ({why}) — the plan carries on{tail}."
                self._emit(ev.Notice(message=msg))
            if reply:
                if said:
                    # An answer to the person is an assistant message, as the answer at a boundary
                    # always was: `lead` rows never reach the conversation's history.
                    self._emit(ev.AssistantMessageComplete(content=reply))
                    self._settle()
                    self.state.open_questions = []          # they have spoken since
                else:
                    self._emit(ev.LeadNote(comment=reply, outcome=event.kind, task=event.title,
                                           halt=self.state.halted))
                self.state.remember_note(reply)
            return self.state.halted
