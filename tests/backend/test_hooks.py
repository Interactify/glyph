"""The five hooks: where behaviour attaches, and the first behaviours that live on them.

docs/harness.md, "The kernel": five fixed points — before a run, before a turn, after a tool
result, before a final answer, after a run. The loop calls them and knows nothing about what hangs
there. `quiet_stretch` and `read_loop` are the first behaviours moved out of the loop onto a hook;
their once-per-run latch lives in the behaviour, so it must never leak from one run into the next.
"""
import dataclasses
import json

import pytest
from pydantic import BaseModel

from glyph.agent.behaviours import CATALOGUE, QUIET_STRETCH, READ_LOOP, READ_LOOP_AT, Behaviour
from glyph.agent.hooks import Hooks, TurnState, default_hooks
from glyph.agent.llm import AssistantTurn, ToolCall
from glyph.agent.loop import run_agent
from glyph.builtin.tools import FilesTool
from glyph.tools.base import Tool, ToolRegistry
from glyph.tools.shell import ShellTool

_BOTH = frozenset({"small", "large"})


class _LLM:
    def __init__(self, turns):
        self.turns, self.calls = list(turns), 0

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        turn = self.turns[min(self.calls, len(self.turns) - 1)]
        self.calls += 1
        return turn


class _Failing:
    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        raise RuntimeError("model process died")


def _state(**kw) -> TurnState:
    base = dict(real_turns=0, tool_turns=0, consecutive=0, unproductive=0, quiet_since=0,
                world_version=0, did_tool=False, bundle="small", push_when_asking=True)
    base.update(kw)
    return TurnState(**base)


def _list(i, path):
    return AssistantTurn(content="", tool_calls=[
        ToolCall(f"c{i}", "files", json.dumps({"action": "list", "path": str(path)}))])


def _echo(i):
    return AssistantTurn(content="", tool_calls=[
        ToolCall(f"e{i}", "shell", json.dumps({"command": f"echo {i}"}))])


@pytest.fixture
def probes(monkeypatch):
    """One catalogued probe per hook, each recording into the run's own event list."""
    for hook in ("before_run", "before_turn", "after_tool_result", "before_final_answer",
                 "after_run"):
        monkeypatch.setitem(CATALOGUE, f"probe_{hook}", Behaviour(
            name=f"probe_{hook}", purpose="Records that it fired.", hook=hook, bundles=_BOTH,
            avoid_when="Always, outside a test."))

    def build(out: list, states: list | None = None) -> Hooks:
        hooks = Hooks()
        for hook in ("before_run", "before_turn", "after_tool_result", "before_final_answer",
                     "after_run"):
            def fn(state, messages, emit, _hook=hook):
                out.append(("hook", _hook))
                if states is not None:
                    states.append((_hook, state))
            hooks.on(hook, f"probe_{hook}", fn)
        return hooks
    return build


def _fired(out):
    return [e[1] for e in out if isinstance(e, tuple)]


# ── the hook points ──────────────────────────────────────────────────────────────────────────────

async def test_each_hook_fires_in_order_and_after_run_precedes_run_finished(tmp_path, probes):
    out, states = [], []
    llm = _LLM([_list(0, tmp_path), AssistantTurn(content="done", tool_calls=[])])
    await run_agent("x", llm, ToolRegistry([FilesTool()]), out.append, hooks=probes(out, states),
                    verify_before_done=False)
    assert _fired(out) == ["before_run", "before_turn", "after_tool_result", "before_turn",
                           "before_final_answer", "after_run"]
    # after_run is said before the run says it is finished, and the finish is still the last word
    assert out.index(("hook", "after_run")) == len(out) - 2
    assert getattr(out[-1], "type", None) == "run_finished"
    # the view a hook gets is the loop's own counters at that moment
    first, last = states[0][1], states[-1][1]
    assert (first.tool_turns, first.real_turns, first.did_tool) == (0, 0, False)
    assert (last.tool_turns, last.real_turns, last.did_tool) == (1, 1, True)


async def test_a_hook_gets_a_view_it_cannot_write_back_through():
    with pytest.raises(dataclasses.FrozenInstanceError):
        _state().consecutive = 9


