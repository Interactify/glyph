"""Parallel C3, Task 5: the brief, the prior work and the status line tell the truth about siblings
that run at the same time — whose work is NOT in the leaf's checkout, or is in it but not yet
checked."""
import asyncio

from glyph.knowledge.blueprint import BlueprintStore, TaskNode
from glyph.agent.plan_executor import execute_plan, LeafRun, LeafLanding
from glyph.agent.prior_work import prior_work_block


def _store(tmp_path):
    s = BlueprintStore(str(tmp_path / "p"))
    s.write_node("s", TaskNode(id="root", title="Root", children=["a", "b", "c", "d", "e"]))
    for nid, status in (("a", "done"), ("b", "in_progress"), ("c", "in_progress"),
                        ("d", "todo"), ("e", "todo")):
        s.write_node("s", TaskNode(id=nid, title=f"Task {nid}", parent="root", status=status,
                                   result=f"made {nid}" if status == "done" else "",
                                   result_files=[f"{nid}.txt"] if status == "done" else []))
    return s


def test_a_running_sibling_is_named_as_not_in_the_checkout_and_not_as_done_or_upcoming(tmp_path):
    s = _store(tmp_path)
    brief = s.orientation_block("s", "d", running=("c", "e"))
    lines = brief.splitlines()
    running = next(ln for ln in lines if ln.startswith("Running at the same time"))
    assert running == ("Running at the same time (their work is NOT in your checkout; it lands after "
                       "yours may): Task c, Task e")
    assert "✓ Task a" in brief
    assert not any("Task c" in ln or "Task e" in ln for ln in lines if ln.startswith("  ✓"))
    upcoming = [ln for ln in lines if ln.startswith("Upcoming")]
    assert all("Task e" not in ln for ln in upcoming)


def test_an_unchecked_landed_sibling_is_named_so(tmp_path):
    s = _store(tmp_path)
    brief = s.orientation_block("s", "d", unchecked=("b",))
    assert "In your checkout, not yet checked: Task b" in brief.splitlines()
    assert not any(ln.startswith("  ✓ Task b") for ln in brief.splitlines())


def test_an_unchecked_sibling_is_a_brief_even_with_nothing_done(tmp_path):
    s = BlueprintStore(str(tmp_path / "p"))
    s.write_node("s", TaskNode(id="root", title="Root", children=["a", "b"]))
    s.write_node("s", TaskNode(id="a", title="Task a", parent="root", status="in_progress"))
    s.write_node("s", TaskNode(id="b", title="Task b", parent="root"))
    assert s.orientation_block("s", "b", running=("a",)) == ""          # nothing done: no brief
    assert "In your checkout, not yet checked: Task a" in s.orientation_block("s", "b", unchecked=("a",))


def test_no_running_no_unchecked_is_byte_identical(tmp_path):
    s = _store(tmp_path)
    for cur in ("a", "b", "d", "e"):
        assert s.orientation_block("s", cur, goal="G", read_tool="delegation_read") == \
            s.orientation_block("s", cur, goal="G", read_tool="delegation_read", running=(), unchecked=())


def test_prior_work_leaves_out_a_sibling_whose_work_did_not_land():
    rows = [{"id": "d1", "task": "one", "status": "done", "result": "found one"},
            {"id": "d2", "task": "two", "status": "done", "result": "found two"}]
    block = prior_work_block(rows, exclude_ids=("d2",))
    assert "found one" in block and "found two" not in block
    assert prior_work_block(rows) == prior_work_block(rows, exclude_ids=())
    assert prior_work_block(rows, exclude_ids=("d1", "d2")) == ""


class _Fake:
    def __init__(self, store):
        self.store = store
        self.n = 0

    def active(self):
        return True

    def width(self, n):
        return 2

    async def start(self, node, feedback="", *, escalate=False, width=1):
        self.n += 1
        await asyncio.sleep(0.03 * self.n)          # a finishes first, then b, then c
        return LeafRun(did=f"d{self.n}", result="ok")

    async def land(self, node, run):
        return LeafLanding("landed", "ok")

    async def drop(self, run):
        pass


async def test_the_phase_names_every_running_leaf(tmp_path):
    s = BlueprintStore(str(tmp_path / "p"))
    s.write_node("s", TaskNode(id="root", title="Root", children=["a", "b", "c"]))
    for i in "abc":
        s.write_node("s", TaskNode(id=i, title=f"Task {i}", parent="root", after=[]))
    seen = []

    def on_running(started, running):
        seen.append(((started.id if started else None), [n.id for n in running]))

    async def run_leaf(node, feedback=""):
        raise AssertionError("branch mode")

    async def verify(node, result):
        return True, ""

    async def skip(node, fb):
        return "skip"

    await execute_plan(s, "s", run_leaf, verify, skip, lambda *a: None, branches=_Fake(s),
                       on_running=on_running)
    assert seen[0] == ("a", [])                      # a starts alone…
    assert seen[1] == ("b", ["a"])                   # …b beside it
    assert ("c", ["b"]) in seen                      # c takes a's place once a finished
    # after a settle, while leaves still run, the line says who is still running
    assert any(started is None and running for started, running in seen)
