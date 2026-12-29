import json
import pytest

from glyph.agent.loop import run_agent
from glyph.agent.llm import AssistantTurn, ToolCall
from glyph.tools.base import ToolRegistry
from glyph.tools.shell import ShellTool
from glyph.builtin.tools import FilesTool, PythonTool


class ScriptedLLM:
    """Returns pre-scripted assistant turns, one per ``complete`` call."""

    def __init__(self, turns):
        self.turns = list(turns)
        self.calls = 0

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        turn = self.turns[self.calls]
        self.calls += 1
        if turn.content and on_token:
            on_token(turn.content)
        return turn


class InfiniteToolLLM:
    """Never stops calling a tool — used to test the max-steps guard."""

    def __init__(self):
        self.calls = 0

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        self.calls += 1
        # unique args each turn so the loop-guard doesn't trip — this tests max_steps
        return AssistantTurn(
            content="",
            tool_calls=[
                ToolCall(id=f"c{self.calls}", name="shell",
                         arguments=json.dumps({"command": f"echo {self.calls}"}))
            ],
        )


class CapturingLLM:
    """Records the messages it was last called with."""

    def __init__(self, turn):
        self.turn = turn
        self.last_messages = None

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        self.last_messages = messages
        return self.turn


def _collector():
    out = []
    return out, out.append


def _types(out):
    return [e.type for e in out]


async def test_max_steps_zero_runs_past_the_old_cap_until_done():
    # max_steps=0 → no cap: 30 distinct tool calls (> old 25 cap) then a final answer,
    # with NO "reached max steps" run_error.
    reg = ToolRegistry([ShellTool()])
    turns = [AssistantTurn(content="", tool_calls=[ToolCall(id=f"c{i}", name="shell",
                arguments=json.dumps({"command": f"echo {i}"}))]) for i in range(30)]
    turns.append(AssistantTurn(content="done", tool_calls=[]))
    out, emit = _collector()
    await run_agent("x", ScriptedLLM(turns), reg, emit, max_steps=0)
    t = _types(out)
    assert "run_error" not in t
    assert t[-1] == "run_finished"


async def test_finite_max_steps_still_stops():
    # an explicit positive cap is still honoured (InfiniteToolLLM uses unique args so the
    # repeat-guard never trips — only the step cap can stop it)
    reg = ToolRegistry([ShellTool()])
    out, emit = _collector()
    await run_agent("x", InfiniteToolLLM(), reg, emit, max_steps=3)
    assert "run_error" in _types(out)


async def test_single_tool_call_then_final():
    reg = ToolRegistry([ShellTool()])
    turns = [
        AssistantTurn(
            content="",
            tool_calls=[ToolCall(id="c1", name="shell",
                                 arguments=json.dumps({"command": "echo hello"}))],
        ),
        AssistantTurn(content="Done — it printed hello.", tool_calls=[]),
    ]
    out, emit = _collector()
    await run_agent("say hello", ScriptedLLM(turns), reg, emit)

    t = _types(out)
    assert t[0] == "run_started"
    assert "tool_call_start" in t
    assert "tool_call_result" in t
    assert t[-1] == "run_finished"
    result_ev = next(e for e in out if e.type == "tool_call_result")
    assert result_ev.ok is True


async def test_invalid_args_are_fed_back_and_recovered():
    reg = ToolRegistry([ShellTool()])
    llm = ScriptedLLM([
        # missing required 'command' + wrong type for timeout_sec
        AssistantTurn(content="",
                      tool_calls=[ToolCall(id="c1", name="shell",
                                           arguments=json.dumps({"timeout_sec": "nope"}))]),
        AssistantTurn(content="Sorry, fixed it.", tool_calls=[]),
    ])
    out, emit = _collector()
    await run_agent("do a thing", llm, reg, emit)

    result_ev = next(e for e in out if e.type == "tool_call_result")
    assert result_ev.ok is False  # validation error fed back
    assert _types(out)[-1] == "run_finished"  # loop recovered and finished
    assert llm.calls == 2  # model got a second turn after the error


async def test_tool_call_in_text_is_promoted():
    reg = ToolRegistry([ShellTool()])
    fenced = '```json\n{"tool": "shell", "arguments": {"command": "echo hi"}}\n```'
    llm = ScriptedLLM([
        AssistantTurn(content=fenced, tool_calls=[]),
        AssistantTurn(content="All done.", tool_calls=[]),
    ])
    out, emit = _collector()
    await run_agent("echo hi please", llm, reg, emit)

    t = _types(out)
    assert "tool_call_start" in t  # the text blob was promoted to a real tool call
    result_ev = next(e for e in out if e.type == "tool_call_result")
    assert result_ev.ok is True
    assert t[-1] == "run_finished"


async def test_extra_system_is_injected_and_transcript_returned():
    reg = ToolRegistry([ShellTool()])
    llm = CapturingLLM(AssistantTurn(content="hi", tool_calls=[]))
    out, emit = _collector()
    transcript = await run_agent("do x", llm, reg, emit, extra_system="LEARNED_SKILL_XYZ")

    system = next(m for m in llm.last_messages if m["role"] == "system")
    assert "LEARNED_SKILL_XYZ" in system["content"]
    assert any(m["role"] == "user" and m["content"] == "do x" for m in transcript)


async def test_no_think_is_not_used_when_the_server_takes_reasoning_effort():
    reg = ToolRegistry([ShellTool()])
    llm = CapturingLLM(AssistantTurn(content="ok", tool_calls=[]))
    llm.supports_effort = True
    out, emit = _collector()
    await run_agent("do x", llm, reg, emit, think=False)
    system = next(m for m in llm.last_messages if m["role"] == "system")
    assert "/no_think" not in system["content"]


async def test_no_think_returns_as_a_fallback_when_the_server_rejected_the_field():
    reg = ToolRegistry([ShellTool()])
    llm = CapturingLLM(AssistantTurn(content="ok", tool_calls=[]))
    llm.supports_effort = False          # a 400 already taught us this provider cannot do it
    out, emit = _collector()
    await run_agent("do x", llm, reg, emit, think=False)
    system = next(m for m in llm.last_messages if m["role"] == "system")
    assert "/no_think" in system["content"]


async def test_thinking_on_by_default_has_no_directive():
    reg = ToolRegistry([ShellTool()])
    llm = CapturingLLM(AssistantTurn(content="ok", tool_calls=[]))
    out, emit = _collector()
    await run_agent("do x", llm, reg, emit)
    system = next(m for m in llm.last_messages if m["role"] == "system")
    assert "/no_think" not in system["content"]


async def test_history_is_included_before_the_new_task():
    reg = ToolRegistry([ShellTool()])
    llm = CapturingLLM(AssistantTurn(content="ok", tool_calls=[]))
    out, emit = _collector()
    await run_agent("now do X", llm, reg, emit, history=[
        {"role": "user", "content": "earlier ask"},
        {"role": "assistant", "content": "earlier reply"},
    ])
    contents = [m.get("content") for m in llm.last_messages]
    assert "earlier ask" in contents
    assert contents.index("earlier ask") < contents.index("now do X")


async def test_context_usage_event_is_emitted():
    reg = ToolRegistry([ShellTool()])
    llm = CapturingLLM(AssistantTurn(content="done", tool_calls=[]))
    out, emit = _collector()
    await run_agent("hello", llm, reg, emit, context_limit=1000)
    usage = [e for e in out if e.type == "context_usage"]
    assert usage
    assert usage[0].limit == 1000
    assert usage[0].used > 0


class SameCallLLM:
    """Always returns the same tool call (a stuck model)."""

    def __init__(self):
        self.calls = 0

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        self.calls += 1
        return AssistantTurn(content="", tool_calls=[
            ToolCall(f"c{self.calls}", "shell", json.dumps({"command": "echo loop"}))])


from pydantic import BaseModel as _BM
from glyph.tools.base import Tool as _Tool


class _CountingArgs(_BM):
    pass


class CountingTool(_Tool):
    name = "ping"
    description = "counts how often it actually runs"
    args_model = _CountingArgs

    def __init__(self):
        self.runs = 0

    async def run(self, args):
        self.runs += 1
        return {"ok": True, "n": self.runs}


class _SearchStubArgs(_BM):
    query: str = ""


class SearchStub(_Tool):
    name = "search"
    description = "stub search returning one result"
    args_model = _SearchStubArgs

    def __init__(self):
        self.runs = 0

    async def run(self, args):
        self.runs += 1
        return {"ok": True, "results": [{"title": "A", "url": "https://a", "content": "x"}]}


async def test_repeated_search_serves_cache_not_a_skip():
    tool = SearchStub()
    reg = ToolRegistry([tool])
    llm = ScriptedLLM([
        AssistantTurn(content="", tool_calls=[ToolCall("c1", "search", '{"query": "x"}')]),
        AssistantTurn(content="", tool_calls=[ToolCall("c2", "search", '{"query": "x"}')]),  # identical
        AssistantTurn(content="done", tool_calls=[]),
    ])
    out, emit = _collector()
    await run_agent("x", llm, reg, emit)
    assert tool.runs == 1  # the repeat was NOT re-executed
    summaries = [e.summary for e in out if e.type == "tool_call_result"]
    # the repeat is not a "repeated call" skip; it's a short pointer back to the earlier result
    assert not any(s.startswith("repeated call") for s in summaries)
    assert any("same call" in s for s in summaries)


class _FilesReadArgs(_BM):
    action: str = "read"
    path: str = ""


class FilesReadStub(_Tool):
    name = "files"
    description = "stub files read"
    args_model = _FilesReadArgs

    def __init__(self):
        self.runs = 0

    async def run(self, args):
        self.runs += 1
        return {"ok": True, "path": args.path, "content": "hello"}


async def test_repeated_files_read_serves_cache_and_does_not_abort():
    tool = FilesReadStub()
    reg = ToolRegistry([tool])
    # the model fixates: 8 identical reads in a row, then finally answers
    turns = [AssistantTurn(content="", tool_calls=[ToolCall(f"c{i}", "files",
             '{"action": "read", "path": "x.txt"}')]) for i in range(8)]
    turns.append(AssistantTurn(content="analysis done", tool_calls=[]))
    out, emit = _collector()
    await run_agent("review", ScriptedLLM(turns), reg, emit, max_steps=20)

    finals = [e for e in out if e.type == "assistant_message_complete"]
    # it was NOT killed with the "stuck in a loop" abort, and reached its real answer
    assert finals[-1].content == "analysis done"
    assert not any("stuck in a loop" in (e.content or "") for e in finals)
    # the read ran once; the repeats were served from cache, not re-dispatched or skipped
    assert tool.runs == 1
    summaries = [e.summary for e in out if e.type == "tool_call_result"]
    assert not any(s.startswith("repeated call") for s in summaries)


async def test_text_emitted_tool_call_uses_hermes_format_both_ways():
    # the model writes its call as TEXT (no native tool_calls) — the call must be normalised
    # to <tool_call> and the result fed back as <tool_response>, the format it's trained on
    tool = CountingTool()
    reg = ToolRegistry([tool])
    turns = [
        AssistantTurn(content='{"tool": "ping", "arguments": {}}', tool_calls=[]),
        AssistantTurn(content="done", tool_calls=[]),
    ]
    out, emit = _collector()
    messages = await run_agent("x", ScriptedLLM(turns), reg, emit)
    assert tool.runs == 1
    assert not any(m.get("role") == "tool" for m in messages)  # no invisible role:tool result
    asst = [m for m in messages if m.get("role") == "assistant"]
    assert any("<tool_call>" in (m.get("content") or "") for m in asst)
    assert all("tool_calls" not in m for m in asst)  # text-emitted turn carries no structured calls
    resp = [m for m in messages if m.get("role") == "user" and "<tool_response id=" in (m.get("content") or "")]
    assert len(resp) == 1 and '"name": "ping"' in resp[0]["content"]


