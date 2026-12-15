"""A task that was split is still checked, piece by piece.

Your run split "Main-menu shell over the live scene" into four children after 70 minutes. The nine
original tasks each carry a machine check — `cd global-front && npm run build` — and all four
children carried NONE: only prose for a model to read. So where the parent was judged by a command
that either runs or does not, each child is judged by a description.

That is the difference between a developer saying "done" and a developer showing you a green build,
and it is caught late: the parent's own check only runs once all four children are finished, so a
child that broke the build is found four tasks after the one that broke it.

Two changes: the decomposer is asked for a check per child, and where it does not give one the
child inherits the parent's — a floor, not a ceiling.
"""
from glyph.agent.engine import checks_for_child
from glyph.knowledge.blueprint import TaskNode


PARENT = TaskNode(id="09-menu-shell", title="Main-menu shell",
                  checks=[{"type": "command", "command": "cd global-front && npm run build"}])


def test_a_child_with_no_check_of_its_own_inherits_the_parents():
    assert checks_for_child({}, PARENT) == PARENT.checks


def test_a_child_that_brought_its_own_keeps_it():
    own = [{"type": "file_exists", "path": "src/menu/Overlay.js"}]
    assert checks_for_child({"checks": own}, PARENT) == own


def test_a_parent_with_no_check_gives_the_child_nothing_to_inherit():
    assert checks_for_child({}, TaskNode(id="x", title="x")) == []


def test_rubbish_from_the_model_is_not_taken_as_a_check():
    """A local model returning a string, or a list of strings, must not become a check the
    executor then tries to run."""
    for bad in ("npm run build", ["npm run build"], [{"no_type": 1}], 42, None):
        assert checks_for_child({"checks": bad}, PARENT) == PARENT.checks


def test_a_check_needs_the_shape_the_runner_understands():
    ok = [{"type": "command", "command": "npm test"}]
    assert checks_for_child({"checks": ok}, PARENT) == ok
    assert checks_for_child({"checks": [{"type": "command"}]}, PARENT) == PARENT.checks


def test_the_decomposer_is_asked_for_one():
    import inspect
    import re
    from glyph.agent.engine import Engine
    src = re.sub(r"\s+", " ", inspect.getsource(Engine._architect_decompose))
    assert "checks" in src, "the prompt has to ask for a check per child"
    assert "checks_for_child(" in src, "and the answer has to reach the node"


def test_a_split_child_really_carries_a_check(tmp_path):
    """End to end through the real store: decompose and read the children back off disk."""
    from glyph.knowledge.blueprint import BlueprintStore

    bp = BlueprintStore(str(tmp_path / "p"))
    bp.write_node("s1", TaskNode(id="root", title="root", children=["09"]))
    bp.write_node("s1", TaskNode(id="09", title="Menu", parent="root", checks=PARENT.checks))
    kids = [TaskNode(id="a", title="Overlay", checks=checks_for_child({}, bp.get_node("s1", "09"))),
            TaskNode(id="b", title="State machine",
                     checks=checks_for_child({"checks": [{"type": "command", "command": "npm test"}]},
                                             bp.get_node("s1", "09")))]
    bp.decompose("s1", "09", kids)

    assert bp.get_node("s1", "a").checks == PARENT.checks
    assert bp.get_node("s1", "b").checks == [{"type": "command", "command": "npm test"}]
