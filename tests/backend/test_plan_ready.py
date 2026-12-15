from glyph.agent import plan_ready as pr
from glyph.knowledge.blueprint import TaskNode


def _t(id, status="todo", parent=None, after=None, **kw):
    return TaskNode(id=id, title=id, status=status, parent=parent, after=after, **kw)


def _tree(*leaves, root_after=None):
    """One root container over `leaves` (in order)."""
    root = TaskNode(id="root", title="root", children=[n.id for n in leaves], after=root_after)
    for n in leaves:
        n.parent = "root"
    return [root, *leaves]


def _ids(nodes):
    return [n.id for n in nodes]


# --- tree order ----------------------------------------------------------------------------

def test_tree_order_follows_children_not_ids():
    nodes = _tree(_t("b"), _t("a"))
    assert _ids(pr.tree_order(nodes)) == ["b", "a"]


def test_tree_order_keeps_an_unreachable_leaf():
    nodes = _tree(_t("a")) + [_t("stray", parent="gone")]
    assert _ids(pr.tree_order(nodes)) == ["a", "stray"]


# --- unstated after = today's walk ----------------------------------------------------------

def test_unstated_leaves_run_one_after_another():
    nodes = _tree(_t("a"), _t("b"), _t("c"))
    assert _ids(pr.ready_leaves(nodes)) == ["a"]


def test_unstated_waits_for_the_one_before_to_finish_not_to_succeed():
    nodes = _tree(_t("a", status="blocked"), _t("b"))
    assert _ids(pr.ready_leaves(nodes)) == ["b"]       # a blocked task does not stop the next


def test_unstated_waits_while_the_one_before_runs():
    nodes = _tree(_t("a", status="in_progress"), _t("b"))
    assert pr.ready_leaves(nodes) == []


# --- stated after ---------------------------------------------------------------------------

def test_after_empty_starts_right_away():
    nodes = _tree(_t("a"), _t("b", after=[]), _t("c", after=[]))
    assert _ids(pr.ready_leaves(nodes)) == ["a", "b", "c"]


def test_explicit_wait_needs_done():
    nodes = _tree(_t("a", status="blocked"), _t("b", after=["a"]))
    assert pr.ready_leaves(nodes) == []
    assert pr.waiting(nodes) == {"b": ["a"]}


def test_explicit_wait_on_a_done_task_is_ready():
    nodes = _tree(_t("a", status="done"), _t("b", after=["a"]), _t("c", after=["a"]))
    assert _ids(pr.ready_leaves(nodes)) == ["b", "c"]


def test_a_containers_after_applies_to_its_leaves():
    m1 = TaskNode(id="m1", title="m1", children=["a"])
    m2 = TaskNode(id="m2", title="m2", children=["b", "c"], after=["m1"])
    a = _t("a", parent="m1", after=[])
    b = _t("b", parent="m2", after=[])
    c = _t("c", parent="m2", after=[])
    nodes = [m1, m2, a, b, c]
    assert _ids(pr.ready_leaves(nodes)) == ["a"]
    a.status = "done"
    m1.status = "done"
    assert _ids(pr.ready_leaves(nodes)) == ["b", "c"]


def test_an_unknown_id_is_not_a_wait():
    nodes = _tree(_t("b", after=["deleted"]))
    assert _ids(pr.ready_leaves(nodes)) == ["b"]


# --- implicit waits -------------------------------------------------------------------------

def test_a_reference_user_waits_for_the_reference_maker_before_it():
    nodes = _tree(_t("ref", after=[], makes_reference=True), _t("use", after=[], reference="ref.png"))
    assert _ids(pr.ready_leaves(nodes)) == ["ref"]


def test_a_fix_task_waits_for_its_milestones_other_leaves_and_runs_alone():
    m = TaskNode(id="m", title="m", children=["a", "fix"])
    a = _t("a", parent="m", after=[])
    fix = _t("fix", parent="m", after=[], fix_for="m")
    other = _t("other", after=[])
    nodes = [m, a, fix, other]
    assert "fix" not in _ids(pr.ready_leaves(nodes))
    a.status = "done"
    assert "fix" in _ids(pr.ready_leaves(nodes))
    assert pr.runs_alone(fix) and not pr.runs_alone(a)


