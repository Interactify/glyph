"""Two ways a task that DID the work still ends up blocked.

Observed in a real run: `03a-camera` outgrew its context, split cleanly into four steps, and then
step-2 outgrew its own budget and asked to be split again. The decomposer put the request to the
model as free text — "Return ONLY a JSON array" — and the model answered with 115 characters of
prose. No JSON, no children, so the executor fell through to `blocked`. Meanwhile the deliverable
existed: step-2's acceptance is seven greps over one scene file, and every one of them passes.

A split is not a failure. It only becomes one when nothing catches it."""
import json

import pytest

from glyph import config
from glyph.agent.plan_executor import execute_plan
from glyph.knowledge.blueprint import BlueprintStore, TaskNode


# ── the machine check is a fact, not an opinion ──────────────────────────────────────────────────

def _store(tmp_path):
    s = BlueprintStore(str(tmp_path / "p"))
    s.write_node("s1", TaskNode(id="root", title="root", children=["a", "b"]))
    s.write_node("s1", TaskNode(id="a", title="A", parent="root",
                                acceptance="Run `test -f out.txt`"))
    s.write_node("s1", TaskNode(id="b", title="B", parent="root"))
    return s


async def _run(tmp_path, *, machine_check):
    s = _store(tmp_path)

    async def run_leaf(node, feedback="", escalate=False):
        return (f"del-{node.id}", "tried")

    async def verify_leaf(node, result):
        return (node.id != "a", "the verifier could not tell")   # 'a' never verifies

    asked = []

    async def on_blocked(node, fb):
        asked.append(node.id)
        return "skip"

    res = await execute_plan(s, "s1", run_leaf, verify_leaf, on_blocked, lambda *a: None,
                             max_retries=0, machine_check=machine_check)
    return s, res, asked


async def test_a_task_whose_acceptance_passes_is_done_not_blocked(tmp_path):
    """The one from the real run. The verifier could not confirm it, the run went badly — and the
    file is there. Blocking it would ask a human to check something a command already answered."""
    async def machine_check(node):
        return True

    s, res, asked = await _run(tmp_path, machine_check=machine_check)

    assert s.get_node("s1", "a").status == "done"
    assert asked == [], "nobody should have been asked about work that is demonstrably finished"
    assert res["complete"] is True


async def test_a_task_whose_acceptance_fails_still_blocks(tmp_path):
    """The check may only ever RESCUE. A failing or absent machine check changes nothing."""
    async def machine_check(node):
        return False

    s, res, asked = await _run(tmp_path, machine_check=machine_check)

    assert s.get_node("s1", "a").status == "blocked"
    assert asked == ["a"]


async def test_no_machine_check_behaves_exactly_as_before(tmp_path):
    s, res, asked = await _run(tmp_path, machine_check=None)
    assert s.get_node("s1", "a").status == "blocked" and asked == ["a"]


async def test_a_split_that_could_not_be_decomposed_is_rescued_by_its_own_acceptance(tmp_path):
    """Exactly the observed shape: the leaf asks to be split, the decomposer produces nothing, and
    the work is already on disk. Before this, that combination was a dead end."""
    s = _store(tmp_path)

    async def run_leaf(node, feedback="", escalate=False):
        if node.id == "a":
            return ("del-a", f"{config.SPLIT_SENTINEL} context budget reached")
        return ("del-b", "built")

    async def verify_leaf(node, result):
        return (not result.startswith(config.SPLIT_SENTINEL), result)

    async def on_over_context(node):
        return False                      # the decomposer answered with prose — no children

    async def on_blocked(node, fb):
        return "skip"

    res = await execute_plan(s, "s1", run_leaf, verify_leaf, on_blocked, lambda *a: None,
                             on_over_context=on_over_context,
                             machine_check=lambda node: _true())

    assert s.get_node("s1", "a").status == "done"
    assert res["complete"] is True


async def _true():
    return True


# ── the decomposer has to come back with JSON ────────────────────────────────────────────────────

def test_json_schema_providers_can_be_constrained():
    """Known local providers honour `response_format: {type: json_schema}` for structured answers,
    while unknown/custom providers fail open."""
    from glyph.agent.constrained import answer_schema_kwargs, constrained_kwargs

    assert answer_schema_kwargs("llamacpp", {"type": "object"})["response_format"]["type"] == "json_schema"
    assert answer_schema_kwargs("ollama", {"type": "object"})["response_format"]["type"] == "json_schema"
    assert answer_schema_kwargs("custom", {"type": "object"}) == {}, "still fails open"
    assert constrained_kwargs("custom", {"type": "object"}) == {}


