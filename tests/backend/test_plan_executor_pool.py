"""The rolling pool: in branch mode the executor runs whatever is ready (plan_ready), up to `width`
at once, each in a copy of its own, starts what becomes ready while others still run, and settles
them — land, judge, retry, outcome — one at a time, in the order they FINISH. Pure: a fake
LeafBranches, no git."""
import asyncio
import time

from glyph.knowledge.blueprint import BlueprintStore, TaskNode
from glyph.agent.plan_executor import execute_plan, LeafRun, LeafLanding, NOT_LANDED, STOPPED


def _store(tmp_path, ids=("a", "b", "c"), after=()):
    """Sibling leaves under one root. `after=()` (the default) writes `after=[]` on each — they may
    all run together; `after=None` leaves it unstated (each waits for the one before it)."""
    s = BlueprintStore(str(tmp_path / "p"))
    s.write_node("s", TaskNode(id="root", title="root", children=list(ids)))
    for i in ids:
        s.write_node("s", TaskNode(id=i, title=i.upper(), parent="root",
                                   after=None if after is None else list(after)))
    return s


def _tree(tmp_path, spec):
    """One root container whose leaves carry `after` (None = unstated); every leaf has an
    acceptance. `spec` is [(id, after)] in tree order."""
    s = BlueprintStore(str(tmp_path / "p"))
    s.write_node("s", TaskNode(id="root", title="root", children=[i for i, _a in spec]))
    for i, after in spec:
        s.write_node("s", TaskNode(id=i, title=i.upper(), parent="root", acceptance=f"{i} works",
                                   after=None if after is None else list(after)))
    return s


class Fake:
    """A LeafBranches that records what happened, in order. `hold[id]` is an Event a leaf's first
    start waits on; `refuse` names leaves whose landing is refused."""

    def __init__(self, store, *, width=3, active=True, refuse=(), hold=None, on_start=None):
        self.store, self._width, self._active = store, width, active
        self.refuse = set(refuse)
        self.hold = hold or {}
        self.on_start = on_start
        self.log: list[str] = []
        self.inflight = 0
        self.max_inflight = 0
        self.dropped: list[str] = []
        self.landed_after_stop = False
        self.stop_flag = False
        self.n = 0

    def active(self):
        return self._active

    def width(self, n):
        return min(n, self._width)

    async def start(self, node, feedback="", *, escalate=False, width=1):
        self.n += 1
        k = self.n                                   # this run's number, whoever starts meanwhile
        self.log.append(f"start {node.id}" + (f"({feedback})" if feedback else ""))
        self.inflight += 1
        self.max_inflight = max(self.max_inflight, self.inflight)
        try:
            await asyncio.sleep(0)                   # a real sub-agent yields: let others start
            if self.on_start is not None:
                await self.on_start(node, feedback)
            ev = self.hold.get(node.id)
            if ev is not None and not feedback:
                await ev.wait()
        finally:
            self.inflight -= 1
        self.log.append(f"finish {node.id}")
        return LeafRun(did=f"d{k}-{node.id}", result=f"built {node.id}",
                       branch=f"glyph/sub/d{k}-{node.id}")

    async def land(self, node, run):
        if self.stop_flag:
            self.landed_after_stop = True
        self.log.append(f"land {node.id}")
        if node.id in self.refuse:
            return LeafLanding("refused", f"Did not land — conflict; the work is on branch {run.branch}")
        return LeafLanding("landed", "Landed on main: 1 commit(s)")

    async def drop(self, run):
        self.dropped.append(run.did)


def _verifier(log, verdict=None, gate=None):
    async def verify_leaf(node, result):
        log.append(f"verify {node.id}")
        if gate is not None and node.id in gate:
            await gate[node.id].wait()
        return (True, "") if verdict is None else verdict(node)
    return verify_leaf


async def _no_run_leaf(node, feedback=""):
    raise AssertionError("run_leaf must not be called in branch mode")


async def _skip(node, fb):
    return "skip"


def _events(log):
    return [e for e in log if not e.startswith("finish")]


