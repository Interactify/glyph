"""The code-side phase machine for project builds. The model executes a phase; it never again
diagnoses which phase it is in from prose."""
from glyph.agent.plan_phases import (COMPONENTS_AND_TREE_INSTRUCTION, GODOT_FENNARA_VERIFICATION,
                                     PlanPhase, phase_instruction, phase_notice, plan_phase)


# ---- the resolver ---------------------------------------------------------
def test_scope_first():
    assert plan_phase(scope_complete=False, has_working_dir=False,
                      components_complete=False, node_count=0) == "scope"


def test_scope_incomplete_wins_even_with_a_tree():
    # a stray tree must not skip scoping — scope is the interactive phase
    assert plan_phase(scope_complete=False, has_working_dir=True,
                      components_complete=True, node_count=5) == "scope"


def test_components_after_scope():
    assert plan_phase(scope_complete=True, has_working_dir=True,
                      components_complete=False, node_count=0) == "components"


def test_no_working_dir_resolves_to_components_which_starts_with_brief():
    # the manifest lives IN the repo, so no working dir → the components phase (whose
    # instruction says to call `brief` first)
    assert plan_phase(scope_complete=True, has_working_dir=False,
                      components_complete=False, node_count=0) == "components"
    assert "call `brief` first" in phase_instruction("components")


def test_tree_after_components():
    assert plan_phase(scope_complete=True, has_working_dir=True,
                      components_complete=True, node_count=0) == "tree"


def test_ready_when_everything_exists():
    assert plan_phase(scope_complete=True, has_working_dir=True,
                      components_complete=True, node_count=7) == "ready"


# ---- the instructions -----------------------------------------------------
def test_each_phase_gets_exactly_its_own_instruction():
    scope, comps, tree = (phase_instruction("scope"), phase_instruction("components"),
                          phase_instruction("tree"))
    assert "scope_set" in scope and "task_write" not in scope
    assert "component_write" in comps and "task_write" not in comps
    assert "task_write" in tree and "component_write" not in tree
    assert phase_instruction("ready") == ""


def test_no_instruction_asks_the_model_to_diagnose_its_phase():
    # the whole point: self-diagnosis prose is gone
    for phase in ("scope", "components", "tree"):
        text = phase_instruction(phase)
        assert "run this phase if" not in text.lower()
        assert "determine which phase" not in text.lower()


def test_the_tree_instruction_demands_completeness():
    text = phase_instruction("tree")
    assert "COMPLETE task tree" in text
    assert "single task is not a plan" in text
    assert "Every component in the manifest gets" in text


def test_review_problems_are_appended_to_a_tree_rerun():
    text = phase_instruction("tree", problems="- The plan has 1 executable task(s)")
    assert "THE CURRENT TREE WAS REVIEWED" in text
    assert "1 executable task(s)" in text
    # and never to other phases
    assert "REVIEWED" not in phase_instruction("components", problems="x")


def test_large_model_collapses_components_and_tree_into_one_run():
    text = phase_instruction("components", large_model=True)
    assert text == COMPONENTS_AND_TREE_INSTRUCTION
    assert "component_write" in text and "task_write" in text
    assert "STOP here" not in text.split("continue directly")[0]   # the mid-STOP was removed
    # small models keep the separate phases
    assert "task_write" not in phase_instruction("components", large_model=False)


def test_phase_notices_are_human_readable():
    for phase in ("scope", "components", "tree", "ready"):
        n = phase_notice(phase)
        assert "Project build" in n


# ---- Godot-on-Fennara verification paragraph -------------------------------
def test_godot_fennara_paragraph_appears_in_the_tree_phase():
    text = phase_instruction("tree", godot_fennara=True)
    assert "script_diagnostics" in text
    assert "validate_scene" in text
    assert "get_scene_tree" in text
    assert "screenshot_scene" in text
    assert "runtime_session" in text and "runtime_script" in text
    assert "Leave `checks` EMPTY" in text
    assert "the game launches" in text


def test_godot_fennara_paragraph_absent_by_default():
    # the flag defaults to False — every existing caller that doesn't pass it is unaffected
    text = phase_instruction("tree")
    assert "script_diagnostics" not in text
    assert GODOT_FENNARA_VERIFICATION not in text


