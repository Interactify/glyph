import pytest

from glyph.builtin.tools import (TaskWriteTool, TaskWriteArgs, TaskNextTool, TaskNextArgs,
                                 TaskStatusTool, TaskStatusArgs, TaskDecomposeTool, TaskDecomposeArgs,
                                 ScopeSetTool, ScopeSetArgs)
from glyph.knowledge.scope import SCOPE_DIMENSIONS


class _FakeDB:
    def __init__(self, working_dir=""): self._wd = working_dir
    async def get_session(self, sid): return {"id": sid, "working_dir": self._wd}


def _wire(tool, fallback_dir, working_dir=""):
    tool.db = _FakeDB(working_dir)
    tool.session_id = "s1"
    tool.fallback_dir = fallback_dir
    return tool


async def _scope_all(fallback_dir, working_dir=""):
    """Seed all 8 scope dimensions directly via ScopeSetTool so task tools are unblocked."""
    for k, _ in SCOPE_DIMENSIONS:
        await _wire(ScopeSetTool(), fallback_dir, working_dir=working_dir).run(
            ScopeSetArgs(dimension=k, value="x"))


async def test_write_then_next_returns_the_leaf(tmp_path):
    fd = str(tmp_path / "g")
    await _scope_all(fd)
    await _wire(TaskWriteTool(), fd).run(TaskWriteArgs(
        id="t1", title="Byg forsiden", acceptance="forsiden loader"))
    res = await _wire(TaskNextTool(), fd).run(TaskNextArgs())
    assert res["ok"] is True and res["task"]["id"] == "t1"
    assert "forsiden loader" in res["task"]["acceptance"]


async def test_status_done_then_next_is_empty(tmp_path):
    fd = str(tmp_path / "g")
    await _scope_all(fd)
    await _wire(TaskWriteTool(), fd).run(TaskWriteArgs(id="t1", title="X"))
    await _wire(TaskStatusTool(), fd).run(TaskStatusArgs(id="t1", status="done"))
    res = await _wire(TaskNextTool(), fd).run(TaskNextArgs())
    assert res["ok"] is True and res["task"] is None and res["complete"] is True


async def test_decompose_creates_children(tmp_path):
    fd = str(tmp_path / "g")
    await _scope_all(fd)
    await _wire(TaskWriteTool(), fd).run(TaskWriteArgs(id="root", title="root"))
    await _wire(TaskDecomposeTool(), fd).run(TaskDecomposeArgs(
        parent="root", children=[{"id": "c1", "title": "C1"}, {"id": "c2", "title": "C2"}]))
    res = await _wire(TaskNextTool(), fd).run(TaskNextArgs())
    assert res["task"]["id"] == "c1"


# --- Fix 3: id validation in tools ---

async def test_task_write_rejects_path_escape_id(tmp_path):
    """task_write with a dangerous id must return ok=False, no file written."""
    fd = str(tmp_path / "g")
    await _scope_all(fd)
    res = await _wire(TaskWriteTool(), fd).run(
        TaskWriteArgs(id="../escape", title="bad"))
    assert res["ok"] is False
    assert "error" in res
    # no file was written outside the blueprint dir
    import os
    assert not (tmp_path / "g" / "escape.md").exists()


async def test_task_write_rejects_empty_id(tmp_path):
    fd = str(tmp_path / "g")
    await _scope_all(fd)
    res = await _wire(TaskWriteTool(), fd).run(TaskWriteArgs(id="", title="bad"))
    assert res["ok"] is False


async def test_task_write_rejects_manifest_id(tmp_path):
    fd = str(tmp_path / "g")
    await _scope_all(fd)
    res = await _wire(TaskWriteTool(), fd).run(TaskWriteArgs(id="manifest", title="bad"))
    assert res["ok"] is False


