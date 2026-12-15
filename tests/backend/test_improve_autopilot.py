import pytest

from glyph.improve.autopilot import Autopilot


class Harness:
    """Injected fakes for the state machine. `queue` is drained by pick (models proposals leaving the
    `proposed` state once dispatched); `infinite` keeps handing out fresh ones (for watchdog/cap tests)."""
    def __init__(self, *, queue=None, infinite=False, terminal="delivered",
                 dispatch_result=None, refill_adds=(), category="bugfix"):
        self._queue = list(queue or [])
        self._infinite = infinite
        self._category = category
        self._n = 0
        self._terminal = terminal
        self._dispatch = dispatch_result or {"ok": True, "status": "in_progress"}
        self._refill = list(refill_adds)
        self.delivered = []
        self.dispatched = []
        self.states = []
        self.notes = []

    async def pick(self, exclude, skipped_lanes):
        if self._infinite:
            if (self._category, "") in skipped_lanes:
                return None
            self._n += 1
            return {"id": f"p{self._n}", "category": self._category}
        while self._queue:
            p = self._queue.pop(0)
            if p["id"] not in exclude and (p.get("category"), p.get("part", "")) not in skipped_lanes:
                return p
        return None

    async def note(self, msg):
        self.notes.append(msg)

    async def dispatch(self, p):
        self.dispatched.append(p["id"])
        return self._dispatch

    async def wait_terminal(self, p):
        return self._terminal(p) if callable(self._terminal) else self._terminal

    async def deliver(self, p):
        self.delivered.append(p["id"])

    async def refill(self):
        return self._refill.pop(0) if self._refill else 0

    async def on_state(self, state, error=""):
        self.states.append((state, error))


def _ap(h, **kw):
    return Autopilot(pick=h.pick, dispatch=h.dispatch, wait_terminal=h.wait_terminal,
                     deliver=h.deliver, refill=h.refill, on_state=h.on_state, **kw)


@pytest.mark.asyncio
async def test_reclaim_runs_before_pick_each_iteration():
    h = Harness(queue=[{"id": "a"}], terminal="delivered", refill_adds=[0, 0])
    order = []
    async def reclaim():
        order.append("reclaim")
    h_pick = h.pick
    async def pick(exclude, skipped_cats):
        order.append("pick")
        return await h_pick(exclude, skipped_cats)
    ap = Autopilot(pick=pick, dispatch=h.dispatch, wait_terminal=h.wait_terminal, deliver=h.deliver,
                   refill=h.refill, on_state=h.on_state, reclaim=reclaim)
    await ap.run()
    assert order[0] == "reclaim" and order[1] == "pick"       # reclaim precedes each pick
    assert order.count("reclaim") == order.count("pick")


@pytest.mark.asyncio
async def test_drains_the_board_then_idles():
    h = Harness(queue=[{"id": "a"}, {"id": "b"}], terminal="delivered", refill_adds=[0, 0])
    end = await _ap(h).run()
    assert end == "idle"
    assert h.delivered == ["a", "b"]                 # both accepted fixes committed
    assert h.states[-1][0] == "idle"


@pytest.mark.asyncio
async def test_refill_that_finds_work_keeps_going():
    # board empty once, refill adds work (represented by re-stocking the queue), then drains → idle.
    h = Harness(queue=[], terminal="delivered", refill_adds=[1, 0, 0])
    async def refill():
        n = h._refill.pop(0) if h._refill else 0
        if n:
            h._queue.append({"id": "late"})
        return n
    h.refill = refill
    end = await _ap(h).run()
    assert end == "idle" and h.delivered == ["late"]  # the refilled proposal was worked before idling


@pytest.mark.asyncio
async def test_watchdog_skips_a_failing_category_then_idles():
    # a single category that keeps failing is SKIPPED after `watchdog` failures (not the whole loop);
    # with nothing else pickable the loop then idles, noting the skip.
    h = Harness(infinite=True, terminal="failed", category="dependencies")
    ap = _ap(h, watchdog=3, note=None)
    ap.note = h.note
    end = await ap.run()
    assert end == "idle" and ap.failed == 3
    assert ("dependencies", "") in ap._skipped_lanes
    assert any("Skipping 'dependencies'" in n for n in h.notes)
    assert "dependencies" in h.states[-1][1]                  # idle reason names the skipped category


@pytest.mark.asyncio
async def test_failing_category_is_skipped_but_others_keep_going():
    # dependencies always fail; ui always delivers. The failing category is skipped after 3 tries while
    # ui keeps being fixed — a stubborn category never blocks the rest.
    deps = [{"id": f"d{i}", "category": "dependencies"} for i in range(9)]
    uis = [{"id": f"u{i}", "category": "ui"} for i in range(3)]
    h = Harness(queue=deps + uis, refill_adds=[0, 0])
    h._terminal = lambda p: "failed" if p["category"] == "dependencies" else "delivered"
    ap = _ap(h, watchdog=3)
    ap.note = h.note
    end = await ap.run()
    assert end == "idle"
    assert ("dependencies", "") in ap._skipped_lanes
    assert h.delivered == ["u0", "u1", "u2"]                  # ui work still got done
    assert ap.fixed == 3


@pytest.mark.asyncio
async def test_backstop_cap_pauses_after_max_fixes():
    h = Harness(infinite=True, terminal="delivered")
    ap = _ap(h, max_fixes=2)
    end = await ap.run()
    assert end == "paused" and ap.fixed == 2
    assert "cap" in h.states[-1][1]


