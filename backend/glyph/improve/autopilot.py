"""The autopilot controller — Glyph's analogue of the blog's autonomous coding loop (issue state
machine + dispatcher + watchdog). It drives the EXISTING pieces (proposal board, gated dispatch,
self-repair, branch delivery) in a continuous loop with no human in it:

    pick → dispatch → await gate → deliver-to-branch / count-failure → refill-when-empty → idle/stop

Everything it touches is INJECTED (pick/dispatch/wait_terminal/deliver/refill/on_state), so the state
machine — pick order, refill-then-idle, watchdog, backstop cap — is unit-tested without an engine, git,
or a model. The server builds the real deps around it."""
from __future__ import annotations

from collections import defaultdict
from typing import Awaitable, Callable

DEFAULT_MAX_FIXES = 50       # backstop: stop a continuous session after this many accepted fixes
DEFAULT_WATCHDOG = 3         # SKIP a category after this many consecutive failures within it
DEFAULT_MAX_FAILURES = 15    # catastrophic backstop: stop entirely after this many failures overall
EMPTY_ROUNDS_TO_IDLE = 2     # two refills in a row that add nothing → nothing left to do → idle


def _lane_label(lane: tuple) -> str:
    """How a skipped lane reads to a person: "'dependencies' in acme-api", or just
    "'dependencies'" on a single-repository project, where naming the repo says nothing."""
    category, part = lane
    return f"'{category}' in {part}" if part else f"'{category}'"


class Autopilot:
    def __init__(self, *,
                 pick: Callable[[set, set], Awaitable[dict | None]],
                 dispatch: Callable[[dict], Awaitable[dict]],
                 wait_terminal: Callable[[dict], Awaitable[str]],
                 deliver: Callable[[dict], Awaitable[None]],
                 refill: Callable[[], Awaitable[int]],
                 on_state: Callable[..., Awaitable[None]],
                 reclaim: Callable[[], Awaitable[None]] | None = None,
                 note: Callable[[str], Awaitable[None]] | None = None,
                 max_fixes: int = DEFAULT_MAX_FIXES,
                 watchdog: int = DEFAULT_WATCHDOG,
                 max_failures: int = DEFAULT_MAX_FAILURES,
                 busy_retry_seconds: float = 5.0):
        self.pick, self.dispatch, self.wait_terminal = pick, dispatch, wait_terminal
        self.deliver, self.refill, self.on_state = deliver, refill, on_state
        self.reclaim, self.note = reclaim, note
        self.max_fixes, self.watchdog, self.max_failures = max_fixes, watchdog, max_failures
        self.busy_retry_seconds = busy_retry_seconds
        self.fixed = 0
        self.failed = 0
        self._stop = False
        self._skip: set = set()          # proposals that couldn't be dispatched this session
        #: proposals passed over because their repository was busy — transient, cleared each round
        self._busy: set = set()
        #: (category, part) pairs skipped after repeated failures, kept for the human. Keyed by LANE,
        #: not by category: on a solution whose board is one category spread over four repositories,
        #: skipping by category alone lets three failures in one repo stop that work everywhere.
        self._skipped_lanes: set = set()

    def stop(self) -> None:
        self._stop = True

    async def _pause_between_rounds(self) -> None:
        """Breathe before re-trying a repository that was busy. Without it the loop spins on
        `dispatch_fix_run`, which does real git work on every attempt."""
        import asyncio
        await asyncio.sleep(self.busy_retry_seconds)

    async def _say(self, msg: str) -> None:
        if self.note is not None:
            await self.note(msg)

    async def run(self) -> str:
        """Run until idle / paused (cap) / stopped. A LANE — one category in one repository — that
        fails `watchdog` times in a row is SKIPPED (not the whole loop), so a stubborn lane (say
        dependency vulns in one repo needing a major upgrade) never blocks the rest. Returns the
        terminal state string."""
        empty_rounds = 0
        fails_by_lane: dict[tuple, int] = defaultdict(int)
        await self.on_state("running")
        while not self._stop:
            if self.reclaim is not None:
                await self.reclaim()            # merge any delivered-but-unmerged fix (post-timeout/restart)
            proposal = await self.pick(self._skip | self._busy, self._skipped_lanes)
            if proposal is None and self._busy:
                # Everything left is behind a busy repository. That is a wait, not an empty board:
                # clear the set and come round again (reclaim first, as always) rather than refill.
                self._busy.clear()
                await self._pause_between_rounds()
                continue
            if proposal is None:
                added = await self.refill()
                empty_rounds = 0 if added else empty_rounds + 1
                if empty_rounds >= EMPTY_ROUNDS_TO_IDLE:
                    reason = (f"nothing left to run — skipped after repeated failures: "
                              f"{', '.join(sorted(_lane_label(l) for l in self._skipped_lanes))}"
                              ) if self._skipped_lanes else ""
                    return await self._end("idle", reason)
                continue
            empty_rounds = 0

            disp = await self.dispatch(proposal)
            if not disp.get("ok"):
                if disp.get("status") == "dirty":
                    # Not "the tree is dirty" any more — dispatch sets the user's work aside and
                    # gives it back, so an ordinary mid-edit tree runs fine. This status now means
                    # the tree could NOT be made clean, which is stuck rather than transient: every
                    # later item in the same repository would hit it too. Pause and pass dispatch's
                    # own reason through, since it is the only thing that says WHY.
                    return await self._end(
                        "paused", disp.get("error") or "the working tree could not be made clean")
                if disp.get("status") == "busy":
                    # Another fix genuinely holds that repository. That is transient by definition,
                    # so it must NOT go in `_skip`, which is permanent for the shift: one long fix
                    # would otherwise abandon every remaining item in its repository. Excluded for
                    # this round only, and reconsidered on the next pass.
                    self._busy.add(proposal["id"])
                    continue
                self._skip.add(proposal["id"])            # needs_manual / invalid → leave it, move on
                continue

            lane = (proposal.get("category", ""), proposal.get("part", "") or "")
            status = await self.wait_terminal(proposal)
            if status == "delivered":
                await self.deliver(proposal)
                self.fixed += 1
                fails_by_lane[lane] = 0                     # this lane is making progress → reset it
            else:                                          # failed / needs_manual (self-repair already tried)
                self.failed += 1
                fails_by_lane[lane] += 1
                if lane[0] and lane not in self._skipped_lanes and fails_by_lane[lane] >= self.watchdog:
                    self._skipped_lanes.add(lane)
                    await self._say(f"⏭ Skipping {_lane_label(lane)} — {fails_by_lane[lane]} fixes "
                                    f"failed in a row; it needs a human. Continuing with the rest.")
            await self.on_state("running")                 # push live counters

            if self.fixed >= self.max_fixes:
                return await self._end("paused", f"reached the {self.max_fixes}-fix session cap")
            if self.failed >= self.max_failures:
                return await self._end("paused", f"{self.failed} fixes failed overall — stopping")

        return await self._end("paused")

    async def _end(self, state: str, error: str = "") -> str:
        await self.on_state(state, error=error)
        return state