async def test_task_write_rejects_uppercase_id(tmp_path):
    """ids must match ^[a-z0-9][a-z0-9_-]*$ — uppercase is rejected."""
    fd = str(tmp_path / "g")
    await _scope_all(fd)
    res = await _wire(TaskWriteTool(), fd).run(TaskWriteArgs(id="BadID", title="bad"))
    assert res["ok"] is False


async def test_task_decompose_gives_a_child_with_no_id_one(tmp_path):
    """A model that left the id out still described work: it gets an id, and the answer says which.
    Refused, the whole batch — the pieces that were fine included — was thrown away."""
    fd = str(tmp_path / "g")
    await _scope_all(fd)
    await _wire(TaskWriteTool(), fd).run(TaskWriteArgs(id="root", title="root"))
    res = await _wire(TaskDecomposeTool(), fd).run(TaskDecomposeArgs(
        parent="root", children=[{"title": "no id here"}]))
    assert res["ok"] is True and res["added"] == ["root-1"]
    store = await _wire(TaskStatusTool(), fd)._resolve_store()
    assert store.get_node("s1", "root-1").title == "no id here"


async def test_task_decompose_refuses_a_child_that_is_neither_id_nor_title(tmp_path):
    fd = str(tmp_path / "g")
    await _scope_all(fd)
    await _wire(TaskWriteTool(), fd).run(TaskWriteArgs(id="root", title="root"))
    res = await _wire(TaskDecomposeTool(), fd).run(TaskDecomposeArgs(parent="root", children=[{}]))
    assert res["ok"] is False and "title" in res["error"]


async def test_task_decompose_makes_a_path_escape_id_harmless(tmp_path):
    fd = str(tmp_path / "g")
    await _scope_all(fd)
    await _wire(TaskWriteTool(), fd).run(TaskWriteArgs(id="root", title="root"))
    res = await _wire(TaskDecomposeTool(), fd).run(TaskDecomposeArgs(
        parent="root", children=[{"id": "../../evil", "title": "evil"}]))
    assert res["ok"] is True and res["added"] == ["evil"]
    assert res["renamed"] == [{"asked": "../../evil", "id": "evil", "title": "evil", "n": 1}]
    store = await _wire(TaskStatusTool(), fd)._resolve_store()
    assert store.get_node("s1", "evil") is not None
    assert not (tmp_path / "evil.md").exists() and not (tmp_path / "g" / "evil.md").exists()


async def test_task_decompose_says_when_an_id_was_already_taken(tmp_path):
    """The tool used to answer with the id it ASKED for. The model then marked that id done — a
    task under another milestone — and a milestone nobody had worked on rolled up to done."""
    fd = str(tmp_path / "g")
    await _scope_all(fd)
    for nid, title in (("root", "root"), ("a", "Milestone A"), ("b", "Milestone B")):
        await _wire(TaskWriteTool(), fd).run(TaskWriteArgs(id=nid, title=title,
                                                           parent="" if nid == "root" else "root"))
    await _wire(TaskDecomposeTool(), fd).run(TaskDecomposeArgs(
        parent="b", children=[{"id": "step-1", "title": "B's only step"}]))
    res = await _wire(TaskDecomposeTool(), fd).run(TaskDecomposeArgs(
        parent="a", children=[{"id": "step-1", "title": "A's only step"}]))
    assert res["added"] == ["a-step-1"]
    assert res["renamed"] == [{"asked": "step-1", "id": "a-step-1", "title": "A's only step", "n": 1}]
    assert "a-step-1" in res["note"]


async def test_task_decompose_on_a_task_that_is_not_there_is_not_an_ok(tmp_path):
    fd = str(tmp_path / "g")
    await _scope_all(fd)
    await _wire(TaskWriteTool(), fd).run(TaskWriteArgs(id="root", title="root"))
    res = await _wire(TaskDecomposeTool(), fd).run(TaskDecomposeArgs(
        parent="gone", children=[{"id": "step-1", "title": "Step"}]))
    assert res["ok"] is False and "no such task: gone" in res["error"]


