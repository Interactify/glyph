"""Seventy minutes of work left no trace, because the leaf split instead of finishing.

A run's events are held in memory and written at boundaries. There are flushes for a leaf that is
DONE (`_on_done`) and for one that is BLOCKED — and none for one that SPLITS or gets STUCK. Those
paths run `continue` and the leaf's whole record stays in memory until the run ends.

On a real run: "Main-menu shell over the live scene" worked for 70 minutes, hit its context budget,
split into four children — and persisted zero tool events, zero messages, zero of the screenshots
the user watched it take. The run later died, and the memory went with it. The screenshots were
never "missing"; they had never been written.

A boundary is a boundary. If the walk is at one, the record goes to disk.
"""
import inspect
import re

from glyph.agent.engine import Engine
from glyph.agent.plan_executor import execute_plan
from glyph.knowledge.blueprint import BlueprintStore, TaskNode
from glyph import config


def _tree(tmp_path):
    s = BlueprintStore(str(tmp_path / "p"))
    s.write_node("s1", TaskNode(id="root", title="root", children=["a"]))
    s.write_node("s1", TaskNode(id="a", title="Task a", parent="root"))
    return s


async def test_the_split_hook_writes_the_leafs_record_down(tmp_path):
    """The walk has to have told somebody before it moves on — proved by driving the real walk."""
    flushed: list = []

    async def run_leaf(node, feedback="", escalate=False):
        return ("d1", f"{config.SPLIT_SENTINEL} context budget reached")

    async def verify_leaf(node, result):
        return (False, result)

    async def on_over_context(node):
        flushed.append("split")           # what the engine's hook must do here
        return False                     # no children: fall through to blocked

    async def on_blocked(node, feedback):
        return "skip"

    await execute_plan(_tree(tmp_path), "s1", run_leaf, verify_leaf, on_blocked,
                       lambda *a: None, on_over_context=on_over_context)

    assert flushed == ["split"], "the split path must be reached at all"


def test_the_engine_writes_at_the_split_boundary():
    src = re.sub(r"\s+", " ", inspect.getsource(Engine._run))
    i = src.index("async def _on_over_context(node)")
    assert "flush_persist()" in src[i:i + 1400], (
        "a leaf that splits leaves its whole record in memory until the run ends — and a run that "
        "dies takes 70 minutes of evidence with it")


async def test_a_stuck_leaf_reaches_the_blocked_path_which_already_writes(tmp_path):
    """STUCK was the other candidate, and it turns out to be covered: it is not a SPLIT, so it
    falls through to the blocked path — and the engine's on_blocked flushes before it returns.
    Asserted by driving the walk rather than by reading, because "it probably falls through" is
    exactly the kind of guess this file exists to stop."""
    seen: list = []

    async def run_leaf(node, feedback="", escalate=False):
        return ("d1", f"{config.STUCK_SENTINEL} nothing worked")

    async def verify_leaf(node, result):
        return (False, result)

    async def on_blocked(node, feedback):
        seen.append(feedback)        # where the engine's flush lives
        return "skip"

    await execute_plan(_tree(tmp_path), "s1", run_leaf, verify_leaf, on_blocked, lambda *a: None)

    assert seen and seen[0].startswith(config.STUCK_SENTINEL)


def test_the_blocked_path_really_is_a_flush_point():
    src = re.sub(r"\s+", " ", inspect.getsource(Engine._run))
    i = src.index("async def on_blocked(node, feedback)")
    assert "flush_persist()" in src[i:i + 2500]


def test_the_flush_points_are_not_only_done_and_blocked():
    """The rule, stated once: every place the walk leaves a leaf writes the leaf down first."""
    src = inspect.getsource(Engine._run)
    assert src.count("flush_persist()") >= 4, (
        f"only {src.count('flush_persist()')} flush points — a leaf that finishes, one that blocks, "
        f"one that splits, and the run's own tail are four different ways to leave a leaf")
