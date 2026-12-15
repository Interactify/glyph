from glyph.knowledge.blueprint import BlueprintStore, TaskNode, resolve_blueprint_base


def _store(tmp_path):
    return BlueprintStore(str(tmp_path / "proj"))


def test_write_read_roundtrip(tmp_path):
    s = _store(tmp_path)
    s.write_node("s1", TaskNode(id="root", title="Build site", acceptance="site loads"))
    n = s.get_node("s1", "root")
    assert n.title == "Build site" and n.status == "todo" and n.acceptance == "site loads"


def test_next_leaf_skips_done_and_nonleaf(tmp_path):
    s = _store(tmp_path)
    s.write_node("s1", TaskNode(id="root", title="root", children=["a", "b"]))
    s.write_node("s1", TaskNode(id="a", title="A", parent="root", status="done"))
    s.write_node("s1", TaskNode(id="b", title="B", parent="root"))
    assert s.next_leaf("s1").id == "b"          # first todo leaf in tree order


def test_decompose_adds_children_under_parent(tmp_path):
    s = _store(tmp_path)
    s.write_node("s1", TaskNode(id="root", title="root"))
    s.decompose("s1", "root", [TaskNode(id="c1", title="C1"), TaskNode(id="c2", title="C2")])
    root = s.get_node("s1", "root")
    assert root.children == ["c1", "c2"]
    assert s.get_node("s1", "c1").parent == "root"
    assert s.next_leaf("s1").id == "c1"          # root is no longer an actionable leaf


def test_resume_from_disk(tmp_path):
    s = _store(tmp_path)
    s.write_node("s1", TaskNode(id="root", title="root", children=["a"]))
    s.write_node("s1", TaskNode(id="a", title="A", parent="root"))
    s.set_status("s1", "a", "done")
    fresh = BlueprintStore(str(tmp_path / "proj"))   # new instance reads disk
    assert fresh.get_node("s1", "a").status == "done"
    assert fresh.is_complete("s1") is True           # all leaves done


def test_is_complete_false_with_todo_leaf(tmp_path):
    s = _store(tmp_path)
    s.write_node("s1", TaskNode(id="root", title="root", children=["a"]))
    s.write_node("s1", TaskNode(id="a", title="A", parent="root"))
    assert s.is_complete("s1") is False


# --- Fix 1: cycle guard ---

def test_next_leaf_cycle_guard(tmp_path):
    """Two nodes referencing each other's ids must not cause RecursionError."""
    s = _store(tmp_path)
    # a references b as child; b references a as child — mutual cycle
    s.write_node("s1", TaskNode(id="a", title="A", children=["b"]))
    s.write_node("s1", TaskNode(id="b", title="B", children=["a"]))
    # should return without crashing (neither is a plain todo leaf with no children)
    result = s.next_leaf("s1")
    # Both nodes have children so neither qualifies as a leaf — result is None
    assert result is None


# --- Fix 2: multi-line frontmatter ---

def test_multiline_acceptance_roundtrips(tmp_path):
    """A node with newlines in acceptance must round-trip without corruption."""
    s = _store(tmp_path)
    n = TaskNode(id="m1", title="Multi", acceptance="line1\nline2\nline3",
                 interfaces="iface-a\niface-b")
    s.write_node("s1", n)
    back = s.get_node("s1", "m1")
    assert back.acceptance == "line1\nline2\nline3"
    assert back.interfaces == "iface-a\niface-b"
    assert back.title == "Multi"


# --- Fix 3: node id validation in BlueprintStore.write_node ---

def test_write_node_rejects_path_escape_id(tmp_path):
    """BlueprintStore.write_node must raise ValueError for dangerous ids."""
    s = _store(tmp_path)
    import pytest
    with pytest.raises(ValueError):
        s.write_node("s1", TaskNode(id="../escape", title="bad"))


def test_write_node_rejects_empty_id(tmp_path):
    s = _store(tmp_path)
    import pytest
    with pytest.raises(ValueError):
        s.write_node("s1", TaskNode(id="", title="bad"))


def test_write_node_rejects_manifest_id(tmp_path):
    s = _store(tmp_path)
    import pytest
    with pytest.raises(ValueError):
        s.write_node("s1", TaskNode(id="manifest", title="bad"))


# --- Fix 5: reset_for_rerun revives blocked and in_progress leaves ---

def test_reset_for_rerun_revives_blocked_and_in_progress(tmp_path):
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode
    store = BlueprintStore(str(tmp_path / "proj"))
    slug = "s1"
    store.write_node(slug, TaskNode(id="a", title="A", status="done"))
    store.write_node(slug, TaskNode(id="b", title="B", status="blocked"))
    store.write_node(slug, TaskNode(id="c", title="C", status="in_progress"))
    store.write_node(slug, TaskNode(id="d", title="D", status="todo"))
    n = store.reset_for_rerun(slug)
    assert n == 2
    by_id = {x.id: x.status for x in store.list_nodes(slug)}
    assert by_id["a"] == "done"        # terminal stays
    assert by_id["b"] == "todo"        # blocked revived
    assert by_id["c"] == "todo"        # stale in_progress revived
    assert by_id["d"] == "todo"