async def test_task_status_unknown_id_returns_not_ok_no_emit(tmp_path):
    """task_status on an unknown id must return ok=False and must NOT emit."""
    tool = _wire(TaskStatusTool(), str(tmp_path / "g"))
    emitted = []
    tool.emit = emitted.append
    res = await tool.run(TaskStatusArgs(id="no-such-task", status="done"))
    assert res["ok"] is False
    assert "error" in res
    assert emitted == []


async def test_task_status_invalid_status_returns_not_ok_no_emit(tmp_path):
    """task_status with an invalid status must return ok=False and must NOT emit."""
    fd = str(tmp_path / "g")
    await _scope_all(fd)
    await _wire(TaskWriteTool(), fd).run(TaskWriteArgs(id="t1", title="Task"))
    tool = _wire(TaskStatusTool(), fd)
    emitted = []
    tool.emit = emitted.append
    res = await tool.run(TaskStatusArgs(id="t1", status="bogus"))
    assert res["ok"] is False
    assert emitted == []


async def test_task_write_lands_in_project_glyph_when_working_dir_set(tmp_path):
    from glyph.knowledge.blueprint import BlueprintStore, resolve_blueprint_base
    wd = str(tmp_path / "site")
    fd = str(tmp_path / "g")
    await _scope_all(fd, working_dir=wd)
    await _wire(TaskWriteTool(), fd, working_dir=wd).run(
        TaskWriteArgs(id="t1", title="X"))
    store = BlueprintStore(resolve_blueprint_base(wd, fd))
    assert store.get_node("s1", "t1") is not None   # written under <wd>/.glyph/blueprints/s1/


async def test_task_write_persists_checks(tmp_path):
    from glyph.knowledge.blueprint import BlueprintStore, resolve_blueprint_base
    fd = str(tmp_path / "g")
    await _scope_all(fd)
    chk = [{"type": "file_exists", "path": "index.html"}]
    await _wire(TaskWriteTool(), fd).run(
        TaskWriteArgs(id="t1", title="X", checks=chk))
    store = BlueprintStore(resolve_blueprint_base("", fd))
    assert store.get_node("s1", "t1").checks == chk


# --- godot_shell_check_refusal enforcement: a raw Godot shell check cannot be written ---

_GODOT_CMD_CHECK = [{"type": "command",
                     "cmd": 'GODOT="/Applications/Godot.app/Contents/MacOS/Godot"; "$GODOT" '
                            '--headless --path . --check-only '
                            '--script res://world/_lighting/env_setup.gd || true'}]


async def test_task_write_refuses_godot_shell_check_on_godot_project(tmp_path):
    from glyph.knowledge.blueprint import BlueprintStore, resolve_blueprint_base
    fd = str(tmp_path / "g")
    await _scope_all(fd)
    tool = _wire(TaskWriteTool(), fd)
    tool.engine = "godot"
    res = await tool.run(TaskWriteArgs(id="t1", title="X", checks=_GODOT_CMD_CHECK))
    assert res["ok"] is False
    assert "acceptance" in res["error"]
    # nothing was written — a refusal must not silently drop the check and store an empty task
    store = BlueprintStore(resolve_blueprint_base("", fd))
    assert store.get_node("s1", "t1") is None


async def test_task_write_allows_non_godot_shell_check_on_godot_project(tmp_path):
    fd = str(tmp_path / "g")
    await _scope_all(fd)
    tool = _wire(TaskWriteTool(), fd)
    tool.engine = "godot"
    res = await tool.run(TaskWriteArgs(
        id="t1", title="X", checks=[{"type": "command", "cmd": "pytest -q"}]))
    assert res["ok"] is True


