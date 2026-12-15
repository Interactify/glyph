from glyph.builtin.tools import TaskWriteTool, TaskWriteArgs
from glyph.knowledge.blueprint import BlueprintStore, TaskNode
from glyph.knowledge.requirements import LedgerStore


class _DB:
    async def get_session(self, sid): return {"id": sid, "working_dir": ""}


def _tool(tmp_path):
    t = TaskWriteTool()
    t.db, t.session_id, t.fallback_dir = _DB(), "s1", str(tmp_path)
    return t


def test_new_fields_round_trip(tmp_path):
    bp = BlueprintStore(str(tmp_path))
    bp.write_node("s1", TaskNode(id="t1", title="T", covers=["R1", "R2"],
                                 reference="docs/target.png vs ?shot=tactical", makes_reference=True))
    n = bp.get_node("s1", "t1")
    assert n.covers == ["R1", "R2"] and n.reference.startswith("docs/target.png") and n.makes_reference


def test_old_node_files_read_with_empty_fields(tmp_path):
    bp = BlueprintStore(str(tmp_path))
    bp.write_node("s1", TaskNode(id="t1", title="T"))
    p = bp._dir("s1") / "t1.md"
    text = "\n".join(l for l in p.read_text().splitlines()
                     if not l.startswith(("covers:", "reference:", "makes_reference:")))
    p.write_text(text + "\n")
    n = bp.get_node("s1", "t1")
    assert n.covers == [] and n.reference == "" and n.makes_reference is False


async def test_unknown_cover_is_refused_when_there_is_a_ledger(tmp_path):
    LedgerStore(str(tmp_path)).add("s1", [{"area": "A", "text": "x", "kind": "feature", "source": "interview"}])
    res = await _tool(tmp_path).run(TaskWriteArgs(id="t1", title="T", covers=["R1", "R9"]))
    assert res["ok"] is False and "R9" in res["error"] and "R1" in res["error"]


async def test_covers_are_free_form_without_a_ledger(tmp_path):
    res = await _tool(tmp_path).run(TaskWriteArgs(id="t1", title="T", covers=["R9"]))
    assert res["ok"] is True


async def test_a_done_task_is_never_rewritten(tmp_path):
    bp = BlueprintStore(str(tmp_path))
    bp.write_node("s1", TaskNode(id="t1", title="Built", status="done", acceptance="old"))
    res = await _tool(tmp_path).run(TaskWriteArgs(id="t1", title="Rewritten", acceptance="new"))
    assert res["ok"] is False and "done" in res["error"]
    n = bp.get_node("s1", "t1")
    assert n.status == "done" and n.title == "Built"


# ---------------------------------------------------------------------------
# A SPLIT INHERITS THE PROMISE. Only leaves cover a requirement, and auto-
# decompose turns a covering leaf into a container with fresh children — so the
# moment a covering task was split, its requirement read as uncovered and the
# next `plan_run` refused with "R1 … has no task" about a task that was
# executing right then.
# ---------------------------------------------------------------------------

def test_decompose_children_inherit_the_parents_promise(tmp_path):
    bp = BlueprintStore(str(tmp_path))
    bp.write_node("s1", TaskNode(id="02a-terrain", title="Terrain", covers=["R1", "R2"],
                                 reference="docs/target.png vs ?shot=tactical",
                                 makes_reference=True, acceptance="a"))
    bp.decompose("s1", "02a-terrain", [TaskNode(id="step-1", title="One"),
                                       TaskNode(id="step-2", title="Two")])
    kids = [n for n in bp.list_nodes("s1") if n.parent == "02a-terrain"]
    assert len(kids) == 2
    for k in kids:
        assert k.covers == ["R1", "R2"]
        assert k.reference == "docs/target.png vs ?shot=tactical"
        assert k.makes_reference is True
    parent = bp.get_node("s1", "02a-terrain")          # nothing MOVED, only copied
    assert parent.covers == ["R1", "R2"] and parent.makes_reference is True


def test_a_split_of_a_task_that_covers_nothing_invents_nothing(tmp_path):
    bp = BlueprintStore(str(tmp_path))
    bp.write_node("s1", TaskNode(id="01-setup", title="Setup", acceptance="a"))
    bp.decompose("s1", "01-setup", [TaskNode(id="step-1", title="One")])
    kid = next(n for n in bp.list_nodes("s1") if n.parent == "01-setup")
    assert kid.covers == [] and kid.reference == "" and kid.makes_reference is False


def test_a_child_that_states_its_own_promise_keeps_it(tmp_path):
    bp = BlueprintStore(str(tmp_path))
    bp.write_node("s1", TaskNode(id="02a", title="T", covers=["R1"], acceptance="a"))
    bp.decompose("s1", "02a", [TaskNode(id="step-1", title="One", covers=["R2"])])
    kid = next(n for n in bp.list_nodes("s1") if n.parent == "02a")
    assert kid.covers == ["R2"]


