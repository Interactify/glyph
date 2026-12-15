from glyph.agent.phase_stops import at_phase_boundary, phase_of, phase_report
from glyph.knowledge.blueprint import TaskNode
from glyph.knowledge.requirements import Ledger, Requirement


def _tree(a_done=2, b_done=0):
    a_kids = [TaskNode(id=f"01{c}", title=f"A{c}", parent="01-a",
                       status="done" if i < a_done else "todo", covers=["R1"] if c == "a" else [],
                       result_files=["docs/shot.png", "src/x.ts"] if c == "a" else [])
              for i, c in enumerate("ab")]
    b_kids = [TaskNode(id=f"02{c}", title=f"B{c}", parent="02-b",
                       status="done" if i < b_done else "todo") for i, c in enumerate("ab")]
    return [TaskNode(id="01-a", title="Phase A", children=[k.id for k in a_kids]), *a_kids,
            TaskNode(id="02-b", title="Phase B", children=[k.id for k in b_kids]), *b_kids]


def test_phase_of_walks_to_the_root():
    assert phase_of(_tree(), "02a") == "02-b"


def test_boundary_when_the_next_leaf_opens_another_phase():
    # the signature is (nodes, the leaf that just finished, the next leaf): the boundary is those
    # two leaves' phases differing, never inferred from where done leaves happen to sit
    assert at_phase_boundary(_tree(), "01b", "02a") == "01-a"


def test_no_boundary_mid_phase_or_at_run_start():
    assert at_phase_boundary(_tree(a_done=1), "01a", "01b") is None
    assert at_phase_boundary(_tree(), None, "02a") is None                 # just resumed
    assert at_phase_boundary(_tree(b_done=1), "02a", "02b") is None


def test_report_lists_tasks_requirements_screenshots_and_next():
    led = Ledger(requirements=[Requirement(id="R1", area="a", text="Plays sounds", kind="feature",
                                           source="message", quote="høre lyde")])
    text = phase_report(_tree(), "01-a", "02-b", led)
    assert "Phase A" in text and "Aa" in text and "Ab" in text
    assert "R1" in text and "høre lyde" in text
    assert "docs/shot.png" in text and "src/x.ts" not in text
    assert "Phase B" in text and "Ba" in text


async def test_the_executor_stops_between_phases_and_finishes_when_stops_are_off(tmp_path):
    from glyph.agent.plan_executor import execute_plan
    from glyph.agent.phase_stops import make_should_pause
    from glyph.knowledge.blueprint import BlueprintStore
    from glyph.knowledge.requirements import Ledger

    async def _run(*a, **k):
        return "ok"

    async def _verify(node, result):
        return True, ""

    for stops, expect_paused in ((True, True), (False, False)):
        bp = BlueprintStore(str(tmp_path / f"s{int(stops)}"))
        for n in _tree(a_done=0):
            bp.write_node("s1", n)
        pred, state = make_should_pause(bp, "s1", Ledger(phase_stops=stops), lambda: False)
        summary = await execute_plan(bp, "s1", _run, _verify, lambda *a, **k: None,
                                     lambda *a, **k: None, should_pause=pred)
        nodes = {n.id: n.status for n in bp.list_nodes("s1")}
        assert bool(summary.get("paused")) is expect_paused
        if expect_paused:
            assert state["finished"] == "01-a" and state["next"] == "02-b"
            assert nodes["01a"] == nodes["01b"] == "done" and nodes["02a"] == "todo"
        else:
            assert all(v == "done" for k, v in nodes.items() if k[0] == "0" and len(k) == 3)


# ---------------------------------------------------------------------------
# The boundary is no longer INFERRED from "the id-last root with any done leaf"
# — a done leaf anywhere later (a fix task, a hand-marked task) titled the
# report with the wrong phase. The predicate remembers the leaf that was
# executing and compares its phase with the next leaf's.
# ---------------------------------------------------------------------------

def _three_phases(c_done=False):
    def kids(root, n=2, done=0):
        return [TaskNode(id=f"{root[:2]}{c}", title=f"{root}-{c}", parent=root,
                         status="done" if i < done else "todo")
                for i, c in enumerate("ab"[:n])]
    a = kids("01-a", done=2)
    b = kids("02-b", done=0)
    c = kids("03-c", done=1 if c_done else 0)
    return [TaskNode(id="01-a", title="Phase A", children=[k.id for k in a]), *a,
            TaskNode(id="02-b", title="Phase B", children=[k.id for k in b]), *b,
            TaskNode(id="03-c", title="Phase C", children=[k.id for k in c]), *c]