async def test_task_write_allows_godot_shell_check_on_non_godot_project(tmp_path):
    """The same check is fine on a project the engine did not detect as Godot — the tool never
    invented a second detector; it only acts on the engine it was wired with."""
    fd = str(tmp_path / "g")
    await _scope_all(fd)
    tool = _wire(TaskWriteTool(), fd)
    assert tool.engine == ""   # default: unknown/non-Godot
    res = await tool.run(TaskWriteArgs(id="t1", title="X", checks=_GODOT_CMD_CHECK))
    assert res["ok"] is True


async def test_task_decompose_refuses_godot_shell_check_in_a_child(tmp_path):
    from glyph.knowledge.blueprint import BlueprintStore, resolve_blueprint_base
    fd = str(tmp_path / "g")
    await _scope_all(fd)
    write_tool = _wire(TaskWriteTool(), fd)
    write_tool.engine = "godot"
    await write_tool.run(TaskWriteArgs(id="root", title="root"))
    decompose_tool = _wire(TaskDecomposeTool(), fd)
    decompose_tool.engine = "godot"
    res = await decompose_tool.run(TaskDecomposeArgs(
        parent="root", children=[{"id": "c1", "title": "C1", "checks": _GODOT_CMD_CHECK}]))
    assert res["ok"] is False
    assert "acceptance" in res["error"]
    store = BlueprintStore(resolve_blueprint_base("", fd))
    assert store.get_node("s1", "c1") is None


async def test_task_write_scope_gate_only_blocks_mid_scoping(tmp_path):
    """The scope gate is for project-build (scope-first) only: it blocks writing the tree while
    scoping is half-done, but a general plan (plan-task / no scope) may write the tree freely."""
    fd = str(tmp_path / "g")
    # Scope NOT started → allowed (general planning needs no scope)
    res0 = await _wire(TaskWriteTool(), fd).run(TaskWriteArgs(id="t0", title="X"))
    assert res0["ok"] is True
    # Scope STARTED but incomplete → blocked (project-build must finish scoping first)
    await _wire(ScopeSetTool(), fd).run(ScopeSetArgs(dimension=SCOPE_DIMENSIONS[0][0], value="x"))
    res1 = await _wire(TaskWriteTool(), fd).run(TaskWriteArgs(id="t1", title="X"))
    assert res1["ok"] is False and "Scope incomplete" in res1["error"]
    # Scope COMPLETE → allowed
    for k, _ in SCOPE_DIMENSIONS:
        await _wire(ScopeSetTool(), fd).run(ScopeSetArgs(dimension=k, value="x"))
    res2 = await _wire(TaskWriteTool(), fd).run(TaskWriteArgs(id="t2", title="X"))
    assert res2["ok"] is True


async def test_gate_survives_working_dir_set_after_scoping(tmp_path):
    """Regression: scope written before brief sets working_dir must still pass the gate.

    Timeline that triggers the bug:
      1. Architect scopes (working_dir="" → fallback_dir used)
      2. brief tool sets working_dir
      3. task_write (working_dir set → resolves <wd>/.glyph → sees empty scope → blocks)

    After the fix: scope tools + gate both use the stable global base (fallback_dir),
    so working_dir changes are invisible to scope reads.
    """
    fd = str(tmp_path / "g")
    wd = str(tmp_path / "site")   # working_dir set by brief AFTER scoping

    # Step 1: scope all dimensions WITHOUT working_dir (like the architect does pre-brief)
    for k, _ in SCOPE_DIMENSIONS:
        await _wire(ScopeSetTool(), fd, working_dir="").run(
            ScopeSetArgs(dimension=k, value="x"))

    # Step 2 + 3: task_write now has working_dir set (like after brief), but scope gate
    # must still read from the stable fallback_dir and see scope as complete.
    res = await _wire(TaskWriteTool(), fd, working_dir=wd).run(
        TaskWriteArgs(id="t1", title="X"))
    assert res["ok"] is True, (
        f"task_write blocked even though scope was fully set: {res.get('error')}"
    )


