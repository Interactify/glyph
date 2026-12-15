"""Sub-agents that run in the background of one run.

`delegate` used to wait for its sub-agent. A local model writes one call per reply almost always,
so four sub-agents asked for in four replies ran one after another, even when the model said it
was sending them "at once" (9/10, Acme). Now the call starts the sub-agent here and returns
at once; its report is said to the model at the next turn boundary, and the run waits for what is
still running before it ends — the way Claude Code's background agents work.

One object per run owns them all:
* the gate — the server's width, so they never exceed its slots;
* a run-wide landing chain — writers on a branch land in the order they were started;
* a review waits for every writer started before it that works in a repository it reads (it runs
  the tests and must see their work) — which repositories, the paths each task names (`scope`);
* finish order — reports are said in the order the sub-agents finished;
* cancellation — every way out of the run cancels what is left, once.

Spec: docs/superpowers/specs/2026-10-09-background-sub-agents-design.md"""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from typing import Awaitable, Callable

from glyph.agent.llm import ToolCall
from glyph.agent.worktrees import LandingChain, set_landing_slot

POLL_S = 0.25

STARTED_NOTE = ("Running in the background. Its report arrives as a message when it finishes. "
                "Start any other independent pieces now; end your reply to wait.")
SAME_CHECKOUT_NOTE = ("It writes in the same checkout as you — do not edit the files it works on "
                      "until its report arrives.")
BRANCH_LANDS_NOTE = ("It lands on your checkout when it finishes: until its report arrives, do not "
                     "edit tracked files, or it cannot land.")
NEVER_BEGAN = "Stopped before it started."
ALREADY_RUNNING_NOTE = "This exact sub-task is already running; its report will arrive."
#: What a call that has not begun says on its row (`on_wait`) until its one result replaces it.
WAITING_FOR = "waiting for: "
QUEUED_LINE = "queued: starts when a slot frees"
_STOPPED_TEXT = "Stopped before it finished."


@dataclass(frozen=True)
class Report:
    call_id: str
    task: str            # the first line of its task
    status: str          # "finished" | "failed" | "stopped"
    text: str            # its report (already capped by the runner) or why it failed


@dataclass
class _Job:
    tc: ToolCall
    task_line: str
    kind: str | None
    task: asyncio.Task | None = None
    wait_for: tuple = ()     # a review's writers: it claims a slot only once they are done
    repos: frozenset = frozenset()   # the repositories its task names; empty: not known
    said: dict | None = None  # what start() answered
    began: bool = False       # its runner was called
    taken: bool = False       # its report was handed to the loop
    closed: bool = False      # a never-began job's row was given its end


def _norm(arguments: str | None) -> str:
    try:
        return json.dumps(json.loads(arguments or "{}"), sort_keys=True)
    except ValueError:
        return arguments or ""


def _tasks(tc: ToolCall) -> list[str]:
    try:
        args = json.loads(tc.arguments or "{}")
    except ValueError:
        return []
    if not isinstance(args, dict):
        return []
    from glyph.builtin.tools import expand_tasks
    tasks = expand_tasks(args.get("tasks"))
    text = args.get("task")
    return ([text] if isinstance(text, str) and text.strip() else []) \
        + [t for t in (tasks if isinstance(tasks, list) else []) if isinstance(t, str)]


#: What a line that holds no words of the task is made of: the brackets and quotes of a list that
#: could not be read. Session 6bacac55's only sub-agent was titled "[".
_NOT_WORDS = " \t[]{}\"',"


def task_title(tc: ToolCall) -> str:
    """The task's title: its first line — or, when that holds no words, the first line that does,
    without the brackets or quotes around it."""
    text = next((t for t in _tasks(tc) if t.strip()), "").strip()
    first = text.splitlines()[0] if text else ""
    if first.strip(_NOT_WORDS):
        return first
    return next((ln.strip(_NOT_WORDS) for ln in text.splitlines() if ln.strip(_NOT_WORDS)), "")


def _overlap(a: frozenset, b: frozenset) -> bool:
    """Whether two sub-agents may work in one repository: yes unless both name theirs, and none
    is the same. A task that names none could be anywhere."""
    return not a or not b or bool(a & b)


#: A background call the loop skipped as a repeat, as `sub_agents_line` lists it.
NOT_STARTED_REPEAT = "not started: a repeat"
#: A title in `sub_agents_line` is cut at this many characters: the line lists every one.
_TITLE_MAX = 120


