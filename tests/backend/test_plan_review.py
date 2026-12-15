"""The plan acceptance gate. The failure it exists to catch: a one-node tree ("write a doc")
executed and reported the whole project done."""
from glyph.knowledge.blueprint import TaskNode
from glyph.knowledge.components import Component
from glyph.knowledge.plan_review import MIN_LEAVES, plan_review, render_problems


def _tree(*nodes):
    return list(nodes)


def _codes(review, severity=None):
    return [p.code for p in review.problems if severity is None or p.severity == severity]


def _full_plan():
    return _tree(
        TaskNode(id="01-architecture", title="Design the solution", acceptance="doc exists",
                 checks=[{"type": "file_exists", "path": "docs/architecture.md"}]),
        TaskNode(id="02-implementation", title="Build the features", acceptance="app runs"),
        TaskNode(id="03-test", title="Verify everything", acceptance="suite green"),
    )


# ---- shape ----------------------------------------------------------------
def test_an_empty_tree_is_an_error():
    r = plan_review([])
    assert not r.ok and _codes(r) == ["empty-tree"]


def test_yesterdays_failure_a_single_leaf_is_rejected():
    r = plan_review(_tree(TaskNode(id="01-architecture", title="Write the architecture doc",
                                   acceptance="docs/architecture.md exists")))
    assert not r.ok
    assert "degenerate-tree" in _codes(r, "error")
    assert MIN_LEAVES == 2


def test_a_real_plan_passes():
    r = plan_review(_full_plan())
    assert r.ok and _codes(r, "error") == []


def test_only_leaves_count_toward_degeneracy():
    # a parent with one child is still one executable task
    parent = TaskNode(id="01-phase", title="Phase", children=["01-phase-a"])
    child = TaskNode(id="01-phase-a", title="Only task", parent="01-phase")
    r = plan_review(_tree(parent, child))
    assert "degenerate-tree" in _codes(r, "error")


# ---- components -----------------------------------------------------------
def _comps():
    return [Component(id="api", name="Api", paths=["src/api"]),
            Component(id="ui", name="Ui", paths=["src/ui"])]


def test_a_component_without_tasks_is_an_error():
    nodes = _full_plan()
    nodes[1].components = ["api"]
    r = plan_review(nodes, components=_comps())
    errs = [p for p in r.problems if p.code == "component-uncovered"]
    assert len(errs) == 1 and errs[0].component_id == "ui"


def test_all_components_covered_is_clean():
    nodes = _full_plan()
    nodes[1].components = ["api", "ui"]
    r = plan_review(nodes, components=_comps())
    assert "component-uncovered" not in _codes(r)


def test_an_unknown_component_id_is_an_error():
    nodes = _full_plan()
    nodes[0].components = ["ghost"]
    nodes[1].components = ["api", "ui"]
    r = plan_review(nodes, components=_comps())
    assert "unknown-component" in _codes(r, "error")


def test_no_manifest_skips_component_checks_entirely():
    r = plan_review(_full_plan(), components=[])
    assert "component-uncovered" not in _codes(r) and "unknown-component" not in _codes(r)


# ---- checks ---------------------------------------------------------------
def test_a_check_with_unknown_type_is_an_error():
    nodes = _full_plan()
    nodes[1].checks = [{"type": "exists", "path": "x"}]      # typo'd type never runs
    r = plan_review(nodes)
    assert "malformed-check" in _codes(r, "error")


def test_a_check_missing_its_required_field_is_an_error():
    nodes = _full_plan()
    nodes[1].checks = [{"type": "command"}]                  # no cmd/command
    r = plan_review(nodes)
    assert "malformed-check" in _codes(r, "error")


def test_command_accepts_either_key():
    nodes = _full_plan()
    nodes[1].checks = [{"type": "command", "command": "npm test"}]
    nodes[2].checks = [{"type": "command", "cmd": "pytest -q"}]
    assert "malformed-check" not in _codes(plan_review(nodes))


# ---- warnings (never block) ----------------------------------------------
def test_missing_lifecycle_phase_is_a_warning_not_an_error():
    nodes = _tree(TaskNode(id="01-a", title="Do thing one"),
                  TaskNode(id="02-b", title="Do thing two"))
    r = plan_review(nodes)
    assert r.ok                                              # warnings alone never block
    assert "no-lifecycle-phase" in _codes(r, "warning")


def test_an_unverifiable_leaf_is_a_warning():
    nodes = _full_plan()
    nodes[1].acceptance = ""
    r = plan_review(nodes)
    assert r.ok and "leaf-unverifiable" in _codes(r, "warning")