async def test_task_status_done_that_finishes_a_milestone_leaves_it_to_be_judged(tmp_path):
    """Nothing judged a milestone its last task was marked done for here: the Plan tab must say so and
    offer Run plan, not read Done over its promise."""
    fd = str(tmp_path / "g")
    await _scope_all(fd)
    await _wire(TaskWriteTool(), fd).run(TaskWriteArgs(id="m", title="Milestone", acceptance="The terrain rises."))
    await _wire(TaskDecomposeTool(), fd).run(TaskDecomposeArgs(parent="m", children=[{"id": "a", "title": "A"}]))
    await _wire(TaskStatusTool(), fd).run(TaskStatusArgs(id="a", status="done"))
    store = await _wire(TaskStatusTool(), fd)._resolve_store()
    m = store.get_node("s1", "m")
    assert m.status == "done" and "has not been judged" in m.unjudged


def test_a_split_writes_all_its_pieces_or_none(tmp_path):
    """A planning model's id — "Step-2", "step 2" — used to raise on the child it could not write,
    AFTER the ones before it were on disk: orphans under a parent that did not list them, while the
    caller was told nothing had been split out."""
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode
    store = BlueprintStore(str(tmp_path / "p"))
    store.write_node("s1", TaskNode(id="root", title="Root", status="blocked"))
    store.decompose("s1", "root", [TaskNode(id="step-1", title="Sub A"),
                                   TaskNode(id="Step 2.", title="Sub B")])
    assert store.get_node("s1", "root").children == ["step-1", "step-2"]
    assert store.get_node("s1", "step-2").title == "Sub B"
    assert [n.id for n in store.list_nodes("s1")] == ["root", "step-1", "step-2"]


def test_a_split_id_nothing_can_be_made_of_still_becomes_a_task(tmp_path):
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode
    store = BlueprintStore(str(tmp_path / "p"))
    store.write_node("s1", TaskNode(id="root", title="Root"))
    store.decompose("s1", "root", [TaskNode(id="!!", title="Sub A"),
                                   TaskNode(id="manifest", title="Sub B")])
    assert store.get_node("s1", "root").children == ["root-1", "root-2"]
    assert [n.title for n in store.list_nodes("s1") if n.parent == "root"] == ["Sub A", "Sub B"]


def test_a_split_id_that_collides_once_it_is_made_usable_is_still_written(tmp_path):
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode
    store = BlueprintStore(str(tmp_path / "p"))
    store.write_node("s1", TaskNode(id="root", title="Root", children=["step-1"]))
    store.write_node("s1", TaskNode(id="step-1", title="Already here", parent="root"))
    store.decompose("s1", "root", [TaskNode(id="Step 1", title="Sub A")])
    assert store.get_node("s1", "root").children == ["step-1", "root-step-1"]
    assert store.get_node("s1", "root-step-1").title == "Sub A"


def test_a_split_id_as_long_as_a_sentence_becomes_a_file_name_that_can_be_written(tmp_path):
    """A planning model answered with prose where an id belongs. Normalised, it passed validation and
    failed on the write — after the children before it were on disk."""
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode
    store = BlueprintStore(str(tmp_path / "p"))
    store.write_node("s1", TaskNode(id="root", title="Root"))
    prose = ("Write the adapter that reads the census record and reports every promise the plan "
             "made, including the ones no task claimed, so the deliverable list is honest " * 3)
    written = store.decompose("s1", "root", [TaskNode(id="step-1", title="Sub A"),
                                             TaskNode(id=prose, title="Sub B")])
    assert len(written) == 2 and all(len(i) <= 100 for i in written)
    assert store.get_node("s1", "root").children == written
    assert store.get_node("s1", written[1]).title == "Sub B"