# --- Fix 4: single reindex after decompose ---

def test_decompose_calls_reindex_once(tmp_path, monkeypatch):
    """decompose() with N children should call _reindex only once, not N+1 times."""
    s = _store(tmp_path)
    s.write_node("s1", TaskNode(id="root", title="root"))
    reindex_calls = []
    original = s._reindex
    monkeypatch.setattr(s, "_reindex", lambda slug: (reindex_calls.append(slug), original(slug)))
    s.decompose("s1", "root", [TaskNode(id="c1", title="C1"),
                                TaskNode(id="c2", title="C2"),
                                TaskNode(id="c3", title="C3")])
    assert len(reindex_calls) == 1, (
        f"Expected 1 reindex call, got {len(reindex_calls)}"
    )


# --- resolve_blueprint_base ---

def test_resolve_blueprint_base_prefers_project_glyph(tmp_path):
    wd = str(tmp_path / "site")
    assert resolve_blueprint_base(wd, "/global/proj") == str(tmp_path / "site" / ".glyph")

def test_resolve_blueprint_base_falls_back_to_global():
    assert resolve_blueprint_base("", "/global/proj") == "/global/proj"
    assert resolve_blueprint_base(None, "/global/proj") == "/global/proj"


# --- looks_large heuristic ---

from glyph.knowledge.blueprint import looks_large


def test_looks_large_long_body_returns_true():
    """A leaf node whose body+acceptance total exceeds 400 chars → True."""
    node = TaskNode(id="t1", title="T", body="x" * 401)
    assert looks_large(node) is True


def test_looks_large_three_criteria_returns_true():
    """A leaf node with 3 acceptance criteria split by '. ' → True."""
    node = TaskNode(id="t2", title="T", acceptance="Do a. Do b. Do c")
    assert looks_large(node) is True


def test_looks_large_short_single_criterion_returns_false():
    """A short leaf node with a single criterion → False."""
    node = TaskNode(id="t3", title="T", body="Short task", acceptance="It works")
    assert looks_large(node) is False


def test_looks_large_node_with_children_returns_false():
    """A node with children is never considered large — decomposition already happened."""
    node = TaskNode(id="t4", title="T", body="x" * 500, acceptance="a. b. c", children=["c1"])
    assert looks_large(node) is False


def test_looks_large_english_and_splits():
    """English ' and ' delimiter splits into 3 criteria → True."""
    node = TaskNode(id="t5", title="T", acceptance="Do alpha and do beta and do gamma")
    assert looks_large(node) is True


def test_looks_large_danish_og_splits():
    """Danish ' og ' delimiter splits into 3 criteria → True (back-compat)."""
    node = TaskNode(id="t6", title="T", acceptance="Gør a og gør b og gør c")
    assert looks_large(node) is True


def test_looks_large_exactly_two_criteria_returns_false():
    """Two criteria is not enough to trigger the heuristic."""
    node = TaskNode(id="t7", title="T", acceptance="Do a. Do b")
    assert looks_large(node) is False


def test_looks_large_plus_delimiter_splits():
    """'+' delimiter splits criteria → True with 3 parts."""
    node = TaskNode(id="t8", title="T", acceptance="feature a + feature b + feature c")
    assert looks_large(node) is True


# --- Fix 5: write_node must not mutate the caller's TaskNode.status ---

def test_write_node_does_not_mutate_status(tmp_path):
    """write_node normalises status internally but must not mutate the caller's node."""
    s = _store(tmp_path)
    n = TaskNode(id="t1", title="T", status="invalid_status")
    s.write_node("s1", n)
    # The caller's node must NOT be mutated
    assert n.status == "invalid_status", (
        "write_node must not mutate the caller's TaskNode.status"
    )


# --- Task 3: delegation_id ---

def test_delegation_id_round_trips(tmp_path):
    s = _store(tmp_path)
    s.write_node("s1", TaskNode(id="t1", title="X", delegation_id="abc123"))
    assert s.get_node("s1", "t1").delegation_id == "abc123"


def test_delegation_id_defaults_none(tmp_path):
    s = _store(tmp_path)
    s.write_node("s1", TaskNode(id="t1", title="X"))
    assert s.get_node("s1", "t1").delegation_id is None


# --- Task 2: checks ---

def test_checks_round_trip(tmp_path):
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode
    s = BlueprintStore(str(tmp_path / "p"))
    checks = [{"type": "command", "cmd": "npm test", "name": "npm test"},
              {"type": "http_ok", "url": "http://localhost:3000"}]
    s.write_node("s1", TaskNode(id="t1", title="X", checks=checks))
    assert s.get_node("s1", "t1").checks == checks