def test_unordered_ids_is_a_warning():
    nodes = _tree(TaskNode(id="build", title="Build the app"),
                  TaskNode(id="arch", title="Design it"),
                  TaskNode(id="test", title="Verify it"))
    r = plan_review(nodes)
    assert "unordered-ids" in _codes(r, "warning")


def test_docs_only_plan_is_a_warning_when_scope_implies_code():
    nodes = _tree(TaskNode(id="01-architecture", title="Design", components=[]),
                  TaskNode(id="02-implementation", title="Write the manual"),
                  TaskNode(id="03-test", title="Review the manual"))
    comps = [Component(id="engine", name="Engine", paths=["src/engine"])]
    scope = [{"key": "technology", "value": "Three.js", "skipped": False}]
    r = plan_review(nodes, scope, comps)
    # engine is uncovered (error) AND the plan touches no code component (warning)
    assert "docs-only-plan" in _codes(r, "warning")


def test_a_docs_project_is_not_flagged():
    # no technology scoped → an honest "write me a report" plan raises no artifact warning
    nodes = _full_plan()
    r = plan_review(nodes, scope=[{"key": "purpose", "value": "a report", "skipped": False}])
    assert "docs-only-plan" not in _codes(r)


# ---- rendering ------------------------------------------------------------
def test_render_problems_is_deterministic_and_actionable():
    r = plan_review(_tree(TaskNode(id="01-architecture", title="Write the doc")))
    a, b = render_problems(r), render_problems(r)
    assert a == b
    assert "REJECTED" in a and "task_write" in a


def test_render_problems_empty_for_a_clean_plan():
    nodes = _full_plan()
    r = plan_review(nodes)
    if r.problems:                                            # warnings may exist
        assert "REJECTED" not in render_problems(r)
    assert render_problems(plan_review(nodes)) == render_problems(plan_review(nodes))


# ── Godot on Fennara: an acceptance the run is not allowed to satisfy ─────────────────────────
# The five strings below are verbatim from a real 53-task plan (2026-09-05). Eleven of its tasks
# were gated on the command line; the run wrote the work through Fennara, went to satisfy
# "parse clean via --check-only", and was halted hours in. The plan review is where that is caught.

_REAL_CLI_ACCEPTANCES = [
    "GameState.gd parses clean (Godot --check-only); it is registered as an autoload in project.godot",
    "All custom Resource classes parse clean via --check-only; one example .tres of each loads",
    "Main scene exists and loads headlessly; `--check-only` on its script passes and a Fennara "
    "validate_scene reports no structural errors",
    "The project opens cleanly in Godot 4.7 editor headless, exports a desktop build",
    "a shader file passes --check-only",
]


def test_a_fennara_project_rejects_an_acceptance_gated_on_the_cli():
    for acc in _REAL_CLI_ACCEPTANCES:
        plan = _full_plan() + [TaskNode(id="godot-task", title="Data resources", acceptance=acc)]
        review = plan_review(plan, godot_fennara=True)
        assert "godot-cli-acceptance" in _codes(review, "error"), acc
        assert review.ok is False, acc          # only an error sends the run back to planning


def test_naming_fennara_validate_scene_does_not_save_a_cli_gate():
    """The real 'Main scene' task named validate_scene AND `--check-only` in one sentence. Naming a
    lawful tool somewhere in the line does not make the unlawful half runnable."""
    plan = _full_plan() + [TaskNode(
        id="main-scene", title="Main scene",
        acceptance="`--check-only` on its script passes and a Fennara validate_scene reports no "
                   "structural errors")]
    assert "godot-cli-acceptance" in _codes(plan_review(plan, godot_fennara=True), "error")


def test_an_acceptance_naming_only_fennara_tools_passes():
    plan = _full_plan() + [TaskNode(
        id="godot-task", title="Data resources",
        acceptance="script_diagnostics reports every file under resources/ clean, and one .tres of "
                   "each kind loads")]
    assert "godot-cli-acceptance" not in _codes(plan_review(plan, godot_fennara=True))


def test_the_same_plan_is_untouched_on_the_cli_backend():
    """The rule is the Fennara backend's, not Godot's. On `cli` the command line IS the way."""
    plan = _full_plan() + [TaskNode(id="godot-task", title="Data resources",
                                    acceptance="All Resource classes parse clean via --check-only")]
    assert "godot-cli-acceptance" not in _codes(plan_review(plan, godot_fennara=False))


def test_the_problem_text_names_the_tools_and_the_one_exception():
    plan = _full_plan() + [TaskNode(id="godot-task", title="x",
                                    acceptance="loads headlessly")]
    text = render_problems(plan_review(plan, godot_fennara=True))
    assert "script_diagnostics" in text and "validate_scene" in text
    assert "export" in text          # the one thing the CLI is still allowed to do