async def _execute(store, fake, **kw):
    async with asyncio.timeout(5):
        return await execute_plan(store, "s", _no_run_leaf, _verifier(fake.log), _skip,
                                  lambda *a: None, branches=fake, **kw)


async def test_independent_leaves_overlap(tmp_path):
    s = _store(tmp_path)
    everyone = asyncio.Event()
    count = {"n": 0}

    async def on_start(node, fb):
        count["n"] += 1
        if count["n"] == 3:
            everyone.set()
        async with asyncio.timeout(3):
            await everyone.wait()                    # opens only when all three are in

    fk = Fake(s, on_start=on_start)
    res = await execute_plan(s, "s", _no_run_leaf, _verifier(fk.log), _skip, lambda *a: None,
                             branches=fk)
    assert fk.max_inflight == 3
    assert sorted(res["done"]) == ["a", "b", "c"] and res["complete"] is True   # finishing order


async def test_they_land_and_are_judged_in_the_order_they_finish(tmp_path):
    s = _store(tmp_path)
    hold = {k: asyncio.Event() for k in "abc"}

    async def on_start(node, fb):
        if node.id == "c":                           # c finishes first, then b, then a
            hold["c"].set()

            async def later():
                await asyncio.sleep(0.03)
                hold["b"].set()
                await asyncio.sleep(0.03)
                hold["a"].set()
            asyncio.get_running_loop().create_task(later())

    fk = Fake(s, hold=hold, on_start=on_start)
    await execute_plan(s, "s", _no_run_leaf, _verifier(fk.log), _skip, lambda *a: None, branches=fk)
    finishes = [e for e in fk.log if e.startswith("finish")]
    assert finishes == ["finish c", "finish b", "finish a"]
    settle = [e for e in fk.log if e.startswith(("land", "verify"))]
    assert settle == ["land c", "verify c", "land b", "verify b", "land a", "verify a"]


async def test_the_next_landing_waits_for_the_previous_verdict(tmp_path):
    s = _store(tmp_path)
    gate = {"a": asyncio.Event()}
    fk = Fake(s)
    task = asyncio.create_task(execute_plan(s, "s", _no_run_leaf, _verifier(fk.log, gate=gate), _skip,
                                            lambda *a: None, branches=fk))
    async with asyncio.timeout(3):
        while "verify a" not in fk.log:
            await asyncio.sleep(0.01)
    await asyncio.sleep(0.1)
    assert "land b" not in fk.log                    # b finished long ago, but a is not judged yet
    gate["a"].set()
    async with asyncio.timeout(3):
        await task
    assert "land b" in fk.log


async def test_a_refused_landing_blocks_that_leaf_names_the_branch_and_the_rest_carry_on(tmp_path):
    s = _store(tmp_path)
    fk = Fake(s, refuse={"b"})
    asked = []

    async def on_blocked(node, fb):
        asked.append((node.id, fb))
        return "skip"

    res = await execute_plan(s, "s", _no_run_leaf, _verifier(fk.log), on_blocked, lambda *a: None,
                             branches=fk)
    assert len(asked) == 1 and asked[0][0] == "b"
    assert asked[0][1].startswith(NOT_LANDED) and "glyph/sub/" in asked[0][1]
    assert "verify b" not in fk.log                  # not judged
    assert [e for e in fk.log if e.startswith("start b")] == ["start b"]   # not retried
    assert res["done"] == ["a", "c"] and res["blocked"] == ["b"]
    assert s.get_node("s", "b").status == "blocked"


async def test_a_refused_leaf_is_never_rescued_by_machine_check(tmp_path):
    s = _store(tmp_path)
    fk = Fake(s, refuse={"a"})
    called = []

    async def machine_check(node):
        called.append(node.id)
        return True

    await execute_plan(s, "s", _no_run_leaf, _verifier(fk.log), _skip, lambda *a: None,
                       machine_check=machine_check, branches=fk)
    assert "a" not in called
    assert s.get_node("s", "a").status == "blocked"