def test_checks_default_empty(tmp_path):
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode
    s = BlueprintStore(str(tmp_path / "p"))
    s.write_node("s1", TaskNode(id="t1", title="X"))
    assert s.get_node("s1", "t1").checks == []


def test_check_results_round_trip(tmp_path):
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode
    s = BlueprintStore(str(tmp_path / "p"))
    cr = [{"name": "npm test", "passed": True, "output": ""}]
    s.write_node("s1", TaskNode(id="t1", title="X", check_results=cr))
    assert s.get_node("s1", "t1").check_results == cr


# --- Regression: JSON-typed frontmatter fields must not be run through _unescape_fv ---
# (checks/check_results/result_files are written with json.dumps, not _escape_fv; unescaping
# their raw value turns \n back into a real newline and corrupts json.loads, silently
# dropping the field back to [] on reload).

def test_check_results_with_newline_in_output_round_trips(tmp_path):
    s = _store(tmp_path)
    cr = [{"type": "command", "name": "build", "passed": True, "output": "line1\nline2\nline3"}]
    s.write_node("s1", TaskNode(id="t1", title="X", check_results=cr))
    reloaded = BlueprintStore(str(tmp_path / "proj"))   # new instance = disk round-trip
    assert reloaded.get_node("s1", "t1").check_results == cr


def test_checks_with_embedded_newline_round_trips(tmp_path):
    s = _store(tmp_path)
    checks = [{"type": "command", "cmd": "npm test", "name": "npm\ntest"}]
    s.write_node("s1", TaskNode(id="t1", title="X", checks=checks))
    reloaded = BlueprintStore(str(tmp_path / "proj"))
    assert reloaded.get_node("s1", "t1").checks == checks


def test_result_files_with_backslash_round_trips(tmp_path):
    s = _store(tmp_path)
    files = ["a\\b.py"]
    s.write_node("s1", TaskNode(id="t1", title="X", result_files=files))
    reloaded = BlueprintStore(str(tmp_path / "proj"))
    assert reloaded.get_node("s1", "t1").result_files == files


def test_acceptance_escaped_newline_still_unescapes(tmp_path):
    """Human-text fields must still round-trip through _escape_fv/_unescape_fv — proves
    the JSON-key exclusion above wasn't over-broadened."""
    s = _store(tmp_path)
    s.write_node("s1", TaskNode(id="t1", title="X", acceptance="line1\nline2"))
    reloaded = BlueprintStore(str(tmp_path / "proj"))
    assert reloaded.get_node("s1", "t1").acceptance == "line1\nline2"


# --- Task 1: reconcile orphaned children from parent pointers ---

def test_list_nodes_reconciles_orphaned_children_from_parent(tmp_path):
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode
    store = BlueprintStore(str(tmp_path / "proj"))
    slug = "s1"
    # parent written with NO children, child written with a parent pointer (the real bug)
    store.write_node(slug, TaskNode(id="03-impl", title="Impl", status="done", children=[]))
    store.write_node(slug, TaskNode(id="03a", title="A", status="todo", parent="03-impl"))
    store.write_node(slug, TaskNode(id="03b", title="B", status="todo", parent="03-impl"))
    nodes = {n.id: n for n in store.list_nodes(slug)}
    # the parent's children are reconciled from the parent pointers
    assert "03a" in nodes["03-impl"].children and "03b" in nodes["03-impl"].children
    # and next_leaf can now reach the orphaned todo child (was returning None → "ukendte opgaver")
    nxt = store.next_leaf(slug)
    assert nxt is not None and nxt.id == "03a"
    # is_complete is False (children todo), not falsely complete
    assert store.is_complete(slug) is False


def test_reconcile_no_self_parent_or_missing_parent(tmp_path):
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode
    store = BlueprintStore(str(tmp_path / "p"))
    store.write_node("s", TaskNode(id="x", title="X", status="todo", parent="x"))        # self-parent
    store.write_node("s", TaskNode(id="y", title="Y", status="todo", parent="ghost"))    # missing parent
    nodes = {n.id: n for n in store.list_nodes("s")}
    assert "x" not in nodes["x"].children          # no self-link
    nxt = store.next_leaf("s")                      # both are reachable roots-ish leaves, no crash
    assert nxt is not None


# --- Fix: next_leaf fallback for mutual-parent cycle ---

def test_next_leaf_mutual_parent_cycle_fallback(tmp_path):
    """A mutual-parent cycle (A.parent=B, B.parent=A) leaves both nodes unreachable from
    any root → the fallback must find a todo leaf rather than deadlocking."""
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode
    store = BlueprintStore(str(tmp_path / "proj"))
    store.write_node("s", TaskNode(id="a", title="A", status="todo", parent="b"))
    store.write_node("s", TaskNode(id="b", title="B", status="todo", parent="a"))
    nxt = store.next_leaf("s")
    assert nxt is not None and nxt.id in ("a", "b")   # fallback finds a todo leaf, no deadlock