def test_compact_run_messages_trims_old_results_keeps_system_and_recent():
    from glyph.agent.loop import _compact_run_messages, _estimate_tokens
    big = "<tool_response>\n" + ("x" * 4000) + "\n</tool_response>"
    messages = [{"role": "system", "content": "persona"},
                {"role": "user", "content": "review the project"}]
    for i in range(10):
        messages.append({"role": "assistant", "content": f"<tool_call>{i}</tool_call>"})
        messages.append({"role": "user", "content": big})
    before = _estimate_tokens(messages)
    trimmed = _compact_run_messages(messages, limit=2000, keep_recent=6)
    assert trimmed is True
    assert _estimate_tokens(messages) < before
    assert messages[0]["content"] == "persona"          # system kept
    assert messages[1]["content"] == "review the project"  # task kept
    # the most recent results are kept full; an early one is trimmed
    assert "trimmed to save space" in messages[3]["content"]
    assert messages[-1]["content"] == big


def _pad(messages, n=8):
    for _ in range(n):
        messages.append({"role": "user", "content": "pad"})
    return messages


def test_compaction_leaves_recall_headline_native():
    from glyph.agent.loop import _compact_run_messages
    big = "x" * 4000
    messages = [{"role": "system", "content": "p"}, {"role": "user", "content": "task"},
                {"role": "tool", "tool_call_id": "t1", "content": big}]
    _pad(messages)
    store = {"t1": {"summary": "read foo.py (9000 chars)", "result": {"ok": True, "content": big}}}
    assert _compact_run_messages(messages, limit=500, keep_recent=8, recall_store=store) is True
    tmsg = next(m for m in messages if m.get("tool_call_id") == "t1")
    assert "read foo.py" in tmsg["content"] and 'recall("t1")' in tmsg["content"]
    assert store["t1"]["result"]["content"] == big  # full result stays intact in the store


def test_compaction_leaves_recall_headline_hermes():
    from glyph.agent.loop import _compact_run_messages
    big = "y" * 4000
    messages = [{"role": "system", "content": "p"}, {"role": "user", "content": "task"},
                {"role": "user", "content": f'<tool_response id="h1">\n{big}\n</tool_response>'}]
    _pad(messages)
    store = {"h1": {"summary": "list src (12)", "result": {"ok": True}}}
    assert _compact_run_messages(messages, limit=500, keep_recent=8, recall_store=store) is True
    hmsg = next(m for m in messages if isinstance(m.get("content"), str) and "list src" in m["content"])
    assert 'recall("h1")' in hmsg["content"]


def test_compaction_falls_back_without_store_entry():
    from glyph.agent.loop import _compact_run_messages
    big = "z" * 4000
    messages = [{"role": "system", "content": "p"}, {"role": "user", "content": "task"},
                {"role": "tool", "tool_call_id": "unknown", "content": big}]
    _pad(messages)
    assert _compact_run_messages(messages, limit=500, keep_recent=8, recall_store={}) is True
    tmsg = next(m for m in messages if m.get("tool_call_id") == "unknown")
    assert "trimmed to save space" in tmsg["content"]


class _BigArgs(_BM):
    n: int = 0


class BigTool(_Tool):
    name = "big"
    description = "returns a large result"
    args_model = _BigArgs

    async def run(self, args):
        return {"ok": True, "content": "B" * 3000}


async def test_recall_roundtrip_after_compaction():
    from glyph.builtin.tools import RecallTool
    reg = ToolRegistry([BigTool(), RecallTool()])
    turns = [AssistantTurn(content="", tool_calls=[ToolCall("c0", "big", "{}")])]  # the one we recall
    for i in range(1, 12):  # more big results to push context past the window
        turns.append(AssistantTurn(content="", tool_calls=[ToolCall(f"c{i}", "big", f'{{"n": {i}}}')]))
    turns.append(AssistantTurn(content="", tool_calls=[ToolCall("r1", "recall", '{"id": "c0"}')]))
    turns.append(AssistantTurn(content="done", tool_calls=[]))
    out, emit = _collector()
    messages = await run_agent("review", ScriptedLLM(turns), reg, emit, max_steps=40, context_limit=2000)
    # c0's result message was compacted to a headline + recall handle...
    c0msg = next(m for m in messages if m.get("tool_call_id") == "c0")
    assert 'recall("c0")' in c0msg["content"]
    # ...yet recall fetched the original content back. It arrives as a bounded CHUNK now: returning
    # the WHOLE stored result is what re-overflowed the context it had just been trimmed to save.
    rec = next(e for e in out if e.type == "tool_call_result" and e.tool == "recall")
    assert rec.result["ok"] is True and "B" * 500 in rec.result["content"]


async def test_verifier_runs_when_config_file_edited(tmp_path):
    # editing a config file (.json) is a real change → the verification gate must engage
    reg = ToolRegistry([ShellTool(), FilesTool()])
    turns = [
        AssistantTurn(content="", tool_calls=[ToolCall("c1", "files", json.dumps(
            {"action": "write", "path": str(tmp_path / "package.json"), "content": "{}\n"}))]),
        AssistantTurn(content="Done.", tool_calls=[]),
        AssistantTurn(content="Done for real.", tool_calls=[]),
    ]
    seen = {"n": 0}
    async def fake_verifier(messages, **_):
        seen["n"] += 1
        return (True, "ok")
    out, emit = _collector()
    await run_agent("update deps", ScriptedLLM(turns), reg, emit, verifier=fake_verifier)
    assert seen["n"] == 1


async def test_verifier_runs_when_files_removed_via_shell(tmp_path):
    (tmp_path / "gone.py").write_text("x=1")
    sh = ShellTool()
    sh.cwd = str(tmp_path)  # run in the temp dir, so the command is just `rm gone.py`
    reg = ToolRegistry([sh, FilesTool()])
    turns = [
        AssistantTurn(content="", tool_calls=[ToolCall("c1", "shell", json.dumps(
            {"command": "rm gone.py"}))]),
        AssistantTurn(content="Removed.", tool_calls=[]),
        AssistantTurn(content="Removed for real.", tool_calls=[]),
    ]
    seen = {"n": 0}
    async def fake_verifier(messages, **_):
        seen["n"] += 1
        return (True, "ok")
    out, emit = _collector()
    await run_agent("remove file", ScriptedLLM(turns), reg, emit, verifier=fake_verifier)
    assert seen["n"] == 1  # `rm` counts as a change → verifier ran


async def test_independent_verifier_runs_even_when_model_self_tested(tmp_path):
    # the model edits code AND runs its own "tests" — the independent verifier must STILL run
    reg = ToolRegistry([ShellTool(), FilesTool()])
    turns = [
        AssistantTurn(content="", tool_calls=[ToolCall("c1", "files", json.dumps(
            {"action": "write", "path": str(tmp_path / "mod.py"), "content": "x=1\n"}))]),
        AssistantTurn(content="", tool_calls=[ToolCall("c2", "shell", json.dumps(
            {"command": "echo pytest"}))]),  # looks like a self-test (sets `verified`)
        AssistantTurn(content="Done.", tool_calls=[]),
        AssistantTurn(content="Done for real.", tool_calls=[]),
    ]
    seen = {"n": 0}
    async def fake_verifier(messages, **_):
        seen["n"] += 1
        return (True, "ok")
    out, emit = _collector()
    await run_agent("change code", ScriptedLLM(turns), reg, emit, verifier=fake_verifier)
    assert seen["n"] == 1  # self-testing does NOT bypass the independent verifier


async def test_verify_escalation_override_surfaces_work(tmp_path):
    reg = ToolRegistry([ShellTool(), FilesTool()])
    turns = [AssistantTurn(content="", tool_calls=[ToolCall("c1", "files", json.dumps(
        {"action": "write", "path": str(tmp_path / "mod.py"), "content": "x=1\n"}))])] \
        + [AssistantTurn(content="Done.", tool_calls=[]) for _ in range(6)]
    async def always_reject(messages, **_):
        return (False, "build fejler stadig")
    async def overrule(feedback):
        return "override"
    out, emit = _collector()
    await run_agent("byg", ScriptedLLM(turns), reg, emit,
                    verifier=always_reject, on_verify_escalate=overrule)
    final = next(e.content for e in reversed(out) if e.type == "assistant_message_complete")
    assert final == "Done."  # user overrode → the model's answer surfaces
    assert any(e.type == "notice" and "despite a REJECTED verdict" in e.message for e in out)


async def test_verify_escalation_stop_does_not_surface(tmp_path):
    reg = ToolRegistry([ShellTool(), FilesTool()])
    turns = [AssistantTurn(content="", tool_calls=[ToolCall("c1", "files", json.dumps(
        {"action": "write", "path": str(tmp_path / "mod.py"), "content": "x=1\n"}))])] \
        + [AssistantTurn(content="Done.", tool_calls=[]) for _ in range(6)]
    async def always_reject(messages, **_):
        return (False, "build fejler stadig")
    async def stop(feedback):
        return "stop"
    out, emit = _collector()
    await run_agent("byg", ScriptedLLM(turns), reg, emit,
                    verifier=always_reject, on_verify_escalate=stop)
    final = next(e.content for e in reversed(out) if e.type == "assistant_message_complete")
    assert "could not get the work approved" in final.lower()


async def test_verify_escalation_retry_grants_more_attempts(tmp_path):
    # "Prøv igen" extends the verify budget by 5 and keeps the fix-loop going; if it still
    # fails after the extra batch it escalates to the user AGAIN (human stays in control).
    reg = ToolRegistry([ShellTool(), FilesTool()])
    turns = [AssistantTurn(content="", tool_calls=[ToolCall("c1", "files", json.dumps(
        {"action": "write", "path": str(tmp_path / "mod.py"), "content": "x=1\n"}))])] \
        + [AssistantTurn(content="Done.", tool_calls=[]) for _ in range(12)]
    rounds = []
    async def always_reject(messages, **_):
        rounds.append(1)
        return (False, "build fejler stadig")
    calls = []
    async def escalate(feedback):
        calls.append(feedback)
        return "retry" if len(calls) == 1 else "stop"   # grant once, then stop
    out, emit = _collector()
    await run_agent("byg", ScriptedLLM(turns), reg, emit,
                    verifier=always_reject, on_verify_escalate=escalate)
    assert len(calls) == 2                       # re-escalated only after the granted batch ran
    assert len(rounds) == 8                       # 3 before the grant + 5 extra rounds
    assert any(e.type == "notice" and "extra attempt" in e.message for e in out)
    final = next(e.content for e in reversed(out) if e.type == "assistant_message_complete")
    assert "could not get the work approved" in final.lower()


async def test_verifier_covers_doc_only_edits_too(tmp_path):
    """POLICY CHANGE: doc writes used to skip verification entirely — the exact carve-out through
    which "write one markdown file, report done" passed unseen. A promised document that does not
    exist or does not say what was asked is a missing deliverable like any other."""
    reg = ToolRegistry([FilesTool()])
    turns = [
        AssistantTurn(content="", tool_calls=[ToolCall("c1", "files", json.dumps(
            {"action": "write", "path": str(tmp_path / "README.md"), "content": "# hi\n"}))]),
        AssistantTurn(content="Done.", tool_calls=[]),
    ]
    seen = {"n": 0}
    async def fake_verifier(messages, *, task="", acceptance="", **_):
        seen["n"] += 1
        return (True, "ok")
    out, emit = _collector()
    await run_agent("update readme", ScriptedLLM(turns), reg, emit, verifier=fake_verifier)
    assert seen["n"] == 1  # docs-only runs meet the verifier now


