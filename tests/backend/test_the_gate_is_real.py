"""Two holes that let a milestone read green over an app that did not work.

Both measured on the Milestone 5 plan (session 2419e930, project /Users/alice/web/llmtest/cc):

1. A TASK GRADED ITSELF. m5-01's commit 01e7cb1 added `scripts/verify-war-terrain.mjs` AND the
   `package.json` entry that runs it. The gate that then closed the task was `npm run verify:all`
   — which runs that very script. The test asserted the heightfield mathematics against a stub rig,
   so it was green while the real camera never drove anything. Four more tasks did the same.

2. A CONTAINER WAS NEVER CHECKED. m5-00 is the only node in the whole tree whose acceptance names
   the visible outcome — the terrain rising. It declares two checks of its own. Its `check_results`
   is empty: a parent is rolled up to done the moment its children are, and nothing ever runs its
   checks or reads its acceptance. That is where "milestone 5 is solved" was born.

A check a task wrote is still real and a failure still fails; what it may no longer do is CLOSE the
task on its own, silencing the one judge that can open the app. How a finished plan's milestones are
then judged — and what blocks — lives in test_the_three_open_ends.py.
"""
import pytest

from glyph.agent.accept_runner import accept_verdict, self_authored, unverified_container


# ── 1. a task must not write its own gate ──────────────────────────────────────────────────────

def test_the_real_case_it_was_written_for():
    """m5-01, exactly: the task added the script and the package.json entry that runs it, and
    `npm run verify:all` then closed it."""
    why = self_authored("cd global-front && npm run verify:all",
                        ["global-front/package.json", "global-front/scripts/verify-war-terrain.mjs"])
    assert why
    assert "package.json" in why


def test_a_check_that_runs_a_file_the_task_wrote():
    why = self_authored("node scripts/verify-war-terrain.mjs",
                        ["global-front/scripts/verify-war-terrain.mjs"])
    assert "verify-war-terrain.mjs" in why


@pytest.mark.parametrize("command, changed", [
    # The project's own suite, untouched by this task: independent evidence.
    ("npm test", ["src/core/camera.js"]),
    ("pytest -q", ["glyph/agent/loop.py"]),
    ("cd global-front && npm run verify:all", ["global-front/src/layers/terrain.js"]),
    ("npm run build", []),
    # A short name must not match half the command line by accident.
    ("pytest -q", ["scripts/test"]),
    ("npm run build", ["bin/run"]),
    # A basename must appear AS a path, not inside a longer one.
    ("pytest tests/test_engine.py", ["glyph/engine.py"]),
    ("node scripts/prerun.mjs", ["scripts/run.mjs"]),
    # Somebody else's code that happens to be dirty in the tree is not this task's work.
    ("npm run verify:all", ["node_modules/left-pad/package.json"]),
])
def test_a_check_the_task_did_not_touch_is_independent(command, changed):
    assert self_authored(command, changed) == ""


def test_a_task_that_only_edited_the_manifest_still_counts_as_self_authored():
    """A false positive here costs one verification, never a block — and the alternative is that
    editing package.json is a way to buy a gate that cannot fail."""
    assert self_authored("npm run verify:all", ["package.json"])


# ── what the verdict does with it ──────────────────────────────────────────────────────────────

def _r(name, passed=True, type_="command"):
    return {"type": type_, "name": name, "command": name, "passed": passed}


def test_a_pass_that_rests_only_on_the_task_s_own_check_does_not_close_it():
    passed, warnings, independent = accept_verdict(
        [_r("npm run verify:all")], is_own=lambda r: r["name"] == "npm run verify:all")
    assert passed is True                 # nothing failed: it is not a rejection
    assert independent is False           # but nothing independent vouched for it either
    assert any("wrote" in w or "own" in w for w in warnings)


def test_one_independent_check_is_enough_to_close_it():
    passed, warnings, independent = accept_verdict(
        [_r("npm run verify:all"), _r("npm test")], is_own=lambda r: r["name"] == "npm run verify:all")
    assert passed is True and independent is True


def test_a_failing_check_still_fails_even_when_the_task_wrote_it():
    """Marking your own homework does not earn you the benefit of the doubt in the other
    direction: a test you wrote that FAILS is a fact about the work."""
    passed, _w, _i = accept_verdict([_r("npm run verify:all", passed=False)],
                                    is_own=lambda r: True)
    assert passed is False