def test_next_leaf_primary_dfs_wins_for_well_formed_tree(tmp_path):
    """The fallback must NOT fire when a normal root-reachable todo leaf exists:
    the primary DFS should return that leaf in correct dependency order."""
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode
    store = BlueprintStore(str(tmp_path / "proj"))
    store.write_node("s", TaskNode(id="root", title="root", children=["c1", "c2"]))
    store.write_node("s", TaskNode(id="c1", title="C1", parent="root", status="done"))
    store.write_node("s", TaskNode(id="c2", title="C2", parent="root", status="todo"))
    nxt = store.next_leaf("s")
    # Primary DFS finds c2 via root; fallback is irrelevant
    assert nxt is not None and nxt.id == "c2"


# --- plan-completion-correctness Task 1: parent-status rollup ---

def test_reconcile_done_rolls_up_legacy_done_children(tmp_path):
    # Legacy tree: leaves were written 'done' directly (no live rollup fired), parents stuck 'todo'.
    store = BlueprintStore(str(tmp_path / "proj"))
    store.write_node("s", TaskNode(id="root", title="root", children=["a", "b"]))
    store.write_node("s", TaskNode(id="a", title="A", parent="root", status="done"))
    store.write_node("s", TaskNode(id="b", title="B", parent="root", children=["b1", "b2"]))
    store.write_node("s", TaskNode(id="b1", title="B1", parent="b", status="done"))
    store.write_node("s", TaskNode(id="b2", title="B2", parent="b", status="done"))
    assert store.get_node("s", "b").status == "todo" and store.get_node("s", "root").status == "todo"
    assert store.reconcile_done("s") >= 1                # promotes b (and root cascades to done)
    assert store.get_node("s", "b").status == "done"
    assert store.get_node("s", "root").status == "done"  # multi-level rolled all the way up
    assert store.is_complete("s") is True


def test_reconcile_done_skips_parent_with_an_unfinished_child(tmp_path):
    store = BlueprintStore(str(tmp_path / "proj"))
    store.write_node("s", TaskNode(id="root", title="root", children=["a", "b"]))
    store.write_node("s", TaskNode(id="a", title="A", parent="root", status="done"))
    store.write_node("s", TaskNode(id="b", title="B", parent="root", status="todo"))
    assert store.reconcile_done("s") == 0
    assert store.get_node("s", "root").status == "todo"


def _rollup_tree(tmp_path):
    """root -> [A (leaf), B -> [B1, B2]]."""
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode
    store = BlueprintStore(str(tmp_path / "proj"))
    store.write_node("s", TaskNode(id="root", title="root", children=["a", "b"]))
    store.write_node("s", TaskNode(id="a", title="A", parent="root"))
    store.write_node("s", TaskNode(id="b", title="B", parent="root", children=["b1", "b2"]))
    store.write_node("s", TaskNode(id="b1", title="B1", parent="b"))
    store.write_node("s", TaskNode(id="b2", title="B2", parent="b"))
    return store


def test_set_status_returns_list_of_changed_ids(tmp_path):
    store = _rollup_tree(tmp_path)
    changed = store.set_status("s", "a", "done")
    assert isinstance(changed, list)
    assert changed == ["a"]                       # no rollup: root has todo child b


def test_set_status_no_rollup_while_sibling_todo(tmp_path):
    store = _rollup_tree(tmp_path)
    changed = store.set_status("s", "b1", "done")
    assert changed == ["b1"]                       # b not done yet (b2 still todo)
    assert store.get_node("s", "b").status == "todo"


def test_set_status_rolls_up_when_all_children_done(tmp_path):
    store = _rollup_tree(tmp_path)
    store.set_status("s", "a", "done")            # root child a done; b still todo
    store.set_status("s", "b1", "done")           # b not done yet
    changed = store.set_status("s", "b2", "done")  # now b -> done, then root -> done
    assert set(changed) == {"b2", "b", "root"}
    assert store.get_node("s", "b").status == "done"
    assert store.get_node("s", "root").status == "done"


def test_set_status_invalid_returns_empty_list(tmp_path):
    store = _rollup_tree(tmp_path)
    assert store.set_status("s", "nope", "done") == []
    assert store.set_status("s", "a", "bogus") == []


def test_set_status_never_un_dones_ancestor(tmp_path):
    """Only rolls TOWARD done — setting a child non-done never auto-changes the parent."""
    store = _rollup_tree(tmp_path)
    store.set_status("s", "b1", "done")
    store.set_status("s", "b2", "done")           # b -> done
    assert store.get_node("s", "b").status == "done"
    changed = store.set_status("s", "b1", "in_progress")
    assert changed == ["b1"]                       # b stays done, no auto-un-done
    assert store.get_node("s", "b").status == "done"


# --- plan-completion-correctness Task 1: unique child ids ---