# Each scenario names the words only its own way out says, so a scenario that drifted onto another
# return path (and still fired after_run once) fails instead of passing for the wrong reason.

def _verifier_gives_up():
    async def verifier(messages, task="", **_):
        return False, "still broken"

    async def escalate(feedback):
        return "stop"
    write = AssistantTurn(content="", tool_calls=[ToolCall(
        "w", "files", json.dumps({"action": "write", "path": "a.py", "content": "x"}))])
    return ([write, AssistantTurn(content="All done.", tool_calls=[])],
            {"verifier": verifier, "on_verify_escalate": escalate, "max_steps": 30},
            "I could not get the work approved by the verifier")


def _stuck_repeating():
    same = AssistantTurn(content="", tool_calls=[ToolCall(
        "s", "shell", json.dumps({"command": "touch b.txt"}))])
    return ([same] * 10, {"max_steps": 30, "large_model": True},
            "I was stuck in a loop with the same action")          # the REPEAT_ABORT stop


def _stuck_skipped():
    # two calls taking turns: never the same one in a row (so not the REPEAT_ABORT stop), each
    # skipped once it has run REPEAT_TOTAL times, until every turn is a skip
    calls = [AssistantTurn(content="", tool_calls=[ToolCall(
        f"s{i}", "shell", json.dumps({"command": f"echo {'ab'[i % 2]}"}))]) for i in range(20)]
    return calls, {"max_steps": 30}, "got stuck in a repeat loop"   # the unproductive-turn stop


def _empty_reply():
    from glyph.agent.loop import NO_RESPONSE_MSG
    return [AssistantTurn(content="", tool_calls=[])], {"max_steps": 30}, NO_RESPONSE_MSG


def _stopped():
    calls = {"n": 0}

    def should_stop():
        calls["n"] += 1
        return calls["n"] > 3
    return ([_echo(i) for i in range(10)], {"max_steps": 30, "should_stop": should_stop},
            "Stopped by user.")


def _max_steps():
    return [_echo(i) for i in range(10)], {"max_steps": 3}, "reached max steps (3)"


class _NoArgs(BaseModel):
    command: str = ""


class _FailingShell(Tool):
    name = "shell"
    description = "fails every time"
    args_model = _NoArgs

    async def run(self, args):
        return {"ok": False, "exit_code": 2, "stdout": "", "stderr": "error"}


def _no_progress(monkeypatch):
    """Different commands (so the exact-repeat guard never fires) in one coarse bucket, failing."""
    from glyph import config
    monkeypatch.setattr(config, "NOPROGRESS_STOP", 3)
    failing = [AssistantTurn(content="", tool_calls=[ToolCall(
        f"f{i}", "shell", json.dumps({"command": f"python -m pytest t_{i}.py"}))]) for i in range(10)]
    return failing, {"max_steps": 30}, "without progress and stopped"


def _said(out) -> str:
    words = []
    for e in out:
        for field in ("content", "message"):
            v = getattr(e, field, None)
            if isinstance(v, str):
                words.append(v)
    return "\n".join(words)


@pytest.mark.parametrize("scenario, finished", [
    (_verifier_gives_up, True), (_stuck_repeating, True), (_stuck_skipped, True), (_empty_reply, True),
    (_stopped, True), (_max_steps, False),
])
async def test_after_run_fires_once_on_every_early_return(tmp_path, monkeypatch, probes,
                                                          scenario, finished):
    monkeypatch.chdir(tmp_path)
    turns, kw, marker = scenario()
    out = []
    await run_agent("x", _LLM(turns), ToolRegistry([FilesTool(), ShellTool()]), out.append,
                    hooks=probes(out), **kw)
    assert marker in _said(out), f"left by another way out than {scenario.__name__}"
    assert _fired(out).count("after_run") == 1
    ends = [i for i, e in enumerate(out) if getattr(e, "type", None) == "run_finished"]
    assert len(ends) == (1 if finished else 0)
    if finished:
        assert out.index(("hook", "after_run")) == ends[0] - 1 == len(out) - 2


