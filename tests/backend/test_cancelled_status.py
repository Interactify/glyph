"""A cancelled task is finished but not done (spec 2026-10-02 §3): settled for the walk and for
completeness, rolled up honestly, never picked again, and its reason kept."""
from glyph.agent.plan_executor import execute_plan
from glyph.knowledge.blueprint import BlueprintStore, TaskNode


def _tree(tmp_path):
    s = BlueprintStore(str(tmp_path / "p"))
    s.write_node("s1", TaskNode(id="m", title="Milestone", children=["a", "b"]))
    s.write_node("s1", TaskNode(id="a", title="A", parent="m"))
    s.write_node("s1", TaskNode(id="b", title="B", parent="m"))
    return s


def test_a_cancelled_task_is_settled_and_never_picked_again(tmp_path):
    s = _tree(tmp_path)
    assert s.set_status("s1", "a", "cancelled") == ["a"]
    assert s.next_leaf("s1").id == "b"
    assert s.is_complete("s1") is False


def test_done_beside_cancelled_rolls_up_as_done(tmp_path):
    s = _tree(tmp_path)
    s.set_status("s1", "a", "cancelled")
    assert s.set_status("s1", "b", "done") == ["b", "m"]
    assert s.get_node("s1", "m").status == "done"
    assert s.is_complete("s1") is True


def test_all_cancelled_rolls_up_as_cancelled(tmp_path):
    s = _tree(tmp_path)
    s.set_status("s1", "a", "cancelled")
    assert s.set_status("s1", "b", "cancelled") == ["b", "m"]
    assert s.get_node("s1", "m").status == "cancelled"
    assert s.is_complete("s1") is True


def test_the_reason_is_stored(tmp_path):
    s = _tree(tmp_path)
    a = s.get_node("s1", "a")
    a.cancel_reason = "the check looks in the wrong place\nand nothing needs it"
    s.write_node("s1", a)
    s.set_status("s1", "a", "cancelled")
    a = s.get_node("s1", "a")
    assert a.status == "cancelled"
    assert a.cancel_reason == "the check looks in the wrong place\nand nothing needs it"


def test_reconcile_rolls_a_legacy_tree_up_the_same_way(tmp_path):
    s = BlueprintStore(str(tmp_path / "p"))
    s.write_node("s1", TaskNode(id="m", title="M", children=["a", "b"]))
    s.write_node("s1", TaskNode(id="a", title="A", parent="m", status="done"))
    s.write_node("s1", TaskNode(id="b", title="B", parent="m", status="cancelled"))
    assert s.reconcile_done("s1") == 1
    assert s.get_node("s1", "m").status == "done"


def test_a_rerun_leaves_a_cancelled_task_alone(tmp_path):
    s = _tree(tmp_path)
    s.set_status("s1", "a", "cancelled")
    s.reset_for_rerun("s1")
    assert s.get_node("s1", "a").status == "cancelled"


def test_the_brief_does_not_list_a_cancelled_task_as_upcoming(tmp_path):
    s = BlueprintStore(str(tmp_path / "p"))
    s.write_node("s1", TaskNode(id="root", title="root", children=["a", "b", "c"]))
    s.write_node("s1", TaskNode(id="a", title="First", parent="root", status="done", result="did it"))
    s.write_node("s1", TaskNode(id="b", title="Second", parent="root"))
    s.write_node("s1", TaskNode(id="c", title="Dropped", parent="root", status="cancelled"))
    assert "Dropped" not in s.orientation_block("s1", "b", goal="g")


def test_a_cancelled_task_never_starts_and_never_holds_up_the_next(tmp_path):
    from glyph.agent.plan_ready import ready_leaves, waiting
    s = BlueprintStore(str(tmp_path / "p"))
    s.write_node("s1", TaskNode(id="root", title="root", children=["a", "b", "c", "d"]))
    s.write_node("s1", TaskNode(id="a", title="A", parent="root", status="done"))
    s.write_node("s1", TaskNode(id="b", title="B", parent="root", status="cancelled"))
    s.write_node("s1", TaskNode(id="c", title="C", parent="root"))           # unstated: after b
    s.write_node("s1", TaskNode(id="d", title="D", parent="root", after=["b"]))
    nodes = s.list_nodes("s1")
    assert [n.id for n in ready_leaves(nodes)] == ["c", "d"], (
        "a cancelled task is settled: neither the next leaf nor an explicit `after` waits on it")
    assert waiting(nodes) == {}