def test_decompose_namespaces_colliding_child_ids(tmp_path):
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode
    store = BlueprintStore(str(tmp_path / "proj"))
    store.write_node("s", TaskNode(id="root", title="root", children=["p1", "p2"]))
    store.write_node("s", TaskNode(id="p1", title="P1", parent="root"))
    store.write_node("s", TaskNode(id="p2", title="P2", parent="root"))
    store.decompose("s", "p1", [TaskNode(id="step-1", title="S1")])
    store.decompose("s", "p2", [TaskNode(id="step-1", title="S1b")])
    p1 = store.get_node("s", "p1")
    p2 = store.get_node("s", "p2")
    # p1 keeps the un-collided id; p2's collides so it is namespaced
    assert p1.children == ["step-1"]
    assert p2.children == ["p2-step-1"]
    assert store.get_node("s", "step-1").parent == "p1"
    assert store.get_node("s", "p2-step-1").parent == "p2"
    assert store.get_node("s", "p2-step-1").title == "S1b"


def test_decompose_namespaces_within_batch(tmp_path):
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode
    store = BlueprintStore(str(tmp_path / "proj"))
    store.write_node("s", TaskNode(id="root", title="root"))
    # an id already in use plus a duplicate within the same batch
    store.write_node("s", TaskNode(id="step-1", title="existing"))
    store.decompose("s", "root", [TaskNode(id="step-1", title="A"),
                                  TaskNode(id="step-1", title="B")])
    root = store.get_node("s", "root")
    # both collide with the pre-existing 'step-1' → both namespaced & distinct
    assert len(root.children) == 2
    assert len(set(root.children)) == 2
    for cid in root.children:
        assert store.get_node("s", cid) is not None
        assert store.get_node("s", cid).parent == "root"


def test_resolve_blueprint_base_prefers_where_the_session_data_already_lives(tmp_path):
    # Setting/changing working_dir AFTER scoping must NOT orphan an existing scope/blueprint: the base
    # resolver prefers whichever candidate already holds this session's data.
    from glyph.knowledge.blueprint import resolve_blueprint_base, BlueprintStore, TaskNode
    glob = str(tmp_path / "app")          # stable per-project app dir
    wd = str(tmp_path / "proj")           # a working dir set later
    # a task tree (blueprint) was written in the GLOBAL dir while working_dir was empty
    BlueprintStore(glob).write_node("s1", TaskNode(id="root", title="r"))
    # now a working_dir is set — without slug-awareness this would point at wd/.glyph (empty)
    assert resolve_blueprint_base(wd, glob, "s1") == glob          # prefers where the blueprint lives
    # a brand-new session with a working dir goes to the working dir (default)
    assert resolve_blueprint_base(wd, glob, "fresh") == str(__import__("pathlib").Path(wd) / ".glyph")
    # no slug → legacy behaviour (working_dir base when set)
    assert resolve_blueprint_base(wd, glob) == str(__import__("pathlib").Path(wd) / ".glyph")
    assert resolve_blueprint_base("", glob) == glob


# --- Bucket 1a cross-run: reset_for_rerun is verdict-aware -------------------

def _passing_results():
    return [{"type": "command", "name": "build", "passed": True, "output": ""}]


def _failing_results():
    return [{"type": "command", "name": "build", "passed": False, "output": "boom"}]


def test_reset_promotes_in_progress_with_passing_verdict_to_done(tmp_path):
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode
    s = BlueprintStore(str(tmp_path / "p"))
    s.write_node("s1", TaskNode(id="root", title="root", children=["a"]))
    s.write_node("s1", TaskNode(id="a", title="A", parent="root",
                                status="in_progress", check_results=_passing_results()))
    s.reset_for_rerun("s1")
    # Interrupted AFTER passing → promoted to done (not revived as todo).
    assert s.get_node("s1", "a").status == "done"


def test_reset_resets_in_progress_without_passing_verdict_to_todo(tmp_path):
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode
    s = BlueprintStore(str(tmp_path / "p"))
    s.write_node("s1", TaskNode(id="root", title="root", children=["a", "b"]))
    # Failing verdict → truly interrupted mid-work → re-run.
    s.write_node("s1", TaskNode(id="a", title="A", parent="root",
                                status="in_progress", check_results=_failing_results()))
    # No verdict at all → re-run.
    s.write_node("s1", TaskNode(id="b", title="B", parent="root",
                                status="in_progress", check_results=[]))
    s.reset_for_rerun("s1")
    assert s.get_node("s1", "a").status == "todo"
    assert s.get_node("s1", "b").status == "todo"


def test_reset_leaves_blocked_reset_to_todo(tmp_path):
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode
    s = BlueprintStore(str(tmp_path / "p"))
    s.write_node("s1", TaskNode(id="root", title="root", children=["a"]))
    s.write_node("s1", TaskNode(id="a", title="A", parent="root",
                                status="blocked", check_results=_passing_results()))
    s.reset_for_rerun("s1")
    # blocked behaviour is unchanged: still reset to todo so the user's re-run picks it up.
    assert s.get_node("s1", "a").status == "todo"