async def test_after_run_fires_when_the_model_call_fails(probes):
    out = []
    await run_agent("x", _Failing(), ToolRegistry([]), out.append, hooks=probes(out))
    assert _fired(out) == ["before_run", "before_turn", "after_run"]
    assert any(getattr(e, "type", None) == "run_error" for e in out)


async def test_the_stuck_stop_says_its_last_result_to_the_hook_first(tmp_path, monkeypatch, probes):
    """The no-progress stop appends the failing call's result and returns; after_tool_result fires
    for that result like every other one, before the run ends."""
    monkeypatch.chdir(tmp_path)
    turns, kw, marker = _no_progress(monkeypatch)
    out = []
    await run_agent("x", _LLM(turns), ToolRegistry([_FailingShell()]), out.append,
                    hooks=probes(out), **kw)
    assert marker in _said(out)
    results = [i for i, e in enumerate(out) if getattr(e, "type", None) == "tool_call_result"]
    fired = [i for i, e in enumerate(out) if e == ("hook", "after_tool_result")]
    assert len(fired) == len(results) == 3
    assert fired[-1] > results[-1]                 # the stopping call's result was seen too
    assert _fired(out).count("after_run") == 1


def _breaking(monkeypatch, hook):
    monkeypatch.setitem(CATALOGUE, f"probe_{hook}", Behaviour(
        name=f"probe_{hook}", purpose="Breaks.", hook=hook, bundles=_BOTH, avoid_when="Always."))
    hooks = Hooks()

    def boom(state, messages, emit):
        raise RuntimeError("behaviour bug")
    hooks.on(hook, f"probe_{hook}", boom)
    return hooks


async def test_a_hook_that_raises_still_lets_the_run_say_it_finished(monkeypatch):
    """after_run sits between the run's last word and its RunFinished: a behaviour that breaks
    there is skipped and named, and the run still says it finished."""
    out = []
    await run_agent("x", _LLM([AssistantTurn(content="hi", tool_calls=[])]), ToolRegistry([]),
                    out.append, hooks=_breaking(monkeypatch, "after_run"))
    notices = [e.message for e in out if getattr(e, "type", None) == "notice"]
    assert notices == ["A behaviour failed and was skipped: probe_after_run — behaviour bug"]
    assert getattr(out[-1], "type", None) == "run_finished"


async def test_a_broken_behaviour_before_a_turn_does_not_end_the_run(monkeypatch, tmp_path):
    """A plugin will hang on these hooks; a broken one must not take a run down. It is shown —
    named, each time it fails — and the run does its work and answers."""
    out = []
    turns = [_list(0, tmp_path), AssistantTurn(content="done", tool_calls=[])]
    await run_agent("x", _LLM(turns), ToolRegistry([FilesTool()]), out.append,
                    hooks=_breaking(monkeypatch, "before_turn"), verify_before_done=False)
    notices = [e.message for e in out if getattr(e, "type", None) == "notice"]
    assert notices == ["A behaviour failed and was skipped: probe_before_turn — behaviour bug"] * 2
    assert [e.content for e in out if getattr(e, "type", None) == "assistant_message_complete"] \
        == ["done"]
    assert [e for e in out if getattr(e, "type", None) == "tool_call_result"]
    assert getattr(out[-1], "type", None) == "run_finished"
    assert not [e for e in out if getattr(e, "type", None) == "run_error"]


async def test_a_hook_sees_the_runs_bundle(tmp_path, probes):
    for large, bundle in ((False, "small"), (True, "large")):
        out, states = [], []
        await run_agent("x", _LLM([AssistantTurn(content="hi", tool_calls=[])]), ToolRegistry([]),
                        out.append, hooks=probes(out, states), large_model=large)
        assert {s.bundle for _h, s in states} == {bundle}


# ── registering ──────────────────────────────────────────────────────────────────────────────────

def test_a_hook_takes_only_a_catalogued_behaviour_at_its_catalogued_point():
    hooks = Hooks()
    with pytest.raises(KeyError):
        hooks.on("before_turn", "no_such_behaviour", lambda s, m, e: None)
    with pytest.raises(ValueError):
        hooks.on("after_run", "read_loop", lambda s, m, e: None)   # catalogued at before_turn
    with pytest.raises(ValueError):
        hooks.on("between_turns", "read_loop", lambda s, m, e: None)
    assert hooks.names("before_turn") == []