def test_the_file_it_just_wrote_is_not_evidence_that_it_wrote_it():
    """A file_exists on a file the task created is the purest self-grading there is: the task wrote
    the file, and the check asks whether the file is there. Judging only COMMANDS left that one
    closing a leaf on its own."""
    from glyph.agent.accept_runner import self_authored_check
    result = {"type": "file_exists", "name": "x", "path": "src/layers/terrain.js", "passed": True}
    assert self_authored_check(result, ["src/layers/terrain.js"])
    assert self_authored_check(result, ["src/core/camera.js"]) == ""


def test_two_checks_that_share_a_name_are_judged_one_by_one():
    """`run_checks` names an unnamed check after its TYPE, so several are literally called
    "command". Keying the self-authored set by name let one flagged check condemn every other."""
    own = {"type": "command", "name": "command", "command": "node scripts/mine.mjs", "passed": True}
    other = {"type": "command", "name": "command", "command": "npm test", "passed": True}
    passed, _w, independent = accept_verdict(
        [own, other], is_own=lambda r: r["command"] == "node scripts/mine.mjs")
    assert passed is True and independent is True      # `npm test` still vouches for the work


def test_nothing_to_own_means_nothing_to_doubt():
    """Called with no self-authored names at all — the common case, and every pre-existing caller —
    a green check vouches for the task exactly as it always did."""
    passed, warnings, independent = accept_verdict([_r("npm test")])
    assert passed is True and independent is True and warnings == []


# ── 2. a container must be checked before it is called done ────────────────────────────────────

class _Node:
    def __init__(self, id, acceptance="", checks=None, results=None, children=("a",)):
        self.id = id
        self.acceptance = acceptance
        self.checks = list(checks or [])
        self.check_results = list(results or [])
        self.children = list(children)


def test_the_container_that_carried_the_whole_promise():
    """m5-00: two declared checks, `check_results: []`, rolled to done because its six children
    were. Its acceptance is the only place the visible outcome was ever written down."""
    node = _Node("m5-00",
                 acceptance="Terrænet rejser sig når krigen starter og fylder rammen.",
                 checks=[{"type": "file_exists", "path": "global-front/src/core/camera.js"}],
                 results=[])
    why = unverified_container(node)
    assert why
    assert "m5-00" in why or "checks" in why.lower()


def test_a_container_whose_checks_actually_ran_is_fine():
    node = _Node("m5-00", checks=[{"type": "command", "cmd": "npm test"}],
                 results=[{"type": "command", "name": "npm test", "passed": True, "container": True}])
    assert unverified_container(node) == ""


def test_a_file_that_was_there_all_along_is_not_a_test_of_a_promise():
    """m5-00's two declared checks were both `file_exists` on files that existed before the
    milestone began. Letting them stand as its verdict would write a permanently-green record over
    the one claim nobody ever tested."""
    node = _Node("m5-00", acceptance="Terrænet rejser sig og fylder rammen.",
                 checks=[{"type": "file_exists", "path": "src/core/camera.js"}],
                 results=[{"type": "file_exists", "name": "camera.js", "passed": True}])
    assert unverified_container(node)


def test_a_container_that_only_declared_structure_is_satisfied_by_structure():
    """No promise in prose, just "these files should exist" — and they do. Nothing is owed."""
    node = _Node("m5-00", checks=[{"type": "file_exists", "path": "x.js"}],
                 results=[{"type": "file_exists", "name": "x", "passed": True, "container": True}])
    assert unverified_container(node) == ""


def test_a_container_that_promised_nothing_and_declared_nothing_is_fine():
    """Most containers are just grouping. Only one that made a promise of its own is owed a check —
    inventing a requirement from an empty node is how a gate blocks finished work."""
    assert unverified_container(_Node("m5-00")) == ""


def test_a_leaf_is_not_a_container():
    assert unverified_container(_Node("m5-01", acceptance="something visible", children=[])) == ""


def test_a_container_with_an_acceptance_and_no_checks_is_still_owed_a_look():
    """The m5-00 shape without the declared checks: a promise nobody ever tested."""
    node = _Node("m5-00", acceptance="Terrænet rejser sig og fylder rammen.", checks=[], results=[])
    assert unverified_container(node)
