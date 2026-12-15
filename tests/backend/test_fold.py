"""A run must not die of its own length.

Session d4f8842f (2026-11-01) built a 3D scene on DeepSeek-V4.1-Flash with a 524,288-token window.
It made 1,009 tool calls in one run. Compaction trimmed the old results, but their calls' arguments —
shell scripts and file bodies, 1.16 MB of them — and the assistant turns were out of its reach. At
445,692 tokens it said nothing more could be compressed; at 524,695 the server refused the prompt.
The screenshot was dropped and the prompt sent again, it was accepted, and the model answered with
one sentence announcing the next edit. A reply without a call is a final answer, so the run was
marked done half-way through a fix.

Two remedies, tested here: old calls' long arguments are trimmed like old results, and a run still
near its window after trimming FOLDS — the model writes a handoff note that replaces the turns
between the task and the last few. A rejected prompt is folded and asked again instead of ending the
run."""
import json

from pydantic import BaseModel

from glyph.agent.llm import AssistantTurn, ToolCall
from glyph.agent.behaviours import FOLD_PROMPT
from glyph.agent.loop import (_compact_run_messages, _estimate_tokens, _fold_bounds,
                              _fold_run, _trim_call_args, run_agent)
from glyph.tools.base import Tool, ToolRegistry


def _call(i: int, script: str) -> dict:
    return {"role": "assistant", "content": f"step {i}", "tool_calls": [
        {"id": f"c{i}", "type": "function",
         "function": {"name": "shell", "arguments": json.dumps({"command": script, "timeout": 30})}}]}


def _result(i: int, text: str = "ok") -> dict:
    return {"role": "tool", "tool_call_id": f"c{i}", "content": text}


# ── old calls' arguments ─────────────────────────────────────────────────────────────────────────

def test_a_long_argument_is_cut_and_stays_valid_json_with_its_keys():
    tc = _call(1, "node -e '" + "x" * 5000 + "'")["tool_calls"][0]
    cut = _trim_call_args(tc)
    args = json.loads(cut["function"]["arguments"])
    assert set(args) == {"command", "timeout"} and args["timeout"] == 30
    assert args["command"].startswith("node -e 'xxx") and "chars trimmed" in args["command"]
    assert len(cut["function"]["arguments"]) < 300
    assert cut["id"] == "c1" and cut["function"]["name"] == "shell"


def test_short_arguments_and_already_cut_ones_are_left_alone():
    assert _trim_call_args(_call(1, "ls -la")["tool_calls"][0]) is None
    once = _trim_call_args(_call(1, "y" * 5000)["tool_calls"][0])
    assert _trim_call_args(once) is None


def test_arguments_that_are_not_json_are_cut_as_text():
    tc = {"id": "c1", "type": "function", "function": {"name": "shell", "arguments": "{broken " + "z" * 3000}}
    assert len(_trim_call_args(tc)["function"]["arguments"]) < 250


def test_compaction_reaches_the_arguments_of_old_calls():
    """The bulk of the session was arguments, not results: with results already small, trimming
    used to find nothing to do."""
    msgs = [{"role": "system", "content": "sys"}, {"role": "user", "content": "task"}]
    for i in range(20):
        msgs += [_call(i, "s" * 4000), _result(i)]
    before = _estimate_tokens(msgs)
    assert _compact_run_messages(msgs, limit=25_000, keep_recent=4, calib=1.0) is True
    assert _estimate_tokens(msgs) < 0.70 * 25_000 < before
    assert msgs[1]["content"] == "task"
    # the newest calls the model is acting on keep their arguments
    assert len(msgs[-2]["tool_calls"][0]["function"]["arguments"]) > 4000


# ── folding ──────────────────────────────────────────────────────────────────────────────────────

def _run_msgs(turns: int, history: int = 0) -> list[dict]:
    msgs = [{"role": "system", "content": "sys"}]
    for h in range(history):
        msgs += [{"role": "user", "content": f"old question {h}"}, {"role": "assistant", "content": "old answer"}]
    msgs.append({"role": "user", "content": "task"})
    for i in range(turns):
        msgs += [_call(i, f"cmd {i}"), _result(i, "R" * 500)]
    return msgs


def test_the_fold_keeps_the_task_and_starts_the_tail_at_a_call():
    msgs = _run_msgs(10)
    head, tail = _fold_bounds(msgs, keep_turns=3)
    assert msgs[head - 1]["content"] == "task"
    assert msgs[tail]["role"] == "assistant" and msgs[tail]["content"] == "step 7"
    assert _fold_bounds(_run_msgs(3), keep_turns=3) is None, "nothing between task and tail"


def test_a_follow_up_folds_after_its_own_task_not_after_the_history():
    msgs = _run_msgs(10, history=2)
    task_at = next(i for i, m in enumerate(msgs) if m.get("content") == "task")
    head, _ = _fold_bounds(msgs, keep_turns=3, head=task_at + 1)
    assert head == task_at + 1


