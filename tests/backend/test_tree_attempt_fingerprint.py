"""Fix round 1 on Task 7: the 3-attempt cap must key on WHICH problems are unresolved, not their
bare category. A planner that clears one uncovered requirement per turn still has SOME
`requirement-uncovered` problem in the set until the very last one clears — a bare set of codes
reads that as "no progress" every single turn. `error_fingerprint`/`advance_tree_attempts`
(glyph.knowledge.plan_review) are the extracted functions the engine itself calls; these tests
exercise them directly so they prove the real increment/reset logic, not a copy of it."""
from glyph.knowledge.blueprint import TaskNode
from glyph.knowledge.plan_review import plan_review, advance_tree_attempts
from glyph.knowledge.requirements import Ledger, Requirement, Area


def _ledger(n=3):
    return Ledger(confirmed=True, areas=[Area(id="a", name="A", status="settled")],
                  requirements=[Requirement(id=f"R{i}", area="a", text=f"requirement {i}",
                                            kind="feature", source="interview")
                                for i in range(1, n + 1)])


def _tree(n, covered):
    """`n` dummy leaf tasks under one stable phase, shape held constant across rounds — only which
    tasks `covers` their requirement changes. Keeps leaf count/shape noise (degenerate-tree,
    phase-single-leaf) out of the fingerprint so only requirement coverage moves it."""
    ids = [f"t{i}" for i in range(1, n + 1)]
    nodes = [TaskNode(id="01-p", title="P", children=ids)]
    for i in range(1, n + 1):
        covers = [f"R{i}"] if i in covered else []
        nodes.append(TaskNode(id=f"t{i}", title=f"T{i}", parent="01-p", covers=covers, acceptance="a"))
    return nodes


def test_a_converging_sequence_never_trips_the_cap():
    """3 uncovered -> 2 uncovered -> 1 uncovered: each round genuinely progresses, so the SET of
    unresolved requirement ids differs every time — tree_attempts must never climb past 1, and the
    cap (advance_tree_attempts' return value) must never fire."""
    led = _ledger(3)
    for covered in (set(), {1}, {1, 2}):
        rv = plan_review(_tree(3, covered), ledger=led)
        stuck = advance_tree_attempts(led, rv)
        assert led.tree_attempts == 1, (covered, led.tree_attempts)
        assert stuck is False


def test_a_stuck_sequence_trips_the_cap():
    """The identical, fully-uncovered tree reviewed over and over: attempts climbs every round and
    the cap eventually fires (phase "stuck" in the caller)."""
    led = _ledger(3)
    tree = _tree(3, set())
    results = []
    for _ in range(4):
        rv = plan_review(tree, ledger=led)
        stuck = advance_tree_attempts(led, rv)      # updates led.tree_attempts, THEN read it below
        results.append((led.tree_attempts, stuck))
    attempts = [a for a, _ in results]
    stuck_flags = [s for _, s in results]
    assert attempts == [1, 2, 3, 4]
    assert stuck_flags == [False, False, False, True]


def test_a_swap_counts_as_progress_even_though_the_code_set_is_unchanged():
    """Round 1: R2 and R3 uncovered. Round 2: R2 gets covered but R1 — previously covered — becomes
    uncovered instead. The bare {code} set is identical both times ({"requirement-uncovered"}), but
    WHICH requirements are unresolved changed, so this must read as progress: tree_attempts resets
    to 1, not 2."""
    led = _ledger(3)
    rv1 = plan_review(_tree(3, {1}), ledger=led)              # uncovered: R2, R3
    assert advance_tree_attempts(led, rv1) is False
    assert led.tree_attempts == 1
    rv2 = plan_review(_tree(3, {2}), ledger=led)               # uncovered: R1, R3 (R1 swapped in)
    assert advance_tree_attempts(led, rv2) is False
    assert led.tree_attempts == 1, "a swapped-in requirement must reset the count, not advance it"


def test_requirement_id_is_set_on_requirement_rules_and_absent_on_shape_rules():
    led = _ledger(1)
    # A single-task "phase" with no coverage: triggers requirement-uncovered (R1) AND
    # phase-single-leaf (a shape rule, no requirement_id).
    tree = [TaskNode(id="01-solo", title="Solo", acceptance="a")]
    rv = plan_review(tree, ledger=led)
    by_code = {p.code: p for p in rv.errors}
    assert "requirement-uncovered" in by_code and "phase-single-leaf" in by_code
    assert by_code["requirement-uncovered"].requirement_id == "R1"
    assert by_code["phase-single-leaf"].requirement_id is None
