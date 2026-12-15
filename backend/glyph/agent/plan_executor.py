"""Deterministic plan executor — the engine, not the LLM, walks the task tree and runs each
leaf as a sub-agent. Pure + injected so it is unit-tested; the engine wires the callables to the
real runner/verifier. See docs/superpowers/specs/2026-06-23-deterministic-plan-executor-design.md."""
from __future__ import annotations

import asyncio
import inspect
from dataclasses import dataclass
from typing import Protocol

from glyph import config
from glyph.agent import plan_ready as _plan_ready
from glyph.agent.verification import NoVerdict

#: How often a running walk looks for a message it could answer now (`message_ready`).
WATCH_S = 0.5


#: What `_attempt` hands back for a leaf whose run was stopped: not a verdict on the work.
STOPPED = "⏹ stopped"

#: Prefix of the feedback of a leaf whose landing was refused. Its work is on a kept branch, not in
#: the checkout: it is blocked with that branch named, never judged, retried or rescued.
NOT_LANDED = "⛔ did not land"


def without_sentinel(text: str) -> str:
    """`text` as a person or a model reads it: the STUCK/SPLIT sentinel is code's mark (what classes
    an ending as not judged), never part of the reason."""
    t = text or ""
    for mark in (config.SPLIT_SENTINEL, config.STUCK_SENTINEL):
        if t.startswith(mark):
            return t[len(mark):].strip()
    return t


def _not_landed(line: str) -> str:
    """The feedback of a refused landing: NOT_LANDED, then why — said once. The landing's own line
    opens with "Did not land …" too, and the card read "⛔ did not land — Did not land — …"."""
    why = (line or "").strip()
    for lead in ("did not land — ", "did not land; ", "did not land - ", "did not land"):
        if why.lower().startswith(lead):
            why = why[len(lead):].lstrip(" —;-")
            break
    return f"{NOT_LANDED} — {why}" if why else NOT_LANDED


async def _to_the_end(coro):
    """Run `coro` to its end whatever cancels the caller, then pass the cancel on."""
    step = asyncio.ensure_future(coro)
    again = False
    while not step.done():
        try:
            await asyncio.shield(step)
        except asyncio.CancelledError:
            again = True
    if again:
        raise asyncio.CancelledError
    return step.result()


@dataclass
class LeafRun:
    """One attempt of a leaf, run on its own branch: finished, committed, not landed."""
    did: str
    result: str
    branch: str = ""
    handle: object = None                  # the engine's own (the worktree)


@dataclass(frozen=True)
class LeafLanding:
    # "landed" | "nothing" | "refused" | "stopped"
    kind: str
    line: str      # the sentence its row / block reason carries ("Landed on main: 1 commit(s) …")


class LeafBranches(Protocol):
    """How a run puts plan leaves on branches (the engine's `_LeafBranches`). With it, the leaves of
    a parallel run each work in a copy of their own, and are brought back one at a time, in the
    order they finish."""
    def active(self) -> bool: ...                            # branch mode for this walk
    def width(self, n: int) -> int: ...                      # how many leaves may run at once
    async def start(self, node, feedback: str = "", *, escalate: bool = False,
                    width: int = 1) -> LeafRun: ...
    async def land(self, node, run: LeafRun) -> LeafLanding: ...
    async def drop(self, run: LeafRun) -> None: ...          # never landed: worktree gone, branch kept iff it has commits