@pytest.mark.asyncio
async def test_a_tree_that_cannot_be_made_clean_hands_control_back():
    """`dirty` no longer means "the user has uncommitted changes" — dispatch sets those aside and
    gives them back. It now means the tree could NOT be made clean, which is stuck rather than
    transient: every later item in that repository would hit the same wall. Pause, and pass
    dispatch's own reason through, because it is the only thing that says what is actually wrong."""
    h = Harness(queue=[{"id": "a"}], dispatch_result={
        "ok": False, "status": "dirty",
        "error": "your uncommitted work could not be set aside (git stash did nothing)"})
    end = await _ap(h).run()
    assert end == "paused"
    assert "could not be set aside" in h.states[-1][1], (
        "the shift's pause reason must carry WHY, not a generic sentence about dirty trees")
    assert h.delivered == []                          # nothing was touched


@pytest.mark.asyncio
async def test_deliver_error_propagates_so_the_loop_can_pause():
    # a halting deliver (e.g. git could not restore the branch) must bubble out of run() so the
    # server's _run_autopilot catches it and pauses — never swallowed and continued.
    h = Harness(queue=[{"id": "a"}], terminal="delivered")
    async def boom(p):
        raise RuntimeError("could not restore the branch")
    h.deliver = boom
    with pytest.raises(RuntimeError):
        await _ap(h).run()


@pytest.mark.asyncio
async def test_undispatchable_proposal_is_skipped_not_looped():
    # a proposal that can't be dispatched (needs_manual) must not spin forever.
    h = Harness(queue=[{"id": "a"}], dispatch_result={"ok": False, "status": "needs_manual"},
                refill_adds=[0, 0])
    end = await _ap(h).run()
    assert end == "idle" and h.delivered == []


@pytest.mark.asyncio
async def test_a_stubborn_repository_does_not_stop_the_same_category_elsewhere():
    """On a four-repo solution the board is 81 npm-audit findings across every part. Skipping by
    category alone means three failures in ONE repo stop dependency work in all four — which is the
    opposite of "if it can't fix one, move on to the next"."""
    props = ([{"id": f"a{i}", "category": "dependencies", "part": "api"} for i in range(9)]
             + [{"id": f"w{i}", "category": "dependencies", "part": "web"} for i in range(4)])
    h = Harness(queue=props, terminal=lambda p: "failed" if p["part"] == "api" else "delivered")
    ap = _ap(h, watchdog=3)
    ap.note = h.note
    end = await ap.run()

    assert end == "idle"
    assert ("dependencies", "api") in ap._skipped_lanes
    assert ("dependencies", "web") not in ap._skipped_lanes
    assert h.delivered == ["w0", "w1", "w2", "w3"]      # the healthy repo finished its work
    assert h.dispatched.count("a3") == 0                # …and the stubborn one stopped after three


@pytest.mark.asyncio
async def test_the_skip_message_names_the_repository():
    props = [{"id": f"a{i}", "category": "dependencies", "part": "acme-api"} for i in range(5)]
    h = Harness(queue=props, terminal="failed")
    ap = _ap(h, watchdog=2)
    ap.note = h.note
    await ap.run()
    assert any("acme-api" in n and "dependencies" in n for n in h.notes)


class LedgerHarness:
    """A `pick` that re-reads a pool each round, the way the real ledger-backed one does — so an
    item passed over for a busy repository comes back, and one that was worked does not."""

    def __init__(self, ids, dispatch):
        self.pool = list(ids)
        self.done: list[str] = []
        self.delivered: list[str] = []
        self.notes: list[str] = []
        self.states: list[tuple] = []
        self._dispatch = dispatch

    async def pick(self, exclude, skipped_lanes):
        return next(({"id": i, "category": "dependencies", "part": "api"} for i in self.pool
                     if i not in exclude and i not in self.done), None)

    async def dispatch(self, p):
        return await self._dispatch(p)

    async def wait_terminal(self, p):
        return "delivered"

    async def deliver(self, p):
        self.done.append(p["id"])
        self.delivered.append(p["id"])

    async def refill(self):
        return 0

    async def on_state(self, state, error=""):
        self.states.append((state, error))

    async def note(self, msg):
        self.notes.append(msg)


@pytest.mark.asyncio
async def test_a_busy_repository_is_retried_not_abandoned():
    """"Another fix is using this repository right now" is transient by definition. Putting it in
    `_skip` — which is permanent for the shift — meant one long-running fix abandoned every
    remaining item in its repository. Observed live: a fix ran past the watchdog and the rest of
    the board was skipped behind it."""
    calls = {"n": 0}

    async def busy_once(p):
        calls["n"] += 1
        if calls["n"] == 1:
            return {"ok": False, "status": "busy", "error": "another fix is using this repository"}
        return {"ok": True, "status": "in_progress"}

    h = LedgerHarness(["p0", "p1", "p2"], busy_once)
    ap = Autopilot(pick=h.pick, dispatch=h.dispatch, wait_terminal=h.wait_terminal,
                   deliver=h.deliver, refill=h.refill, on_state=h.on_state, note=h.note,
                   busy_retry_seconds=0)
    end = await ap.run()

    assert end == "idle"
    assert "p0" not in ap._skip, "a busy repository is not a permanent skip"
    assert sorted(h.delivered) == ["p0", "p1", "p2"], "every item was worked once it freed up"
