"""Plan tasks say what they wait for, Task 3: task_write takes `after`, checked against the tree
by glyph.agent.plan_ready.after_problem, and its result line says when the task starts."""
from glyph.builtin.tools import TaskWriteArgs, TaskWriteTool
from glyph.knowledge.blueprint import BlueprintStore
from glyph.persistence.db import Database
from glyph.tools.schema_sanitize import sanitize_schema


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


def test_the_model_facing_schema_requires_after():
    schema = sanitize_schema(TaskWriteArgs.model_json_schema())
    assert "after" in schema["required"]
    assert TaskWriteArgs(id="a", title="A").after is None      # optional in Python


async def test_after_is_written_and_explained(tmp_path):
    tool, _, bp = await _wired(tmp_path, TaskWriteTool())
    tool.parallel = 4
    out = await tool.run(TaskWriteArgs(id="a", title="A", after=[]))
    assert out["ok"] is True and out["starts"] == "starts as soon as one of 4 slots is free"
    out = await tool.run(TaskWriteArgs(id="b", title="B", after=["a"]))
    assert out["starts"] == "starts after a"
    assert bp.get_node("s1", "b").after == ["a"]


async def test_unstated_after_is_explained_as_a_nudge(tmp_path):
    tool, _, bp = await _wired(tmp_path, TaskWriteTool())
    out = await tool.run(TaskWriteArgs(id="a", title="A"))
    assert out["ok"] is True and "after: []" in out["starts"]
    assert bp.get_node("s1", "a").after is None


async def test_a_rewrite_that_omits_after_keeps_it(tmp_path):
    tool, _, bp = await _wired(tmp_path, TaskWriteTool())
    await tool.run(TaskWriteArgs(id="a", title="A", after=[]))
    await tool.run(TaskWriteArgs(id="b", title="B", after=["a"]))
    await tool.run(TaskWriteArgs(id="b", title="B", acceptance="now with a promise"))
    assert bp.get_node("s1", "b").after == ["a"]


async def test_a_rewrite_can_clear_after(tmp_path):
    tool, _, bp = await _wired(tmp_path, TaskWriteTool())
    await tool.run(TaskWriteArgs(id="a", title="A", after=[]))
    await tool.run(TaskWriteArgs(id="b", title="B", after=["a"]))
    await tool.run(TaskWriteArgs(id="b", title="B", after=[]))
    assert bp.get_node("s1", "b").after == []


async def test_an_unknown_id_is_refused_and_nothing_written(tmp_path):
    tool, _, bp = await _wired(tmp_path, TaskWriteTool())
    out = await tool.run(TaskWriteArgs(id="b", title="B", after=["ghost"]))
    assert out["ok"] is False and "ghost" in out["error"]
    assert bp.get_node("s1", "b") is None


async def test_a_cycle_is_refused(tmp_path):
    tool, _, bp = await _wired(tmp_path, TaskWriteTool())
    await tool.run(TaskWriteArgs(id="a", title="A", after=[]))
    await tool.run(TaskWriteArgs(id="b", title="B", after=["a"]))
    out = await tool.run(TaskWriteArgs(id="a", title="A", after=["b"]))
    assert out["ok"] is False and "wait for each other" in out["error"]
    assert bp.get_node("s1", "a").after == []                  # unchanged


def test_the_planner_text_mentions_after_and_not_part():
    from pathlib import Path
    import glyph
    skill = (Path(glyph.__file__).parent / "builtin" / "skills" / "plan-task" / "SKILL.md").read_text()
    assert "`after`" in skill
    assert "set `part`" not in skill
    assert "`after`" in TaskWriteTool.description
    assert "read-only `delegate`" in skill


# --- final review: what task_write accepts, the scheduler can run ----------------------------

def _run_out(bp):
    """Walk the written tree as the scheduler would; the ids it ran, in order."""
    from glyph.agent import plan_ready as pr
    ran = []
    for _ in range(20):
        ready = pr.ready_leaves(bp.list_nodes("s1"))
        if not ready:
            break
        bp.set_status("s1", ready[0].id, "done")
        ran.append(ready[0].id)
    return ran


async def test_an_old_plan_rewritten_to_wait_on_a_later_unstated_task_is_refused(tmp_path):
    tool, _, bp = await _wired(tmp_path, TaskWriteTool())
    for i in ("01", "02", "03", "04"):
        await tool.run(TaskWriteArgs(id=i, title=i))          # an old plan: every after unstated
    out = await tool.run(TaskWriteArgs(id="03", title="03", after=["04"]))
    assert out["ok"] is False and "wait for each other" in out["error"], out
    assert bp.get_node("s1", "03").after is None              # unchanged
    # the migration: say what 04 waits for first, then 03 may wait for it — and the plan runs
    assert (await tool.run(TaskWriteArgs(id="04", title="04", after=["02"])))["ok"] is True
    assert (await tool.run(TaskWriteArgs(id="03", title="03", after=["04"])))["ok"] is True
    assert sorted(_run_out(bp)) == ["01", "02", "03", "04"]


async def test_a_new_first_task_that_waits_on_the_next_one_is_refused(tmp_path):
    tool, _, bp = await _wired(tmp_path, TaskWriteTool())
    await tool.run(TaskWriteArgs(id="02", title="02"))
    await tool.run(TaskWriteArgs(id="03", title="03"))
    out = await tool.run(TaskWriteArgs(id="01", title="01", after=["02"]))
    assert out["ok"] is False and "wait for each other" in out["error"], out
    assert bp.get_node("s1", "01") is None
    assert _run_out(bp) == ["02", "03"]