async def test_a_retry_that_is_refused_ends_the_attempt_not_landed(tmp_path):
    s = _store(tmp_path, ids=("a",))

    class Fk(Fake):
        async def land(self, node, run):
            self.log.append(f"land {node.id}")
            if self.n >= 2:
                return LeafLanding("refused", f"Did not land; the work is on branch {run.branch}")
            return LeafLanding("landed", "ok")

    fk = Fk(s)
    asked = []

    async def on_blocked(node, fb):
        asked.append(fb)
        return "skip"

    await execute_plan(s, "s", _no_run_leaf, _verifier(fk.log, verdict=lambda n: (False, "fix it")),
                       on_blocked, lambda *a: None, max_retries=2, branches=fk)
    assert _events(fk.log) == ["start a", "land a", "verify a", "start a(fix it)", "land a"]
    assert asked and asked[0].startswith(NOT_LANDED)


async def test_a_retry_starts_a_new_branch_and_lands_before_it_is_judged(tmp_path):
    s = _store(tmp_path, ids=("a",))
    fk = Fake(s)
    verdicts = iter([(False, "again"), (True, "")])
    await execute_plan(s, "s", _no_run_leaf, _verifier(fk.log, verdict=lambda n: next(verdicts)),
                       _skip, lambda *a: None, branches=fk)
    assert _events(fk.log) == ["start a", "land a", "verify a", "start a(again)", "land a", "verify a"]
    assert s.get_node("s", "a").status == "done"
    assert s.get_node("s", "a").delegation_id == "d2-a"          # the retry's run is on record


async def test_width_bounds_how_many_run_at_once(tmp_path):
    s = _store(tmp_path, ids=("a", "b", "c", "d"))

    async def on_start(node, fb):
        await asyncio.sleep(0.05)

    fk = Fake(s, width=2, on_start=on_start)
    res = await execute_plan(s, "s", _no_run_leaf, _verifier(fk.log), _skip, lambda *a: None,
                             branches=fk)
    assert fk.max_inflight == 2
    assert res["done"] == ["a", "b", "c", "d"]


async def test_stop_mid_pool_lands_nothing_more_and_every_unsettled_leaf_is_todo(tmp_path):
    s = _store(tmp_path)
    hold = {"a": asyncio.Event()}                    # a hangs; b and c finish after the Stop
    go = asyncio.Event()

    async def on_start(node, fb):
        if node.id in ("b", "c"):
            await go.wait()

    fk = Fake(s, hold=hold, on_start=on_start)
    stop = {"on": False}

    async def watcher():
        while fk.log.count("start b") + fk.log.count("start c") < 2:
            await asyncio.sleep(0.01)
        stop["on"] = True
        fk.stop_flag = True
        go.set()                                     # b and c finish now, with the Stop on

    w = asyncio.create_task(watcher())
    async with asyncio.timeout(5):
        res = await execute_plan(s, "s", _no_run_leaf, _verifier(fk.log), _skip, lambda *a: None,
                                 should_stop=lambda: stop["on"], branches=fk)
    await w
    assert res["stopped"] is True
    assert not fk.landed_after_stop and not any(e.startswith("land") for e in fk.log)
    assert sorted(fk.dropped) == sorted(["d2-b", "d3-c"])   # finished, never landed
    for i in "abc":
        assert s.get_node("s", i).status == "todo"
    assert s.get_node("s", "root").status != "done"


async def test_stop_while_a_leaf_hangs_returns_promptly(tmp_path):
    s = _store(tmp_path, ids=("a", "b"))
    forever = asyncio.Event()
    cancelled = []

    async def on_start(node, fb):
        try:
            await forever.wait()
        except asyncio.CancelledError:
            cancelled.append(node.id)
            raise

    fk = Fake(s, on_start=on_start)
    stop = {"on": False}

    async def later():
        await asyncio.sleep(0.2)
        stop["on"] = True

    asyncio.create_task(later())
    t0 = time.monotonic()
    res = await execute_plan(s, "s", _no_run_leaf, _verifier(fk.log), _skip, lambda *a: None,
                             should_stop=lambda: stop["on"], branches=fk)
    assert time.monotonic() - t0 < 2
    assert res["stopped"] is True
    assert sorted(cancelled) == ["a", "b"]
    assert s.get_node("s", "a").status == "todo" and s.get_node("s", "b").status == "todo"


