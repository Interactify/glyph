"""One delegate call can carry several tasks, and they run at the same time.

26/9: asked to review Acme's four repositories, the model handed out one sub-agent, waited,
then the next. Several calls in one reply run at once — but a local model writes one call per reply
almost always (45 of ~990 replies had more). A list in one call is the shape it already writes.

9/10: it happened again on the same review. `task` was still offered beside `tasks`, and the loop
recorded every split call as `task`, so the model's own history showed it the single form every
time. Now `tasks` is the only shape the model is shown, and the only one recorded. Each split call
starts its sub-agent in the background and answers at once; its report arrives as a message
(agent/background.py)."""
from __future__ import annotations

import asyncio
import json

import pytest
from pydantic import ValidationError

from glyph.agent.llm import AssistantTurn, ToolCall
from glyph.agent.loop import _split_delegate_lists, run_agent
from glyph.builtin.tools import DelegateArgs, DelegateTool
from tests.backend.test_parallel_delegates import (_Probe, _SeqLLM, _registry, _reports,
                                                   _tool_results)


def _call(cid, **args):
    return ToolCall(cid, "delegate", json.dumps(args))


async def test_one_call_with_four_tasks_runs_four_sub_agents_at_once():
    repos = ["acme-api", "acme-render-v2", "acme-socket-redis", "acme.example"]
    probe = _Probe()
    got = []

    all_in = asyncio.Event()

    async def runner(task, playbook=None):
        got.append((task, playbook))
        async with probe.running():          # a barrier, not a duration: all four inside at once
            if probe.now == 4:
                all_in.set()
            try:
                await asyncio.wait_for(all_in.wait(), timeout=2)
            except asyncio.TimeoutError:
                pass
        return f"reviewed {task}"

    llm = _SeqLLM([AssistantTurn(content="", tool_calls=[
        _call("c1", tasks=[f"Review {r}" for r in repos], playbook="review")])], parallel=5)
    messages = await run_agent("go", llm, _registry(runner), lambda e: None, verify_before_done=False)

    assert probe.peak == 4, "all four sub-agents must be running at once"
    assert sorted(got) == sorted((f"Review {r}", "review") for r in repos)
    results = _tool_results(messages)
    assert [cid for cid, _ in results] == ["c1_1", "c1_2", "c1_3", "c1_4"]      # the order asked
    assert [(r["status"], r["task"]) for _, r in results] == [("started", f"Review {r}") for r in repos]
    # each sub-agent's own findings reach the model as its report
    heard = {h.splitlines()[1]: h for h in _reports(messages)}
    assert sorted(heard) == sorted(f"Sub-agent finished: Review {r}" for r in repos)
    assert all(f"reviewed Review {r}" in heard[f"Sub-agent finished: Review {r}"] for r in repos)
    # the reply as recorded holds one call per task, so every result answers a call it made
    asked = next(m for m in messages if m.get("role") == "assistant" and m.get("tool_calls"))
    assert [c["id"] for c in asked["tool_calls"]] == ["c1_1", "c1_2", "c1_3", "c1_4"]
    # ...and each is written in the list shape, so the model's history never shows it another one
    assert [json.loads(c["function"]["arguments"]) for c in asked["tool_calls"]] == [
        {"playbook": "review", "tasks": [f"Review {r}"]} for r in repos]


async def test_the_server_still_bounds_how_many_run_at_once():
    probe = _Probe()

    async def runner(task, playbook=None):
        async with probe.running():
            await asyncio.sleep(0.03)
        return task

    llm = _SeqLLM([AssistantTurn(content="", tool_calls=[
        _call("c1", tasks=["a", "b", "c", "d", "e"], playbook="research")])], parallel=3)
    await run_agent("go", llm, _registry(runner), lambda e: None, verify_before_done=False)
    assert probe.peak == 2, "three slots: two sub-agents, one kept for the orchestrator"


def test_the_model_is_shown_only_the_list():
    params = DelegateTool().json_schema()["function"]["parameters"]
    assert "task" not in params["properties"]
    assert params["properties"]["tasks"]["type"] == "array"
    assert "tasks" in params.get("required", [])