def test_the_boundary_is_the_leaf_that_just_finished():
    nodes = _three_phases()
    assert at_phase_boundary(nodes, "01b", "02a") == "01-a"
    assert at_phase_boundary(nodes, "01a", "01b") is None          # mid-phase
    assert at_phase_boundary(nodes, None, "02a") is None           # first ask of a resumed run


def test_a_done_leaf_in_a_later_phase_does_not_title_the_report():
    # 03-c has a done leaf (a fix task, or one marked by hand) while the run crosses 01 → 02
    nodes = _three_phases(c_done=True)
    assert at_phase_boundary(nodes, "01b", "02a") == "01-a"


async def test_the_predicate_names_the_phase_that_actually_finished(tmp_path):
    from glyph.agent.phase_stops import make_should_pause
    from glyph.knowledge.blueprint import BlueprintStore
    from glyph.agent.plan_executor import execute_plan

    async def _run(*a, **k):
        return "ok"

    async def _verify(node, result):
        return True, ""

    bp = BlueprintStore(str(tmp_path / "three"))
    for n in _three_phases(c_done=True):
        bp.write_node("s1", n)
    # phase 01 is already done, 03 has a done leaf; the run starts at 02a
    pred, state = make_should_pause(bp, "s1", Ledger(phase_stops=True), lambda: False)
    summary = await execute_plan(bp, "s1", _run, _verify, lambda *a, **k: None,
                                 lambda *a, **k: None, should_pause=pred)
    assert summary.get("paused") is True
    assert state["finished"] == "02-b" and state["next"] == "03-c"



async def test_the_pause_is_judged_against_the_leaf_that_will_really_run(tmp_path):
    # 02a waits for 03a (stated), so after 01a the leaf that runs is 03a — next_leaf would name
    # 02a. The stop after phase 01 must announce phase 03 as next, and once 03a has run, finishing
    # phase 03 before 02a is a boundary of its own.
    from glyph.agent.phase_stops import make_should_pause
    from glyph.knowledge.blueprint import BlueprintStore

    bp = BlueprintStore(str(tmp_path / "ready"))
    nodes = [TaskNode(id="01-a", title="Phase A", children=["01a"]),
             TaskNode(id="01a", title="Aa", parent="01-a", after=[]),
             TaskNode(id="02-b", title="Phase B", children=["02a"]),
             TaskNode(id="02a", title="Ba", parent="02-b", after=["03a"]),
             TaskNode(id="03-c", title="Phase C", children=["03a"]),
             TaskNode(id="03a", title="Ca", parent="03-c", after=["01a"])]
    for n in nodes:
        bp.write_node("s1", n)
    pred, state = make_should_pause(bp, "s1", Ledger(phase_stops=True), lambda: False)
    assert pred() is False                                # first ask: 01a is next, nothing finished
    bp.set_status("s1", "01a", "done")
    assert bp.next_leaf("s1").id == "02a"                 # what the predicate used to ask
    assert pred() is True                                 # 01a → 03a: phase 01 finished …
    assert state["finished"] == "01-a" and state["next"] == "03-c"   # … and 03 comes next
    bp.set_status("s1", "03a", "done")
    assert pred() is True                                 # 03a → 02a: phase 03 finished
    assert state["finished"] == "03-c" and state["next"] == "02-b"


# ---------------------------------------------------------------------------
# Final review: phase stops hold in the rolling pool. While they are armed, no leaf of a later
# top-level phase starts while a leaf of an earlier one is unfinished; within a phase, leaves still
# run side by side; the report names the phase that really finished.
# ---------------------------------------------------------------------------

def _phase_tree(tmp_path, spec):
    """spec: [(phase id, title, [leaf ids])]; every leaf says it waits for nothing."""
    from glyph.knowledge.blueprint import BlueprintStore
    s = BlueprintStore(str(tmp_path / "pool"))
    for pid, title, kids in spec:
        s.write_node("s", TaskNode(id=pid, title=title, children=list(kids)))
        for k in kids:
            s.write_node("s", TaskNode(id=k, title=k, parent=pid, after=[]))
    return s