def test_default_hooks_carry_the_moved_behaviours_for_their_bundle(monkeypatch):
    for bundle in ("small", "large"):
        assert default_hooks(bundle).names("before_turn") == ["quiet_stretch", "read_loop"]
        for hook in ("before_run", "after_tool_result", "before_final_answer", "after_run"):
            assert default_hooks(bundle).names(hook) == []
    with pytest.raises(ValueError):      # an unknown bundle carries nothing — required ones included
        default_hooks("x")
    monkeypatch.setitem(CATALOGUE, "read_loop",
                        dataclasses.replace(CATALOGUE["read_loop"], bundles=frozenset({"large"})))
    assert default_hooks("small").names("before_turn") == ["quiet_stretch"]
    assert default_hooks("large").names("before_turn") == ["quiet_stretch", "read_loop"]


# ── read_loop ────────────────────────────────────────────────────────────────────────────────────

async def test_read_loop_fires_once_at_read_loop_at_consecutive_repeats():
    hooks, messages, out = default_hooks("small"), [], []
    await hooks.fire("before_turn", _state(consecutive=READ_LOOP_AT - 1), messages, out.append)
    assert messages == []
    for _ in range(3):
        await hooks.fire("before_turn", _state(consecutive=READ_LOOP_AT), messages, out.append)
    assert messages == [{"role": "user", "content": "[Glyph · read_loop]\n" + READ_LOOP}]
    assert [e.name for e in out if e.type == "behaviour_spoke"] == ["read_loop"]


async def test_the_latch_never_leaks_from_one_run_into_the_next(tmp_path):
    """default_hooks() builds fresh behaviours each call: two runs in a row both break the loop."""
    for _ in range(2):
        out = []
        turns = [_list(i, tmp_path) for i in range(5)] + [AssistantTurn(content="d", tool_calls=[])]
        messages = await run_agent("review", _LLM(turns), ToolRegistry([FilesTool()]), out.append,
                                   max_steps=20, verify_before_done=False)
        told = [m for m in messages if m["role"] == "user"
                and str(m["content"]).startswith("[Glyph · read_loop]")]
        assert len(told) == 1
        assert [e.name for e in out if e.type == "behaviour_spoke"].count("read_loop") == 1


async def test_the_loop_itself_no_longer_breaks_a_read_loop(tmp_path):
    """The kernel knows nothing about what hangs on a hook: with none, nothing is said."""
    turns = [_list(i, tmp_path) for i in range(5)] + [AssistantTurn(content="d", tool_calls=[])]
    messages = await run_agent("review", _LLM(turns), ToolRegistry([FilesTool()]), [].append,
                               max_steps=20, verify_before_done=False, hooks=Hooks())
    assert not [m for m in messages if "the same call several times in a row" in str(m.get("content"))]


# ── quiet_stretch ────────────────────────────────────────────────────────────────────────────────

async def test_quiet_stretch_tells_the_person_once_and_never_the_model():
    hooks, messages, out = default_hooks("large"), [], []
    await hooks.fire("before_turn", _state(real_turns=QUIET_STRETCH - 1), messages, out.append)
    assert out == []
    for n in (QUIET_STRETCH, QUIET_STRETCH + 5):
        await hooks.fire("before_turn", _state(real_turns=n), messages, out.append)
    notices = [e for e in out if e.type == "notice"]
    assert len(notices) == 1 and notices[0].message.startswith(f"🔎 {QUIET_STRETCH} steps in a row")
    assert [(e.name, e.tokens) for e in out if e.type == "behaviour_spoke"] == [("quiet_stretch", 0)]
    assert messages == []


async def test_quiet_stretch_counts_from_the_last_change_and_keeps_out_of_answer_runs():
    hooks, out = default_hooks("small"), []
    await hooks.fire("before_turn", _state(real_turns=QUIET_STRETCH + 10, quiet_since=11),
                     [], out.append)
    assert out == []                                     # 39 since the last change: not yet
    await hooks.fire("before_turn", _state(real_turns=QUIET_STRETCH + 10,
                                           push_when_asking=False), [], out.append)
    assert out == []                                     # a run that answers is never nagged