def test_a_call_in_the_old_single_form_still_runs_as_a_list():
    assert DelegateArgs(task="t").tasks == ["t"]
    assert DelegateArgs(task="first", tasks=["second"]).tasks == ["first", "second"]


def test_splitting_writes_every_delegate_call_as_a_list():
    one = _split_delegate_lists([_call("c1", task="only", playbook="research")])
    assert [(c.id, json.loads(c.arguments)) for c in one] == [("c1", {"playbook": "research", "tasks": ["only"]})]
    single = _split_delegate_lists([_call("c2", tasks=["x"], playbook="review")])
    assert [(c.id, json.loads(c.arguments)) for c in single] == [("c2", {"playbook": "review", "tasks": ["x"]})]
    both = _split_delegate_lists([_call("c3", task="first", tasks=["second", "  "])])
    assert [(c.id, json.loads(c.arguments)["tasks"]) for c in both] == [("c3_1", ["first"]), ("c3_2", ["second"])]


def test_splitting_keeps_everything_else_as_it_came():
    empty = _call("c0", tasks=["  "])
    assert _split_delegate_lists([empty]) == [empty]
    other = ToolCall("c4", "files", json.dumps({"action": "read", "path": "a", "tasks": ["x", "y"]}))
    broken = ToolCall("c5", "delegate", "{not json")
    assert _split_delegate_lists([other, broken]) == [other, broken]


async def test_without_the_loop_the_tool_runs_each_task_and_returns_every_result():
    t = DelegateTool()

    async def runner(task, playbook=None):
        return f"did {task}"
    t.runner = runner
    res = await t.run(DelegateArgs(tasks=["a", "b"], playbook="research"))
    assert res["ok"] is True and [r["result"] for r in res["results"]] == ["did a", "did b"]
    assert (await t.run(DelegateArgs(tasks=["  "])))["ok"] is False
    with pytest.raises(ValidationError):
        DelegateArgs()


async def test_each_split_task_knows_the_call_it_answers():
    """A list in one call is split into one call per task (c1_1, c1_2 …), and each sub-agent is
    told which: that id is what puts the call and its sub-agent on one line in the conversation."""
    from glyph.agent import progress
    seen = {}

    async def runner(task, playbook=None):
        seen[task] = progress.call_id.get()
        return task

    llm = _SeqLLM([AssistantTurn(content="", tool_calls=[
        _call("c1", tasks=["a", "b", "c"], playbook="review")])], parallel=3)
    await run_agent("go", llm, _registry(runner), lambda e: None, verify_before_done=False)
    assert seen == {"a": "c1_1", "b": "c1_2", "c": "c1_3"}
    assert progress.call_id.get() is None, "the id must not outlive the call"


def test_the_cli_line_shows_the_task_in_either_shape():
    from glyph.cli_session.render import tool_args
    assert tool_args("delegate", json.dumps({"tasks": ["Review the API"], "playbook": "review"})) == "Review the API"
    assert tool_args("delegate", json.dumps({"task": "Build the map"})) == "Build the map"


def test_tasks_given_as_one_string_is_a_list_of_one():
    """Session 9d8674e1: the model sent `tasks` as a string twice in one run, and each refused call
    cost a whole round."""
    assert DelegateArgs(tasks="Review /r/site").tasks == ["Review /r/site"]
    assert DelegateArgs(tasks='["a", "b"]').tasks == ["a", "b"]      # a list written as a string
    assert DelegateArgs(tasks="[not a list").tasks == ["[not a list"]
    assert DelegateArgs(task="first", tasks="second").tasks == ["first", "second"]


def test_splitting_writes_a_string_task_list_as_a_list():
    one = _split_delegate_lists([_call("c1", tasks="only", playbook="review")])
    assert [(c.id, json.loads(c.arguments)) for c in one] == [("c1", {"playbook": "review", "tasks": ["only"]})]


