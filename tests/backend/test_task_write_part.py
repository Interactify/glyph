"""Repo lanes, Task 2: task_write takes the task's repository (`part`), checked against the
project's parts, and derives it from the task's checks when the planner leaves it empty."""
from glyph.builtin.tools import TaskDecomposeArgs, TaskDecomposeTool, TaskWriteArgs, TaskWriteTool
from glyph.knowledge.blueprint import BlueprintStore, TaskNode
from glyph.persistence.db import Database


async def _wired(tmp_path, tool, names=("web", "api")):
    d = await Database.connect(":memory:")
    await d.create_project("p1", "P")
    await d.create_session("s1", "p1", "S")
    roots = {}
    for n in names:
        r = tmp_path / "proj" / n
        r.mkdir(parents=True, exist_ok=True)
        await d.create_part("p1", n, str(r))
        roots[n] = str(r)
    tool.db, tool.session_id, tool.fallback_dir = d, "s1", str(tmp_path / "g")
    return tool, roots, BlueprintStore(str(tmp_path / "g"))


async def test_a_known_part_is_written(tmp_path):
    tool, _, bp = await _wired(tmp_path, TaskWriteTool())
    out = await tool.run(TaskWriteArgs(id="t1", title="Fix the queue", part="api"))
    assert out["ok"] is True and out["part"] == "api"
    assert bp.get_node("s1", "t1").part == "api"


async def test_an_unknown_part_is_refused_with_the_known_ones(tmp_path):
    tool, _, bp = await _wired(tmp_path, TaskWriteTool())
    out = await tool.run(TaskWriteArgs(id="t1", title="Fix", part="render"))
    assert out["ok"] is False
    assert "render" in out["error"] and "api" in out["error"] and "web" in out["error"]
    assert bp.get_node("s1", "t1") is None


async def test_a_part_on_a_project_without_parts_is_refused(tmp_path):
    tool, _, _ = await _wired(tmp_path, TaskWriteTool(), names=())
    out = await tool.run(TaskWriteArgs(id="t1", title="Fix", part="api"))
    assert out["ok"] is False and "no registered parts" in out["error"]


async def test_an_empty_part_is_read_off_the_checks(tmp_path):
    tool, roots, bp = await _wired(tmp_path, TaskWriteTool())
    out = await tool.run(TaskWriteArgs(id="t1", title="Fix", checks=[
        {"type": "command", "command": f"cd {roots['web']} && npm test"}]))
    assert out["ok"] is True and out.get("part") == "web"
    assert bp.get_node("s1", "t1").part == "web"


async def test_checks_spanning_two_parts_leave_it_empty(tmp_path):
    tool, roots, bp = await _wired(tmp_path, TaskWriteTool())
    out = await tool.run(TaskWriteArgs(id="t1", title="Fix", checks=[
        {"type": "command", "command": f"cd {roots['web']} && npm test"},
        {"type": "command", "command": f"cd {roots['api']} && pytest"}]))
    assert out["ok"] is True and "part" not in out
    assert bp.get_node("s1", "t1").part == ""


async def test_a_rewrite_keeps_the_address_unless_it_names_another(tmp_path):
    tool, _, bp = await _wired(tmp_path, TaskWriteTool())
    await tool.run(TaskWriteArgs(id="t1", title="Fix", part="web"))
    await tool.run(TaskWriteArgs(id="t1", title="Fix", acceptance="now with a promise"))
    assert bp.get_node("s1", "t1").part == "web"
    await tool.run(TaskWriteArgs(id="t1", title="Fix", part="api"))
    assert bp.get_node("s1", "t1").part == "api"


async def test_task_decompose_children_inherit_the_parents_part(tmp_path):
    tool, _, bp = await _wired(tmp_path, TaskWriteTool())
    await tool.run(TaskWriteArgs(id="t1", title="Fix", part="web"))
    dec = TaskDecomposeTool()
    dec.db, dec.session_id, dec.fallback_dir = tool.db, "s1", tool.fallback_dir
    out = await dec.run(TaskDecomposeArgs(parent="t1", children=[
        {"id": "t1a", "title": "A"}, {"id": "t1b", "title": "B", "part": "api"}]))
    assert out["ok"] is True
    assert bp.get_node("s1", "t1a").part == "web" and bp.get_node("s1", "t1b").part == "api"


def test_a_context_split_keeps_its_parents_part(tmp_path):
    s = BlueprintStore(str(tmp_path / "p"))
    s.write_node("s", TaskNode(id="a", title="A", part="web"))
    s.decompose("s", "a", [TaskNode(id="a1", title="A1"), TaskNode(id="a2", title="A2", part="api")])
    assert s.get_node("s", "a1").part == "web" and s.get_node("s", "a2").part == "api"


async def test_a_one_repository_project_never_gets_a_part(tmp_path):
    # Final review #1: on a project with ONE part, an address pairs nothing (lanes need two) and
    # only splits the tree — the (since removed) component waves then refused to pair a task with
    # a check in the part and one without.
    tool, roots, bp = await _wired(tmp_path, TaskWriteTool(), names=("web",))
    out = await tool.run(TaskWriteArgs(id="t1", title="Fix", checks=[
        {"type": "command", "command": f"cd {roots['web']} && npm test"}]))
    assert out["ok"] is True and "part" not in out
    assert bp.get_node("s1", "t1").part == ""
    out = await tool.run(TaskWriteArgs(id="t2", title="Fix", part="web"))
    assert out["ok"] is True and "part" not in out
    assert bp.get_node("s1", "t2").part == ""


async def test_a_rewrite_whose_checks_moved_is_addressed_where_they_now_point(tmp_path):
    tool, roots, bp = await _wired(tmp_path, TaskWriteTool())
    await tool.run(TaskWriteArgs(id="t1", title="Fix", checks=[
        {"type": "command", "command": f"cd {roots['web']} && npm test"}]))
    assert bp.get_node("s1", "t1").part == "web"
    out = await tool.run(TaskWriteArgs(id="t1", title="Fix", checks=[
        {"type": "command", "command": f"cd {roots['api']} && pytest"}]))
    assert out["ok"] is True and out.get("part") == "api"
    assert bp.get_node("s1", "t1").part == "api"
    # Checks that name no part leave the address the task already had.
    await tool.run(TaskWriteArgs(id="t1", title="Fix", checks=[]))
    assert bp.get_node("s1", "t1").part == "api"


async def test_a_relative_check_is_read_from_the_sessions_working_folder(tmp_path):
    tool, _, _ = await _wired(tmp_path, TaskWriteTool())
    await tool.db.set_session_working_dir("s1", str(tmp_path / "proj"))
    out = await tool.run(TaskWriteArgs(id="t1", title="Fix", checks=[
        {"type": "command", "command": "cd api && pytest"}]))
    assert out["ok"] is True and out.get("part") == "api"
    # with a working folder, the tree lives there
    assert (await tool._resolve_store()).get_node("s1", "t1").part == "api"