def test_two_fix_tasks_of_one_milestone_do_not_wait_for_each_other():
    # A reopened fix task beside a newer one (both unstated, as the engine writes them): each
    # waited for "every other leaf under m" — the other fix task too — and neither could start.
    m = TaskNode(id="m", title="m", children=["a", "m-fix-1", "m-fix-2"])
    nodes = [m, _t("a", parent="m", status="done"), _t("m-fix-1", parent="m", fix_for="m"),
             _t("m-fix-2", parent="m", fix_for="m")]
    assert _ids(pr.ready_leaves(nodes)) == ["m-fix-1"]          # and m-fix-2 after it, in order


def test_a_fix_task_does_not_wait_for_an_unstated_task_written_after_it():
    # A task written under the milestone after the engine appended its fix task: b (unstated)
    # waits for the fix task before it, and the fix task waited for b — neither could start. The
    # old walk ran the fix task, then b.
    m = TaskNode(id="m", title="m", children=["a", "m-fix-1", "b"])
    a, fix, b = (_t("a", parent="m", status="done"), _t("m-fix-1", parent="m", fix_for="m"),
                 _t("b", parent="m"))
    nodes = [m, a, fix, b]
    assert _ids(pr.ready_leaves(nodes)) == ["m-fix-1"]
    fix.status = "done"
    assert _ids(pr.ready_leaves(nodes)) == ["b"]


def test_a_fix_task_still_waits_for_a_task_after_it_that_says_it_waits_for_nothing():
    m = TaskNode(id="m", title="m", children=["a", "m-fix-1", "b"])
    nodes = [m, _t("a", parent="m", status="done"), _t("m-fix-1", parent="m", fix_for="m"),
             _t("b", parent="m", after=[])]
    assert _ids(pr.ready_leaves(nodes)) == ["b"]


# --- has_parallel ---------------------------------------------------------------------------

def test_an_old_plan_has_no_room_for_two():
    assert pr.has_parallel(_tree(_t("a"), _t("b"), _t("c"))) is False


def test_two_independent_todo_leaves_make_room():
    assert pr.has_parallel(_tree(_t("a"), _t("b", after=[]))) is True


def test_a_chain_through_a_done_task_does_not_join_two_leaves():
    nodes = _tree(_t("x", status="done"), _t("a", after=["x"]), _t("b", after=["x"]))
    assert pr.has_parallel(nodes) is True


def test_a_transitive_wait_is_not_room():
    nodes = _tree(_t("a", after=[]), _t("b", after=["a"]), _t("c", after=["b"]))
    assert pr.has_parallel(nodes) is False


def test_fix_tasks_never_make_room():
    m = TaskNode(id="m", title="m", children=["fix"])
    nodes = [m, _t("fix", parent="m", after=[], fix_for="m"), _t("z", after=[])]
    assert pr.has_parallel(nodes) is False


# --- after_problem (task_write validation) --------------------------------------------------

def test_problem_unknown_id():
    nodes = _tree(_t("a"))
    msg = pr.after_problem(nodes, _t("b", parent="root", after=["nope"]))
    assert "nope" in msg and "a" in msg


def test_problem_self():
    nodes = _tree(_t("a"))
    assert "itself" in pr.after_problem(nodes, _t("a", parent="root", after=["a"]))


def test_problem_own_ancestor():
    nodes = _tree(_t("a"))
    assert "root" in pr.after_problem(nodes, _t("a", parent="root", after=["root"]))


def test_problem_own_descendant():
    nodes = _tree(_t("a"))
    assert "a" in pr.after_problem(nodes, TaskNode(id="root", title="root", children=["a"],
                                                    after=["a"]))


def test_problem_cycle_through_an_implicit_wait():
    # a waits for b; b says nothing, so it waits for a (the task before it) → a cycle
    nodes = _tree(_t("a"), _t("b"))
    msg = pr.after_problem(nodes, _t("a", parent="root", after=["b"]))
    assert "a" in msg and "b" in msg and "wait for each other" in msg