def test_a_milestone_with_a_cancelled_task_is_still_judged(tmp_path):
    from glyph.agent.milestones import _basis, _to_look_at
    s = BlueprintStore(str(tmp_path / "p"))
    s.write_node("s1", TaskNode(id="m", title="M", acceptance="The shop sells.", children=["a", "b"]))
    s.write_node("s1", TaskNode(id="a", title="A", parent="m", status="done"))
    s.write_node("s1", TaskNode(id="b", title="B", parent="m", status="cancelled"))
    m = s.get_node("s1", "m")
    look = _to_look_at(m, lambda i: s.get_node("s1", i), set(), set(), _basis(s.list_nodes("s1")))
    assert look is not None, "its promise is owed a judgement once nothing under it is left to run"


async def test_the_executor_settles_a_task_on_blocked_cancelled_without_listing_it_blocked(tmp_path):
    s = BlueprintStore(str(tmp_path / "p"))
    s.write_node("s1", TaskNode(id="root", title="root", children=["a", "b"]))
    s.write_node("s1", TaskNode(id="a", title="A", parent="root"))
    s.write_node("s1", TaskNode(id="b", title="B", parent="root"))

    async def run_leaf(node, feedback=""):
        return ("d", "x")

    async def verify_leaf(node, result):
        return (node.id != "a", "no")

    async def on_blocked(node, fb):
        s.set_status("s1", node.id, "cancelled")
        return "cancelled"

    res = await execute_plan(s, "s1", run_leaf, verify_leaf, on_blocked, lambda *a: None, max_retries=0)
    assert res["blocked"] == [] and res["done"] == ["b"] and res["complete"] is True
    assert s.get_node("s1", "a").status == "cancelled"


def test_the_cli_counts_a_cancelled_task_as_no_work_left():
    from glyph.cli_session.header import plan_progress
    from glyph.cli_session.plan import _shown, can_reset
    nodes = [{"id": "m", "status": "done", "children": ["a", "b"]},
             {"id": "a", "status": "done", "children": []},
             {"id": "b", "status": "cancelled", "children": []}]
    assert plan_progress(nodes) == (1, 1)
    assert _shown(nodes[0], {n["id"]: n for n in nodes}) == "done"
    assert can_reset(nodes[2], "cancelled") is True


def test_the_blueprint_endpoint_serves_the_reason(tmp_path, monkeypatch):
    import os
    from fastapi.testclient import TestClient
    from glyph import config
    from glyph.server import app

    monkeypatch.setattr(config, "GLYPH_HOME", str(tmp_path))
    with TestClient(app) as client:
        pid = client.post("/api/projects", json={"name": "P"}).json()["id"]
        sid = client.post(f"/api/projects/{pid}/sessions", json={"title": "S"}).json()["id"]
        store = BlueprintStore(os.path.join(config.GLYPH_HOME, "projects", pid))
        store.write_node(sid, TaskNode(id="a", title="A", status="cancelled", cancel_reason="not needed"))
        node = client.get(f"/api/sessions/{sid}/blueprint").json()["nodes"][0]
        assert node["status"] == "cancelled" and node["cancel_reason"] == "not needed"


# ---- fix round 1 -----------------------------------------------------------------------------

def test_the_cli_footer_and_hold_count_a_cancelled_task_as_finished():
    from glyph.cli_session.plan import blocked_footer, plan_holds
    nodes = [{"id": "a", "title": "A", "status": "done", "children": []},
             {"id": "b", "title": "B", "status": "cancelled", "children": []}]
    plan = {"census": {"ok": False, "missing": ["src/x.js"], "promised_by": {}}}
    assert plan_holds(nodes, 0, plan) is False, "a finished plan whose deliverable is missing does not hold"
    text = blocked_footer(nodes, 0, plan)
    assert "without its deliverable" in text and "src/x.js" in text
    assert text != "Waiting for your decision"