async def test_pause_mid_pool_starts_no_new_leaf_and_settles_the_running_ones(tmp_path):
    s = _store(tmp_path)
    armed = {"on": False}

    async def on_start(node, fb):
        if node.id == "b":
            armed["on"] = True                       # pause requested while two leaves run
        await asyncio.sleep(0.05)

    fk = Fake(s, width=2, on_start=on_start)
    res = await execute_plan(s, "s", _no_run_leaf, _verifier(fk.log), _skip, lambda *a: None,
                             should_pause=lambda: armed["on"], branches=fk)
    starts = [e for e in fk.log if e.startswith("start")]
    assert starts == ["start a", "start b"]
    assert res["paused"] is True
    assert res["done"] == ["a", "b"]
    assert s.get_node("s", "c").status == "todo"


async def test_a_halt_behaves_like_a_pause_for_the_rest_of_the_pool(tmp_path):
    s = _store(tmp_path)
    hold = {"b": asyncio.Event()}
    asked = []

    async def coordinate(node, outcome, detail):
        asked.append(node.id)
        return node.id == "a"                        # the coordinator halts after a

    # Width 2: a and b run (b held); a finishes and the lead halts on it; c, waiting for a place,
    # never starts. (No leaf starts while one is judged, so b must already be running.)
    fk = Fake(s, width=2, hold=hold)

    async def release():
        while not asked:
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)
        hold["b"].set()

    r = asyncio.create_task(release())
    res = await execute_plan(s, "s", _no_run_leaf, _verifier(fk.log), _skip, lambda *a: None,
                             coordinate=coordinate, branches=fk)
    await r
    assert [e for e in fk.log if e.startswith("start")] == ["start a", "start b"]  # c never started
    assert res["halted"] is True
    assert res["done"] == ["a", "b"]                 # b was running: it settled
    assert asked == ["a"]                            # not asked again in this pool
    assert s.get_node("s", "c").status == "todo"


async def test_the_parent_rolls_up_only_when_every_child_is_judged_done(tmp_path):
    s = _store(tmp_path)
    seen = []

    async def verify_leaf(node, result):
        seen.append((node.id, s.get_node("s", "root").status))
        return True, ""

    fk = Fake(s)
    await execute_plan(s, "s", _no_run_leaf, verify_leaf, _skip, lambda *a: None, branches=fk)
    assert seen == [("a", "todo"), ("b", "todo"), ("c", "todo")]
    assert s.get_node("s", "root").status == "done"


async def test_a_leaf_that_grew_children_in_the_pool_goes_back_to_todo(tmp_path):
    s = _store(tmp_path, ids=("a", "b"))

    async def on_start(node, fb):
        if node.id == "a" and not fb:
            s.decompose("s", "a", [TaskNode(id="a1", title="A1")])

    fk = Fake(s, width=2, on_start=on_start)
    emits = []
    res = await execute_plan(s, "s", _no_run_leaf, _verifier(fk.log), _skip,
                             lambda nid, st: emits.append((nid, st)), branches=fk)
    assert ("a", "todo") in emits
    assert s.get_node("s", "a1").status == "done"   # its child ran afterwards
    assert "b" in res["done"] and "a1" in res["done"]
    assert s.get_node("s", "a").status == "done"    # rolled up only once a1 was done


async def test_a_message_is_answered_between_settles(tmp_path):
    s = _store(tmp_path)
    fk = Fake(s)

    async def on_message():
        fk.log.append("message")

    await execute_plan(s, "s", _no_run_leaf, _verifier(fk.log), _skip, lambda *a: None,
                       on_message=on_message, branches=fk)
    settle = [e for e in fk.log if e.startswith(("verify", "message"))]
    assert settle[:6] == ["message", "verify a", "message", "verify b", "message", "verify c"]