def test_a_split_that_cannot_be_written_leaves_nothing_behind(tmp_path, monkeypatch):
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode
    store = BlueprintStore(str(tmp_path / "p"))
    store.write_node("s1", TaskNode(id="root", title="Root"))
    real = store._write_node_no_reindex

    def fail_on_second(slug, node):
        if node.id == "step-2":
            raise OSError("file name too long")
        return real(slug, node)

    monkeypatch.setattr(store, "_write_node_no_reindex", fail_on_second)
    with pytest.raises(OSError):
        store.decompose("s1", "root", [TaskNode(id="step-1", title="Sub A"),
                                       TaskNode(id="step-2", title="Sub B")])
    assert store.get_node("s1", "step-1") is None and store.get_node("s1", "root").children == []


async def test_task_decompose_tells_two_children_that_asked_for_one_id_apart(tmp_path):
    """The answer used to be a map keyed by the id ASKED for. Two children asking for "step-1" gave
    one entry — "step-1 → a-step-1" — about the child that did NOT get "step-1", and the model
    marked its sibling's task done on the strength of it."""
    fd = str(tmp_path / "g")
    await _scope_all(fd)
    await _wire(TaskWriteTool(), fd).run(TaskWriteArgs(id="a", title="Milestone A"))
    res = await _wire(TaskDecomposeTool(), fd).run(TaskDecomposeArgs(parent="a", children=[
        {"id": "step-1", "title": "Write the parser"},
        {"id": "step-1", "title": "Write the renderer"}]))
    assert res["added"] == ["step-1", "a-step-1"]
    assert res["tasks"] == [{"asked": "step-1", "id": "step-1", "title": "Write the parser", "n": 1},
                            {"asked": "step-1", "id": "a-step-1", "title": "Write the renderer", "n": 2}]
    assert res["renamed"] == [{"asked": "step-1", "id": "a-step-1", "title": "Write the renderer", "n": 2}]
    assert "'Write the renderer' is a-step-1" in res["note"]
    store = await _wire(TaskStatusTool(), fd)._resolve_store()
    assert store.get_node("s1", "step-1").title == "Write the parser"


async def test_task_decompose_with_no_children_says_what_is_missing(tmp_path):
    fd = str(tmp_path / "g")
    await _scope_all(fd)
    await _wire(TaskWriteTool(), fd).run(TaskWriteArgs(id="root", title="root"))
    res = await _wire(TaskDecomposeTool(), fd).run(TaskDecomposeArgs(parent="root", children=[]))
    assert res["ok"] is False and "at least one child" in res["error"]


async def test_task_decompose_tells_title_less_children_apart_by_their_place(tmp_path):
    """A child with no title is titled after the id it asked for — which is the very thing two
    children can share, so the note read as the id-keyed map it replaced."""
    fd = str(tmp_path / "g")
    await _scope_all(fd)
    await _wire(TaskWriteTool(), fd).run(TaskWriteArgs(id="a", title="Milestone A"))
    res = await _wire(TaskDecomposeTool(), fd).run(TaskDecomposeArgs(parent="a", children=[
        {"id": "step-1"}, {"id": "step-1"}]))
    assert res["added"] == ["step-1", "a-step-1"]
    assert res["note"] == ("These tasks were written under a different id — use it: the 2nd child "
                           "you listed is a-step-1 (you asked for step-1)")


def test_a_split_is_not_summarised_as_ok():
    """The summary is what survives compaction. As "ok", the model saw its own ask for two children
    under one id, then a turn saying it worked."""
    from glyph.agent.loop import _summarize
    from glyph.agent.llm import ToolCall
    res = {"ok": True, "parent": "a", "added": ["step-1", "a-step-1"],
           "note": "These tasks were written under a different id — use it: 'Write the renderer' is a-step-1 (you asked for step-1)"}
    out = _summarize(res, ToolCall(id="c1", name="task_decompose", arguments="{}"))
    assert out.startswith("split a → step-1, a-step-1")
    assert "'Write the renderer' is a-step-1" in out