async def execute_plan(store, slug, run_leaf, verify_leaf, on_blocked, emit_status, max_retries=2, on_done=None, maybe_decompose=None, escalate=False, on_over_context=None, tree_probe=None, should_pause=None, machine_check=None, coordinate=None, on_message=None, on_delegation_recorded=None, should_stop=None, branches=None, on_running=None, hold_phases=None, message_ready=None):
    """`should_pause` is a plain `() -> bool` asked between leaves — never mid-leaf. A pause has to
    land on a task boundary to be worth having: stopping inside a leaf would throw away whatever the
    sub-agent had built and leave the tree claiming `in_progress` for work nobody finished. Asked at
    the TOP of the loop, so it fires after the leaf that was running completes and before the next
    one starts. The plan is durable on disk, so resuming is just running the session again — the
    same walk picks up where this stopped.

    `should_stop` is the person's Stop. The walk used to carry on through it: every remaining task
    started a sub-agent that returned "⏹ Stopped by user." at once, was retried, verified by a verifier
    that was stopped too, and was then blocked with a card each — or closed as done on a check that
    was already green, with the stop text as its result. A stopped leaf is not judged at all: it goes
    back to todo, and the walk ends there.

    Which leaf runs next is `plan_ready`'s: the first ready leaf in tree order (for a tree whose
    tasks never say `after`, exactly the leaf `next_leaf` gave). When todo leaves remain and none
    can start, the walk ends and the summary's `waiting` names what each still waits for.

    `branches` (a LeafBranches) puts every leaf on its own branch while it says `active()`: a
    rolling pool keeps up to `branches.width` ready leaves running, starts whatever becomes ready as
    others finish, and lands and judges them one at a time, in the order they finish. See
    `_run_pool`. None, or inactive: one leaf at a time, in the checkout.

    `on_running(started, running)` is the status line of the pool: told when a leaf starts
    (`started`, with the leaves already running beside it) and after each settle while leaves still
    run (`started` None). Never allowed to fail the walk.

    `hold_phases` (`() -> bool`): phase stops are armed. Then no leaf of a later top-level phase
    starts while a leaf of an earlier one is unfinished (`plan_ready.ready_leaves(phases=True)`),
    in the pool as on the sequential path — a stop between phases finds the one before it finished
    and the next untouched. Unsure (it raises) → held: holding only ever runs less at once.

    `message_ready` (`() -> int | bool`): a message waits AND a reply could be given now (a free slot
    on the coordinator's server) — as what was said (the mailbox's version), falsy otherwise. Asked every WATCH_S while the walk runs; true, `on_message` answers
    at once, beside the running work, instead of at the next boundary. An answer that stops the plan
    halts the walk at its next boundary: the running work is never cut short. None: boundaries only."""
    done: list[str] = []
    blocked: list[str] = []
    paused = False
    halted = False
    stopped = False

    def _stopping() -> bool:
        try:
            return bool(should_stop is not None and should_stop())
        except Exception:
            return False

    #: A coordinator that halted inside the pool is not asked again about the leaves that finish
    #: after it.
    _mute = {"on": False}
    #: An answer given while work ran (the watcher, below) stopped the plan: the next boundary halts.
    _msg_halt = {"on": False}

    async def _boundary(node, outcome: str, detail: str = "") -> bool:
        """Tell the coordinator what just settled, and ask whether to stop.

        Every terminal transition goes through here, a split included. Failures are swallowed: a
        coordinator that can break the run it coordinates is worse than none."""
        if _stopping():
            return False                    # you stopped it: nobody is asked to comment on the way out
        if coordinate is None or _mute["on"]:
            return False
        try:
            return bool(await coordinate(node, outcome, detail))
        except Exception:
            return False
    split_count: dict[str, int] = {}   # per-node automatic context-splits, capped to prevent runaway

    def _record_delegation(node, did) -> None:
        """Persist the delegation link WITHOUT clobbering what the run itself wrote. The node object
        was read before run_leaf; writing it back whole silently reverts every change the leaf made to
        its own record while running — most visibly the children of a self-decompose, which is how a
        container came to be marked done with todo children still under it."""
        node.delegation_id = did                     # keep the caller's copy in step
        fresh = store.get_node(slug, node.id)
        if fresh is None:                            # node deleted mid-run — nothing to preserve
            store.write_node(slug, node)
            return
        fresh.delegation_id = did
        store.write_node(slug, fresh)
        if on_delegation_recorded is not None:
            try:
                on_delegation_recorded(node.id)
            except Exception:
                pass          # telling the UI must never fail the plan

    async def _again(node, feedback, lane, escalate=False):
        """One more run of a leaf — a retry or the escalation. Returns (did, result, cut): `cut` is
        None, or the feedback that ends the attempt here (STOPPED, or NOT_LANDED for a branch run
        whose landing was refused). Sequential: `run_leaf`, exactly as before. On a branch (`lane`
        is the pool's gate and width): start a fresh branch, then land it — in the settle chain,
        before it is judged — so the verdict reads the combined checkout."""
        if lane is None:
            if escalate:
                did, result = await run_leaf(node, feedback, escalate=True)
            else:
                did, result = await run_leaf(node, feedback)
            _record_delegation(node, did)
            return did, result, None
        async with lane["gate"]:
            run = await branches.start(node, feedback, escalate=escalate, width=lane["width"])
        _record_delegation(node, run.did)
        if _stopping():
            await _drop_quietly(run)
            return run.did, run.result, STOPPED
        landing = await branches.land(node, run)
        if landing.kind == "stopped":
            await _drop_quietly(run)
            return run.did, run.result, STOPPED
        if landing.kind == "refused":
            return run.did, run.result, _not_landed(landing.line)
        return run.did, run.result, None

    async def _drop_quietly(run) -> None:
        try:
            await branches.drop(run)
        except Exception:
            pass                     # its row already says where the work is; the walk goes on

    async def _attempt(node, first=None, lane=None):
        """Run → verify → retries → escalation. `first=(did, result)` is a first run that already
        happened elsewhere (a branch leaf, launched by the pool, and landed): the attempt starts
        from it. `lane` puts every retry on a branch of its own (see `_again`)."""
        if first is None:
            did, result = await run_leaf(node, "")
            _record_delegation(node, did)
        else:
            did, result = first
        if _stopping():
            return False, STOPPED, result
        # A leaf that outgrew its context budget (SPLIT) or got stuck (STUCK) stops here — no retry.
        if result and (result.startswith(config.STUCK_SENTINEL) or result.startswith(config.SPLIT_SENTINEL)):
            return False, result, result
        approved, feedback = await verify_leaf(node, result)
        if not approved and _stopping():
            return False, STOPPED, result
        tries = 0
        # A verifier that ended without a verdict (stopped, crashed, outgrew its window) said nothing
        # about the work: running the work again cannot answer it, so it spends no retry and gets no
        # escalation re-run. It goes as it is to the person — never as a rejection, never as done.
        while not approved and tries < max_retries and not isinstance(feedback, NoVerdict):
            snap_before = await tree_probe() if tree_probe is not None else None
            if _stopping():
                return False, STOPPED, result
            did, result, cut = await _again(node, feedback, lane)
            if cut:
                return False, cut, result
            if _stopping():
                return False, STOPPED, result
            if result and result.startswith(config.STUCK_SENTINEL):
                return False, result, result
            approved, feedback = await verify_leaf(node, result)
            if not approved and _stopping():
                return False, STOPPED, result
            tries += 1
            # In-run idempotency guard (Bucket 1a): a fresh, identical sub-agent that leaves the
            # working tree unchanged only reproduces the same rejected result — stop retrying. A
            # retry that DID change the tree (genuine progress/fix) proceeds as today. An unknown
            # snapshot (non-git worktree / probe error → None) falls back to today's behaviour.
            if not approved and snap_before is not None:
                snap_after = await tree_probe()
                if snap_after is not None and snap_after == snap_before:
                    break
        if not approved and escalate and not isinstance(feedback, NoVerdict):
            if _stopping():
                return False, STOPPED, result
            did, result, cut = await _again(node, feedback, lane, escalate=True)
            if cut:
                return False, cut, result
            if _stopping():
                return False, STOPPED, result
            if result and result.startswith(config.STUCK_SENTINEL):
                return False, result, result
            approved, feedback = await verify_leaf(node, result)
            if not approved and _stopping():
                return False, STOPPED, result
        return approved, feedback, result

    def _became_a_container(node_id: str) -> bool:
        """True when the leaf grew children while it ran — it called task_decompose, or wrote a task
        naming it as parent. It is a plan for work now, not finished work: marking it done would claim
        its children's results before any of them has run, and the rollup only ever moves toward done,
        so nothing would ever correct it. Hand it back as todo instead — next_leaf never returns a node
        with children, so it descends into them, and the rollup flips the parent once they are done."""
        fresh = store.get_node(slug, node_id)
        return fresh is not None and bool(fresh.children)

    async def _conclude(node, approved, feedback, result) -> str:
        """Settle one leaf's outcome after its attempt: stop / split / done / container / rescue /
        blocked. Returns "next" (walk on), "stopped" or "halted"."""
        #: The coordinator halted while this task's outcome was still open: the walk ends once it is
        #: recorded.
        halt_here = False
        if feedback == STOPPED or (not approved and _stopping()):
            # Not judged, not rescued, not a decision for anyone: the task simply did not finish.
            # (One that grew children while it ran is todo as well: those carry its work.) Asked
            # again here and below: a Stop that lands after the last attempt — during a split, the
            # coordinator or the rescue — must not end in a block with a card.
            store.set_status(slug, node.id, "todo")
            emit_status(node.id, "todo")
            return "stopped"
        # Context-based decomposition: the leaf ran out of context budget mid-execution → split it into
        # smaller subtasks (bounded per node) and re-loop so its children run with fresh, small context.
        if not approved and feedback and feedback.startswith(config.SPLIT_SENTINEL):
            split_count[node.id] = split_count.get(node.id, 0) + 1
            split = False
            if on_over_context is not None and split_count[node.id] <= config.MAX_CONTEXT_SPLITS:
                split = await on_over_context(store.get_node(slug, node.id))
                if isinstance(split, str):
                    # Not split, and why: what the block, its card and the coordinator say — never
                    # "decompose the remaining work" about a task that will not be decomposed.
                    if split.strip():
                        feedback = f"{config.SPLIT_SENTINEL} {split.strip()}"
                    split = False
            if split:
                store.set_status(slug, node.id, "todo")   # children added → next_leaf returns a child
                # A split is a settle too: whoever holds the walk hears what it became.
                fresh = store.get_node(slug, node.id)
                kids = [store.get_node(slug, c) for c in (fresh.children if fresh is not None else [])]
                said = "split into " + ", ".join(f"{k.id} ({k.title})" for k in kids if k is not None)
                if await _boundary(fresh or node, "split", said):
                    return "halted"
                return "next"
            if _stopping():
                store.set_status(slug, node.id, "todo")
                emit_status(node.id, "todo")
                return "stopped"
            if await _boundary(store.get_node(slug, node.id), "split", feedback):
                # Not a break here: the task was still in progress, and a halted walk left it so — the
                # next run promoted it to done on an older attempt's passing checks, and a fix task in
                # its milestone's last round was never handed over. Its outcome is settled below
                # (rescued, or blocked with its reason on record), and then the walk ends.
                halt_here = True
            # cap reached or decompose produced nothing → fall through to the blocked path below
        if approved:
            if _became_a_container(node.id):
                store.set_status(slug, node.id, "todo")   # its children carry the work now
                emit_status(node.id, "todo")
                return "next"
            for changed_id in store.set_status(slug, node.id, "done"):
                emit_status(changed_id, "done")   # leaf + any rolled-up ancestors
            if on_done:
                await on_done(store.get_node(slug, node.id), result)
            if node.id not in done:
                done.append(node.id)
            if await _boundary(store.get_node(slug, node.id), "done", result or ""):
                return "halted"
            return "next"
        # Before blocking: the deliverable may already be there. A machine-checkable acceptance is a
        # FACT — a command with an exit code — while everything that led here is opinion: a verifier
        # that could not tell, a decomposer that answered in prose, a context budget that ran out.
        # Observed: a task blocked after its split found no children, while its acceptance (seven
        # greps over one scene file) passed. It may only ever rescue — a failing or absent check
        # changes nothing, so a wrong guess cannot mark unfinished work done.
        # …except for work that never reached the checkout: a refused landing left it on a kept
        # branch, and a check that passes on the checkout would mark done work that is not there.
        not_landed = bool(feedback) and feedback.startswith(NOT_LANDED)
        if machine_check is not None and not not_landed and _stopping():
            store.set_status(slug, node.id, "todo")
            emit_status(node.id, "todo")
            return "stopped"
        if machine_check is not None and not not_landed:
            try:
                _proved = await machine_check(store.get_node(slug, node.id))
            except Exception:
                _proved = False          # the check itself failing is not evidence of anything
            if not _proved and _stopping():
                store.set_status(slug, node.id, "todo")
                emit_status(node.id, "todo")
                return "stopped"
            if _proved:
                for changed_id in store.set_status(slug, node.id, "done"):
                    emit_status(changed_id, "done")
                if on_done:
                    await on_done(store.get_node(slug, node.id), result)
                if node.id not in done:
                    done.append(node.id)
                if halt_here or await _boundary(store.get_node(slug, node.id), "rescued",
                                                "its acceptance check passed after the run failed"):
                    return "halted"
                return "next"
        # blocked → pause and ask the user
        store.set_status(slug, node.id, "blocked")
        emit_status(node.id, "blocked")
        # The block is recorded BEFORE the coordinator is asked: a halt here — on a repeated
        # failure, say — once ended the walk with no card, no reason on record and, at a milestone's
        # last round, no hand-over.
        action = await on_blocked(store.get_node(slug, node.id), feedback)
        if action == "retry":
            store.set_status(slug, node.id, "todo")  # next_leaf will pick it up again
        elif action == "fix":
            if _became_a_container(node.id):
                store.set_status(slug, node.id, "todo")   # its children carry the work now
                emit_status(node.id, "todo")
                if halt_here:
                    return "halted"
                return "next"
            # the user fixed it manually — like every other terminal transition
            for changed_id in store.set_status(slug, node.id, "done"):
                emit_status(changed_id, "done")       # leaf + any rolled-up ancestors
            if on_done:
                await on_done(store.get_node(slug, node.id), result)
            if node.id not in done:
                done.append(node.id)
        elif action == "decompose":
            store.set_status(slug, node.id, "todo")   # the engine's on_blocked added children
        elif action == "cancelled":
            # Settled with a reason: not blocked, not done. Announced like every other terminal
            # transition — the node, and each ancestor the settle rolled up — so the engine
            # withdraws its cards and owes a rolled-up milestone its judgement.
            cur = store.get_node(slug, node.id)
            emit_status(node.id, "cancelled")
            seen_up = {node.id}
            while cur is not None and cur.parent and cur.parent not in seen_up:
                seen_up.add(cur.parent)
                cur = store.get_node(slug, cur.parent)
                if cur is not None and cur.status in ("done", "cancelled"):
                    emit_status(cur.id, cur.status)
        else:  # skip (or unknown)
            if node.id not in blocked:
                blocked.append(node.id)
        if halt_here or await _boundary(store.get_node(slug, node.id),
                                        "cancelled" if action == "cancelled" else "blocked", feedback or ""):
            return "halted"
        # for retry/decompose the node is todo again; a re-block re-asks the user (no infinite loop:
        # each block awaits a fresh user decision)
        return "next"

    def _branch_mode() -> bool:
        if branches is None:
            return False
        try:
            return bool(branches.active())
        except Exception:
            return False          # unsure → one at a time, in the checkout, as before

    def _phases() -> bool:
        if hold_phases is None:
            return False
        try:
            return bool(hold_phases())
        except Exception:
            return True               # unsure → held: fewer at once, never a wrong phase report

    def _ready_now() -> list:
        # An unreadable tree is an error, not "nothing is ready": swallowed, the walk ended quietly
        # as if every task waited, where `next_leaf` used to raise.
        return _plan_ready.ready_leaves(store.list_nodes(slug), phases=_phases())

    try:
        _names_next = "next_id" in inspect.signature(should_pause).parameters
    except (TypeError, ValueError):
        _names_next = False

    def _pause_before(node_id: str) -> bool:
        """Ask `should_pause` before `node_id` starts in the pool, telling it which leaf that is
        when it can be told (a launched leaf is still todo until its task runs)."""
        try:
            return bool(should_pause(next_id=node_id) if _names_next else should_pause())
        except Exception:
            return False

    async def _run_pool() -> str:
        """Run every ready leaf, up to `width` at once, each through `branches` (its own copy);
        whenever one finishes or settles, start whatever became ready. Settle one at a time, in
        the order the leaves FINISH: land → judge → retries → outcome. No new leaf starts while
        one is being settled — its judge is a model call too. Returns "stopped", "paused",
        "halted", "next" (copies ended mid-run: the rest goes one at a time in place) or "idle"
        (nothing more can start).

        - Stop: every unsettled leaf is cancelled once, nothing lands after it, finished work that
          did not land is dropped (its branch kept and named), every unsettled leaf is todo again.
        - Pause / a coordinator's halt: no further leaf starts; the ones running finish and settle.
        - A leaf that writes tasks under itself while it runs is not joined by them: they start
          once it has settled (back to todo, a container), not in copies of their own beside it."""
        try:
            todo = sum(1 for n in store.list_nodes(slug) if not n.children and n.status == "todo")
            width = max(1, int(branches.width(max(2, todo))))
        except Exception:
            width = 1
        lane = {"gate": asyncio.Semaphore(width), "width": width}
        held = {"why": ""}                     # "paused" | "halted" | "copies" (branches ended)
        unlanded: dict[str, LeafRun] = {}      # finished runs that have not landed
        in_flight: list = []                   # leaves whose sub-agent is running now
        tasks: dict[str, tuple] = {}           # node id → (node, task): launched, not settled
        finished: list[str] = []               # node ids, in the order their sub-agent ended
        launches = {"n": 0}

        def _tell(started) -> None:
            if on_running is None:
                return
            try:
                on_running(started, [n for n in in_flight if started is None or n.id != started.id])
            except Exception:
                pass                            # a status line must never fail the walk

        def _startable() -> list:
            """The ready leaves not launched yet, less any written under a leaf that is still out
            (launched, not settled): its sub-agent may still be doing their work."""
            try:
                nodes = store.list_nodes(slug)
                by_id = {x.id: x for x in nodes}
                out = []
                for n in _plan_ready.ready_leaves(nodes, phases=_phases(), out=tuple(tasks)):
                    if n.id in tasks:
                        continue
                    seen, cur, under = {n.id}, by_id.get(n.parent) if n.parent else None, False
                    while cur is not None and cur.id not in seen:
                        if cur.id in tasks:
                            under = True
                            break
                        seen.add(cur.id)
                        cur = by_id.get(cur.parent) if cur.parent else None
                    if not under:
                        out.append(n)
                return out
            except Exception:
                return []                       # unsure → nothing more starts now

        async def _launch(n):
            async with lane["gate"]:
                if _stopping() or held["why"]:
                    return None
                # Read again at launch: the leaf was drawn before what settled since, and a
                # settle may have cancelled, split or rewritten it. Only a todo leaf starts — one
                # that is not stays as it is.
                now = store.get_node(slug, n.id)
                if now is None or now.status != "todo" or now.children:
                    return None
                emit_status(n.id, "in_progress")
                store.set_status(slug, n.id, "in_progress")
                fresh = store.get_node(slug, n.id) or n
                in_flight.append(fresh)
                _tell(fresh)
                try:
                    run = await branches.start(fresh, "", width=width)
                finally:
                    in_flight[:] = [x for x in in_flight if x.id != n.id]
            unlanded[n.id] = run
            _record_delegation(fresh, run.did)
            return run

        async def _fill() -> None:
            """Start ready leaves while there is room. A fix task starts only into an empty pool,
            and nothing starts beside it."""
            while not held["why"] and not _stopping():
                running = [t for _n, t in tasks.values() if not t.done()]
                if len(running) >= width:
                    return
                if any(_plan_ready.runs_alone(n) for n, _t in tasks.values()):
                    return
                ready = _startable()
                if not ready:
                    return
                n = ready[0]
                if _plan_ready.runs_alone(n) and tasks:
                    return
                if launches["n"] > 0 and should_pause is not None:
                    if _pause_before(n.id):
                        held["why"] = "paused"
                        return
                # Asked only when a leaf is about to start — it reads the checkout with git, and
                # the pool comes back here every quarter second while leaves run.
                if not _branch_mode():
                    held["why"] = "copies"
                    return
                if maybe_decompose is not None and await maybe_decompose(n):
                    continue                    # it became a container: ask again
                launches["n"] += 1
                if launches["n"] > 1000:        # the walk's own backstop
                    held["why"] = "halted"
                    return
                t = asyncio.create_task(_launch(n))
                t.add_done_callback(lambda _t, nid=n.id: finished.append(nid))
                tasks[n.id] = (n, t)

        async def _abandon() -> None:
            """Stop, or a crash: cancel every unsettled leaf ONCE (a second cancel would cut short a
            runner's own cleanup), wait for them to record their rows, drop what finished and never
            landed, and put every unsettled leaf back in line. Run to its end whatever cancels the
            walk meanwhile (`_to_the_end`): cut off, finished work kept a `running` row and a
            worktree only the boot sweep would find."""
            await _to_the_end(_abandon_now())

        async def _abandon_now() -> None:
            pending = [t for _n, t in tasks.values()]
            for t in pending:
                if not t.done():
                    t.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            for nid, run in list(unlanded.items()):
                unlanded.pop(nid, None)
                await _drop_quietly(run)
            for nid in list(tasks):
                cur = store.get_node(slug, nid)
                if cur is not None and cur.status != "todo":
                    store.set_status(slug, nid, "todo")
                    emit_status(nid, "todo")

        try:
            while True:
                if _stopping():
                    await _abandon()
                    return "stopped"
                if not finished:
                    # Filled only when nobody waits to be settled: a leaf launched here would start
                    # at the settle's first await, beside the judge that holds a place.
                    await _fill()
                if finished:
                    nid = finished.pop(0)
                    n, t = tasks[nid]
                    run = t.result()                           # a crash in the runner surfaces here
                    if run is None:                            # never started: it stays as it is
                        tasks.pop(nid, None)
                        continue
                    fresh = store.get_node(slug, nid) or n
                    landing = await branches.land(fresh, run)
                    unlanded.pop(nid, None)
                    if landing.kind == "stopped":
                        await _drop_quietly(run)
                        await _abandon()
                        return "stopped"
                    if landing.kind == "refused":
                        # Not judged, not retried, not rescued: its work is on a kept branch.
                        approved, feedback, result = False, _not_landed(landing.line), run.result
                    else:
                        approved, feedback, result = await _attempt(
                            store.get_node(slug, nid) or n, first=(run.did, run.result), lane=lane)
                    outcome = await _conclude(n, approved, feedback, result)
                    tasks.pop(nid, None)
                    if outcome == "stopped":
                        await _abandon()
                        return "stopped"
                    if outcome == "halted":
                        # A halt wins over a pause asked for earlier, as in the sequential walk:
                        # the walk ends halted, and its reason is said.
                        held["why"] = "halted"
                        _mute["on"] = True                     # not asked again in this run
                    if on_message is not None:                 # each settle is a boundary
                        try:
                            if await on_message():
                                held["why"] = "halted"         # answering, it stopped the plan
                                _mute["on"] = True
                        except Exception:
                            pass
                    if _msg_halt["on"]:                        # an answer during the work did
                        held["why"] = "halted"
                        _mute["on"] = True
                    if in_flight:
                        _tell(None)                            # who is still running, after the verdict
                    continue
                if not tasks:
                    break
                pending = {t for _n, t in tasks.values() if not t.done()}
                if pending:
                    await asyncio.wait(pending, timeout=0.25,
                                       return_when=asyncio.FIRST_COMPLETED)  # never wait_for
                else:
                    await asyncio.sleep(0)                     # let the done-callbacks run
        except BaseException:
            await _abandon()
            raise
        finally:
            _mute["on"] = False
        if held["why"] == "copies":
            return "next"
        return held["why"] or "idle"

    async def _watch() -> None:
        """While work runs: a message that waits, with a slot free to answer it, is answered now.

        Once per message: `message_ready()` returns what was said (a version that changes only when
        the person says something new), and a reply that could not be given is not tried again for
        the same words — the next boundary does, as it always did. Retried every tick, a failing
        model filled the conversation with a warning every half second for the whole task."""
        tried = None
        while True:
            await asyncio.sleep(WATCH_S)
            try:
                said = message_ready()
                if _msg_halt["on"] or not said or said == tried:
                    continue
                tried = said
                if await on_message():
                    _msg_halt["on"] = True
            except asyncio.CancelledError:
                raise
            except Exception:
                pass                          # an answer that breaks never breaks the walk

    _watcher = (asyncio.get_running_loop().create_task(_watch())
                if on_message is not None and message_ready is not None else None)
    try:
        guard = 0
        ended_waiting = False
        while True:
            ended_waiting = False
            while not store.is_complete(slug):
                if _msg_halt["on"]:
                    halted = True                 # an answer given while the last task ran stopped it
                    break
                # Anything the human said since the last task, answered before the next one starts. Asked
                # HERE, at the boundary, for the same reason the pause is: mid-leaf there is nothing to
                # interrupt that would not throw work away. Answering is not stopping — the plan carries on,
                # and a failure to answer is never allowed to end it.
                if on_message is not None:
                    try:
                        if await on_message():
                            halted = True             # the coordinator, answering, stopped the plan
                            break
                    except Exception:
                        pass
                if _stopping():
                    stopped = True
                    break
                if should_pause is not None and should_pause():
                    paused = True
                    break
                guard += 1
                if guard > 1000:
                    break
                if _branch_mode():
                    outcome = await _run_pool()
                    if outcome == "stopped":
                        stopped = True
                        break
                    if outcome == "halted":
                        halted = True
                        break
                    if outcome == "paused":
                        paused = True
                        break
                    if outcome == "idle":
                        ended_waiting = True
                        break
                    continue                               # "next": copies ended — go on one at a time
                ready = _ready_now()
                if not ready:
                    ended_waiting = True
                    break                                  # nothing can start: blocked, or waiting on it
                node = ready[0]
                if maybe_decompose is not None and await maybe_decompose(node):
                    continue                               # re-loop so the first ready leaf is a child
                emit_status(node.id, "in_progress")
                store.set_status(slug, node.id, "in_progress")
                approved, feedback, result = await _attempt(store.get_node(slug, node.id))
                outcome = await _conclude(node, approved, feedback, result)
                if outcome == "stopped":
                    stopped = True
                    break
                if outcome == "halted":
                    halted = True
                    break

            # One last boundary. The loop reads the mailbox BEFORE each task, so a message typed during
            # the final task hit no boundary at all: the plan finished and the question was never seen.
            # The answer is worth as much after the last task as before it — more, since the work is
            # done. It is a coordinator turn with live tools, so what it decides counts: a stop is a halt,
            # and work it put in line (a task added or revived) runs in this walk rather than never.
            if on_message is None:
                break
            try:
                # A stop here is a halt only when nothing else ended the walk: after a Stop or a pause
                # there is nothing left for it to stop, and the pause (or Stop) is what ended it.
                if await on_message() and not (stopped or paused):
                    halted = True
            except Exception:
                pass
            if stopped or paused or halted or _stopping() or guard > 1000:
                break                 # the guard bounds re-entry as it bounds the walk: 1000 leaves
            if not _ready_now():
                break

        # What is blocked NOW: a task blocked earlier in the walk may have been revised, split or
        # cancelled at a later boundary, and listing it as blocked would say the plan is stuck on it.
        def _still_blocked(nid: str) -> bool:
            cur = store.get_node(slug, nid)
            return cur is not None and cur.status == "blocked"

        blocked = [b for b in blocked if _still_blocked(b)]
        try:
            _waiting = (_plan_ready.waiting(store.list_nodes(slug))
                        if ended_waiting and not store.is_complete(slug) else {})
        except Exception:
            _waiting = {}
    finally:
        if _watcher is not None:
            _watcher.cancel()
            await asyncio.gather(_watcher, return_exceptions=True)
    if _msg_halt["on"] and not (stopped or paused):
        halted = True
    return {"done": done, "blocked": blocked, "complete": store.is_complete(slug),
            "paused": paused, "halted": halted, "stopped": stopped, "waiting": _waiting}