async def test_inactive_branches_is_exactly_today(tmp_path):
    async def run(branches):
        s = _store(tmp_path / ("x" if branches is None else "y"))
        log = []

        async def run_leaf(node, feedback=""):
            log.append(f"run {node.id}")
            return f"del-{node.id}", "built"

        emits = []
        res = await execute_plan(s, "s", run_leaf, _verifier(log), _skip,
                                 lambda nid, st: emits.append((nid, st)), branches=branches)
        return log, emits, res

    seq = await run(None)
    fk_store = _store(tmp_path / "z")
    off = await run(Fake(fk_store, active=False))
    assert seq == off


async def test_a_pool_of_one_in_branch_mode_still_lands_before_it_is_judged(tmp_path):
    s = _store(tmp_path, ids=("a",))
    fk = Fake(s)
    res = await execute_plan(s, "s", _no_run_leaf, _verifier(fk.log), _skip, lambda *a: None,
                             branches=fk)
    assert _events(fk.log) == ["start a", "land a", "verify a"]
    assert res["done"] == ["a"]


async def test_a_stop_seen_at_the_landing_is_a_stop(tmp_path):
    s = _store(tmp_path, ids=("a", "b"))

    class Fk(Fake):
        async def land(self, node, run):
            self.log.append(f"land {node.id}")
            return LeafLanding("stopped", "stopped before landing")

    fk = Fk(s)
    res = await execute_plan(s, "s", _no_run_leaf, _verifier(fk.log), _skip, lambda *a: None,
                             branches=fk)
    assert res["stopped"] is True
    assert _events(fk.log).count("land a") == 1 and "land b" not in fk.log
    assert "verify a" not in fk.log
    assert s.get_node("s", "a").status == "todo" and s.get_node("s", "b").status == "todo"
    assert "d2-b" in fk.dropped


async def test_a_start_that_raises_cleans_up_the_pool_and_raises(tmp_path):
    s = _store(tmp_path, ids=("a", "b"))
    forever = asyncio.Event()

    async def on_start(node, fb):
        if node.id == "a":
            await asyncio.sleep(0.01)
            raise RuntimeError("boom")
        await forever.wait()

    fk = Fake(s, on_start=on_start)
    try:
        await execute_plan(s, "s", _no_run_leaf, _verifier(fk.log), _skip, lambda *a: None,
                           branches=fk)
    except RuntimeError:
        pass
    else:
        raise AssertionError("the crash must reach the caller, as run_leaf's does")
    assert s.get_node("s", "b").status == "todo"
    assert s.get_node("s", "a").status == "todo"


async def test_the_runs_statuses_are_written_to_the_task_files(tmp_path):
    s = _store(tmp_path, ids=("a", "b"))
    fk = Fake(s)
    await execute_plan(s, "s", _no_run_leaf, _verifier(fk.log), _skip, lambda *a: None, branches=fk)
    assert s.get_node("s", "a").delegation_id == "d1-a"
    assert s.get_node("s", "b").delegation_id == "d2-b"
    assert STOPPED not in (s.get_node("s", "a").result or "")


async def test_a_refused_landing_says_did_not_land_once(tmp_path):
    s = _store(tmp_path, ids=("a",))
    fk = Fake(s, refuse={"a"})
    asked = []

    async def on_blocked(node, fb):
        asked.append(fb)
        return "skip"

    await execute_plan(s, "s", _no_run_leaf, _verifier(fk.log), on_blocked, lambda *a: None,
                       branches=fk)
    assert asked[0].lower().count("did not land") == 1, asked[0]
    assert asked[0] == f"{NOT_LANDED} — conflict; the work is on branch glyph/sub/d1-a"