# --- Orientation brief: additive result / result_files fields ---

def test_result_fields_default_empty_and_roundtrip(tmp_path):
    s = _store(tmp_path)
    s.write_node("s1", TaskNode(id="a", title="A"))
    n = s.get_node("s1", "a")
    assert n.result == "" and n.result_files == []      # safe defaults

    n.result = "did the thing"
    n.result_files = ["src/foo.py", "src/bar.py"]
    s.write_node("s1", n)
    reloaded = BlueprintStore(str(tmp_path / "proj")).get_node("s1", "a")   # new instance = disk
    assert reloaded.result == "did the thing"
    assert reloaded.result_files == ["src/foo.py", "src/bar.py"]


def test_old_node_file_without_result_fields_loads_with_defaults(tmp_path):
    s = _store(tmp_path)
    # An "old" node file whose frontmatter predates the two fields.
    d = s._dir("s1")
    d.mkdir(parents=True, exist_ok=True)
    (d / "old.md").write_text(
        "---\nid: old\ntitle: Old\nstatus: done\nparent: \nchildren: \n"
        "delegation_id: \nchecks: []\ncheck_results: []\nauto_decomposed: 0\n"
        "acceptance: \ninterfaces: \n---\n\nbody\n",
        encoding="utf-8")
    n = s.get_node("s1", "old")
    assert n.result == "" and n.result_files == []       # missing keys → defaults, no crash


# --- Data-corruption fix: '---' inside a frontmatter value must not split mid-value ---

def test_result_with_inline_dashes_does_not_corrupt_siblings(tmp_path):
    """A leaf sub-agent's free-form result commonly contains markdown '---' separators.
    _parse_md must not treat that inline '---' as the frontmatter delimiter — doing so
    silently drops acceptance/interfaces/result_files and mangles body on reload."""
    s = _store(tmp_path)
    n = TaskNode(
        id="a", title="A",
        result="Did the thing. --- Next: stuff",
        acceptance="REAL ACCEPTANCE",
        interfaces="REAL IFACE",
        result_files=["x.py"],
        body="REAL BODY",
    )
    s.write_node("s1", n)
    reloaded = BlueprintStore(str(tmp_path / "proj")).get_node("s1", "a")   # new instance = disk
    assert reloaded.result == "Did the thing. --- Next: stuff"
    assert reloaded.acceptance == "REAL ACCEPTANCE"
    assert reloaded.interfaces == "REAL IFACE"
    assert reloaded.result_files == ["x.py"]
    assert reloaded.body == "REAL BODY"


def test_acceptance_with_inline_dashes_does_not_corrupt_siblings(tmp_path):
    """Same corruption class, but triggered via acceptance instead of result — proves the
    fix is class-wide (any frontmatter value), not a result-only patch."""
    s = _store(tmp_path)
    n = TaskNode(
        id="a", title="A",
        acceptance="Criterion one --- criterion two",
        interfaces="REAL IFACE",
        result="REAL RESULT",
        result_files=["y.py"],
        body="REAL BODY",
    )
    s.write_node("s1", n)
    reloaded = BlueprintStore(str(tmp_path / "proj")).get_node("s1", "a")
    assert reloaded.acceptance == "Criterion one --- criterion two"
    assert reloaded.interfaces == "REAL IFACE"
    assert reloaded.result == "REAL RESULT"
    assert reloaded.result_files == ["y.py"]
    assert reloaded.body == "REAL BODY"


def test_value_with_multiple_dash_runs_roundtrips_intact(tmp_path):
    """A value with several separate '---' occurrences must round-trip whole, not just
    survive a single occurrence."""
    s = _store(tmp_path)
    n = TaskNode(id="a", title="A", result="a --- b --- c")
    s.write_node("s1", n)
    reloaded = BlueprintStore(str(tmp_path / "proj")).get_node("s1", "a")
    assert reloaded.result == "a --- b --- c"


# --- Orientation brief: orientation_block assembly ---

def _plan(tmp_path):
    s = _store(tmp_path)
    s.write_node("s1", TaskNode(id="root", title="root", children=["a", "b", "c", "d"]))
    s.write_node("s1", TaskNode(id="a", title="Set up project", parent="root", status="done",
                                result="scaffolded the app", result_files=["app.py", "README.md"]))
    s.write_node("s1", TaskNode(id="b", title="Add login", parent="root", status="done",
                                result="added login form", result_files=[]))
    s.write_node("s1", TaskNode(id="c", title="Add dashboard", parent="root", status="in_progress"))
    s.write_node("s1", TaskNode(id="d", title="Write docs", parent="root", status="todo"))
    return s


def test_orientation_block_marks_current_lists_done_and_upcoming(tmp_path):
    s = _plan(tmp_path)
    block = s.orientation_block("s1", "c", goal="Build a todo app\nsecond line ignored")
    assert "Project: Build a todo app" in block           # first non-empty brief line only
    assert 'Progress: task 3/4 — now: "Add dashboard"' in block
    assert "✓ Set up project — scaffolded the app  [files: app.py, README.md]" in block
    assert "✓ Add login — added login form" in block      # empty result_files → no [files:]
    assert "[files:" not in block.split("Add login")[1].split("\n")[0]
    assert "Upcoming: Write docs" in block                # not-done leaves after current