def test_no_problem():
    nodes = _tree(_t("a"), _t("b"))
    assert pr.after_problem(nodes, _t("c", parent="root", after=["a"])) is None


# --- describe_wait --------------------------------------------------------------------------

def test_describe_wait_lines():
    nodes = _tree(_t("a"), _t("b", after=[]), _t("c", after=["a", "b"]))
    by = {n.id: n for n in nodes}
    assert pr.describe_wait(by["b"], nodes, 4) == "starts as soon as one of 4 slots is free"
    assert pr.describe_wait(by["b"], nodes, 1) == "starts right away"
    assert pr.describe_wait(by["c"], nodes, 4) == "starts after a and b"
    assert pr.describe_wait(by["a"], nodes, 4) == (
        "waits until the task before it has finished (say `after: []` if it doesn't need it)")


# --- final review: what task_write accepts, the scheduler can run ----------------------------

def _walk(nodes):
    """Run the tree as the sequential walk would: the first ready leaf, done, until none."""
    ran = []
    for _ in range(50):
        ready = pr.ready_leaves(nodes)
        if not ready:
            break
        ready[0].status = "done"
        ran.append(ready[0].id)
    return ran


def _flat(*leaves):
    """Top-level leaves, as list_nodes reads them: sorted by id (file name)."""
    return sorted(leaves, key=lambda n: n.id)


def test_problem_checks_the_tree_order_the_store_will_read_for_a_rewritten_root():
    # An old flat plan 01–04; 03 rewritten to wait for 04. 04 is unstated, so it waits for 03.
    # Checked with 03 moved to the END (as the old check appended it), the cycle was invisible.
    nodes = _flat(_t("01"), _t("02"), _t("03"), _t("04"))
    msg = pr.after_problem([n for n in nodes if n.id != "03"], _t("03", after=["04"]))
    assert msg and "wait for each other" in msg and "03" in msg and "04" in msg


def test_problem_checks_a_new_root_at_its_sorted_position():
    # 02 and 03 exist; a new 01 that waits for 02 sits BEFORE 02, which (unstated) waits for it.
    nodes = _flat(_t("02"), _t("03"))
    msg = pr.after_problem(nodes, _t("01", after=["02"]))
    assert msg and "wait for each other" in msg and "01" in msg and "02" in msg


def test_problem_checks_a_cycle_even_when_after_is_unstated():
    # 02 waits for 03; 03 rewritten to say nothing → it waits for 02, the task before it.
    nodes = _flat(_t("01", after=[]), _t("02", after=["03"]), _t("03", after=[]))
    msg = pr.after_problem([n for n in nodes if n.id != "03"], _t("03", after=None))
    assert msg and "wait for each other" in msg and "02" in msg and "03" in msg
    # … and the same with `after: []` written as a list of nothing
    nodes = _flat(_t("01", after=[]), _t("02"), _t("03", after=[]))
    msg = pr.after_problem([n for n in nodes if n.id != "02"], _t("02", after=["03"]))
    assert msg is None                                   # 03 says [] — no cycle


def test_a_cycle_elsewhere_in_the_tree_does_not_refuse_an_unrelated_write():
    nodes = _flat(_t("01", after=["02"]), _t("02", after=["01"]))
    assert pr.after_problem(nodes, _t("09", after=[])) is None


def test_an_accepted_rewrite_runs_to_the_end():
    nodes = _flat(_t("01"), _t("02"), _t("03"), _t("04", after=[]))
    cand = _t("03", after=["04"])
    assert pr.after_problem([n for n in nodes if n.id != "03"], cand) is None
    tree = _flat(*[n for n in nodes if n.id != "03"], cand)
    assert sorted(_walk(tree)) == ["01", "02", "03", "04"]


# --- final review: split pieces under a container that says what it waits for ---------------

def _split(a_after, b_after, a_status="todo"):
    """root → a, then b split into b1, b2 (the pieces say nothing, as a split writes them)."""
    root = TaskNode(id="root", title="root", children=["a", "b"])
    a = _t("a", parent="root", after=a_after, status=a_status)
    b = TaskNode(id="b", title="b", parent="root", children=["b1", "b2"], after=b_after)
    return [root, a, b, _t("b1", parent="b"), _t("b2", parent="b")]