async def test_a_second_cancel_while_the_pool_is_abandoned_still_drops_and_resets(tmp_path):
    """The run's task is cancelled mid-pool (not a Stop): the pool is abandoned — and a second
    cancel landing while a finished run is being dropped must not cut that short."""
    s = _store(tmp_path, ids=("a", "b", "c"))
    forever = asyncio.Event()
    dropping, release = asyncio.Event(), asyncio.Event()

    class Fk(Fake):
        async def drop(self, run):
            dropping.set()
            await release.wait()
            self.dropped.append(run.did)

    async def on_start(node, fb):
        if node.id == "b":
            await forever.wait()                     # b never finishes
        if node.id == "c":
            while "verify a" not in fk.log:          # c finishes while a is being judged …
                await asyncio.sleep(0.01)

    fk = Fk(s, on_start=on_start)
    judging = asyncio.Event()                        # … which never ends: c waits in line to land
    task = asyncio.create_task(execute_plan(s, "s", _no_run_leaf,
                                            _verifier(fk.log, gate={"a": judging}), _skip,
                                            lambda *a: None, branches=fk))
    async with asyncio.timeout(3):
        while "finish c" not in fk.log:
            await asyncio.sleep(0.01)
    task.cancel()                                    # the run is cancelled …
    async with asyncio.timeout(3):
        await dropping.wait()
    task.cancel()                                    # … and cancelled again while it cleans up
    await asyncio.sleep(0.05)
    release.set()
    try:
        async with asyncio.timeout(3):
            await task
    except asyncio.CancelledError:
        pass
    assert fk.dropped == ["d3-c"]
    assert "land c" not in fk.log
    for i in "abc":
        assert s.get_node("s", i).status == "todo"


# ── the rolling pool ─────────────────────────────────────────────────────────────────────────────

async def test_settles_in_finishing_order(tmp_path):
    # a and b run together; b finishes first → b lands first
    store = _tree(tmp_path, [("a", []), ("b", [])])
    hold = {"a": asyncio.Event()}
    fake = Fake(store, width=2, hold=hold)

    async def release_a_after_b_landed():
        while "land b" not in fake.log:
            await asyncio.sleep(0.01)
        hold["a"].set()
    helper = asyncio.create_task(release_a_after_b_landed())
    try:
        await _execute(store, fake)
    finally:
        helper.cancel()
    assert fake.log.index("land b") < fake.log.index("land a")


async def test_a_leaf_that_becomes_ready_starts_while_others_run(tmp_path):
    # a, b independent; c after a. c must start while b is still running.
    store = _tree(tmp_path, [("a", []), ("b", []), ("c", ["a"])])
    hold = {"b": asyncio.Event()}
    fake = Fake(store, width=3, hold=hold)

    async def release_b_after_c_started():
        while "start c" not in fake.log:
            await asyncio.sleep(0.01)
        hold["b"].set()
    helper = asyncio.create_task(release_b_after_c_started())
    try:
        await _execute(store, fake)
    finally:
        helper.cancel()
    assert fake.log.index("start c") < fake.log.index("finish b")


async def test_width_is_never_exceeded(tmp_path):
    store = _tree(tmp_path, [(i, []) for i in "abcde"])
    fake = Fake(store, width=2)
    await _execute(store, fake)
    assert fake.max_inflight == 2


async def test_unstated_after_runs_one_at_a_time_in_the_pool(tmp_path):
    store = _tree(tmp_path, [("a", None), ("b", None), ("c", None)])
    fake = Fake(store, width=3)
    await _execute(store, fake)
    assert fake.max_inflight == 1
    assert [e for e in fake.log if e.startswith("start")] == ["start a", "start b", "start c"]


async def test_a_wait_on_a_blocked_task_ends_the_walk_naming_it(tmp_path):
    store = _tree(tmp_path, [("a", []), ("b", ["a"])])
    fake = Fake(store, width=2, refuse={"a"})     # a's landing is refused → a ends blocked
    summary = await _execute(store, fake)
    assert summary["waiting"] == {"b": ["a"]}
    assert store.get_node("s", "b").status == "todo"