async def test_a_repeated_call_is_told_it_is_repeating(tmp_path):
    (tmp_path / "a.txt").write_text("x")
    reg = ToolRegistry([FilesTool()])
    args = json.dumps({"action": "list", "path": str(tmp_path)})
    turns = [AssistantTurn(content="", tool_calls=[ToolCall(f"c{i}", "files", args)]) for i in range(5)]
    turns.append(AssistantTurn(content="done", tool_calls=[]))
    out, emit = _collector()
    messages = await run_agent("review", ScriptedLLM(turns), reg, emit, max_steps=20)
    nudges = [m for m in messages
              if m.get("role") == "user" and "the same call several times in a row" in (m.get("content") or "")]
    assert len(nudges) == 1  # the read-loop is broken once, early


async def test_token_usage_event_is_emitted_per_turn():
    reg = ToolRegistry([])
    turns = [AssistantTurn(content="hej", tool_calls=[], usage={"prompt": 120, "completion": 18})]
    out, emit = _collector()
    await run_agent("x", ScriptedLLM(turns), reg, emit)
    tu = [e for e in out if e.type == "token_usage"]
    assert tu and tu[0].prompt == 120 and tu[0].completion == 18


def test_summarize_shows_file_path_and_search_query():
    from glyph.agent.loop import _summarize
    tc_read = ToolCall("c1", "files", '{"action": "read", "path": "src/main.py"}')
    assert _summarize({"ok": True, "path": "src/main.py", "content": "abc"}, tc_read) == "read src/main.py (3 chars)"
    tc_list = ToolCall("c2", "files", '{"action": "list", "path": "src"}')
    assert _summarize({"ok": True, "path": "src", "entries": ["a", "b"]}, tc_list) == "list src (2)"
    tc_search = ToolCall("c3", "search", '{"query": "hello"}')
    assert _summarize({"ok": True, "results": [{}, {}]}, tc_search) == "🔎 hello · 2 results"


async def test_a_long_run_is_never_told_to_wrap_up():
    """There is no volume at which work becomes too much work. A nudge used to fire at 14 tool
    turns — "STOP collecting and give your complete, concrete answer/assessment" — sized for a
    25-step cap; uncapped, it landed a third of the way into real work and turned a fix into a
    report ending in "shall I?". The stuck-run guards below still catch a run going nowhere."""
    tool = CountingTool()  # "ping"; distinct args each turn so the repeat-guard never fires
    reg = ToolRegistry([tool])
    turns = [AssistantTurn(content="", tool_calls=[ToolCall(f"c{i}", "ping", f'{{"a": {i}}}')])
             for i in range(16)]
    turns.append(AssistantTurn(content="my assessment", tool_calls=[]))
    out, emit = _collector()
    messages = await run_agent("review", ScriptedLLM(turns), reg, emit, max_steps=30)
    assert not [m for m in messages if m.get("role") == "user"
                and "STOP collecting" in (m.get("content") or "")]
    assert tool.runs == 16   # every one of them ran


def _same_ping_llm():
    return SameCallLLM()


async def test_relentless_repetition_aborts_gracefully():
    tool = CountingTool()
    reg = ToolRegistry([tool])

    class PingForever:
        def __init__(self):
            self.calls = 0

        async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
            self.calls += 1
            return AssistantTurn(content="", tool_calls=[ToolCall(f"c{self.calls}", "ping", "{}")])

    llm = PingForever()
    out, emit = _collector()
    await run_agent("x", llm, reg, emit, max_steps=50)

    assert _types(out)[-1] == "run_finished"  # graceful stop, not max-steps run_error
    assert any(e.type == "assistant_message_complete" and "loop" in e.content for e in out)
    assert tool.runs <= 2          # repeats are NOT re-executed, just nudged
    assert llm.calls <= 8          # and the whole thing is bounded


async def test_repeated_noncontiguous_call_is_nudged():
    tool = CountingTool()  # name "ping", counts real runs
    reg = ToolRegistry([tool])
    # alternate two distinct args so CONSECUTIVE never triggers; a:1 recurs 3 times total
    llm = ScriptedLLM([
        AssistantTurn(content="", tool_calls=[ToolCall("c1", "ping", '{"a": 1}')]),
        AssistantTurn(content="", tool_calls=[ToolCall("c2", "ping", '{"a": 2}')]),
        AssistantTurn(content="", tool_calls=[ToolCall("c3", "ping", '{"a": 1}')]),
        AssistantTurn(content="", tool_calls=[ToolCall("c4", "ping", '{"a": 2}')]),
        AssistantTurn(content="", tool_calls=[ToolCall("c5", "ping", '{"a": 1}')]),  # 3rd a:1 → nudged
        AssistantTurn(content="done", tool_calls=[]),
    ])
    out, emit = _collector()
    await run_agent("x", llm, reg, emit)
    assert tool.runs == 4  # a:1 ran twice, a:2 ran twice; the 3rd a:1 was skipped
    assert any(e.type == "tool_call_result" and e.summary.startswith("repeated call") for e in out)


async def test_repeated_call_is_nudged_not_re_executed_then_recovers():
    tool = CountingTool()
    reg = ToolRegistry([tool])
    llm = ScriptedLLM([
        AssistantTurn(content="", tool_calls=[ToolCall("c1", "ping", "{}")]),
        AssistantTurn(content="", tool_calls=[ToolCall("c2", "ping", "{}")]),  # identical → nudged
        AssistantTurn(content="all done", tool_calls=[]),                       # model recovers
    ])
    out, emit = _collector()
    await run_agent("x", llm, reg, emit)

    finals = [e for e in out if e.type == "assistant_message_complete"]
    assert finals[-1].content == "all done"
    assert tool.runs == 1  # the duplicate was skipped, not run again


async def test_empty_final_after_tools_is_nudged_for_an_answer():
    reg = ToolRegistry([ShellTool()])
    llm = ScriptedLLM([
        AssistantTurn(content="", tool_calls=[ToolCall("c1", "shell", json.dumps({"command": "echo hi"}))]),
        AssistantTurn(content="", tool_calls=[]),  # empty final after tool use → nudge
        AssistantTurn(content="here is the answer", tool_calls=[]),
    ])
    out, emit = _collector()
    await run_agent("do x", llm, reg, emit)

    finals = [e for e in out if e.type == "assistant_message_complete"]
    assert finals and finals[-1].content == "here is the answer"
    assert llm.calls == 3  # the empty turn triggered one extra nudge call


async def test_empty_final_without_tools_is_not_nudged():
    reg = ToolRegistry([ShellTool()])
    llm = ScriptedLLM([AssistantTurn(content="", tool_calls=[])])
    out, emit = _collector()
    await run_agent("hi", llm, reg, emit)
    assert _types(out)[-1] == "run_finished"
    assert llm.calls == 1  # no tools → no nudge, just finishes


async def test_tool_exception_becomes_error_result_and_loop_continues():
    from pydantic import BaseModel
    from glyph.tools.base import Tool

    class BoomArgs(BaseModel):
        pass

    class BoomTool(Tool):
        name = "boom"
        description = "raises"
        args_model = BoomArgs

        async def run(self, args):
            raise RuntimeError("kaboom")

    reg = ToolRegistry([BoomTool()])
    llm = ScriptedLLM([
        AssistantTurn(content="", tool_calls=[ToolCall("c1", "boom", "{}")]),
        AssistantTurn(content="recovered", tool_calls=[]),
    ])
    out, emit = _collector()
    await run_agent("x", llm, reg, emit)

    result = next(e for e in out if e.type == "tool_call_result")
    assert result.ok is False
    assert "kaboom" in result.result.get("error", "")
    assert _types(out)[-1] == "run_finished"  # loop survived the tool crash


async def test_screenshot_result_is_attached_as_image_for_vision():
    from pydantic import BaseModel
    from glyph.tools.base import Tool

    class ShotArgs(BaseModel):
        pass

    class ShotTool(Tool):
        name = "shot"
        description = "returns a screenshot"
        args_model = ShotArgs

        async def run(self, args):
            return {"ok": True, "screenshot_b64": "QUJD", "note": "page"}

    reg = ToolRegistry([ShotTool()])
    llm = ScriptedLLM([
        AssistantTurn(content="", tool_calls=[ToolCall("c1", "shot", "{}")]),
        AssistantTurn(content="done", tool_calls=[]),
    ])
    out, emit = _collector()
    transcript = await run_agent("x", llm, reg, emit)

    # the screenshot was attached as a vision (image_url) user message
    img_msgs = [m for m in transcript
                if m["role"] == "user" and isinstance(m["content"], list)]
    assert img_msgs
    parts = img_msgs[-1]["content"]
    assert any(p.get("type") == "image_url" and "QUJD" in p["image_url"]["url"]
               for p in parts)
    # the base64 is NOT dumped into the tool-result event (keeps the log/context lean)
    result_ev = next(e for e in out if e.type == "tool_call_result")
    assert "QUJD" not in json.dumps(result_ev.result)


def _image_msgs(transcript):
    return [m for m in transcript if isinstance(m.get("content"), list)
            and any(p.get("type") == "image_url" for p in m["content"])]


async def test_only_latest_screenshot_is_kept_in_context():
    from pydantic import BaseModel
    from glyph.tools.base import Tool

    class ShotArgs(BaseModel):
        tag: str = ""

    class ShotTool(Tool):
        name = "shot"
        description = "returns a screenshot"
        args_model = ShotArgs

        def __init__(self):
            self.n = 0

        async def run(self, args):
            self.n += 1
            return {"ok": True, "screenshot_b64": f"IMG{self.n}"}

    reg = ToolRegistry([ShotTool()])
    # distinct args so the repeat-guard doesn't skip the second call
    llm = ScriptedLLM([
        AssistantTurn(content="", tool_calls=[ToolCall("c1", "shot", '{"tag":"a"}')]),
        AssistantTurn(content="", tool_calls=[ToolCall("c2", "shot", '{"tag":"b"}')]),
        AssistantTurn(content="done", tool_calls=[]),
    ])
    out, emit = _collector()
    transcript = await run_agent("x", llm, reg, emit)

    imgs = _image_msgs(transcript)
    assert len(imgs) == 1  # only the most recent screenshot survives — images blow context
    assert "IMG2" in json.dumps(imgs[0])
    assert "IMG1" not in json.dumps(transcript)  # the older image was dropped


async def test_image_overflow_error_falls_back_to_text_then_answers():
    from pydantic import BaseModel
    from glyph.tools.base import Tool

    class ShotArgs(BaseModel):
        pass

    class ShotTool(Tool):
        name = "shot"
        description = "screenshot"
        args_model = ShotArgs

        async def run(self, args):
            return {"ok": True, "screenshot_b64": "BIGIMG"}

    class FailOnImageLLM:
        def __init__(self):
            self.calls = 0

        async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
            self.calls += 1
            has_img = any(isinstance(m.get("content"), list) for m in messages)
            if self.calls == 1:
                return AssistantTurn(content="", tool_calls=[ToolCall("c1", "shot", "{}")])
            if has_img:
                raise RuntimeError("Context overflow ... not supported for prompts with images")
            return AssistantTurn(content="answer without the image", tool_calls=[])

    reg = ToolRegistry([ShotTool()])
    out, emit = _collector()
    transcript = await run_agent("x", FailOnImageLLM(), reg, emit)

    finals = [e for e in out if e.type == "assistant_message_complete"]
    assert finals and finals[-1].content == "answer without the image"
    assert _types(out)[-1] == "run_finished"  # degraded to text instead of crashing


async def test_should_stop_halts_the_loop_gracefully():
    reg = ToolRegistry([ShellTool()])
    calls = {"n": 0}

    def should_stop():
        calls["n"] += 1
        return calls["n"] > 1  # allow one iteration, then stop

    out, emit = _collector()
    await run_agent("loop forever", InfiniteToolLLM(), reg, emit,
                    should_stop=should_stop, max_steps=50)

    t = _types(out)
    assert t[-1] == "run_finished"  # graceful stop, not max-steps run_error
    assert any(e.type == "assistant_message_complete" and "Stopped" in e.content for e in out)