async def test_a_schema_reaches_the_request(monkeypatch):
    """The constraint has to survive the whole path — complete -> _complete_locked -> _stream_once."""
    from glyph.agent import llm as _llm

    seen = {}

    async def spy(self, messages, tools, on_token, on_reasoning, should_stop, extra):
        seen.update(extra or {})
        return {"content": "[]", "reasoning": "", "tool_calls": [], "finish_reason": "stop",
                "usage": {"prompt": 1, "completion": 1, "prompt_last": 1},
                "looped": False}

    monkeypatch.setattr(_llm.OllamaClient, "_stream_with_load_retry", spy)
    c = _llm.OllamaClient("m", base_url="http://127.0.0.1:1/v1", api_key="k", provider_id="llamacpp")
    await c.complete([{"role": "user", "content": "x"}], [],
                     response_schema={"type": "object", "properties": {}})

    assert seen.get("response_format", {}).get("type") == "json_schema"


def test_the_decomposer_accepts_both_shapes():
    """A constrained answer is an OBJECT with a key; an unconstrained one is a bare array. The
    parser has to take either, or turning the constraint on breaks the providers without it."""
    from glyph.agent.engine import parse_subtasks

    arr = '[{"id": "step-1", "title": "A"}]'
    obj = '{"subtasks": [{"id": "step-1", "title": "A"}]}'
    fenced = '```json\n' + obj + '\n```'
    assert parse_subtasks(arr) == parse_subtasks(obj) == parse_subtasks(fenced)
    assert parse_subtasks(arr)[0]["id"] == "step-1"
    assert parse_subtasks("I would split this into a scene task and a script task.") is None
    assert parse_subtasks("") is None


# ── the wiring, which is where this wants to die ─────────────────────────────────────────────────

async def test_a_run_verifies_a_task_by_running_its_acceptance_command(db, tmp_path):
    """End to end, and the one that decides whether any of this reaches a real run.

    The task's acceptance is the shape the planner actually writes — ``Run `...`; exit code is 0`` —
    and the command passes. The model says it failed. Before this, `checks` was empty and
    `extract_path_check` returned None for that sentence, so zero machine checks ran, the only
    signal left was the model, and the task blocked with `check_results: []`. That is the observed
    failure, reproduced.

    An earlier version of this test passed WITHOUT the wiring, because verification is off by
    default in the settings the suite loads: the leaf was approved and marked done by a route that
    had nothing to do with the fix. `verify=True` is what makes it bite."""
    from glyph.agent.engine import Engine
    from glyph.agent.llm import AssistantTurn
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode, resolve_blueprint_base
    from glyph.knowledge.store import KnowledgeStore
    from glyph.tools.base import ToolRegistry
    from glyph.server import LLM_SETTINGS, project_dir

    work = tmp_path / "code"
    work.mkdir()
    (work / "rig.tscn").write_text("[node name=\"CameraRig\"]\nCamera3D\n")

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    await db.set_session_working_dir("s1", str(work))

    bp = BlueprintStore(resolve_blueprint_base(str(work), project_dir("p1"), "s1"))
    bp.write_node("s1", TaskNode(id="root", title="root", children=["a"]))
    bp.write_node("s1", TaskNode(
        id="a", title="Build the rig scene", parent="root",
        # An EXISTENCE check: the task cannot pass it by typing a string, only by making the file.
        # A grep for a literal in a file the task writes is refused now — see
        # test_acceptance_command.test_the_acceptance_from_the_run_that_blocked_is_now_REFUSED.
        acceptance="Run `test -f rig.tscn` from the project root; exit code is 0."))

    class _Unhelpful:
        model = "m"

        async def complete(self, messages, tools, on_token=None, on_reasoning=None,
                           should_stop=None, response_schema=None):
            return AssistantTurn(content="I was not able to complete this task.", tool_calls=[],
                                 usage={"prompt": 10, "prompt_last": 10, "completion": 6})

        def use_profile(self, name):
            pass

    eng = Engine(db=db, llm_factory=lambda model=None: _Unhelpful(),
                 registry_factory=lambda store=None, disabled=None: ToolRegistry([]),
                 store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
                 broadcast=lambda e: None, llm_settings=LLM_SETTINGS)
    eng.start()
    await eng.enqueue("s1", "p1", "Execute the plan.", run_mode="execute_plan", verify=True)
    await eng.queue_idle()

    node = bp.get_node("s1", "a")
    assert node.status == "done", "the acceptance command passes — nothing should have blocked"
    assert node.check_results, "and the exit code must be recorded as the reason"
    assert any(r.get("type") == "command" and r.get("passed") for r in node.check_results)