def sub_agents_line(said: list[tuple[str, str]]) -> str:
    """What one reply's background calls became, as a fact: how many, and each one's title (with its
    status when not every one simply started — `NOT_STARTED_REPEAT` for a call the loop answered
    without starting it). `said` is (title, status) per call, in order.
    Session 6bacac55's model meant three, one started, and its result said only `"task": "["`."""
    n = len(said)
    noun = "sub-agent" if n == 1 else "sub-agents"

    def title(t: str) -> str:
        t = t or "(no title)"
        return t if len(t) <= _TITLE_MAX else t[:_TITLE_MAX - 1].rstrip() + "…"
    if all(status == "started" for _, status in said):
        return f"{n} {noun} started: " + "; ".join(title(t) for t, _ in said)
    return f"{n} {noun} asked for: " + "; ".join(
        f"{title(t)} ({status.replace('_', ' ')})" for t, status in said)


def subagent_report_text(report: Report, still_running: list[str]) -> str:
    """What the model is told when a background sub-agent ends (behaviour `subagent_report`)."""
    lines = [f"Sub-agent finished: {report.task}", f"Status: {report.status}"]
    if report.text:
        lines.append(report.text)
    if still_running:
        lines.append(
            f"Still running: {len(still_running)} — " + "; ".join(still_running)
            + ". Hold your final answer until the remaining sub-agent(s) finish — "
            "keep working or post only a brief 1–2 sentence status update while waiting."
        )
    else:
        lines.append("Still running: none")
    return "\n".join(lines)