async def test_max_steps_emits_run_error():
    reg = ToolRegistry([ShellTool()])
    out, emit = _collector()
    await run_agent("loop forever", InfiniteToolLLM(), reg, emit, max_steps=3)

    assert _types(out)[-1] == "run_error"


def test_is_code_file_classifies_by_extension():
    from glyph.agent.loop import _is_code_file
    assert _is_code_file("a.py")
    assert _is_code_file("src/components/B.tsx")
    assert _is_code_file("/abs/path/main.go")
    assert not _is_code_file("notes.md")
    assert not _is_code_file("data.csv")
    assert not _is_code_file("README.txt")
    assert not _is_code_file("")


def _pushes(messages):
    return [m for m in messages if m.get("role") == "user"
            and str(m.get("content") or "").startswith("[Glyph · ")]


async def test_a_code_change_with_no_test_run_ends_the_run_without_a_push(tmp_path):
    """verify_yourself told a run that changed code and ran no test to go and test it — work nobody
    asked for. In the lean-harness measurement (docs/experiments/2026-10-lean-harness.md) it spoke
    only in the runs that went past the request. The reply is the answer; the person decides."""
    reg = ToolRegistry([FilesTool(), ShellTool()])
    f = tmp_path / "mod.py"
    turns = [
        AssistantTurn(content="", tool_calls=[ToolCall(id="c1", name="files",
            arguments=json.dumps({"action": "write", "path": str(f), "content": "x = 1\n"}))]),
        AssistantTurn(content="Changed mod.py: x is now 1.", tool_calls=[]),
        AssistantTurn(content="I ran the tests, all pass.", tool_calls=[]),
    ]
    out, emit = _collector()
    llm = ScriptedLLM(turns)
    msgs = await run_agent("change code", llm, reg, emit)
    assert _pushes(msgs) == []
    assert llm.calls == 2
    assert [e.content for e in out if e.type == "assistant_message_complete"] == [
        "Changed mod.py: x is now 1."]
    assert _types(out)[-1] == "run_finished"


async def test_an_empty_turn_after_a_code_change_is_still_asked_for_an_answer(tmp_path):
    """no_final_answer reacts to what IS — an empty turn — and stays."""
    reg = ToolRegistry([FilesTool()])
    f = tmp_path / "mod.py"
    turns = [
        AssistantTurn(content="", tool_calls=[ToolCall(id="c1", name="files",
            arguments=json.dumps({"action": "write", "path": str(f), "content": "x = 1\n"}))]),
        AssistantTurn(content="", tool_calls=[]),
        AssistantTurn(content="Done.", tool_calls=[]),
        AssistantTurn(content="Really done.", tool_calls=[]),
    ]
    out, emit = _collector()
    llm = ScriptedLLM(turns)
    msgs = await run_agent("change code", llm, reg, emit)
    assert [m["content"] for m in _pushes(msgs)] and all(
        "final answer" in m["content"] for m in _pushes(msgs))
    assert llm.calls == 3
    assert _types(out)[-1] == "run_finished"


# ── browser scroll/screenshot are stateful: the repeat-guard must not skip them ──
from pydantic import BaseModel as _BrowserBM
from glyph.tools.base import Tool as _BrowserTool


class _FakeBrowserArgs(_BrowserBM):
    action: str = ""
    direction: str = "down"
    url: str = ""


class _CountingBrowser(_BrowserTool):
    name = "browser"
    description = "fake browser that counts real runs"
    args_model = _FakeBrowserArgs

    def __init__(self):
        self.runs = 0

    async def run(self, args):
        self.runs += 1
        return {"ok": True, "text": f"view {self.runs}"}


def _scrolls(n):
    return [AssistantTurn(content="", tool_calls=[
        ToolCall(f"c{i}", "browser", '{"action":"scroll","direction":"down"}')]) for i in range(n)]


async def test_browser_scroll_is_not_skipped_when_repeated():
    # scroll advances the viewport, so identical args legitimately yield a new view —
    # the repeat-guard must NOT skip it (regression: scrolling a long page stalled).
    tool = _CountingBrowser()
    reg = ToolRegistry([tool])
    llm = ScriptedLLM(_scrolls(3) + [AssistantTurn(content="done", tool_calls=[])])
    out, emit = _collector()
    await run_agent("x", llm, reg, emit)
    assert tool.runs == 3  # every scroll ran; none skipped as a "repeat"
    assert not any(e.type == "tool_call_result" and e.summary.startswith("gentaget") for e in out)


async def test_browser_screenshot_is_not_skipped_when_repeated():
    tool = _CountingBrowser()
    reg = ToolRegistry([tool])
    llm = ScriptedLLM([
        AssistantTurn(content="", tool_calls=[ToolCall("c1", "browser", '{"action":"screenshot"}')]),
        AssistantTurn(content="", tool_calls=[ToolCall("c2", "browser", '{"action":"screenshot"}')]),
        AssistantTurn(content="", tool_calls=[ToolCall("c3", "browser", '{"action":"screenshot"}')]),
        AssistantTurn(content="done", tool_calls=[]),
    ])
    out, emit = _collector()
    await run_agent("x", llm, reg, emit)
    assert tool.runs == 3


async def test_browser_repeated_navigate_is_still_guarded():
    # The fix is narrow: an identical navigate (a genuinely pointless repeat) is STILL
    # skipped, so the failing-URL loop protection stays intact.
    tool = _CountingBrowser()
    reg = ToolRegistry([tool])
    llm = ScriptedLLM([
        AssistantTurn(content="", tool_calls=[ToolCall("c1", "browser", '{"action":"navigate","url":"http://x"}')]),
        AssistantTurn(content="", tool_calls=[ToolCall("c2", "browser", '{"action":"navigate","url":"http://x"}')]),
        AssistantTurn(content="done", tool_calls=[]),
    ])
    out, emit = _collector()
    await run_agent("x", llm, reg, emit)
    assert tool.runs == 1  # the identical navigate was skipped, not re-run
    assert any(e.type == "tool_call_result" and e.summary.startswith("repeated call") for e in out)


def _final_answer(out):
    """Content of the last assistant_message_complete event (the answer shown to the user)."""
    return next((e.content for e in reversed(out) if e.type == "assistant_message_complete"), None)


async def test_length_cut_empty_turn_nudges_instead_of_faking_done():
    # A reasoning model can burn its whole generation budget on chain-of-thought and get
    # cut off (finish_reason="length") with empty content. That is NOT a finished answer:
    # the loop must nudge for a real answer, not emit the canned "Færdig — se handlingerne…".
    reg = ToolRegistry([ShellTool()])
    turns = [
        AssistantTurn(content="", tool_calls=[], reasoning="lang tankerække…",
                      finish_reason="length"),
        AssistantTurn(content="Her er ikonerne.", tool_calls=[]),
    ]
    llm = ScriptedLLM(turns)
    out, emit = _collector()
    await run_agent("lav ikoner", llm, reg, emit)

    assert llm.calls == 2, "loop should have re-asked the model, not stopped on the empty turn"
    assert _final_answer(out) == "Her er ikonerne."
    assert "Done — see the actions above." not in [
        e.content for e in out if e.type == "assistant_message_complete"
    ]
    assert _types(out)[-1] == "run_finished"


async def test_persistently_empty_turn_reports_no_answer_not_fake_done():
    # If the model keeps returning empty (never recovers), Glyph must surface an honest
    # abort message — never the fake "Færdig — se handlingerne ovenfor." success,
    # which would poison the session history with a bogus assistant turn.
    # The run-level circuit-breaker aborts after LOOP_STOP consecutive empty turns.
    import glyph.config as _lcfg

    class _LoopingLLM:
        """Always returns the same empty turn (never recovers)."""
        async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
            return AssistantTurn(content="", tool_calls=[], reasoning="…", finish_reason="length")

    reg = ToolRegistry([ShellTool()])
    old_stop = _lcfg.LOOP_STOP
    _lcfg.LOOP_STOP = 3
    try:
        out, emit = _collector()
        await run_agent("lav ikoner", _LoopingLLM(), reg, emit, max_steps=20)
    finally:
        _lcfg.LOOP_STOP = old_stop

    answer = _final_answer(out)
    assert answer is not None
    assert "Done — see the actions above." not in answer
    assert _types(out)[-1] == "run_finished"


async def test_verifier_gates_surfacing_and_loops_on_rejection(tmp_path):
    reg = ToolRegistry([ShellTool(), FilesTool()])
    turns = [
        AssistantTurn(content="", tool_calls=[ToolCall("c1", "files",
                      json.dumps({"action": "write", "path": str(tmp_path / "app.py"), "content": "x=1\n"}))]),
        AssistantTurn(content="Færdig med app.py.", tool_calls=[]),
        AssistantTurn(content="Rettet og færdig.", tool_calls=[]),
    ]
    calls = {"n": 0}
    async def fake_verifier(messages, **_):
        calls["n"] += 1
        return (calls["n"] >= 2, "build fejler" if calls["n"] < 2 else "build grøn")
    out, emit = _collector()
    await run_agent("byg app", ScriptedLLM(turns), reg, emit, verifier=fake_verifier)
    assert calls["n"] == 2
    final = next(e.content for e in reversed(out) if e.type == "assistant_message_complete")
    assert final == "Rettet og færdig."


async def test_verifier_escalates_after_cap(tmp_path):
    reg = ToolRegistry([ShellTool(), FilesTool()])
    turns = [AssistantTurn(content="", tool_calls=[ToolCall("c1", "files",
                 json.dumps({"action": "write", "path": str(tmp_path / "app.py"), "content": "x=1\n"}))])] \
            + [AssistantTurn(content="Færdig.", tool_calls=[]) for _ in range(6)]
    async def always_reject(messages, **_):
        return (False, "build fejler stadig")
    out, emit = _collector()
    await run_agent("byg app", ScriptedLLM(turns), reg, emit, verifier=always_reject)
    final = next(e.content for e in reversed(out) if e.type == "assistant_message_complete")
    assert "build fejler stadig" in final
    assert final.split("\n")[0].strip() != "Done — see the actions above."


async def test_run_task_forwards_verifier_to_run_agent(tmp_path):
    from glyph.agent.orchestrator import run_task

    class _StubStore:
        """Minimal stub — implements only the methods run_task calls on store."""
        def render_context(self, disabled_skills):
            return ""
        def list_skills(self):
            return []
        def read_memory(self):
            return {"global": [], "project": []}
        def context_facts(self, disabled=None):
            return [], 0

    seen = {}
    async def fake_verifier(messages, **_):
        seen["called"] = True
        return (True, "ok")

    reg = ToolRegistry([ShellTool(), FilesTool()])
    turns = [
        AssistantTurn(content="", tool_calls=[ToolCall("c1", "files",
                      json.dumps({"action": "write", "path": str(tmp_path / "a.py"), "content": "x=1\n"}))]),
        AssistantTurn(content="done", tool_calls=[]),
    ]
    out, emit = _collector()
    await run_task("go", ScriptedLLM(turns), reg, _StubStore(), emit, verifier=fake_verifier)
    assert seen.get("called") is True


async def test_context_usage_shows_real_prompt_tokens_and_calibrates():
    from glyph.agent import loop as loop_mod
    reg = ToolRegistry([])  # no tools needed for a one-step final answer
    model = "test-model-ctx"
    loop_mod._CTX_CALIB.pop(model, None)  # clean slate
    # A prompt close to the estimate: an ordinary reading, and it teaches the meter.
    turn = AssistantTurn(content="done", tool_calls=[], usage={"prompt": 1400, "completion": 80})
    llm = ScriptedLLM([turn])
    out, emit = _collector()
    await run_agent("hej", llm, reg, emit, model=model, verify_before_done=False)
    ctx = [e for e in out if e.type == "context_usage"]
    # the bar's final value is the server's EXACT prompt_tokens, not the char/4 estimate
    assert ctx[-1].used == 1400
    assert loop_mod.CALIB_LO <= loop_mod._CTX_CALIB[model] <= loop_mod.CALIB_HI