# ---------------------------------------------------------------------------
# The same rule on the OTHER door into a container: `task_write` with a parent
# demotes that parent from leaf to container, so with "only leaves cover" its
# `covers` stops counting — the planner following TREE_INSTRUCTION's "decompose
# every phase and task with `parent`" re-creates the blocking state by hand.
# ---------------------------------------------------------------------------

async def test_task_write_child_inherits_the_parents_promise(tmp_path):
    bp = BlueprintStore(str(tmp_path))
    bp.write_node("s1", TaskNode(id="02a-terrain", title="Terrain", covers=["R1", "R2"],
                                 reference="docs/target.png vs ?shot=tactical",
                                 makes_reference=True, acceptance="a"))
    res = await _tool(tmp_path).run(TaskWriteArgs(id="02a-1", title="One", parent="02a-terrain",
                                                  acceptance="a"))
    assert res["ok"] is True
    kid = bp.get_node("s1", "02a-1")
    assert kid.covers == ["R1", "R2"]
    assert kid.reference == "docs/target.png vs ?shot=tactical" and kid.makes_reference is True
    parent = bp.get_node("s1", "02a-terrain")            # the parent keeps its own
    assert parent.covers == ["R1", "R2"] and parent.makes_reference is True
    assert parent.children == ["02a-1"]


async def test_task_write_child_that_names_its_own_covers_keeps_them(tmp_path):
    bp = BlueprintStore(str(tmp_path))
    bp.write_node("s1", TaskNode(id="02a", title="T", covers=["R1"], makes_reference=True,
                                 acceptance="a"))
    await _tool(tmp_path).run(TaskWriteArgs(id="02a-1", title="One", parent="02a", covers=["R2"],
                                            acceptance="a"))
    kid = bp.get_node("s1", "02a-1")
    assert kid.covers == ["R2"]


async def test_task_write_under_a_parent_that_covers_nothing_invents_nothing(tmp_path):
    bp = BlueprintStore(str(tmp_path))
    bp.write_node("s1", TaskNode(id="01-setup", title="Setup", acceptance="a"))
    await _tool(tmp_path).run(TaskWriteArgs(id="01-1", title="One", parent="01-setup",
                                            acceptance="a"))
    kid = bp.get_node("s1", "01-1")
    assert kid.covers == [] and kid.reference == "" and kid.makes_reference is False


async def test_task_write_with_a_parent_that_does_not_exist_still_writes(tmp_path):
    res = await _tool(tmp_path).run(TaskWriteArgs(id="x-1", title="One", parent="nope",
                                                  acceptance="a"))
    assert res["ok"] is True
    assert BlueprintStore(str(tmp_path)).get_node("s1", "x-1").covers == []


# ---------------------------------------------------------------------------
# Inheritance is about a leaf GAINING children — it has nothing to say about a
# task the planner is REWRITING. Applied to a rewrite it silently reassigned a
# requirement: c1 covering R2, rewritten with covers=[], came back covering the
# PARENT's R1 — not empty, and not what it covered before.
# ---------------------------------------------------------------------------

async def _parent_and_child(tmp_path):
    bp = BlueprintStore(str(tmp_path))
    bp.write_node("s1", TaskNode(id="p", title="P", covers=["R1"],
                                 reference="docs/target.png", makes_reference=True, acceptance="a"))
    await _tool(tmp_path).run(TaskWriteArgs(id="c1", title="C", parent="p", covers=["R2"],
                                            acceptance="a"))
    return bp


async def test_rewriting_a_child_with_empty_covers_leaves_it_covering_nothing(tmp_path):
    bp = await _parent_and_child(tmp_path)
    assert bp.get_node("s1", "c1").covers == ["R2"]
    res = await _tool(tmp_path).run(TaskWriteArgs(id="c1", title="C", parent="p", acceptance="a"))
    assert res["ok"] is True
    c1 = bp.get_node("s1", "c1")
    assert c1.covers == [] and c1.reference == "" and c1.makes_reference is False
    assert bp.get_node("s1", "p").covers == ["R1"]            # the parent is untouched


async def test_rewriting_a_child_keeps_exactly_the_covers_it_was_given(tmp_path):
    bp = await _parent_and_child(tmp_path)
    await _tool(tmp_path).run(TaskWriteArgs(id="c1", title="C", parent="p", covers=["R3"],
                                            acceptance="a"))
    assert bp.get_node("s1", "c1").covers == ["R3"]


async def test_a_new_child_under_a_covering_parent_still_inherits(tmp_path):
    bp = await _parent_and_child(tmp_path)
    await _tool(tmp_path).run(TaskWriteArgs(id="c2", title="C2", parent="p", acceptance="a"))
    c2 = bp.get_node("s1", "c2")
    assert c2.covers == ["R1"] and c2.reference == "docs/target.png" and c2.makes_reference is True


def test_decompose_still_inherits_after_the_rewrite_rule(tmp_path):
    bp = BlueprintStore(str(tmp_path))
    bp.write_node("s1", TaskNode(id="p", title="P", covers=["R1"], acceptance="a"))
    bp.decompose("s1", "p", [TaskNode(id="k1", title="K")])
    assert bp.get_node("s1", "k1").covers == ["R1"]