class BackgroundDelegations:
    def __init__(self, run: Callable[[ToolCall], Awaitable[dict]], width: int, *,
                 on_begin: Callable[[ToolCall, dict], None] | None = None,
                 on_never_began: Callable[[ToolCall, dict], None] | None = None,
                 on_wait: Callable[[ToolCall, str], None] | None = None,
                 scope: Callable[[str], list[str] | None] | None = None):
        """`on_begin(tc, result)` is called the moment a sub-agent's runner starts, and
        `on_never_began(tc, result)` for one cancelled before it did: the person's row for the call
        is given its one result then — never "queued" or "started" over a sub-agent that never ran.
        Until then `on_wait(tc, line)` says what it waits for (its writers, or a slot), each time
        that changes; nothing calls it once the call has begun.
        `scope(task_text)` names the repositories a task is about. A review waits only for the
        writers that may work in one of its own; without `scope`, or when either names none, a
        review waits for every writer."""
        self._run = run
        self._on_begin = on_begin
        self._on_never_began = on_never_began
        self._on_wait = on_wait
        self._scope = scope
        self._width = max(1, int(width or 1))
        self._gate = asyncio.Semaphore(self._width)
        self._chain = LandingChain(0)
        self._jobs: list[_Job] = []
        self._finished: list[_Job] = []       # finish order, not yet taken
        self._cancelling = False

    # ── starting ─────────────────────────────────────────────────────────────────────────────
    def start(self, tc: ToolCall, kind: str | None) -> dict:
        """Launch `tc`'s sub-agent and say at once what became of it. Never raises."""
        same = _norm(tc.arguments)
        for j in self._jobs:
            if not j.task.done() and _norm(j.tc.arguments) == same:
                # The exact same sub-task while it still runs: one sub-agent, one report.
                return {"ok": True, "background": True, "status": "already_running",
                        "task": j.task_line, "note": ALREADY_RUNNING_NOTE}
        repos = self._repos(tc) if self._scope is not None else frozenset()
        writers = [j for j in self._jobs
                   if j.kind in (None, "branch") and not j.task.done() and _overlap(j.repos, repos)]
        wait_for = [j.task for j in writers] if kind == "review" else []
        slot = self._chain.next_slot() if kind == "branch" else None
        # Counted, not read off the gate: a task just created has not reached the gate yet.
        claiming = sum(1 for j in self._jobs
                       if not j.task.done() and all(w.done() for w in j.wait_for))
        queued = not wait_for and claiming >= self._width
        job = _Job(tc=tc, task_line=task_title(tc), kind=kind, wait_for=tuple(wait_for),
                   repos=repos)
        status = "waiting" if wait_for else ("queued" if queued else "started")
        note = STARTED_NOTE + {None: " " + SAME_CHECKOUT_NOTE,
                               "branch": " " + BRANCH_LANDS_NOTE}.get(kind, "")
        out = {"ok": True, "background": True, "status": status, "task": job.task_line,
               "note": note}
        if wait_for:
            out["waiting_for"] = len(wait_for)
        job.said = dict(out)
        job.task = asyncio.create_task(self._one(job, wait_for, slot))
        self._jobs.append(job)
        # Finish order; busy()/take_finished() read the tasks themselves, never only this — asyncio
        # runs a done-callback a tick after the task is done.
        job.task.add_done_callback(lambda _t, j=job: self._finished.append(j))
        if wait_for:
            self._say_waiting(job, WAITING_FOR + "; ".join(j.task_line or "a writer" for j in writers))
        elif queued:
            self._say_waiting(job, QUEUED_LINE)
        return out

    def _repos(self, tc: ToolCall) -> frozenset:
        try:
            return frozenset(self._scope("\n".join(_tasks(tc))) or ())
        except Exception:       # noqa: BLE001 — a scope that cannot answer is "not known": it waits
            return frozenset()

    def _say_waiting(self, job: _Job, line: str) -> None:
        if self._on_wait is not None and not job.began:
            self._on_wait(job.tc, line)

    async def _one(self, job: _Job, wait_for: list[asyncio.Task], slot) -> dict:
        tc = job.tc
        set_landing_slot(slot)               # this task's own context: reaches only its run
        try:
            if wait_for:
                await asyncio.wait(wait_for)  # never raises on their failures
                if self._gate.locked():
                    self._say_waiting(job, QUEUED_LINE)
            await self._gate.acquire()
            held = [True]

            def _leave_gate() -> None:
                if held[0]:
                    held[0] = False
                    self._gate.release()
            if slot is not None:
                # A finished writer waiting its turn to land gives its place in the gate back.
                slot.on_wait = _leave_gate
            try:
                job.began = True
                if self._on_begin is not None:
                    self._on_begin(tc, {**(job.said or {}), "status": "started"})
                return await self._run(tc)
            finally:
                _leave_gate()
        finally:
            if slot is not None:
                slot.done()                  # however it ended: no later writer waits for ever

    # ── what the loop reads ──────────────────────────────────────────────────────────────────
    def is_running(self, tc: ToolCall) -> bool:
        """Whether a sub-agent with exactly these arguments is still running."""
        same = _norm(tc.arguments)
        return any(not j.task.done() and _norm(j.tc.arguments) == same for j in self._jobs)

    def pending(self) -> int:
        return sum(1 for j in self._jobs if not j.task.done())

    def _untaken(self) -> list[_Job]:
        """Done and not yet handed over, in finish order where the callback has recorded it."""
        ordered = [j for j in self._finished if not j.taken]
        return ordered + [j for j in self._jobs
                          if j.task.done() and not j.taken and j not in ordered]

    def busy(self) -> bool:
        return bool(self.pending() or self._untaken())

    def running_lines(self) -> list[str]:
        return [j.task_line for j in self._jobs if not j.task.done()]

    def take_finished(self) -> list[Report]:
        done = self._untaken()
        for j in done:
            j.taken = True
        self._finished = []
        return [self._report(j) for j in done]

    @staticmethod
    def _report(job: _Job) -> Report:
        t = job.task
        if t.cancelled():
            return Report(job.tc.id, job.task_line, "stopped", _STOPPED_TEXT)
        exc = t.exception()
        if exc is not None:
            return Report(job.tc.id, job.task_line, "failed", f"{type(exc).__name__}: {exc}")
        result = t.result() if isinstance(t.result(), dict) else {"ok": True, "result": t.result()}
        if not result.get("ok"):
            return Report(job.tc.id, job.task_line, "failed", str(result.get("error") or "failed"))
        # The runner's own landing line already says where a writer's work is; the result's
        # `branch` is named even when that branch is gone (landed, or nothing changed).
        return Report(job.tc.id, job.task_line, "finished", str(result.get("result") or ""))

    async def wait_any(self, should_stop: Callable[[], bool] | None, also=None) -> None:
        """Return when a sub-agent has finished (or one already had, untaken), when none is
        running, when Stop is asked — or when `also` (the person's inbox, agent/interject.py)
        holds something: the person is answered without waiting for the sub-agents. It returns at
        once while a report is untaken, so its caller takes them (`take_finished`) before it waits
        again — the loop does, every step."""
        while not self._untaken():
            live = {j.task for j in self._jobs if not j.task.done()}
            if not live or (should_stop and should_stop()) or (also is not None and also):
                return
            waits = set(live)
            spoke = None
            if also is not None:
                spoke = asyncio.ensure_future(also.arrived.wait())
                waits.add(spoke)
            try:
                await asyncio.wait(waits, timeout=POLL_S, return_when=asyncio.FIRST_COMPLETED)
            finally:
                if spoke is not None and not spoke.done():
                    spoke.cancel()

    async def cancel_all(self) -> None:
        """Cancel every sub-agent still running and wait for each to clean up. The cancel is sent
        once: a second one would cut a runner's own cleanup (landing, its row) short."""
        live = [j.task for j in self._jobs if not j.task.done()]
        if not self._cancelling:
            self._cancelling = True
            for t in live:
                t.cancel()
        if live:
            await asyncio.gather(*live, return_exceptions=True)
        for j in self._jobs:
            if not j.began and not j.closed and j.task.done():
                j.closed = True
                if self._on_never_began is not None:
                    self._on_never_began(j.tc, {"ok": False, "background": True,
                                                "status": "stopped", "error": NEVER_BEGAN})