async def _pool_run(s, hold, width=2):
    import asyncio
    from glyph.agent.phase_stops import make_should_pause
    from glyph.agent.plan_executor import execute_plan
    from tests.backend.test_plan_executor_pool import Fake, _verifier, _no_run_leaf, _skip
    fk = Fake(s, width=width, hold=hold)
    ledger = Ledger(phase_stops=True)
    pred, state = make_should_pause(s, "s", ledger, lambda: False)
    async with asyncio.timeout(5):
        res = await execute_plan(s, "s", _no_run_leaf, _verifier(fk.log), _skip, lambda *a: None,
                                 branches=fk, should_pause=pred,
                                 hold_phases=lambda: ledger.phase_stops)
    return fk, res, state, ledger


async def test_a_later_phase_does_not_start_beside_an_unfinished_earlier_one(tmp_path):
    import asyncio
    s = _phase_tree(tmp_path, [("01", "P1", ["01a", "01b"]), ("02", "P2", ["02a"])])
    hold = {"01b": asyncio.Event()}

    async def release():
        await asyncio.sleep(0.5)
        hold["01b"].set()
    asyncio.create_task(release())
    fk, res, state, ledger = await _pool_run(s, hold)

    assert "start 02a" not in fk.log, fk.log                       # never beside phase 01
    assert fk.max_inflight == 2                                     # 01a and 01b side by side
    assert res["paused"] is True
    assert state == {"finished": "01", "next": "02"}, state
    nodes = {n.id: n.status for n in s.list_nodes("s")}
    assert nodes["01a"] == nodes["01b"] == "done" and nodes["02a"] == "todo"
    text = phase_report(s.list_nodes("s"), state["finished"], state["next"], ledger)
    assert "Phase finished: P1" in text and "✓ 01a" in text and "✓ 01b" in text
    assert "Next: P2" in text and "- 02a" in text


async def test_the_stop_waits_for_the_last_leaf_of_its_phase(tmp_path):
    s = _phase_tree(tmp_path, [("01", "P1", ["01a"]), ("02", "P2", ["02a", "02b"])])
    fk, res, state, _ledger = await _pool_run(s, {})

    assert fk.log.index("finish 01a") < len(fk.log)
    assert not [e for e in fk.log if e.startswith("start 02")], fk.log
    assert res["paused"] is True and state == {"finished": "01", "next": "02"}, (res, state)
    nodes = {n.id: n.status for n in s.list_nodes("s")}
    assert nodes["01a"] == "done" and nodes["02a"] == nodes["02b"] == "todo"


def test_no_phase_report_while_the_phase_before_has_an_unfinished_leaf(tmp_path):
    # 01b waits for 02a: 02a runs while phase 01 is unfinished. That is no "Phase finished: 01".
    from glyph.agent.phase_stops import make_should_pause
    from glyph.knowledge.blueprint import BlueprintStore
    bp = BlueprintStore(str(tmp_path / "honest"))
    for n in [TaskNode(id="01", title="P1", children=["01a", "01b"]),
              TaskNode(id="01a", title="01a", parent="01", after=[]),
              TaskNode(id="01b", title="01b", parent="01", after=["02a"]),
              TaskNode(id="02", title="P2", children=["02a"]),
              TaskNode(id="02a", title="02a", parent="02", after=[])]:
        bp.write_node("s1", n)
    pred, state = make_should_pause(bp, "s1", Ledger(phase_stops=True), lambda: False)
    assert pred() is False                                   # 01a next, nothing finished
    bp.set_status("s1", "01a", "done")
    assert pred() is False and "finished" not in state       # 02a next — 01b is not done
    bp.set_status("s1", "02a", "done")
    assert pred() is True and state == {"finished": "02", "next": "01"}


def test_the_leaf_about_to_start_is_the_one_the_pool_names(tmp_path):
    # In the pool a launched leaf is still todo until its task runs: the predicate is told which
    # leaf really starts next, and remembers that one.
    from glyph.agent.phase_stops import make_should_pause
    s = _phase_tree(tmp_path, [("01", "P1", ["01a", "01b"]), ("02", "P2", ["02a"])])
    pred, state = make_should_pause(s, "s", Ledger(phase_stops=True), lambda: False)
    assert pred() is False                                   # 01a next
    assert pred(next_id="01b") is False                      # 01a launched (still todo); 01b next
    s.set_status("s", "01a", "done")
    s.set_status("s", "01b", "done")
    assert pred(next_id="02a") is True and state == {"finished": "01", "next": "02"}