class _Notes:
    def __init__(self, note="NOTE: sky.js rewritten; next: fix the fog", fail=False):
        self.note, self.fail, self.asked = note, fail, []

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        self.asked.append(messages)
        if self.fail:
            raise RuntimeError("server down")
        return AssistantTurn(content=self.note, tool_calls=[], usage={})


async def test_a_fold_replaces_the_middle_with_the_models_note():
    msgs = _run_msgs(12)
    llm = _Notes()
    before, after, by_model = await _fold_run(msgs, llm, limit=100_000, keep_turns=3, head=2)
    assert by_model and after < before
    assert msgs[:2] == [{"role": "system", "content": "sys"}, {"role": "user", "content": "task"}]
    assert msgs[2]["role"] == "user" and "sky.js rewritten" in msgs[2]["content"]
    assert "9 earlier steps" in msgs[2]["content"]
    assert [m["content"] for m in msgs[3:] if m["role"] == "assistant"] == ["step 9", "step 10", "step 11"]
    # the model was asked with the prefix it had been sent, plus the request
    assert llm.asked[0][-1]["role"] == "user" and FOLD_PROMPT in llm.asked[0][-1]["content"]
    assert llm.asked[0][:-1][:5] == _run_msgs(12)[:5]
    assert not llm.asked[0][-1].get("tool_calls")


async def test_a_fold_still_makes_room_when_the_model_cannot_write_the_note():
    msgs = _run_msgs(12)
    before, after, by_model = await _fold_run(msgs, _Notes(fail=True), limit=100_000, keep_turns=3, head=2)
    assert not by_model and after < before
    assert "shell(" in msgs[2]["content"] and "cmd 0" in msgs[2]["content"]


# ── end to end ───────────────────────────────────────────────────────────────────────────────────

class _Args(BaseModel):
    command: str = ""


class _Shell(Tool):
    name = "shell"
    description = "runs a command"
    args_model = _Args

    async def run(self, args: _Args) -> dict:
        return {"ok": True, "out": "done"}


class _LongRun:
    """Thinks out loud (assistant text compaction may not trim) and runs a long script every turn,
    then finishes. With `window`, it behaves like a server: a prompt over it is refused with the
    message the Slipstream engine sends."""

    def __init__(self, turns: int, window: int | None = None):
        self.turns, self.window, self.calls, self.folds, self.biggest = turns, window, 0, 0, 0

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        size = _estimate_tokens(messages) + len(json.dumps(tools)) // 4
        self.biggest = max(self.biggest, size)
        if self.window and size > self.window:
            raise RuntimeError(f"Error code: 400 - {{'error': {{'message': 'prompt {size} tokens exceeds "
                               f"{self.window} (engine context capacity)'}}}}")
        if FOLD_PROMPT in str(messages[-1].get("content")):
            self.folds += 1
            return AssistantTurn(content="Handoff: steps so far done; keep going.", tool_calls=[], usage={})
        self.calls += 1
        if self.calls > self.turns:
            return AssistantTurn(content="All steps finished.", tool_calls=[], usage={})
        return AssistantTurn(content=f"Thinking about step {self.calls}. " + "w" * 1600, usage={},
                             tool_calls=[ToolCall(f"c{self.calls}", "shell",
                                                  json.dumps({"command": f"step {self.calls} " + "x" * 3000}))])


def _said(events, kind):
    return [getattr(e, "message", None) or getattr(e, "content", "") for e in events
            if getattr(e, "type", None) == kind]


async def test_a_run_that_outgrows_its_window_folds_and_carries_on():
    events = []
    llm = _LongRun(turns=60)
    await run_agent("do sixty steps", llm, ToolRegistry([_Shell()]), events.append,
                    max_steps=200, context_limit=30_000, model="fold-test")
    assert llm.folds >= 1, "the run had to fold to get through sixty long turns"
    assert any("condensed the earlier steps" in n for n in _said(events, "notice"))
    assert not _said(events, "run_error")
    assert llm.calls == 61 and "All steps finished." in _said(events, "assistant_message_complete")
    assert llm.biggest < 30_000


async def test_a_refused_prompt_is_folded_and_asked_again():
    """Glyph thinks the window is twice what the server holds, so nothing folds in time and the
    server refuses — the run folds and carries on instead of ending."""
    events = []
    llm = _LongRun(turns=40, window=20_000)
    await run_agent("do forty steps", llm, ToolRegistry([_Shell()]), events.append,
                    max_steps=200, context_limit=40_000, model="fold-test-overflow")
    assert any("no longer fit" in n for n in _said(events, "notice"))
    assert not _said(events, "run_error")
    assert "All steps finished." in _said(events, "assistant_message_complete")