async def test_a_rewrite_to_unstated_that_closes_a_cycle_is_refused(tmp_path):
    tool, _, bp = await _wired(tmp_path, TaskWriteTool())
    await tool.run(TaskWriteArgs(id="01", title="01", after=[]))
    await tool.run(TaskWriteArgs(id="02", title="02", after=["01"]))
    await tool.run(TaskWriteArgs(id="03", title="03", after=[]))
    assert (await tool.run(TaskWriteArgs(id="02", title="02", after=["03"])))["ok"] is True
    out = await tool.run(TaskWriteArgs(id="03", title="03", after=None))   # waits for 02 now
    assert out["ok"] is False and "wait for each other" in out["error"], out
    assert bp.get_node("s1", "03").after == []                # unchanged
    assert sorted(_run_out(bp)) == ["01", "02", "03"]


def test_the_slots_in_the_result_line_are_the_execution_servers():
    """task_write's "one of N slots" is how many tasks can run at once — the EXECUTION model's
    server, where each task's calls go (as the pool's width reads it), not the orchestrator's."""
    from types import SimpleNamespace
    from glyph.agent.engine import Engine
    from glyph.agent.run_models import RunModels
    from glyph.model_servers import ModelServer

    main = SimpleNamespace(server=ModelServer("orch", "O", "http://orch.invalid", "", 2))
    execu = SimpleNamespace(server=ModelServer("exec", "E", "http://exec.invalid", "", 6))
    eng = SimpleNamespace(llm_factory=lambda m=None: execu if m == "exec-model" else main,
                          _llm_settings={})

    def models(execution):
        return RunModels(main="main-model", decomposition="", execution=execution, escalation="",
                         verification="", utility="", chosen=False)
    assert Engine._execution_slots(eng, "main-model", models("exec-model")) == 6
    assert Engine._execution_slots(eng, "main-model", models("")) == 2  # no execution model: the main
    assert Engine._execution_slots(eng, "main-model") == 2
    broken = SimpleNamespace(llm_factory=lambda m=None: SimpleNamespace(), _llm_settings={})
    assert Engine._execution_slots(broken, "main-model") >= 1       # unknown: the main's, or one


def test_the_project_build_tree_instruction_asks_for_after():
    """The full-project planner is told what plan-task's planner is: ids set the order, every task
    says what it waits for — never that tasks are simply walked in id order."""
    from glyph.agent.plan_phases import COMPONENTS_AND_TREE_INSTRUCTION, TREE_INSTRUCTION
    for text in (TREE_INSTRUCTION, COMPONENTS_AND_TREE_INSTRUCTION):
        text = " ".join(text.split())
        assert "walked in id order" not in text
        assert "set `after` to the ids of the tasks whose result it needs; `[]` if it needs none" in text
        assert "A task without `after` waits for the one before it." in text


def test_no_stale_lane_wording():
    from pathlib import Path
    import glyph
    root = Path(glyph.__file__).parent
    for rel in ("agent/task_part.py", "toolchain.py"):
        text = (root / rel).read_text()
        assert "lane wave" not in text and "repo lanes" not in text, rel


# --- 2026-11-07 (98947f0d): a milestone written beside its tasks, not above them -------------

def test_the_model_facing_schema_requires_parent():
    """Strict tool calling writes only what is required. With `after` required and `parent` not,
    GLM-5.3-Flash put "belongs to m1" in the one field it had to fill: four tasks `after: ["m1"]`,
    none `parent: "m1"`, so the milestone ran first as one leaf promising the whole milestone."""
    schema = sanitize_schema(TaskWriteArgs.model_json_schema())
    assert "parent" in schema["required"]
    assert TaskWriteArgs(id="a", title="A").parent is None     # optional in Python


async def test_waiting_on_the_childless_task_its_id_names_is_refused_as_a_missed_parent(tmp_path):
    tool, _, bp = await _wired(tmp_path, TaskWriteTool())
    assert (await tool.run(TaskWriteArgs(id="m1", title="Milestone 1", after=[])))["ok"] is True
    out = await tool.run(TaskWriteArgs(id="m1-wp1-api", title="WP1", after=["m1"]))
    assert out["ok"] is False, out
    assert '`parent: "m1"`' in out["error"], out
    assert bp.get_node("s1", "m1-wp1-api") is None


async def test_the_same_task_under_its_milestone_is_written(tmp_path):
    tool, _, bp = await _wired(tmp_path, TaskWriteTool())
    await tool.run(TaskWriteArgs(id="m1", title="Milestone 1", after=[]))
    out = await tool.run(TaskWriteArgs(id="m1-wp1-api", title="WP1", parent="m1", after=[]))
    assert out["ok"] is True, out
    assert bp.get_node("s1", "m1").children == ["m1-wp1-api"]


async def test_waiting_on_an_unrelated_task_is_still_an_ordinary_wait(tmp_path):
    tool, _, bp = await _wired(tmp_path, TaskWriteTool())
    await tool.run(TaskWriteArgs(id="01-setup", title="setup", after=[]))
    out = await tool.run(TaskWriteArgs(id="02-api", title="api", after=["01-setup"]))
    assert out["ok"] is True and out["starts"] == "starts after 01-setup", out
    # a shared prefix that is not the whole id is not a claim of membership
    await tool.run(TaskWriteArgs(id="m1", title="m1", after=[]))
    assert (await tool.run(TaskWriteArgs(id="m10", title="m10", after=["m1"])))["ok"] is True