async def test_a_walk_that_finishes_waits_on_nothing(tmp_path):
    store = _tree(tmp_path, [("a", []), ("b", ["a"])])
    summary = await _execute(store, Fake(store, width=2))
    assert summary["complete"] is True and summary["waiting"] == {}


async def test_a_fix_task_runs_alone(tmp_path):
    # m → (a, fix[fix_for=m]) plus an independent z: fix never starts while z or a runs
    s = BlueprintStore(str(tmp_path / "p"))
    s.write_node("s", TaskNode(id="root", title="root", children=["m", "z"]))
    s.write_node("s", TaskNode(id="m", title="M", parent="root", children=["a", "fix"]))
    s.write_node("s", TaskNode(id="a", title="A", parent="m", acceptance="a works", after=[]))
    s.write_node("s", TaskNode(id="fix", title="FIX", parent="m", acceptance="m works", after=[],
                               fix_for="m"))
    s.write_node("s", TaskNode(id="z", title="Z", parent="root", acceptance="z works", after=[]))
    hold = {"z": asyncio.Event()}
    fake = Fake(s, width=3, hold=hold)

    async def release_z_after_a_settled():
        while "verify a" not in fake.log:
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.6)                     # the pool polls every 0.25 s meanwhile
        hold["z"].set()
    helper = asyncio.create_task(release_z_after_a_settled())
    try:
        res = await _execute(s, fake)
    finally:
        helper.cancel()
    assert fake.log.index("start fix") > fake.log.index("finish z")
    assert fake.log.index("start fix") > fake.log.index("finish a")
    assert res["complete"] is True


async def test_nothing_starts_beside_a_fix_task(tmp_path):
    s = BlueprintStore(str(tmp_path / "p"))
    s.write_node("s", TaskNode(id="root", title="root", children=["m", "y"]))
    s.write_node("s", TaskNode(id="m", title="M", parent="root", children=["a", "fix"]))
    s.write_node("s", TaskNode(id="a", title="A", parent="m", acceptance="a works", after=[]))
    s.write_node("s", TaskNode(id="fix", title="FIX", parent="m", acceptance="m works", after=[],
                               fix_for="m"))
    s.write_node("s", TaskNode(id="y", title="Y", parent="root", acceptance="y works", after=["a"]))
    hold = {"fix": asyncio.Event()}
    fake = Fake(s, width=3, hold=hold)

    async def release_fix_later():
        while "start fix" not in fake.log:
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.6)
        hold["fix"].set()
    helper = asyncio.create_task(release_fix_later())
    try:
        await _execute(s, fake)
    finally:
        helper.cancel()
    assert fake.log.index("start y") > fake.log.index("finish fix")


async def test_a_leaf_that_splits_itself_while_running_does_not_start_its_children_beside_it(tmp_path):
    # a writes children under itself while it runs: they carry its work once a is settled, and must
    # not start in a copy of their own while a's sub-agent is still working on the same thing.
    store = _tree(tmp_path, [("a", []), ("b", [])])
    hold = {"a": asyncio.Event()}

    async def on_start(node, fb):
        if node.id == "a" and not fb:
            store.decompose("s", "a", [TaskNode(id="a1", title="A1", after=[])])

    fake = Fake(store, width=3, hold=hold, on_start=on_start)

    async def release_a_later():
        while "finish b" not in fake.log:
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.6)                     # the pool polls every 0.25 s meanwhile
        hold["a"].set()
    helper = asyncio.create_task(release_a_later())
    try:
        res = await _execute(store, fake)
    finally:
        helper.cancel()
    assert fake.log.index("start a1") > fake.log.index("land a")
    assert res["complete"] is True


async def test_no_leaf_starts_while_one_is_being_judged(tmp_path):
    # Width 1: a finishes and is judged. b is ready and a place is free — but the judge is a model
    # call too, so b starts only once a's verdict is in.
    store = _tree(tmp_path, [("a", []), ("b", [])])
    fake = Fake(store, width=1)
    judging = asyncio.Event()

    async def release_judge_later():
        while "verify a" not in fake.log:
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.3)
        fake.log.append("verdict a")
        judging.set()
    helper = asyncio.create_task(release_judge_later())
    try:
        async with asyncio.timeout(5):
            await execute_plan(store, "s", _no_run_leaf, _verifier(fake.log, gate={"a": judging}),
                               _skip, lambda *a: None, branches=fake)
    finally:
        helper.cancel()
    assert fake.log.index("start b") > fake.log.index("verdict a")