def test_a_split_leaf_that_waited_for_nothing_keeps_running_beside_the_one_before_it():
    nodes = _split(a_after=[], b_after=[], a_status="in_progress")
    assert _ids(pr.ready_leaves(nodes)) == ["b1"]        # b said [] — its first piece too
    by = {n.id: n for n in nodes}
    by["b1"].status = "done"
    assert _ids(pr.ready_leaves(nodes)) == ["b2"]        # inside b, the pieces go in order


def test_an_earlier_task_waiting_on_a_split_leaf_does_not_deadlock():
    nodes = _split(a_after=["b"], b_after=[])
    assert _ids(pr.ready_leaves(nodes)) == ["b1"]
    assert _walk(nodes) == ["b1", "b2"] and {n.id: n.status for n in nodes}["a"] == "todo"
    by = {n.id: n for n in nodes}
    by["b"].status = "done"                              # the rollup, as set_status does it
    assert _ids(pr.ready_leaves(nodes)) == ["a"]
    assert pr.after_problem([n for n in nodes if n.id != "a"], by["a"]) is None


def test_an_unstated_container_keeps_the_old_walk_for_its_pieces():
    nodes = _split(a_after=None, b_after=None)
    assert _ids(pr.ready_leaves(nodes)) == ["a"]         # b1 still waits for a, as before
    assert _walk(nodes) == ["a", "b1", "b2"]


def test_a_piece_inside_an_unstated_container_under_a_stated_one_still_waits_in_order():
    # m (stated) → c1, then c2 (unstated) → d1. d1's previous leaf c1 is inside m: the wait stays.
    m = TaskNode(id="m", title="m", children=["c1", "c2"], after=[])
    nodes = [m, _t("c1", parent="m"), TaskNode(id="c2", title="c2", parent="m", children=["d1"]),
             _t("d1", parent="c2")]
    assert _ids(pr.ready_leaves(nodes)) == ["c1"]


# --- final review: phase stops hold the next phase back -------------------------------------

def _phases(*spec):
    """spec: (phase id, [(leaf id, status, after)]) in order."""
    out = []
    for pid, leaves in spec:
        out.append(TaskNode(id=pid, title=pid, children=[i for i, _s, _a in leaves]))
        out += [_t(i, status=s, parent=pid, after=a) for i, s, a in leaves]
    return out


def test_the_phase_gate_holds_a_later_phase_while_an_earlier_one_runs():
    nodes = _phases(("01", [("01a", "done", []), ("01b", "in_progress", [])]),
                    ("02", [("02a", "todo", [])]))
    assert _ids(pr.ready_leaves(nodes)) == ["02a"]                 # unarmed: as before
    assert pr.ready_leaves(nodes, phases=True) == []
    nodes[2].status = "done"
    assert _ids(pr.ready_leaves(nodes, phases=True)) == ["02a"]


def test_the_phase_gate_counts_a_launched_leaf_as_running():
    nodes = _phases(("01", [("01a", "todo", []), ("01b", "todo", [])]),
                    ("02", [("02a", "todo", [])]))
    assert _ids(pr.ready_leaves(nodes, phases=True)) == ["01a", "01b"]   # side by side in a phase
    assert _ids(pr.ready_leaves(nodes, phases=True, out=("01a",))) == ["01b"]
    assert pr.ready_leaves(nodes, phases=True, out=("01a", "01b")) == []


def test_the_phase_gate_lets_the_next_phase_go_when_an_earlier_one_waits_for_it():
    # 01b waits for 02a: holding 02 back would wait for ever — the tree's own waits decide.
    nodes = _phases(("01", [("01a", "done", []), ("01b", "todo", ["02a"])]),
                    ("02", [("02a", "todo", [])]), ("03", [("03a", "todo", [])]))
    assert _ids(pr.ready_leaves(nodes, phases=True)) == ["02a"]    # not 03a beside it
