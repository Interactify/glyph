"""The gate that only guarded PRISTINE trees: "plan the rest" adds tasks to a tree with progress,
and those new tasks must pass review before they run.

Adapted from the task brief's monkeypatch-of-a-free-function version: the engine reaches a
project's directory through `self.store_factory(project_id).project_dir`, never a bare
`project_dir(...)` function (that would be an import from `glyph.server`, which imports the
engine — circular). So the fixture wires `store_factory` itself to the tmp project dir, instead of
monkeypatching a module-level name engine.py does not have."""
import pytest_asyncio

from glyph.agent.engine import Engine
from glyph.knowledge.blueprint import BlueprintStore, TaskNode
from glyph.knowledge.requirements import LedgerStore
from glyph.knowledge.store import KnowledgeStore
from glyph.persistence.db import Database
from glyph.tools.base import ToolRegistry


@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    try:
        yield d
    finally:
        await d.close()


async def _engine(db, tmp_path):
    e = Engine(db=db, llm_factory=lambda m=None: None,
               registry_factory=lambda store=None, disabled=None: ToolRegistry([]),
               store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "proj")),
               broadcast=lambda b: None)
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "one")
    return e


async def test_new_uncovered_tasks_after_progress_are_blocked(db, tmp_path):
    e = await _engine(db, tmp_path)
    proj = str(tmp_path / "proj")
    ls = LedgerStore(proj)
    ls.add("s1", [{"area": "Codex", "text": "sounds", "kind": "feature", "source": "interview"}])
    led = ls.load("s1"); led.confirmed = True; led.areas[0].status = "settled"
    led.approved_nodes = ["01-a", "01a-x"]; ls.save("s1", led)
    for k in ("purpose", "audience", "features", "content", "technology", "design",
              "success_criteria", "scope_boundaries"):
        BlueprintStore(proj).set_scope("s1", k, "x")
    bp = BlueprintStore(proj)
    bp.write_node("s1", TaskNode(id="01-a", title="A", children=["01a-x"]))
    bp.write_node("s1", TaskNode(id="01a-x", title="X", parent="01-a", status="done"))
    bp.write_node("s1", TaskNode(id="02-b", title="B"))                     # new, single leaf
    res = await e.request_plan_run("s1", "run")
    assert res.get("blocked") is True


async def test_an_unchanged_tree_with_progress_still_runs(db, tmp_path):
    """The other half of the gate: widening it to "new since the last approval" must not stop a
    plan being resumed. Same tree, nothing added since it was approved — it runs, even though it
    is no longer pristine and would fail review as it stands (02-b is a single leaf)."""
    e = await _engine(db, tmp_path)
    proj = str(tmp_path / "proj")
    ls = LedgerStore(proj)
    ls.add("s1", [{"area": "Codex", "text": "sounds", "kind": "feature", "source": "interview"}])
    led = ls.load("s1"); led.confirmed = True; led.areas[0].status = "settled"
    led.approved_nodes = ["01-a", "01a-x", "02-b"]; ls.save("s1", led)
    for k in ("purpose", "audience", "features", "content", "technology", "design",
              "success_criteria", "scope_boundaries"):
        BlueprintStore(proj).set_scope("s1", k, "x")
    bp = BlueprintStore(proj)
    bp.write_node("s1", TaskNode(id="01-a", title="A", children=["01a-x"]))
    bp.write_node("s1", TaskNode(id="01a-x", title="X", parent="01-a", status="done"))
    bp.write_node("s1", TaskNode(id="02-b", title="B"))          # approved earlier, unchanged
    res = await e.request_plan_run("s1", "run")
    assert res.get("blocked") is not True and res.get("ok") is True


async def test_a_split_mid_run_does_not_make_the_gate_refuse(db, tmp_path):
    """The person's experience: a ledger-backed plan that passed review, auto-decompose splits a
    covering leaf while it executes, and the next "continue" is refused with "R1 … has no task" —
    about the task running right then. The split's children must inherit the promise. The gate
    still NOTICES them (they are not in approved_nodes); what it must not do is find them
    uncovered."""
    e = await _engine(db, tmp_path)
    proj = str(tmp_path / "proj")
    ls = LedgerStore(proj)
    ls.add("s1", [{"area": "Codex", "text": "sounds", "kind": "feature", "source": "interview"}])
    led = ls.load("s1"); led.confirmed = True; led.areas[0].status = "settled"
    led.approved_nodes = ["01-a", "01a-x", "01b-y"]; ls.save("s1", led)
    for k in ("purpose", "audience", "features", "content", "technology", "design",
              "success_criteria", "scope_boundaries"):
        BlueprintStore(proj).set_scope("s1", k, "x")
    bp = BlueprintStore(proj)
    bp.write_node("s1", TaskNode(id="01-a", title="A", children=["01a-x", "01b-y"]))
    bp.write_node("s1", TaskNode(id="01a-x", title="X", parent="01-a", acceptance="a",
                                 covers=["R1"]))
    bp.write_node("s1", TaskNode(id="01b-y", title="Y", parent="01-a", acceptance="a"))
    assert (await e._plan_review_for("s1"))[2].ok                      # passes before the split
    bp.decompose("s1", "01a-x", [TaskNode(id="step-1", title="One", acceptance="a"),
                                 TaskNode(id="step-2", title="Two", acceptance="a")])
    review = (await e._plan_review_for("s1"))[2]
    assert review.ok, [p.message for p in review.errors]
    res = await e.request_plan_run("s1", "continue")
    assert res.get("blocked") is not True and res.get("ok") is True