async def test_an_unreadable_tree_is_an_error_not_nothing_ready(tmp_path):
    """The sequential walk used to ask `next_leaf`, which raised on a tree it could not read. Its
    ready set swallowed that as "nothing is ready": the walk ended quietly, as if every task
    waited. A failure must not read as a clean end."""
    import pytest

    class Unreadable(BlueprintStore):
        def is_complete(self, slug):
            return False

        def list_nodes(self, slug):
            raise OSError("the task files cannot be read")

    s = Unreadable(str(tmp_path / "p"))

    async def run_leaf(node, feedback=""):
        raise AssertionError("nothing may run")

    with pytest.raises(OSError, match="cannot be read"):
        async with asyncio.timeout(5):
            await execute_plan(s, "s", run_leaf, _verifier([]), _skip, lambda *a: None)


async def test_a_leaf_cancelled_before_its_launch_never_starts(tmp_path):
    # Width 1: a runs; b and c wait for a place. Settling a, the coordinator cancels c, which was
    # todo when the pool last looked. When a place comes it must not start.
    s = _store(tmp_path)
    hold = {"b": asyncio.Event()}

    async def coordinate(node, outcome, detail):
        if node.id == "a":
            s.set_status("s", "c", "cancelled")
            hold["b"].set()
        return False

    fk = Fake(s, width=1, hold=hold)
    res = await execute_plan(s, "s", _no_run_leaf, _verifier(fk.log), _skip, lambda *a: None,
                             coordinate=coordinate, branches=fk)
    assert [e for e in fk.log if e.startswith("start")] == ["start a", "start b"]
    assert s.get_node("s", "c").status == "cancelled"
    assert res["done"] == ["a", "b"] and res["complete"] is True


async def test_a_message_turn_that_stops_the_plan_at_a_settle_holds_the_rest_of_the_pool(tmp_path):
    # The coordinator, answering the person at a settle, stopped the plan: like its halt at a settle,
    # the leaves already running finish and settle, and nothing new starts.
    s = _store(tmp_path)
    hold = {"b": asyncio.Event()}
    fk = Fake(s, width=2, hold=hold)
    calls = {"n": 0}

    async def on_message():
        calls["n"] += 1
        if calls["n"] == 2:                          # the settle of a
            hold["b"].set()
            return True
        return False

    res = await execute_plan(s, "s", _no_run_leaf, _verifier(fk.log), _skip, lambda *a: None,
                             on_message=on_message, branches=fk)
    assert [e for e in fk.log if e.startswith("start")] == ["start a", "start b"]  # c never started
    assert res["halted"] is True
    assert res["done"] == ["a", "b"]
    assert s.get_node("s", "c").status == "todo"


async def test_a_halt_at_a_settle_wins_over_an_earlier_pause(tmp_path):
    # A pause asked for first, then the coordinator stops the plan at the next settle: the walk ends
    # halted, so its reason is said — as the sequential walk does.
    s = _store(tmp_path)
    hold = {"b": asyncio.Event()}
    fk = Fake(s, width=2, hold=hold)
    pause = {"on": False}
    calls = {"n": 0}

    async def on_message():
        calls["n"] += 1
        if calls["n"] == 2:                          # the settle of a: b is running, c is ready
            pause["on"] = True
            hold["b"].set()
        if calls["n"] == 3:                          # the settle of b
            return True
        return False

    res = await execute_plan(s, "s", _no_run_leaf, _verifier(fk.log), _skip, lambda *a: None,
                             on_message=on_message, branches=fk, should_pause=lambda: pause["on"])
    assert res["halted"] is True and res["paused"] is False