# ── session 6bacac55 (2026-10-16): three tasks as ONE string inside the list ─────────────────
# GLM-5.3-Flash wrote `tasks: ["[\n\"…\", \"…\", \"…\"]"]` — a JSON list spelled inside the list's
# only string, with raw newlines in its strings. One sub-agent started, titled "[", and the model
# waited for two that never existed.

def _observed():
    from pathlib import Path
    return json.loads((Path(__file__).parent / "fixtures" / "delegate_tasks_one_json_string.json")
                      .read_text())


def _spelled():
    return json.loads(_observed()["tasks"][0], strict=False)


def test_a_list_item_that_spells_a_json_list_is_those_tasks():
    tasks = DelegateArgs(**_observed()).tasks
    assert len(tasks) == 3 and tasks == _spelled()
    assert [t.split()[2] for t in tasks] == ["/Users/alice/web/llmtest/acme/acme-render-v2",
                                             "/Users/alice/web/llmtest/acme/acme.example",
                                             "/Users/alice/web/llmtest/acme/acme-api"]


def test_a_string_spelling_a_list_with_raw_newlines_is_that_list():
    assert DelegateArgs(tasks='[\n"line one\nline two", "b"\n]').tasks == ["line one\nline two", "b"]


def test_splitting_expands_a_list_spelled_inside_the_list():
    calls = _split_delegate_lists([ToolCall("c1", "delegate", json.dumps(_observed()))])
    assert [c.id for c in calls] == ["c1_1", "c1_2", "c1_3"]
    assert [json.loads(c.arguments)["tasks"] for c in calls] == [[t] for t in _spelled()]


def test_a_normal_list_is_unchanged():
    assert DelegateArgs(tasks=["Review /r/api", "[WIP] tidy /r/site"]).tasks == \
        ["Review /r/api", "[WIP] tidy /r/site"]
    calls = _split_delegate_lists([_call("c1", tasks=["a", "b"], playbook="review")])
    assert [(c.id, json.loads(c.arguments)) for c in calls] == [
        ("c1_1", {"playbook": "review", "tasks": ["a"]}),
        ("c1_2", {"playbook": "review", "tasks": ["b"]})]


# ── session 6bacac55 (2026-10-15 15:51:26): `tasks` as a list of objects ─────────────────────
# `tasks: [{"playbook": "review", "tasks": ["…"]}, …×3]` — each object its own delegate call.
# Refused whole with three validation errors; the model spent a round sending it again.

def _objects():
    from pathlib import Path
    return json.loads((Path(__file__).parent / "fixtures" / "delegate_tasks_list_of_objects.json")
                      .read_text())


def test_splitting_makes_each_task_object_its_own_call_with_its_playbook():
    args = _objects()
    calls = _split_delegate_lists([ToolCall("c1", "delegate", json.dumps(args))])
    assert [(c.id, json.loads(c.arguments)) for c in calls] == [
        (f"c1_{i}", {"playbook": "review", "tasks": item["tasks"]})
        for i, item in enumerate(args["tasks"], 1)]


def test_a_task_object_without_a_playbook_takes_the_calls_own():
    calls = _split_delegate_lists([_call("c1", playbook="research", tasks=[
        {"playbook": "implement", "tasks": ["Build the form"]}, {"task": "Read the docs"},
        "Look at the API"])])
    assert [json.loads(c.arguments) for c in calls] == [
        {"playbook": "implement", "tasks": ["Build the form"]},
        {"playbook": "research", "tasks": ["Read the docs"]},
        {"playbook": "research", "tasks": ["Look at the API"]}]


def test_task_objects_are_their_tasks_and_their_one_playbook():
    args = DelegateArgs(**_objects())
    assert args.tasks == [item["tasks"][0] for item in _objects()["tasks"]]
    assert args.playbook == "review"


def test_task_objects_that_name_different_playbooks_are_refused_in_one_call():
    """Outside the loop's split, one call has one playbook: which of two was meant is not known."""
    with pytest.raises(ValidationError, match="playbook"):
        DelegateArgs(tasks=[{"playbook": "implement", "tasks": ["a"]},
                            {"playbook": "review", "tasks": ["b"]}])