async def test_an_impossible_prompt_reading_does_not_move_the_meter():
    """This assertion used to be "a (clamped) factor was learned". Six days of measured running
    showed what clamping does: a screenshot makes this server report a prompt several times the
    estimate with no matching generation time, and clamping turned that into a plausible-looking
    4.0. 59% of 4,278 stored factors sat exactly on a bound, and the inflated estimate then fired
    context splits at ~13% of the real window, discarding 17.3 hours of generation.

    A reading outside the band real content measures in (0.31-1.79) is not a tokenisation rate, and
    the meter now keeps what it had rather than believing it."""
    from glyph.agent import loop as loop_mod
    reg = ToolRegistry([])
    model = "test-model-spike"
    loop_mod._CTX_CALIB.pop(model, None)
    turn = AssistantTurn(content="done", tool_calls=[], usage={"prompt": 237_547, "completion": 80})
    out, emit = _collector()
    await run_agent("hej", ScriptedLLM([turn]), reg, emit, model=model, verify_before_done=False)

    assert model not in loop_mod._CTX_CALIB, "an impossible ratio must teach nothing"
    ctx = [e for e in out if e.type == "context_usage"]
    assert ctx[-1].used == 237_547, "the bar still reports what the server said — honestly"


# ── no-progress detector: nudge then stop on repeated failing actions ──────────

from pydantic import BaseModel as _NPBm
from glyph.tools.base import Tool as _NPTool


class _ShellFailArgs(_NPBm):
    command: str = ""


class AlwaysFailShell(_NPTool):
    """Fake shell that always returns a failing result (exit_code=1, ok=False)."""
    name = "shell"
    description = "shell that always fails"
    args_model = _ShellFailArgs

    async def run(self, args):
        return {"ok": False, "exit_code": 1, "stdout": "", "stderr": "error"}


async def test_noprogress_nudge_then_stop(monkeypatch):
    import glyph.agent.loop as loop_mod
    from glyph import config

    monkeypatch.setattr(config, "NOPROGRESS_NUDGE", 2)
    monkeypatch.setattr(config, "NOPROGRESS_STOP", 4)

    # ScriptedLLM that keeps calling shell with VARIED paths (so exact-sig guard never fires),
    # but coarse_fingerprint collapses them all to "shell:python -m pytest" — same fp, always failing.
    turns = [
        AssistantTurn(content="", tool_calls=[
            ToolCall(f"c{i}", "shell",
                     json.dumps({"command": f"python -m pytest tests/path_{i}.py"}))
        ])
        for i in range(10)
    ]
    turns.append(AssistantTurn(content="all done", tool_calls=[]))

    reg = ToolRegistry([AlwaysFailShell()])
    out, emit = _collector()
    msgs = await run_agent("run tests", ScriptedLLM(turns), reg, emit,
                           max_steps=20, verify_before_done=False)

    assistant_msgs = [e.content for e in out if e.type == "assistant_message_complete"]
    # the run must have ended with the STUCK_SENTINEL
    assert any(config.STUCK_SENTINEL in m for m in assistant_msgs), (
        f"Expected STUCK_SENTINEL in assistant messages, got: {assistant_msgs}")
    # a no-progress note must have been injected into the message history
    nudges = [m for m in msgs if m.get("role") == "user" and "times without success" in (m.get("content") or "")]
    assert len(nudges) >= 1, "Expected a no-progress note before STOP"
    run_finished = [e for e in out if e.type == "run_finished"]
    assert run_finished, "run must have finished"


async def test_noprogress_nudge_injected_into_messages(monkeypatch):
    """The no-progress note appears in the conversation after NUDGE failures."""
    from glyph import config

    monkeypatch.setattr(config, "NOPROGRESS_NUDGE", 2)
    monkeypatch.setattr(config, "NOPROGRESS_STOP", 10)  # high stop so we don't hit it

    turns = [
        AssistantTurn(content="", tool_calls=[
            ToolCall(f"c{i}", "shell",
                     json.dumps({"command": f"python -m pytest tests/path_{i}.py"}))
        ])
        for i in range(5)
    ]
    turns.append(AssistantTurn(content="all done", tool_calls=[]))

    reg = ToolRegistry([AlwaysFailShell()])
    out, emit = _collector()
    msgs = await run_agent("run tests", ScriptedLLM(turns), reg, emit,
                           max_steps=20, verify_before_done=False)

    nudges = [m for m in msgs if m.get("role") == "user" and "times without success" in (m.get("content") or "")]
    assert len(nudges) >= 1, "Expected a no-progress note"
    # nudged only ONCE for this fp (even though failures kept coming)
    assert len(nudges) == 1


async def test_noprogress_healthy_run_unaffected(monkeypatch):
    """A run with only a couple of failures then success must NOT trip NUDGE/STOP."""
    from glyph import config

    monkeypatch.setattr(config, "NOPROGRESS_NUDGE", 4)
    monkeypatch.setattr(config, "NOPROGRESS_STOP", 7)

    # 2 failing calls (below NUDGE=4), then success, then final answer
    turns = [
        AssistantTurn(content="", tool_calls=[
            ToolCall(f"c{i}", "shell",
                     json.dumps({"command": f"python -m pytest tests/path_{i}.py"}))
        ])
        for i in range(2)
    ]
    turns.append(AssistantTurn(content="all done", tool_calls=[]))

    reg = ToolRegistry([AlwaysFailShell()])
    out, emit = _collector()
    msgs = await run_agent("run tests", ScriptedLLM(turns), reg, emit,
                           max_steps=20, verify_before_done=False)

    assistant_msgs = [e.content for e in out if e.type == "assistant_message_complete"]
    # healthy run must NOT produce STUCK_SENTINEL
    assert not any(config.STUCK_SENTINEL in m for m in assistant_msgs), (
        f"STUCK_SENTINEL appeared in healthy run: {assistant_msgs}")
    assert assistant_msgs[-1] == "all done"


async def test_exact_repeat_skips_do_not_count_toward_noprogress(monkeypatch):
    """A run whose only 'failures' are exact-repeat skips (repeated: True) must NOT trip
    the coarse no-progress NUDGE/STOP — the exact-sig guard already handles exact repeats
    via REPEAT_ABORT, so counting them here would be double-counting."""
    from glyph import config

    # Very tight thresholds: any coarse_fail count would trip NUDGE at 2 / STOP at 3.
    monkeypatch.setattr(config, "NOPROGRESS_NUDGE", 2)
    monkeypatch.setattr(config, "NOPROGRESS_STOP", 3)

    # A tool that succeeds on its first call (so coarse_fail is never incremented for
    # the initial dispatch), then the model repeats the exact same call several times.
    # The repeats are exact-sig skips (repeated: True) — they must NOT feed coarse_fail.
    tool = CountingTool()
    reg = ToolRegistry([tool])
    # c1: runs the tool (ok:True → _failed=False, coarse_fail stays 0)
    # c2..c5: identical exact-repeat skips (repeated:True) — must NOT increment coarse_fail
    # c6: model finally answers
    turns = [
        AssistantTurn(content="", tool_calls=[ToolCall("c1", "ping", "{}")]),
        AssistantTurn(content="", tool_calls=[ToolCall("c2", "ping", "{}")]),  # repeat skip
        AssistantTurn(content="", tool_calls=[ToolCall("c3", "ping", "{}")]),  # repeat skip
        AssistantTurn(content="", tool_calls=[ToolCall("c4", "ping", "{}")]),  # repeat skip
        AssistantTurn(content="", tool_calls=[ToolCall("c5", "ping", "{}")]),  # repeat skip
        AssistantTurn(content="finished fine", tool_calls=[]),
    ]
    out, emit = _collector()
    msgs = await run_agent("ping once", ScriptedLLM(turns), reg, emit,
                           max_steps=20, verify_before_done=False)

    assistant_msgs = [e.content for e in out if e.type == "assistant_message_complete"]
    # Must NOT have been stopped by the coarse no-progress detector
    assert not any(config.STUCK_SENTINEL in m for m in assistant_msgs), (
        f"Exact-repeat skips incorrectly tripped the no-progress STOP: {assistant_msgs}")
    # Must NOT have had a no-progress note injected (no genuine dispatched failures)
    nudges = [m for m in msgs if m.get("role") == "user" and "times without success" in (m.get("content") or "")]
    assert nudges == [], f"Unexpected nudge from exact-repeat skips: {nudges}"
    # The tool ran exactly once (the repeats were skipped, not re-dispatched)
    assert tool.runs == 1


# ── per-tool-call timeout ─────────────────────────────────────────────────────

import asyncio as _asyncio


class _SlowArgs(_BM):
    pass


class SlowTool(_Tool):
    """Sleeps longer than the patched TOOL_TIMEOUT to simulate a hanging tool."""
    name = "slow"
    description = "hangs forever"
    args_model = _SlowArgs

    async def run(self, args):
        await _asyncio.sleep(10)  # much longer than any test timeout
        return {"ok": True}


class _FastArgs(_BM):
    pass


class FastTool(_Tool):
    """Returns immediately."""
    name = "fast"
    description = "instant"
    args_model = _FastArgs

    async def run(self, args):
        return {"ok": True, "done": True}


async def test_hanging_tool_times_out_and_returns_error(monkeypatch):
    """A tool that sleeps past TOOL_TIMEOUT must return an error dict, not hang."""
    from glyph import config
    from glyph.agent.loop import _dispatch
    from glyph.agent.llm import ToolCall

    monkeypatch.setattr(config, "TOOL_TIMEOUT", 0.05)  # 50 ms — well under the 10s sleep

    reg = ToolRegistry([SlowTool()])
    tc = ToolCall(id="t1", name="slow", arguments="{}")
    result = await _dispatch(reg, tc)

    assert result.get("ok") is False
    assert "timed out" in result.get("error", "")


async def test_fast_tool_is_unaffected_by_timeout(monkeypatch):
    """A tool that completes quickly must not be interrupted."""
    from glyph import config
    from glyph.agent.loop import _dispatch
    from glyph.agent.llm import ToolCall

    monkeypatch.setattr(config, "TOOL_TIMEOUT", 0.05)  # tiny timeout

    reg = ToolRegistry([FastTool()])
    tc = ToolCall(id="t2", name="fast", arguments="{}")
    result = await _dispatch(reg, tc)

    assert result.get("ok") is True
    assert result.get("done") is True


async def test_timeout_error_feeds_back_and_loop_continues(monkeypatch):
    """A timed-out tool must not crash the loop — the agent gets an error result and continues."""
    from glyph import config

    monkeypatch.setattr(config, "TOOL_TIMEOUT", 0.05)

    reg = ToolRegistry([SlowTool()])
    llm = ScriptedLLM([
        AssistantTurn(content="", tool_calls=[ToolCall("t1", "slow", "{}")]),
        AssistantTurn(content="recovered after timeout", tool_calls=[]),
    ])
    out, emit = _collector()
    await run_agent("x", llm, reg, emit)

    result_ev = next(e for e in out if e.type == "tool_call_result")
    assert result_ev.ok is False
    assert "timed out" in result_ev.result.get("error", "")
    assert _types(out)[-1] == "run_finished"
    finals = [e for e in out if e.type == "assistant_message_complete"]
    assert finals[-1].content == "recovered after timeout"


# ── system-prompt token counting ──────────────────────────────────────────────