def test_godot_fennara_paragraph_absent_for_non_godot_projects():
    # a caller must explicitly say this run is Godot-on-Fennara; passing False (a non-Godot or
    # non-fennara-backend project) must never inject it
    text = phase_instruction("tree", godot_fennara=False)
    assert GODOT_FENNARA_VERIFICATION not in text


def test_godot_fennara_paragraph_absent_from_scope_and_components_phases():
    # only the tree (or the large-model collapsed components+tree) phase writes tasks
    assert GODOT_FENNARA_VERIFICATION not in phase_instruction("scope", godot_fennara=True)
    assert GODOT_FENNARA_VERIFICATION not in phase_instruction("components", godot_fennara=True)


def test_godot_fennara_paragraph_present_in_large_model_collapsed_run():
    # the large tier collapses components+tree into one run, and that run still writes tasks
    text = phase_instruction("components", large_model=True, godot_fennara=True)
    assert GODOT_FENNARA_VERIFICATION in text
    assert "component_write" in text and "task_write" in text


def test_godot_fennara_paragraph_sits_with_the_acceptance_and_checks_guidance():
    # inserted where the tree instruction already explains acceptance/checks, not bolted onto the
    # end after the STOP line
    text = phase_instruction("tree", godot_fennara=True)
    before_paragraph, _, after_paragraph = text.partition(GODOT_FENNARA_VERIFICATION)
    assert "Attach `checks` to every machine-verifiable task" in before_paragraph
    assert "Do NOT execute, delegate, or verify anything yourself." in after_paragraph
    assert "STOP when the WHOLE tree is written" in after_paragraph


def test_godot_fennara_paragraph_combines_with_review_problems():
    text = phase_instruction("tree", godot_fennara=True, problems="- fix the thing")
    assert GODOT_FENNARA_VERIFICATION in text
    assert "THE CURRENT TREE WAS REVIEWED" in text
    assert "fix the thing" in text


def test_existing_tree_instruction_content_survives_the_godot_fennara_addition():
    # a future edit to this paragraph must not quietly gut the pre-existing tree instruction
    text = phase_instruction("tree", godot_fennara=True)
    assert "COMPLETE task tree" in text
    assert "single task is not a plan" in text
    assert "Every component in the manifest gets" in text
    assert "Give each task a clear `acceptance`" in text
    assert "Keep each task SMALL" in text
    assert "`command`: a shell command that must exit 0" in text


def test_phase_instruction_existing_call_shapes_still_work():
    # every pre-existing call shape (no kwargs, large_model alone, problems alone, both) keeps
    # working after adding the new keyword-only godot_fennara parameter
    assert phase_instruction("scope") != ""
    assert phase_instruction("components", large_model=True) == COMPONENTS_AND_TREE_INSTRUCTION
    assert "THE CURRENT TREE WAS REVIEWED" in phase_instruction("tree", problems="x")
    assert phase_instruction("ready") == ""


# ---- ledger-backed sessions -------------------------------------------------
def test_legacy_session_is_unchanged_by_the_new_inputs():
    assert plan_phase(scope_complete=True, has_working_dir=True, components_complete=True,
                      node_count=7) == "ready"


def test_unconfirmed_ledger_keeps_scope_even_with_a_tree():
    # "plan the rest" on a built project: the tree exists, the interview has not finished
    assert plan_phase(scope_complete=True, has_working_dir=True, components_complete=True,
                      node_count=12, ledger_active=True, ledger_confirmed=False) == "scope"


def test_confirmed_ledger_with_uncovered_requirements_goes_to_tree():
    assert plan_phase(scope_complete=True, has_working_dir=True, components_complete=True,
                      node_count=12, ledger_active=True, ledger_confirmed=True,
                      ledger_uncovered=True) == "tree"


def test_ledger_scope_instruction_is_the_area_loop():
    text = phase_instruction("scope", ledger=True)
    assert "ask_area" in text and "area_settle" in text and "scope_confirm" in text
    assert "scope_set" not in text          # dimensions are drafted by code now