async def test_the_executor_announces_a_cancel_and_its_rollup_and_names_it_cancelled(tmp_path):
    s = BlueprintStore(str(tmp_path / "p"))
    s.write_node("s1", TaskNode(id="m", title="M", children=["a", "b"]))
    s.write_node("s1", TaskNode(id="a", title="A", parent="m"))
    s.write_node("s1", TaskNode(id="b", title="B", parent="m", status="done"))
    emitted, outcomes = [], []

    async def run_leaf(node, feedback=""):
        return ("d", "x")

    async def verify_leaf(node, result):
        return (False, "no")

    async def on_blocked(node, fb):
        s.set_status("s1", node.id, "cancelled")
        return "cancelled"

    async def coordinate(node, outcome, detail):
        outcomes.append((node.id, outcome))
        return False

    await execute_plan(s, "s1", run_leaf, verify_leaf, on_blocked, lambda i, st: emitted.append((i, st)),
                       max_retries=0, coordinate=coordinate)
    assert ("a", "cancelled") in emitted and ("m", "done") in emitted
    assert ("a", "cancelled") in outcomes and ("a", "blocked") not in outcomes


async def test_task_write_refuses_to_rewrite_a_cancelled_task(tmp_path):
    from glyph.builtin.tools import TaskWriteArgs, TaskWriteTool
    from tests.backend.test_task_tools import _scope_all, _wire
    fd = str(tmp_path / "g")
    await _scope_all(fd)
    await _wire(TaskWriteTool(), fd).run(TaskWriteArgs(id="t1", title="X"))
    store = await _wire(TaskWriteTool(), fd)._resolve_store()
    store.set_status("s1", "t1", "cancelled")
    res = await _wire(TaskWriteTool(), fd).run(TaskWriteArgs(id="t1", title="Y"))
    assert res["ok"] is False and "cancelled" in res["error"]
    assert store.get_node("s1", "t1").status == "cancelled" and store.get_node("s1", "t1").title == "X"


async def test_task_status_does_not_cancel(tmp_path):
    from glyph.builtin.tools import TaskStatusArgs, TaskStatusTool, TaskWriteArgs, TaskWriteTool
    from tests.backend.test_task_tools import _scope_all, _wire
    fd = str(tmp_path / "g")
    await _scope_all(fd)
    await _wire(TaskWriteTool(), fd).run(TaskWriteArgs(id="t1", title="X"))
    res = await _wire(TaskStatusTool(), fd).run(TaskStatusArgs(id="t1", status="cancelled"))
    assert res["ok"] is False and "reason" in res["error"]
    store = await _wire(TaskStatusTool(), fd)._resolve_store()
    assert store.get_node("s1", "t1").status == "todo"


def test_the_brief_counts_tasks_without_the_cancelled_ones(tmp_path):
    s = BlueprintStore(str(tmp_path / "p"))
    s.write_node("s1", TaskNode(id="root", title="root", children=["a", "b", "c"]))
    s.write_node("s1", TaskNode(id="a", title="First", parent="root", status="done", result="did it"))
    s.write_node("s1", TaskNode(id="b", title="Dropped", parent="root", status="cancelled"))
    s.write_node("s1", TaskNode(id="c", title="Third", parent="root"))
    brief = s.orientation_block("s1", "c", goal="g")
    assert "task 2/2" in brief
    assert "Upcoming:" not in brief


def test_a_cancel_reason_is_cleared_when_the_task_goes_back_in_line(tmp_path):
    s = _tree(tmp_path)
    a = s.get_node("s1", "a")
    a.cancel_reason = "not needed"
    s.write_node("s1", a)
    s.set_status("s1", "a", "cancelled")
    s.set_status("s1", "a", "todo")
    assert s.get_node("s1", "a").cancel_reason == ""


def test_a_phase_report_marks_a_cancelled_task_as_neither_done_nor_failed():
    from glyph.agent.phase_stops import phase_report
    nodes = [TaskNode(id="p", title="P", children=["a", "b"]),
             TaskNode(id="a", title="Aa", parent="p", status="done"),
             TaskNode(id="b", title="Bb", parent="p", status="cancelled")]
    text = phase_report(nodes, "p", None, None)
    assert "- × Bb (cancelled)" in text and "✗" not in text