async def test_context_usage_includes_system_prompt_tokens():
    """The pre-call context_usage estimate must grow when a large system prompt is present.
    Passing a large extra_system must yield a higher estimate than an empty one so that
    the context bar and the 0.75 compaction gate both reflect the real prompt size."""
    from glyph.agent.loop import _calibrated_used
    from glyph.tools.base import ToolRegistry as _TR

    reg = _TR([])
    schema_tokens = len(json.dumps(reg.schemas())) // 4

    # Build the message list that run_agent would construct for a minimal call
    # with no extra system vs. a large extra system.
    short_system = "You are a helpful assistant."
    large_extra = "X" * 12000  # ~3000 tokens — large repo digest / skill bodies
    long_system = short_system + "\n\n" + large_extra

    msgs_short = [{"role": "system", "content": short_system},
                  {"role": "user", "content": "do x"}]
    msgs_long  = [{"role": "system", "content": long_system},
                  {"role": "user", "content": "do x"}]

    est_short = _calibrated_used(msgs_short, schema_tokens, "any-model")
    est_long  = _calibrated_used(msgs_long, schema_tokens, "any-model")

    # The large system prompt must be reflected in the estimate.
    assert est_long > est_short + 2000, (
        f"System prompt not counted: short={est_short}, long={est_long} "
        f"(expected long >> short by at least 2000 tokens)"
    )


async def test_compaction_gate_accounts_for_system_prompt():
    """The 0.75 compaction gate in _compact_run_messages must account for the system message
    so a fat system prompt (repo digest + skills) doesn't leave the gate blind to the real usage."""
    from glyph.agent.loop import _compact_run_messages, _estimate_tokens

    # A system message large enough to dominate the context
    big_system = "S" * 20000  # ~5000 tokens
    messages = [{"role": "system", "content": big_system},
                {"role": "user", "content": "task"}]

    # Add a compactable tool result so there's something to trim
    big_tool = "T" * 4000
    messages.insert(2, {"role": "tool", "tool_call_id": "t1", "content": big_tool})
    # Pad so keep_recent doesn't protect the tool result
    for _ in range(10):
        messages.append({"role": "user", "content": "pad"})

    # With a tight limit the compaction gate must fire even when tool results alone
    # are under the threshold — because the system prompt is also counted.
    total_before = _estimate_tokens(messages)
    # limit = 2000, 0.75*2000=1500 — the system alone is ~5000 tokens so gate fires
    triggered = _compact_run_messages(messages, limit=2000, keep_recent=2)
    assert triggered is True, (
        "Compaction gate did not fire even though the system prompt alone exceeds 0.75 * limit; "
        "the system prompt is not being counted in the estimate."
    )


class _CountingRegistry(ToolRegistry):
    """Wraps a real registry, counting schemas() calls to prove it is built once per run."""
    def __init__(self, tools):
        super().__init__(tools)
        self.schema_calls = 0
    def schemas(self):
        self.schema_calls += 1
        return super().schemas()


async def test_schemas_built_once_per_run():
    reg = _CountingRegistry([ShellTool()])
    turns = [AssistantTurn(content="", tool_calls=[ToolCall(id=f"c{i}", name="shell",
                arguments=json.dumps({"command": f"echo {i}"}))]) for i in range(3)]
    turns.append(AssistantTurn(content="done", tool_calls=[]))
    out, emit = _collector()
    await run_agent("x", ScriptedLLM(turns), reg, emit, max_steps=0)
    # schemas() is identical across the whole run — build it once, reuse every turn.
    assert reg.schema_calls == 1


async def test_context_estimate_computed_once_per_quiet_turn(monkeypatch):
    import glyph.agent.loop as loop_mod
    calls = {"n": 0}
    real = loop_mod._estimate_tokens
    def counting(msgs):
        calls["n"] += 1
        return real(msgs)
    monkeypatch.setattr(loop_mod, "_estimate_tokens", counting)

    reg = ToolRegistry([ShellTool()])
    # One quiet turn: a final answer, no tools, tiny messages, ample window (no trim). Provide usage
    # so the post-call calibration path runs too — it must reuse the pre-call estimate (not recompute).
    turns = [AssistantTurn(content="done", tool_calls=[], usage={"prompt": 40, "completion": 4})]
    out, emit = _collector()
    await run_agent("x", ScriptedLLM(turns), reg, emit, context_limit=100000)
    # meter + compaction guard + calibration all share ONE estimate this turn.
    assert calls["n"] == 1


# ── change-aware repeat guard (Task 1): re-verify after a real edit is never blocked ──

class _CheckFailArgs(_BM):
    tag: str = ""


class CheckFailTool(_Tool):
    """A 'check' that always fails (like a red test run). Counts real dispatches."""
    name = "check"
    description = "always-failing check, counts real runs"
    args_model = _CheckFailArgs

    def __init__(self):
        self.runs = 0

    async def run(self, args):
        self.runs += 1
        return {"ok": False, "error": "still failing"}


async def test_reverify_after_change_is_not_blocked(tmp_path):
    # check(fail) → edit a real .py (world advances) → check → edit → check.
    # The three identical checks are NON-consecutive but exceed REPEAT_TOTAL=3 in lifetime;
    # WITHOUT change-awareness the 3rd check would be skipped as a "repeated call". With it,
    # every intervening edit advances world_version, so each check is a fresh re-verify.
    check = CheckFailTool()
    reg = ToolRegistry([check, FilesTool()])
    same_check = json.dumps({"tag": "tsc"})
    turns = [
        AssistantTurn(content="", tool_calls=[ToolCall("k1", "check", same_check)]),
        AssistantTurn(content="", tool_calls=[ToolCall("e1", "files", json.dumps(
            {"action": "write", "path": str(tmp_path / "a.py"), "content": "x=1\n"}))]),
        AssistantTurn(content="", tool_calls=[ToolCall("k2", "check", same_check)]),
        AssistantTurn(content="", tool_calls=[ToolCall("e2", "files", json.dumps(
            {"action": "write", "path": str(tmp_path / "b.py"), "content": "y=2\n"}))]),
        AssistantTurn(content="", tool_calls=[ToolCall("k3", "check", same_check)]),
        AssistantTurn(content="green now", tool_calls=[]),
    ]
    out, emit = _collector()
    await run_agent("fix it", ScriptedLLM(turns), reg, emit,
                    max_steps=20, verify_before_done=False)

    # every check actually ran — none was blocked/skipped as a "repeated call"
    assert check.runs == 3
    summaries = [e.summary for e in out if e.type == "tool_call_result"]
    assert not any(s.startswith("repeated call") for s in summaries)


async def test_noprogress_resets_when_world_changes(monkeypatch, tmp_path):
    # A run of failing checks with a REAL edit between each: the edit advances world_version,
    # so coarse_fail decays and the hard STOP is never reached (progress is being made).
    from glyph import config
    monkeypatch.setattr(config, "NOPROGRESS_NUDGE", 2)
    monkeypatch.setattr(config, "NOPROGRESS_STOP", 3)

    check = CheckFailTool()
    reg = ToolRegistry([check, FilesTool()])
    same_check = json.dumps({"tag": "build"})
    turns = []
    for i in range(5):
        turns.append(AssistantTurn(content="", tool_calls=[ToolCall(f"k{i}", "check", same_check)]))
        turns.append(AssistantTurn(content="", tool_calls=[ToolCall(f"e{i}", "files", json.dumps(
            {"action": "write", "path": str(tmp_path / f"f{i}.py"), "content": f"v={i}\n"}))]))
    turns.append(AssistantTurn(content="all green", tool_calls=[]))

    out, emit = _collector()
    msgs = await run_agent("iterate", ScriptedLLM(turns), reg, emit,
                           max_steps=30, verify_before_done=False)
    assistant_msgs = [e.content for e in out if e.type == "assistant_message_complete"]
    # never hit the no-progress hard stop, because each edit advanced the world
    assert not any(config.STUCK_SENTINEL in m for m in assistant_msgs), assistant_msgs
    assert assistant_msgs[-1] == "all green"


async def test_identical_write_hammer_is_still_broken(tmp_path):
    # A model stuck writing the SAME content to the SAME file forever. Each write is itself a
    # successful mutation, so world_version advances on every call — but that self-advance must
    # NOT reset the write's own repeat counter (last_bump_sig guard), or the breaker never trips
    # and the run hammers on to max_steps.
    reg = ToolRegistry([FilesTool()])
    same_write = json.dumps({"action": "write", "path": str(tmp_path / "a.py"), "content": "x=1\n"})

    class WriteForever:
        def __init__(self):
            self.calls = 0

        async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
            self.calls += 1
            return AssistantTurn(content="", tool_calls=[ToolCall(f"c{self.calls}", "files", same_write)])

    llm = WriteForever()
    out, emit = _collector()
    await run_agent("x", llm, reg, emit, max_steps=50, verify_before_done=False)

    assert _types(out)[-1] == "run_finished"
    # bounded well below max_steps — the breaker fired instead of running to completion
    assert llm.calls <= 8
    # a repeated/loop signal fired: either the total-repeat skip or the graceful stuck-in-a-loop stop
    summaries = [e.summary for e in out if e.type == "tool_call_result"]
    assistant_msgs = [e.content for e in out if e.type == "assistant_message_complete"]
    assert (any(s.startswith("repeated call") for s in summaries)
            or any("loop" in m for m in assistant_msgs))


# ── inform-don't-block under large_model (Task 2) ──

_SOFT_NUDGE_MARK = "run this same call a few times"  # substring of the soft repeat nudge


def _soft_nudges(messages):
    return [m for m in messages if m.get("role") == "user"
            and _SOFT_NUDGE_MARK in (m.get("content") or "")]


async def test_large_model_dispatches_repeat_with_soft_nudge():
    # Same non-mutating call 3× total, non-consecutive (world never changes). With large_model
    # ON the total-repeat skip must NOT block — the call is dispatched and a soft nudge appears
    # at most once.
    tool = CountingTool()  # "ping"
    reg = ToolRegistry([tool])
    llm = ScriptedLLM([
        AssistantTurn(content="", tool_calls=[ToolCall("c1", "ping", '{"a": 1}')]),
        AssistantTurn(content="", tool_calls=[ToolCall("c2", "ping", '{"a": 2}')]),
        AssistantTurn(content="", tool_calls=[ToolCall("c3", "ping", '{"a": 1}')]),  # 3rd a:1
        AssistantTurn(content="", tool_calls=[ToolCall("c4", "ping", '{"a": 2}')]),
        AssistantTurn(content="", tool_calls=[ToolCall("c5", "ping", '{"a": 1}')]),  # 4th a:1
        AssistantTurn(content="done", tool_calls=[]),
    ])
    out, emit = _collector()
    msgs = await run_agent("x", llm, reg, emit, large_model=True)
    # a:1 ran all 3 times (2,3,5) + a:2 twice = 5 real dispatches; NOTHING skipped
    assert tool.runs == 5
    assert not any(e.type == "tool_call_result" and (e.summary or "").startswith("repeated call")
                   for e in out)
    assert len(_soft_nudges(msgs)) == 1  # nudged, not forbidden — and only once


async def test_large_model_off_still_blocks_repeat():
    # Identical run with large_model OFF (default) → today's behaviour: the 3rd a:1 is skipped.
    tool = CountingTool()
    reg = ToolRegistry([tool])
    llm = ScriptedLLM([
        AssistantTurn(content="", tool_calls=[ToolCall("c1", "ping", '{"a": 1}')]),
        AssistantTurn(content="", tool_calls=[ToolCall("c2", "ping", '{"a": 2}')]),
        AssistantTurn(content="", tool_calls=[ToolCall("c3", "ping", '{"a": 1}')]),
        AssistantTurn(content="", tool_calls=[ToolCall("c4", "ping", '{"a": 2}')]),
        AssistantTurn(content="", tool_calls=[ToolCall("c5", "ping", '{"a": 1}')]),  # 3rd a:1 → skip
        AssistantTurn(content="done", tool_calls=[]),
    ])
    out, emit = _collector()
    msgs = await run_agent("x", llm, reg, emit)  # large_model defaults False
    assert tool.runs == 4  # the 3rd a:1 was skipped, not re-run
    assert any(e.type == "tool_call_result" and (e.summary or "").startswith("repeated call")
               for e in out)
    assert _soft_nudges(msgs) == []