async def test_a_subtask_written_under_a_covering_leaf_does_not_make_the_gate_refuse(db, tmp_path):
    """The same failure as the split, reached through `task_write(parent=...)`: the planner is told
    to decompose tasks with `parent`, and doing so demotes the covering leaf to a container."""
    from glyph.builtin.tools import TaskWriteTool, TaskWriteArgs
    e = await _engine(db, tmp_path)
    proj = str(tmp_path / "proj")
    ls = LedgerStore(proj)
    ls.add("s1", [{"area": "Codex", "text": "sounds", "kind": "feature", "source": "interview"}])
    led = ls.load("s1"); led.confirmed = True; led.areas[0].status = "settled"
    led.approved_nodes = ["01-a", "01a-x", "01b-y"]; ls.save("s1", led)
    for k in ("purpose", "audience", "features", "content", "technology", "design",
              "success_criteria", "scope_boundaries"):
        BlueprintStore(proj).set_scope("s1", k, "x")
    bp = BlueprintStore(proj)
    bp.write_node("s1", TaskNode(id="01-a", title="A", children=["01a-x", "01b-y"]))
    bp.write_node("s1", TaskNode(id="01a-x", title="X", parent="01-a", acceptance="a",
                                 covers=["R1"]))
    bp.write_node("s1", TaskNode(id="01b-y", title="Y", parent="01-a", acceptance="a"))
    assert (await e._plan_review_for("s1"))[2].ok

    class _DB:
        async def get_session(self, sid):
            return {"id": sid, "working_dir": ""}
    t = TaskWriteTool()
    t.db, t.session_id, t.fallback_dir = _DB(), "s1", proj
    assert (await t.run(TaskWriteArgs(id="01a-x-1", title="Half", parent="01a-x",
                                      acceptance="a")))["ok"]
    review = (await e._plan_review_for("s1"))[2]
    assert review.ok, [p.message for p in review.errors]
    res = await e.request_plan_run("s1", "run")
    assert res.get("blocked") is not True and res.get("ok") is True


# --- 2026-11-07 (98947f0d): the review measured the plan against the wrong repository ---------

async def _two_repo_session(db, tmp_path):
    """A session whose working folder is one repository (web, with its own component map), in a
    project that also has another (api)."""
    from glyph.knowledge.components import Component, ComponentStore
    e = await _engine(db, tmp_path)
    web, api = tmp_path / "web", tmp_path / "api"
    web.mkdir(); api.mkdir()
    await db.create_part("p1", "web", str(web))
    await db.create_part("p1", "api", str(api))
    await db.set_session_working_dir("s1", str(web))
    ComponentStore(str(web)).save([Component(id="customers", name="Customers"),
                                   Component(id="shell", name="Shell")])
    from glyph.knowledge.blueprint import resolve_blueprint_base
    bp = BlueprintStore(resolve_blueprint_base(str(web), str(tmp_path / "proj"), "s1"))
    return e, bp


async def test_a_plan_that_works_only_in_another_repository_is_not_held_to_this_ones_components(
        db, tmp_path):
    """A Temporal plan for acme-api and acme-hive, in a session opened in
    acme.example, was reviewed against acme.example's components: nine "Component 'customers'
    has no tasks" errors, about a repository the plan never touches."""
    e, bp = await _two_repo_session(db, tmp_path)
    bp.write_node("s1", TaskNode(id="01-sdk", title="SDK", part="api", acceptance="a"))
    bp.write_node("s1", TaskNode(id="02-relay", title="relay", part="api", acceptance="b"))
    _, _, review = await e._plan_review_for("s1")
    assert not [p for p in review.problems if p.code == "component-uncovered"], review.to_dict()


async def test_a_plan_that_works_in_this_repository_is_still_held_to_its_components(db, tmp_path):
    e, bp = await _two_repo_session(db, tmp_path)
    bp.write_node("s1", TaskNode(id="01-ui", title="UI", part="web", acceptance="a",
                                 components=["shell"]))
    bp.write_node("s1", TaskNode(id="02-sdk", title="SDK", part="api", acceptance="b"))
    _, _, review = await e._plan_review_for("s1")
    assert [p.component_id for p in review.problems if p.code == "component-uncovered"] == ["customers"]