def test_orientation_block_first_leaf_returns_empty(tmp_path):
    s = _store(tmp_path)
    s.write_node("s1", TaskNode(id="root", title="root", children=["a", "b"]))
    s.write_node("s1", TaskNode(id="a", title="First", parent="root", status="in_progress"))
    s.write_node("s1", TaskNode(id="b", title="Second", parent="root", status="todo"))
    assert s.orientation_block("s1", "a", goal="anything") == ""   # nothing done → no brief


def test_orientation_block_empty_result_shows_title_only(tmp_path):
    s = _store(tmp_path)
    s.write_node("s1", TaskNode(id="root", title="root", children=["a", "b"]))
    s.write_node("s1", TaskNode(id="a", title="Done thing", parent="root", status="done"))  # no result
    s.write_node("s1", TaskNode(id="b", title="Current", parent="root", status="in_progress"))
    block = s.orientation_block("s1", "b")
    assert "✓ Done thing" in block
    assert "Done thing —" not in block                    # no " — result" dangling


def test_orientation_block_omits_project_line_when_no_goal(tmp_path):
    s = _plan(tmp_path)
    block = s.orientation_block("s1", "c")
    assert "Project:" not in block
    assert "Progress: task 3/4" in block


def test_orientation_block_caps_file_list_at_six(tmp_path):
    s = _store(tmp_path)
    files = [f"f{i}.py" for i in range(9)]
    s.write_node("s1", TaskNode(id="root", title="root", children=["a", "b"]))
    s.write_node("s1", TaskNode(id="a", title="Big", parent="root", status="done",
                                result="touched many files", result_files=files))
    s.write_node("s1", TaskNode(id="b", title="Now", parent="root", status="in_progress"))
    block = s.orientation_block("s1", "b")
    assert "f0.py, f1.py, f2.py, f3.py, f4.py, f5.py +3 more" in block
    assert "f6.py" not in block


def test_orientation_block_caps_done_list_and_prefixes_omitted(tmp_path):
    s = _store(tmp_path)
    kids = [f"k{i}" for i in range(12)]
    s.write_node("s1", TaskNode(id="root", title="root", children=kids + ["cur"]))
    for i in range(12):
        s.write_node("s1", TaskNode(id=f"k{i}", title=f"Task {i}", parent="root",
                                    status="done", result=f"did {i}"))
    s.write_node("s1", TaskNode(id="cur", title="Current", parent="root", status="in_progress"))
    block = s.orientation_block("s1", "cur")
    assert "(earlier tasks omitted)" in block
    assert "Task 0" not in block                          # oldest dropped
    assert "Task 11" in block                             # most recent 8 kept
    assert block.count("✓") == 8                          # done list capped at 8


def test_orientation_block_result_is_bounded(tmp_path):
    s = _store(tmp_path)
    s.write_node("s1", TaskNode(id="root", title="root", children=["a", "b"]))
    s.write_node("s1", TaskNode(id="a", title="Verbose", parent="root", status="done",
                                result="Z" * 500))        # already-stored long result
    s.write_node("s1", TaskNode(id="b", title="Now", parent="root", status="in_progress"))
    block = s.orientation_block("s1", "b")
    # each done line stays bounded (result re-capped defensively in the block)
    done_line = [ln for ln in block.splitlines() if "Verbose" in ln][0]
    assert len(done_line) <= 340                          # "  ✓ Verbose — " + <=300


def test_orientation_block_no_llm_pure_read(tmp_path):
    # Deterministic: same inputs → identical output, and no attribute access beyond the store.
    s = _plan(tmp_path)
    assert s.orientation_block("s1", "c", goal="G") == s.orientation_block("s1", "c", goal="G")


def test_orientation_injection_contract(tmp_path):
    # Mirrors run_leaf's prepend: task = block + "\n\n" + task when block is non-empty.
    s = _plan(tmp_path)

    def inject(block: str, task: str) -> str:
        return f"{block}\n\n{task}" if block else task

    base_task = "Add dashboard\n\nbody\n\nAcceptance criterion: works"
    injected = inject(s.orientation_block("s1", "c", goal="Build a todo app"), base_task)
    assert injected.startswith("Project: Build a todo app")     # brief comes first
    assert injected.endswith(base_task)                          # original task preserved verbatim

    # First leaf of a fresh plan → empty block → task byte-identical to today.
    s2 = _store(tmp_path / "x")
    s2.write_node("s1", TaskNode(id="root", title="root", children=["a"]))
    s2.write_node("s1", TaskNode(id="a", title="First", parent="root", status="in_progress"))
    assert inject(s2.orientation_block("s1", "a", goal="G"), base_task) == base_task