async def test_circuit_breaker_fires_even_under_large_model():
    # A truly pathological, world-unchanged hammer (identical non-mutating call forever) must
    # still hard-stop via the change-aware consecutive breaker, even with large_model ON.
    tool = CountingTool()
    reg = ToolRegistry([tool])

    class PingForever:
        def __init__(self):
            self.calls = 0
        async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
            self.calls += 1
            return AssistantTurn(content="", tool_calls=[ToolCall(f"c{self.calls}", "ping", "{}")])

    llm = PingForever()
    out, emit = _collector()
    await run_agent("x", llm, reg, emit, max_steps=50, large_model=True)
    assert _types(out)[-1] == "run_finished"  # graceful hard stop, not a max-steps run_error
    assert any(e.type == "assistant_message_complete" and "loop" in (e.content or "")
               for e in out)
    assert llm.calls <= 10  # the breaker bounds it even with more rope


async def test_shell_polling_with_changing_output_does_not_trip_repeat_abort():
    """Polling a long-running background job repeats the exact same read-only shell command
    (`sleep 175; tail -1 job.log`). While stdout advances each poll, it is real progress and must
    not be killed by REPEAT_ABORT."""
    class _PollArgs(_BM):
        command: str = ""

    class _PollingShell(_Tool):
        name = "shell"
        description = "stub shell returning progressing log lines"
        args_model = _PollArgs

        def __init__(self, lines):
            self.lines = list(lines)
            self.runs = 0

        async def run(self, args):
            idx = min(self.runs, len(self.lines) - 1)
            self.runs += 1
            return {"ok": True, "exit_code": 0, "stdout": self.lines[idx], "stderr": ""}

    poll_cmd = json.dumps({"command": "sleep 1; tail -1 /tmp/render.log"})
    tool = _PollingShell([f"progress {p}%\n" for p in range(10, 90, 10)])
    reg = ToolRegistry([tool])
    turns = [AssistantTurn(content="", tool_calls=[ToolCall(f"c{i}", "shell", poll_cmd)]) for i in range(8)]
    turns.append(AssistantTurn(content="Render finished.", tool_calls=[]))
    out, emit = _collector()
    await run_agent("wait for render", ScriptedLLM(turns), reg, emit, max_steps=30, large_model=True)

    assert tool.runs == 8
    final = [e for e in out if e.type == "assistant_message_complete"][-1]
    assert final.content == "Render finished."


async def test_shell_polling_still_aborts_when_output_stalls():
    """Once a polled shell command stops producing new output, REPEAT_ABORT must still stop it."""
    class _PollArgs(_BM):
        command: str = ""

    class _StallingShell(_Tool):
        name = "shell"
        description = "stub shell that advances twice then stalls"
        args_model = _PollArgs

        def __init__(self):
            self.runs = 0

        async def run(self, args):
            self.runs += 1
            line = "progress 10%\n" if self.runs == 1 else "progress 20%\n"
            return {"ok": True, "exit_code": 0, "stdout": line, "stderr": ""}

    poll_cmd = json.dumps({"command": "sleep 1; tail -1 /tmp/render.log"})
    tool = _StallingShell()
    reg = ToolRegistry([tool])

    class _PollForever:
        def __init__(self):
            self.calls = 0

        async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
            self.calls += 1
            return AssistantTurn(content="", tool_calls=[ToolCall(f"c{self.calls}", "shell", poll_cmd)])

    llm = _PollForever()
    out, emit = _collector()
    await run_agent("wait for render", llm, reg, emit, max_steps=30, large_model=True)

    assert _types(out)[-1] == "run_finished"
    assert any(e.type == "assistant_message_complete" and "loop" in (e.content or "") for e in out)
    assert llm.calls <= 10


async def test_strict_final_envelope_is_unwrapped():
    # In strict tool-grammar mode a final answer arrives as {"final": "..."}. The user must
    # see the inner text, never the JSON envelope.
    reg = ToolRegistry([ShellTool()])
    turns = [AssistantTurn(content='{"final": "All done — hello printed."}', tool_calls=[])]
    out, emit = _collector()
    await run_agent("x", ScriptedLLM(turns), reg, emit, verify_before_done=False)
    msg = [e for e in out if e.type == "assistant_message_complete"][-1]
    assert msg.content == "All done — hello printed."


async def test_strict_toolcall_envelope_is_promoted_and_runs():
    # A strict tool-call envelope emitted as text content must promote to a real tool call
    # (via extract_text_tool_calls), then a following {"final": …} concludes cleanly.
    reg = ToolRegistry([ShellTool()])
    turns = [
        AssistantTurn(content='{"tool": "shell", "arguments": {"command": "echo hi"}}', tool_calls=[]),
        AssistantTurn(content='{"final": "done"}', tool_calls=[]),
    ]
    out, emit = _collector()
    await run_agent("x", ScriptedLLM(turns), reg, emit, verify_before_done=False)
    t = _types(out)
    assert "tool_call_result" in t
    msg = [e for e in out if e.type == "assistant_message_complete"][-1]
    assert msg.content == "done"


async def test_plain_answer_not_mistaken_for_envelope():
    # A normal answer that isn't the exact {"final": str} shape passes through untouched.
    reg = ToolRegistry([ShellTool()])
    turns = [AssistantTurn(content='Here is my answer.', tool_calls=[])]
    out, emit = _collector()
    await run_agent("x", ScriptedLLM(turns), reg, emit, verify_before_done=False)
    msg = [e for e in out if e.type == "assistant_message_complete"][-1]
    assert msg.content == "Here is my answer."


class ToolsRecordingLLM:
    """Records the set of tool names it was offered on each call, then returns scripted turns."""

    def __init__(self, turns):
        self.turns = list(turns)
        self.calls = 0
        self.tools_seen = []

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        self.tools_seen.append({t["function"]["name"] for t in (tools or [])})
        turn = self.turns[self.calls]
        self.calls += 1
        return turn


async def test_find_tool_exposes_a_hidden_schema_on_next_turn():
    from glyph.builtin.tools import FindToolTool
    reg = ToolRegistry([FilesTool(), ShellTool()], core={"files", "find_tool"})
    reg.register(FindToolTool(reg))

    turns = [
        AssistantTurn(content="", tool_calls=[ToolCall(id="c1", name="find_tool",
                      arguments=json.dumps({"query": "run a shell command"}))]),
        AssistantTurn(content="done", tool_calls=[]),
    ]
    llm = ToolsRecordingLLM(turns)
    out, emit = _collector()
    await run_agent("x", llm, reg, emit, verify_before_done=False)

    assert "shell" not in llm.tools_seen[0]   # outside the core → hidden on turn 1
    assert "find_tool" in llm.tools_seen[0]
    assert "shell" in llm.tools_seen[1]       # found → visible on turn 2


class _McpCallArgs(_BM):
    server: str = ""
    tool: str = ""
    args: dict = {}


class FakeMcpGatewayTool(_Tool):
    """Stands in for the MCP gateway: every MCP tool a run uses arrives through this one name."""
    name = "mcp_call"
    description = "invoke a tool on an MCP server"
    args_model = _McpCallArgs

    async def run(self, args):
        return {"ok": True, "content": f"{args.tool} done"}


async def test_work_done_through_mcp_counts_as_progress(monkeypatch):
    """A Fennara-driven Godot project writes through MCP — `files` is refused for .gd/.tscn — so a
    world that only advanced for `files` and `shell` never advanced at all. Failure counts then
    never decayed and a run doing real work was halted as stuck. Observed 2026-09-05: seven
    failures, fingerprint 'mcp_call', on a task whose changes had actually landed.

    Each check carries a DIFFERENT tag on purpose. Identical checks are skipped by the exact-repeat
    guard and never reach the failure counter at all, which makes the whole scenario pass whether or
    not the world advances — the first version of this test proved nothing for exactly that reason."""
    from glyph import config
    monkeypatch.setattr(config, "NOPROGRESS_NUDGE", 2)
    monkeypatch.setattr(config, "NOPROGRESS_STOP", 3)

    reg = ToolRegistry([CheckFailTool(), FakeMcpGatewayTool()])
    turns = []
    for i in range(5):
        turns.append(AssistantTurn(content="", tool_calls=[
            ToolCall(f"k{i}", "check", json.dumps({"tag": f"build-{i}"}))]))
        turns.append(AssistantTurn(content="", tool_calls=[ToolCall(f"w{i}", "mcp_call", json.dumps(
            {"server": "fennara:0ab08bd7", "tool": "write_or_update_file",
             "args": {"path": f"scripts/f{i}.gd", "content": f"# v{i}"}}))]))
    turns.append(AssistantTurn(content="all green", tool_calls=[]))

    out, emit = _collector()
    await run_agent("iterate", ScriptedLLM(turns), reg, emit, max_steps=30, verify_before_done=False)
    assistant_msgs = [e.content for e in out if e.type == "assistant_message_complete"]
    assert not any(config.STUCK_SENTINEL in m for m in assistant_msgs), assistant_msgs
    assert assistant_msgs[-1] == "all green"


async def test_reading_through_mcp_is_not_progress(monkeypatch):
    """The other half of the same rule: if any successful MCP call counted, a read-only poll between
    failures would decay the counter forever and the guard would never fire at all. Same distinct
    tags, so the failures genuinely reach the counter."""
    from glyph import config
    monkeypatch.setattr(config, "NOPROGRESS_NUDGE", 2)
    monkeypatch.setattr(config, "NOPROGRESS_STOP", 3)

    reg = ToolRegistry([CheckFailTool(), FakeMcpGatewayTool()])
    turns = []
    for i in range(5):
        turns.append(AssistantTurn(content="", tool_calls=[
            ToolCall(f"k{i}", "check", json.dumps({"tag": f"build-{i}"}))]))
        turns.append(AssistantTurn(content="", tool_calls=[ToolCall(f"r{i}", "mcp_call", json.dumps(
            {"server": "fennara:0ab08bd7", "tool": "get_scene_tree",
             "args": {"path": f"/root/child{i}"}}))]))
    turns.append(AssistantTurn(content="all green", tool_calls=[]))

    out, emit = _collector()
    await run_agent("iterate", ScriptedLLM(turns), reg, emit, max_steps=30, verify_before_done=False)
    assistant_msgs = [e.content for e in out if e.type == "assistant_message_complete"]
    assert any(config.STUCK_SENTINEL in m for m in assistant_msgs), assistant_msgs


async def test_an_answer_that_stops_at_a_colon_ends_the_run():
    """dangling_colon read a trailing colon as "stopped halfway" and pushed the model on — a guess
    at what it meant. A reply ending on a colon is the reply; the person decides what comes next."""
    reg = ToolRegistry([ShellTool()])
    llm = ScriptedLLM([
        AssistantTurn(content="", tool_calls=[ToolCall("c1", "shell", json.dumps({"command": "echo hi"}))]),
        AssistantTurn(content="  **Prøv at få projektion og zoom til at svare rigtigt sammen:**", tool_calls=[]),
        AssistantTurn(content="", tool_calls=[ToolCall("c2", "shell", json.dumps({"command": "echo more"}))]),
        AssistantTurn(content="Projection and zoom now agree; the map stays north-up.", tool_calls=[]),
    ])
    out, emit = _collector()
    messages = await run_agent("fix the map", llm, reg, emit, verify_before_done=False)
    finals = [e for e in out if e.type == "assistant_message_complete"]
    assert [e.content for e in finals] == ["  **Prøv at få projektion og zoom til at svare rigtigt sammen:**"]
    assert llm.calls == 2
    assert _pushes(messages) == []


