"""Tests for live streaming of file-writing tool calls (Slipstream / OpenAI delta.tool_calls)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from glyph.agent import events as ev
from glyph.agent import llm as _llm
from glyph.agent.loop import run_agent
from glyph.live import LiveRegistry, TOOL_DELTA_CAP
from glyph.tools.base import Tool, ToolRegistry
from pydantic import BaseModel


def _tc_chunk(index: int, *, cid: str = "", name: str = "", arguments: str = ""):
    fn = SimpleNamespace(name=name or None, arguments=arguments or None)
    tc = SimpleNamespace(index=index, id=cid or None, function=fn)
    delta = SimpleNamespace(content=None, reasoning_content=None, tool_calls=[tc])
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta, finish_reason=None)], usage=None)


async def _fake_stream(chunks):
    for c in chunks:
        yield c


async def test_ollama_client_emits_tool_call_deltas_with_reset_on_first_chunk():
    chunks = [
        _tc_chunk(0, cid="call_1", name="files", arguments='{"action":"write",'),
        _tc_chunk(0, arguments='"path":"src/app.ts",'),
        _tc_chunk(0, arguments='"content":"const x = 1\\n"}'),
    ]
    client = _llm.OllamaClient("m", base_url="http://slipstream.local/v1")

    async def fake_create(**kw):
        return _fake_stream(chunks)

    client._client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=fake_create)))
    seen: list[tuple] = []
    turn = await client.complete(
        [{"role": "user", "content": "write app.ts"}],
        [],
        on_tool_call_delta=lambda idx, cid, name, delta, reset: seen.append((idx, cid, name, delta, reset)),
    )

    assert len(turn.tool_calls) == 1
    assert turn.tool_calls[0].name == "files"
    assert seen == [
        (0, "call_1", "files", '{"action":"write",', True),
        (0, "call_1", "files", '"path":"src/app.ts",', False),
        (0, "call_1", "files", '"content":"const x = 1\\n"}', False),
    ]


async def test_ollama_client_resets_tool_call_delta_on_transient_load_retry(monkeypatch):
    monkeypatch.setattr(_llm.OllamaClient, "_LOAD_RETRY_BACKOFF_S", (0.0,))
    attempt = 0

    async def fake_create(**kw):
        nonlocal attempt
        attempt += 1
        if attempt == 1:
            async def failing():
                yield _tc_chunk(0, cid="c1", name="files", arguments='{"action":"write"')
                raise RuntimeError("model is loading")
            return failing()
        return _fake_stream([
            _tc_chunk(0, cid="c2", name="files", arguments='{"action":"write","path":"a.py","content":"ok"}'),
        ])

    client = _llm.OllamaClient("m", base_url="http://slipstream.local/v1")
    client._client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=fake_create)))
    seen: list[tuple] = []
    turn = await client.complete(
        [{"role": "user", "content": "hi"}],
        [],
        on_tool_call_delta=lambda idx, cid, name, delta, reset: seen.append((idx, cid, name, delta, reset)),
    )
    assert len(turn.tool_calls) == 1
    # Both attempts mark their first chunk with reset=True so the UI drops attempt 1's partial buffer.
    assert seen[0][4] is True
    assert seen[1][4] is True
    assert seen[1][1] == "c2"


class _DummyArgs(BaseModel):
    action: str = "write"
    path: str = "a.ts"
    content: str = ""


class _DummyTool(Tool):
    name = "files"
    description = "files"
    args_model = _DummyArgs

    async def run(self, args: _DummyArgs) -> dict:
        return {"ok": True}


class _DummyShellArgs(BaseModel):
    command: str = "echo hi"


class _DummyShell(Tool):
    name = "shell"
    description = "shell"
    args_model = _DummyShellArgs

    async def run(self, args: _DummyShellArgs) -> dict:
        return {"ok": True}


async def test_loop_forwards_tool_call_delta_for_file_tools_only():
    class StreamingFakeLLM:
        model = "test"

        def __init__(self):
            self.calls = 0

        async def complete(self, messages, tools, on_token=None, on_reasoning=None,
                           should_stop=None, on_tool_call_delta=None):
            self.calls += 1
            if self.calls == 1:
                assert on_tool_call_delta is not None
                # Non-file tool delta should be filtered out by the loop
                on_tool_call_delta(0, "s1", "shell", '{"command":"ls"}', True)
                # File tool delta should be emitted as ToolCallDelta
                on_tool_call_delta(1, "f1", "files", '{"action":"write","path":"a.ts",', True)
                on_tool_call_delta(1, "f1", "files", '"content":"export const a = 1"}', False)
                return _llm.AssistantTurn(
                    content="",
                    tool_calls=[_llm.ToolCall(id="f1", name="files",
                                              arguments='{"action":"write","path":"a.ts","content":"export const a = 1"}')],
                )
            return _llm.AssistantTurn(content="Done.")

    reg = ToolRegistry()
    reg.register(_DummyTool())
    reg.register(_DummyShell())
    events: list = []
    await run_agent(
        task="write a.ts",
        llm=StreamingFakeLLM(),
        registry=reg,
        emit=events.append,
    )

    deltas = [e for e in events if isinstance(e, ev.ToolCallDelta)]
    assert len(deltas) == 2
    assert all(d.tool == "files" for d in deltas)
    assert deltas[0].reset is True
    assert deltas[1].reset is False
    # ToolCallDelta must arrive before ToolCallStart
    first_delta_i = next(i for i, e in enumerate(events) if isinstance(e, ev.ToolCallDelta))
    first_start_i = next(i for i, e in enumerate(events) if isinstance(e, ev.ToolCallStart))
    assert first_delta_i < first_start_i


def test_live_registry_folds_and_releases_tool_call_delta():
    reg = LiveRegistry()
    sid = "s-delta"
    reg.begin(sid)

    e1 = {"type": "tool_call_delta", "session_id": sid, "index": 0, "id": "c1", "tool": "files",
          "args_delta": '{"action":"write","path":"a.ts",', "reset": True}
    e2 = {"type": "tool_call_delta", "session_id": sid, "index": 0, "id": "c1", "tool": "files",
          "args_delta": '"content":"hello"}', "reset": False}
    reg.stamp(e1)
    reg.stamp(e2)

    snap = reg.snapshot(sid)
    assert len(snap["tail"]) == 1
    assert snap["tail"][0]["reset"] is True
    assert snap["tail"][0]["args_delta"] == '{"action":"write","path":"a.ts","content":"hello"}'
    assert snap["tail"][0]["seq_first"] == 1
    assert snap["tail"][0]["seq"] == 2

    # Persisting before tool_call_start keeps the delta in the tail (still unwritten)
    reg.persisted(sid, 2)
    assert len(reg.snapshot(sid)["tail"]) == 1

    # Once tool_call_start arrives and is persisted, the streaming delta is released
    e3 = {"type": "tool_call_start", "session_id": sid, "id": "c1", "tool": "files", "args_raw": "{}"}
    e4 = {"type": "tool_call_result", "session_id": sid, "id": "c1", "tool": "files", "ok": True,
          "summary": "ok", "result": {}}
    reg.stamp(e3)
    reg.stamp(e4)
    reg.persisted(sid, 4)
    assert reg.snapshot(sid)["tail"] == []


def test_live_registry_caps_huge_tool_call_delta():
    reg = LiveRegistry()
    sid = "s-cap"
    reg.begin(sid)
    reg.stamp({"type": "tool_call_delta", "session_id": sid, "index": 0, "id": "c1", "tool": "files",
               "args_delta": "x" * (TOOL_DELTA_CAP + 5000), "reset": True})
    assert len(reg.snapshot(sid)["tail"][0]["args_delta"]) == TOOL_DELTA_CAP