def test_components_roundtrip(tmp_path):
    s = _store(tmp_path)
    s.write_node("s1", TaskNode(id="t1", title="Render", components=["render"]))
    assert s.get_node("s1", "t1").components == ["render"]


def test_node_file_written_before_components_existed_parses_unscoped(tmp_path):
    s = _store(tmp_path)
    s.write_node("s1", TaskNode(id="t1", title="Render"))
    p = tmp_path / "proj" / "blueprints" / "s1" / "t1.md"
    p.write_text(p.read_text().replace("components: []\n", ""), encoding="utf-8")
    n = s.get_node("s1", "t1")
    assert n.components == [] and n.title == "Render"      # old trees keep working, unscoped


def test_decompose_children_inherit_the_parents_component(tmp_path):
    # a context-driven split must not silently drop the boundary the parent ran under
    s = _store(tmp_path)
    s.write_node("s1", TaskNode(id="p", title="Big", components=["render"]))
    s.decompose("s1", "p", [TaskNode(id="a", title="A"),
                            TaskNode(id="b", title="B", components=["upload"])])
    assert s.get_node("s1", "a").components == ["render"]   # inherited
    assert s.get_node("s1", "b").components == ["upload"]   # explicit wins


# --- The blueprints directory keeps itself out of the repository -----------------------------
#
# `.glyph/` holds two different kinds of thing: what the REPOSITORY declares about itself
# (dev-env.yaml, journeys/*.yaml — hand-written, reviewed, and the only record of how some repos
# start) and what GLYPH remembers while working (task trees, per session and per machine). The
# declarations belong in git; a task tree does not. Rather than ask every repository for a
# .gitignore rule, the state excludes itself — the same trick `_baseline_dir` already uses for its
# sidecar: "the sidecar folder ignores itself".

def test_blueprints_directory_ignores_itself_so_glyph_can_be_committed(tmp_path):
    s = _store(tmp_path)
    s.write_node("s1", TaskNode(id="root", title="root"))
    ignore = tmp_path / "proj" / "blueprints" / ".gitignore"
    assert ignore.is_file()
    assert ignore.read_text() == "*\n"


def test_an_existing_blueprints_gitignore_is_left_alone(tmp_path):
    """A user who wrote their own rule there keeps it — this never overwrites, only supplies."""
    s = _store(tmp_path)
    d = tmp_path / "proj" / "blueprints"
    d.mkdir(parents=True)
    (d / ".gitignore").write_text("# mine\n*.md\n")
    s.write_node("s1", TaskNode(id="root", title="root"))
    assert (d / ".gitignore").read_text() == "# mine\n*.md\n"


def test_part_survives_a_write_and_read(tmp_path):
    s = _store(tmp_path)
    s.write_node("s1", TaskNode(id="root", title="rename the field", part="api"))
    assert s.get_node("s1", "root").part == "api"


def test_a_node_written_before_part_existed_reads_as_empty(tmp_path):
    """Back-compat: every task file on disk today has no `part:` line. It must parse, not raise,
    and must not invent a repository — "" means "this project has one, or nobody said"."""
    s = _store(tmp_path)
    d = tmp_path / "proj" / "blueprints" / "s1"
    d.mkdir(parents=True)
    (d / "root.md").write_text(
        "---\nid: root\ntitle: old node\nstatus: todo\nparent: \nchildren: \n---\n\nbody\n",
        encoding="utf-8")
    n = s.get_node("s1", "root")
    assert n.part == "" and n.title == "old node"


def test_after_roundtrips_none_empty_and_ids(tmp_path):
    s = _store(tmp_path)
    s.write_node("s1", TaskNode(id="a", title="A"))
    s.write_node("s1", TaskNode(id="b", title="B", after=[]))
    s.write_node("s1", TaskNode(id="c", title="C", after=["a", "b"]))
    assert s.get_node("s1", "a").after is None
    assert s.get_node("s1", "b").after == []
    assert s.get_node("s1", "c").after == ["a", "b"]


def test_node_file_written_before_after_existed_reads_as_unstated(tmp_path):
    s = _store(tmp_path)
    s.write_node("s1", TaskNode(id="t1", title="Render", after=[]))
    p = tmp_path / "proj" / "blueprints" / "s1" / "t1.md"
    text = p.read_text()
    assert "after: []\n" in text
    p.write_text(text.replace("after: []\n", ""), encoding="utf-8")
    assert s.get_node("s1", "t1").after is None          # not [] — "not said"


def test_a_garbled_after_line_reads_as_unstated(tmp_path):
    s = _store(tmp_path)
    s.write_node("s1", TaskNode(id="t1", title="Render", after=["x"]))
    p = tmp_path / "proj" / "blueprints" / "s1" / "t1.md"
    p.write_text(p.read_text().replace('after: ["x"]\n', 'after: {oops\n'), encoding="utf-8")
    assert s.get_node("s1", "t1").after is None