@pytest.mark.parametrize("content", [
    "Here is what I found:\n- a\n- b",          # a list follows the colon
    "Done. Time: 12:30",                         # a colon inside the last line is not an ending one
    "All three checks pass.",
])
async def test_a_complete_answer_is_not_continued(content):
    reg = ToolRegistry([ShellTool()])
    llm = ScriptedLLM([
        AssistantTurn(content="", tool_calls=[ToolCall("c1", "shell", json.dumps({"command": "echo hi"}))]),
        AssistantTurn(content=content, tool_calls=[]),
    ])
    out, emit = _collector()
    await run_agent("x", llm, reg, emit, verify_before_done=False)
    finals = [e for e in out if e.type == "assistant_message_complete"]
    assert finals and finals[-1].content == content          # surfaced as the answer, not nudged
    assert "run_error" not in _types(out)


async def test_a_chat_reply_with_no_work_behind_it_is_left_alone():
    reg = ToolRegistry([ShellTool()])
    llm = ScriptedLLM([AssistantTurn(content="Two options:", tool_calls=[])])
    out, emit = _collector()
    await run_agent("hi", llm, reg, emit, verify_before_done=False)
    assert llm.calls == 1


class _FlakyShellArgs(_NPBm):
    command: str = ""


class FlakyShell(_NPTool):
    """Fake shell that fails unless the command says `ok`."""
    name = "shell"
    description = "shell that fails unless the command says ok"
    args_model = _FlakyShellArgs

    async def run(self, args):
        if "ok" in (args.command or ""):
            return {"ok": True, "exit_code": 0, "stdout": "fine", "stderr": ""}
        return {"ok": False, "exit_code": 1, "stdout": "", "stderr": "error"}


async def test_a_shell_call_that_now_works_clears_its_own_failure_bucket(monkeypatch):
    """A browser call that succeeds pops its own coarse fingerprint — the model corrected itself.
    A shell call that succeeds did not, and the only other way down was `world_version`, which
    bumps on a LOCAL file mutation only. So a run whose commands changed a remote host — installed
    a package, wrote a config, reloaded a service — kept a counter that could only rise. Observed
    2026-09-19 on session be8e7f46: nine failures interleaved with twenty successes over ssh
    halted a run that was working."""
    from glyph import config
    monkeypatch.setattr(config, "NOPROGRESS_NUDGE", 2)
    monkeypatch.setattr(config, "NOPROGRESS_STOP", 3)

    # fail, fail, SUCCEED, fail, fail, SUCCEED, fail, fail — same coarse fingerprint throughout.
    script = ["bad_1", "bad_2", "ok_3", "bad_4", "bad_5", "ok_6", "bad_7", "bad_8"]
    turns = [
        AssistantTurn(content="", tool_calls=[
            ToolCall(f"c{i}", "shell", json.dumps({"command": f"python -m pytest tests/{tag}.py"}))])
        for i, tag in enumerate(script)
    ]
    turns.append(AssistantTurn(content="all done", tool_calls=[]))

    reg = ToolRegistry([FlakyShell()])
    out, emit = _collector()
    await run_agent("work on it", ScriptedLLM(turns), reg, emit,
                    max_steps=20, verify_before_done=False)

    assistant_msgs = [e.content for e in out if e.type == "assistant_message_complete"]
    assert not any(config.STUCK_SENTINEL in m for m in assistant_msgs), assistant_msgs
    assert assistant_msgs[-1] == "all done"


async def test_shell_that_never_works_is_still_stopped(monkeypatch):
    """The clearing must not disarm the detector: with no success in between, STOP still fires."""
    from glyph import config
    monkeypatch.setattr(config, "NOPROGRESS_NUDGE", 2)
    monkeypatch.setattr(config, "NOPROGRESS_STOP", 3)

    turns = [
        AssistantTurn(content="", tool_calls=[
            ToolCall(f"c{i}", "shell", json.dumps({"command": f"python -m pytest tests/bad_{i}.py"}))])
        for i in range(8)
    ]
    turns.append(AssistantTurn(content="all done", tool_calls=[]))

    reg = ToolRegistry([FlakyShell()])
    out, emit = _collector()
    await run_agent("work on it", ScriptedLLM(turns), reg, emit,
                    max_steps=20, verify_before_done=False)

    assistant_msgs = [e.content for e in out if e.type == "assistant_message_complete"]
    assert any(config.STUCK_SENTINEL in m for m in assistant_msgs), assistant_msgs


class _ExitCodeShellArgs(_NPBm):
    command: str = ""


class ExitCodeShell(_NPTool):
    """Fake shell whose exit code is read off the command: `#exit=N` at the end."""
    name = "shell"
    description = "shell with a scripted exit code"
    args_model = _ExitCodeShellArgs

    async def run(self, args):
        cmd = args.command or ""
        code = int(cmd.rsplit("#exit=", 1)[1].split()[0].strip("'\"")) if "#exit=" in cmd else 0
        return {"ok": code == 0, "exit_code": code, "stdout": "", "stderr": ""}


async def test_a_grep_that_found_nothing_does_not_count_as_a_failed_attempt(monkeypatch):
    """`grep` exits 1 when it matched nothing — that is the ANSWER to the question asked, not an
    attempt that failed. The browser branch already says so for a find with count 0; shell had no
    equivalent, so a run's probes ('does this package exist?', 'is this in the log?') filled the
    stuck counter. Observed 2026-09-19 on session be8e7f46, seq 222 and 243."""
    from glyph import config
    monkeypatch.setattr(config, "NOPROGRESS_NUDGE", 2)
    monkeypatch.setattr(config, "NOPROGRESS_STOP", 3)

    turns = [
        AssistantTurn(content="", tool_calls=[ToolCall(f"c{i}", "shell", json.dumps(
            {"command": f"ssh host 'docker logs app | grep pattern_{i} #exit=1'"}))])
        for i in range(8)
    ]
    turns.append(AssistantTurn(content="nothing in the logs", tool_calls=[]))

    reg = ToolRegistry([ExitCodeShell()])
    out, emit = _collector()
    await run_agent("look", ScriptedLLM(turns), reg, emit, max_steps=20, verify_before_done=False)

    assistant_msgs = [e.content for e in out if e.type == "assistant_message_complete"]
    assert not any(config.STUCK_SENTINEL in m for m in assistant_msgs), assistant_msgs
    assert assistant_msgs[-1] == "nothing in the logs"


async def test_a_grep_that_could_not_run_is_still_a_failure(monkeypatch):
    """Exit 2 from grep is a broken pattern or an unreadable file — a real failure. Only the
    'matched nothing' code is an answer, so the detector must still fire here."""
    from glyph import config
    monkeypatch.setattr(config, "NOPROGRESS_NUDGE", 2)
    monkeypatch.setattr(config, "NOPROGRESS_STOP", 3)

    turns = [
        AssistantTurn(content="", tool_calls=[ToolCall(f"c{i}", "shell", json.dumps(
            {"command": f"ssh host 'docker logs app | grep pattern_{i} #exit=2'"}))])
        for i in range(8)
    ]
    turns.append(AssistantTurn(content="done", tool_calls=[]))

    reg = ToolRegistry([ExitCodeShell()])
    out, emit = _collector()
    await run_agent("look", ScriptedLLM(turns), reg, emit, max_steps=20, verify_before_done=False)

    assistant_msgs = [e.content for e in out if e.type == "assistant_message_complete"]
    assert any(config.STUCK_SENTINEL in m for m in assistant_msgs), assistant_msgs


async def test_a_probe_answer_does_not_clear_an_existing_failure_bucket(monkeypatch):
    """A probe that answers 'no' is neither a failure nor a correction. If it CLEARED the bucket,
    a model alternating a broken command with a fruitless grep would never be stopped."""
    from glyph import config
    monkeypatch.setattr(config, "NOPROGRESS_NUDGE", 2)
    monkeypatch.setattr(config, "NOPROGRESS_STOP", 3)

    # real failure, probe answer, real failure, probe answer, … — same coarse fingerprint.
    script = ["#exit=7", "| grep x #exit=1", "#exit=7", "| grep y #exit=1", "#exit=7", "#exit=7"]
    turns = [
        AssistantTurn(content="", tool_calls=[ToolCall(f"c{i}", "shell", json.dumps(
            {"command": f"ssh host 'systemctl status svc -n {i} {tail}'"}))])
        for i, tail in enumerate(script)
    ]
    turns.append(AssistantTurn(content="done", tool_calls=[]))

    reg = ToolRegistry([ExitCodeShell()])
    out, emit = _collector()
    await run_agent("look", ScriptedLLM(turns), reg, emit, max_steps=20, verify_before_done=False)

    assistant_msgs = [e.content for e in out if e.type == "assistant_message_complete"]
    assert any(config.STUCK_SENTINEL in m for m in assistant_msgs), assistant_msgs


class _AskArgs(_NPBm):
    pass


async def test_a_tool_waiting_for_a_person_is_not_timed_out(monkeypatch):
    """Every tool call is wrapped in `wait_for(..., TOOL_TIMEOUT)` — 180 s. Asking someone for a
    password happens INSIDE that call, so a person who took longer than three minutes had the
    whole call cancelled under them, the prompt withdrawn, and the next command asked again.

    Measured on 2026-09-20 from the prompt journal: four prompts withdrawn at 179, 177, 180 and
    178 seconds. `waits_for_human` already exempts tools that ALWAYS wait; what was missing is a
    tool that turns out to be waiting partway through. The timeout bounds the tool's work, never
    the person's thinking."""
    from glyph import config
    from glyph.agent.humanwait import waiting_for_person
    monkeypatch.setattr(config, "TOOL_TIMEOUT", 1)

    class AsksAPerson(_NPTool):
        name = "asks"
        description = "asks a person something"
        args_model = _AskArgs

        async def run(self, args):
            import asyncio
            with waiting_for_person():
                await asyncio.sleep(1.4)       # they are away from the keyboard
            return {"ok": True, "answer": "given"}

    turns = [AssistantTurn(content="", tool_calls=[ToolCall("c1", "asks", "{}")]),
             AssistantTurn(content="done", tool_calls=[])]
    out, emit = _collector()
    await run_agent("ask them", ScriptedLLM(turns), ToolRegistry([AsksAPerson()]), emit,
                    max_steps=6, verify_before_done=False)

    results = [e.result for e in out if e.type == "tool_call_result"]
    assert results and results[0].get("answer") == "given", results


async def test_a_tool_that_is_merely_slow_still_times_out(monkeypatch):
    """The exemption is the person, not a way for any slow tool to run unbounded."""
    from glyph import config
    monkeypatch.setattr(config, "TOOL_TIMEOUT", 1)

    class JustSlow(_NPTool):
        name = "slow"
        description = "slow"
        args_model = _AskArgs

        async def run(self, args):
            import asyncio
            await asyncio.sleep(3)
            return {"ok": True}

    turns = [AssistantTurn(content="", tool_calls=[ToolCall("c1", "slow", "{}")]),
             AssistantTurn(content="done", tool_calls=[])]
    out, emit = _collector()
    await run_agent("go", ScriptedLLM(turns), ToolRegistry([JustSlow()]), emit,
                    max_steps=6, verify_before_done=False)

    results = [e.result for e in out if e.type == "tool_call_result"]
    assert results and "timed out" in (results[0].get("error") or ""), results



def test_reading_the_stash_is_not_a_change():
    """A `git stash show`/`git stash list` in a benchmark run set code_changed, sent a read-only run
    to the verifier, and the verifier round demoted its full report to a `thought`."""
    from glyph.agent.loop import _mutates_files
    assert not _mutates_files("git stash show -p")
    assert not _mutates_files("git stash list")
    assert not _mutates_files("cd repo && git stash show stash@{0}")
    for cmd in ("git stash", "git stash push -m wip", "git stash pop", "git stash apply", "git stash drop"):
        assert _mutates_files(cmd), cmd

