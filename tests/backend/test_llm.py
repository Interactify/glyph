"""OllamaClient.complete — streaming behaviour, incl. reasoning models."""
from glyph.agent.llm import OllamaClient


class FakeDelta:
    def __init__(self, content=None, reasoning_content=None, tool_calls=None, model_extra=None):
        self.content = content
        self.reasoning_content = reasoning_content
        self.tool_calls = tool_calls
        # Mirrors the real openai-SDK delta: fields the pydantic schema doesn't declare
        # (e.g. Ollama's `reasoning`) land in .model_extra instead of as an attribute.
        self.model_extra = model_extra or {}


class FakeChoice:
    def __init__(self, delta, finish_reason=None):
        self.delta = delta
        self.finish_reason = finish_reason


class FakeChunk:
    def __init__(self, delta, finish_reason=None):
        self.choices = [FakeChoice(delta, finish_reason)]


async def _fake_stream(chunks):
    for c in chunks:
        yield c


async def test_reasoning_content_streams_but_is_not_part_of_the_answer():
    client = OllamaClient(model="m", base_url="http://x/v1")
    chunks = [
        FakeChunk(FakeDelta(reasoning_content="Okay, the user wants ")),
        FakeChunk(FakeDelta(reasoning_content="a greeting...")),
        FakeChunk(FakeDelta(content="Hej!")),
    ]

    async def fake_create(**kwargs):
        return _fake_stream(chunks)

    client._client.chat.completions.create = fake_create

    tokens: list[str] = []
    reasoning: list[str] = []
    turn = await client.complete(
        [{"role": "user", "content": "hi"}], [],
        on_token=tokens.append, on_reasoning=reasoning.append,
    )

    # the real answer is only the content — reasoning is NOT folded into it
    assert turn.content == "Hej!"
    assert "".join(tokens) == "Hej!"
    # the chain-of-thought streams on its own channel and is captured on the turn
    assert "Okay, the user wants" in "".join(reasoning)
    assert turn.reasoning == "Okay, the user wants a greeting..."


async def test_ollama_reasoning_field_reaches_on_reasoning():
    # Ollama's OpenAI-compatible endpoint streams the chain-of-thought under the field
    # name `reasoning` (arriving in model_extra, not as a declared attribute) — LM Studio
    # spells the same thing `reasoning_content`. Both must reach on_reasoning.
    client = OllamaClient(model="m", base_url="http://x/v1")
    chunks = [
        FakeChunk(FakeDelta(model_extra={"reasoning": "Tænker over det... "})),
        FakeChunk(FakeDelta(model_extra={"reasoning": "svaret er 4."})),
        FakeChunk(FakeDelta(content="4")),
    ]

    async def fake_create(**kwargs):
        return _fake_stream(chunks)

    client._client.chat.completions.create = fake_create

    reasoning: list[str] = []
    turn = await client.complete(
        [{"role": "user", "content": "hi"}], [],
        on_reasoning=reasoning.append,
    )

    assert "".join(reasoning) == "Tænker over det... svaret er 4."
    assert turn.reasoning == "Tænker over det... svaret er 4."
    assert turn.content == "4"


async def test_lm_studio_reasoning_content_field_still_reaches_on_reasoning():
    # Regression guard: adding support for Ollama's `reasoning` field must not break
    # LM Studio's existing `reasoning_content` spelling.
    client = OllamaClient(model="m", base_url="http://x/v1")
    chunks = [
        FakeChunk(FakeDelta(reasoning_content="Thinking...")),
        FakeChunk(FakeDelta(content="Hi!")),
    ]

    async def fake_create(**kwargs):
        return _fake_stream(chunks)

    client._client.chat.completions.create = fake_create

    reasoning: list[str] = []
    turn = await client.complete(
        [{"role": "user", "content": "hi"}], [],
        on_reasoning=reasoning.append,
    )

    assert "".join(reasoning) == "Thinking..."
    assert turn.reasoning == "Thinking..."
    assert turn.content == "Hi!"


async def test_finish_reason_length_is_captured_on_the_turn():
    # A reasoning model can exhaust its generation budget on chain-of-thought and be cut
    # off with empty content. The loop needs finish_reason="length" to tell that apart from
    # a genuinely finished answer, so complete() must surface it on the turn.
    client = OllamaClient(model="m", base_url="http://x/v1")
    chunks = [
        FakeChunk(FakeDelta(reasoning_content="thinking and thinking…")),
        FakeChunk(FakeDelta(), finish_reason="length"),  # cut off before any content
    ]

    async def fake_create(**kwargs):
        return _fake_stream(chunks)

    client._client.chat.completions.create = fake_create

    turn = await client.complete([{"role": "user", "content": "hi"}], [])

    assert turn.content == ""           # never got to write an answer
    assert turn.finish_reason == "length"


_LOOP_BLOCK = "I think the best approach here is to carefully reconsider. "  # 58 chars


async def test_loop_triggers_one_retry_then_returns_clean_answer():
    client = OllamaClient(model="m", base_url="http://x/v1")
    calls = {"n": 0}
    looping = [FakeChunk(FakeDelta(content=_LOOP_BLOCK * 6))]
    clean = [FakeChunk(FakeDelta(content="Det korte svar er 42."))]

    async def fake_create(**kwargs):
        calls["n"] += 1
        return _fake_stream(looping if calls["n"] == 1 else clean)

    client._client.chat.completions.create = fake_create
    turn = await client.complete([{"role": "user", "content": "hi"}], [])

    assert calls["n"] == 2                       # retried exactly once
    assert turn.looped is True
    assert turn.content == "Det korte svar er 42."  # the clean retry's answer


async def test_the_loop_retry_sends_no_penalty():
    # The retry is the nudge and a fresh draw. A repetition penalty there (vLLM / vengine: over the whole
    # context) left a 35k-token review no ordinary word to pick: after ~3k tokens it wrote Cyrillic letters.
    client = OllamaClient(model="m", base_url="http://x/v1")
    sent: list[dict] = []
    looping = [FakeChunk(FakeDelta(content=_LOOP_BLOCK * 6))]
    clean = [FakeChunk(FakeDelta(content="Det korte svar er 42."))]

    async def fake_create(**kwargs):
        sent.append(kwargs)
        return _fake_stream(looping if len(sent) == 1 else clean)

    client._client.chat.completions.create = fake_create
    await client.complete([{"role": "user", "content": "hi"}], [])

    retry = sent[1]
    assert "You started repeating yourself" in retry["messages"][-1]["content"]
    for k in ("temperature", "top_p", "presence_penalty", "frequency_penalty"):
        assert k not in retry, k
    assert not {"repetition_penalty", "repeat_penalty", "top_k", "min_p"} & set(retry.get("extra_body") or {})


async def test_loop_on_both_attempts_cuts_off():
    client = OllamaClient(model="m", base_url="http://x/v1")
    calls = {"n": 0}

    async def fake_create(**kwargs):
        calls["n"] += 1
        return _fake_stream([FakeChunk(FakeDelta(content=_LOOP_BLOCK * 6))])

    client._client.chat.completions.create = fake_create
    turn = await client.complete([{"role": "user", "content": "hi"}], [])

    assert calls["n"] == 2
    assert turn.looped is True
    assert turn.finish_reason == "looped"


async def test_normal_output_is_not_retried():
    client = OllamaClient(model="m", base_url="http://x/v1")
    calls = {"n": 0}

    async def fake_create(**kwargs):
        calls["n"] += 1
        return _fake_stream([FakeChunk(FakeDelta(content="Hej!"))])

    client._client.chat.completions.create = fake_create
    turn = await client.complete([{"role": "user", "content": "hi"}], [])

    assert calls["n"] == 1
    assert turn.looped is False
    assert turn.content == "Hej!"


async def test_loop_detect_disabled_is_passthrough(monkeypatch):
    """When LOOP_DETECT=False, a looping stream passes through as-is with no retry."""
    from glyph import config
    monkeypatch.setattr(config, "LOOP_DETECT", False)

    client = OllamaClient(model="m", base_url="http://x/v1")
    calls = {"n": 0}
    looping_content = _LOOP_BLOCK * 6

    async def fake_create(**kwargs):
        calls["n"] += 1
        return _fake_stream([FakeChunk(FakeDelta(content=looping_content))])

    client._client.chat.completions.create = fake_create
    turn = await client.complete([{"role": "user", "content": "hi"}], [])

    assert calls["n"] == 1                     # exactly one call — no retry
    assert turn.looped is False                # detection was off, not flagged
    assert turn.content == looping_content     # looped content returned intact


async def test_reasoning_channel_loop_triggers_retry(monkeypatch):
    """A loop in reasoning_content (not content) still triggers a retry."""
    client = OllamaClient(model="m", base_url="http://x/v1")
    calls = {"n": 0}
    looping_reasoning = _LOOP_BLOCK * 6
    clean = [FakeChunk(FakeDelta(content="Svaret er 42."))]

    async def fake_create(**kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            return _fake_stream([FakeChunk(FakeDelta(reasoning_content=looping_reasoning))])
        return _fake_stream(clean)

    client._client.chat.completions.create = fake_create
    turn = await client.complete([{"role": "user", "content": "hi"}], [])

    assert calls["n"] == 2                     # retried once due to reasoning loop
    assert turn.looped is True
    assert turn.content == "Svaret er 42."


# ── No reasoning cap: a turn thinks as long as it needs ──────────────────────────────────────────

# Varied (non-repeating) reasoning, so the loop detector has nothing to find.
_LONG_REASONING = " ".join(f"step{i}" for i in range(400))  # ~2800 chars, no repeated block/phrase


async def test_long_thinking_is_never_cut():
    """Long, non-repeating thinking runs to its answer in one call. Glyph cut a turn at 5000
    reasoning tokens and retried it with "stop deliberating": GLM-5.3-Flash reviewing 35-40k
    tokens of code thinks ~5000+, so 10 of 62 calls were cut and 54 % of all written tokens thrown
    away (2026-10-13), one review four times in a row without getting anywhere."""
    client = OllamaClient(model="m", base_url="http://x/v1")
    calls = {"n": 0}

    async def fake_create(**kwargs):
        calls["n"] += 1
        return _fake_stream([
            FakeChunk(FakeDelta(reasoning_content=_LONG_REASONING * 50)),  # ~140 000 chars
            FakeChunk(FakeDelta(content="ok")),
        ])

    client._client.chat.completions.create = fake_create
    turn = await client.complete([{"role": "user", "content": "hi"}], [])

    assert calls["n"] == 1
    assert turn.content == "ok"
    assert len(turn.reasoning) == len(_LONG_REASONING) * 50


async def test_ollama_retries_transient_load_error(monkeypatch):
    """A 'model is (un)loading / load canceled' error is transient (the local server is mid-swap) —
    complete() retries it after a short wait instead of failing the whole run."""
    import glyph.agent.llm as _llm
    monkeypatch.setattr(_llm.asyncio, "sleep", lambda *_a, **_k: _noop())
    c = _llm.OllamaClient("m", base_url="http://x/v1")
    calls = {"n": 0}
    async def fake_stream(*a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("Model has not started loading/has been unloaded.")
        return {"content": "ok", "tool_calls": [], "reasoning": "", "finish_reason": "stop",
                "usage": {}, "looped": False}
    c._stream_once = fake_stream
    turn = await c.complete([{"role": "user", "content": "hi"}], [])
    assert turn.content == "ok" and calls["n"] == 2   # retried once, then succeeded


async def test_ollama_non_transient_error_propagates(monkeypatch):
    import glyph.agent.llm as _llm
    monkeypatch.setattr(_llm.asyncio, "sleep", lambda *_a, **_k: _noop())
    c = _llm.OllamaClient("m", base_url="http://x/v1")
    async def fake_stream(*a, **k):
        raise ValueError("400 bad request")
    c._stream_once = fake_stream
    import pytest
    with pytest.raises(ValueError):
        await c.complete([{"role": "user", "content": "hi"}], [])


async def test_model_lock_serializes_completions():
    """The global model lock keeps completions sequential — two never run at once (so the local
    server is never asked to load a second model mid-completion)."""
    import asyncio
    import glyph.agent.llm as _llm
    c = _llm.OllamaClient("m", base_url="http://x/v1")
    state = {"active": 0, "max": 0}
    async def fake_stream(*a, **k):
        state["active"] += 1
        state["max"] = max(state["max"], state["active"])
        await asyncio.sleep(0.01)
        state["active"] -= 1
        return {"content": "ok", "tool_calls": [], "reasoning": "", "finish_reason": "stop",
                "usage": {}, "looped": False}
    c._stream_once = fake_stream
    await asyncio.gather(*[c.complete([{"role": "user", "content": "hi"}], []) for _ in range(4)])
    assert state["max"] == 1   # never two completions overlapping


async def _noop():
    return None


def test_llm_queue_snapshot_running_first_then_clears():
    """The live model-call registry lists running calls first and clears when calls finish."""
    import glyph.agent.llm as _llm
    _llm._llm_calls.clear()
    _llm._llm_set("a", "qwen-2b", "queued")
    _llm._llm_set("b", "ornith-35b", "running")
    snap = _llm.llm_queue_snapshot()
    assert snap[0]["state"] == "running" and snap[0]["model"] == "ornith-35b"
    assert {c["model"] for c in snap} == {"qwen-2b", "ornith-35b"}
    assert all("elapsed_ms" in c for c in snap)
    _llm._llm_clear("a"); _llm._llm_clear("b")
    assert _llm.llm_queue_snapshot() == []


async def test_run_agent_preserves_reasoning_content_across_tool_calls():
    """Interleaved thinking (DeepSeek / GLM-5 / Qwen spec): assistant messages with tool_calls
    must carry `reasoning_content` back to the model on subsequent steps of the same user turn."""
    from pydantic import BaseModel
    from glyph.agent.llm import AssistantTurn, ToolCall
    from glyph.agent.loop import run_agent
    from glyph.tools.base import Tool, ToolRegistry

    class _EchoArgs(BaseModel):
        msg: str

    class _EchoTool(Tool):
        name = "echo"
        description = "Echo back msg"
        args_model = _EchoArgs

        async def run(self, args):
            return {"ok": True, "echo": args.msg}

    seen_messages: list[list[dict]] = []

    class _ReasoningLLM:
        def __init__(self):
            self.turns = [
                AssistantTurn(
                    content="",
                    tool_calls=[ToolCall("tc1", "echo", '{"msg": "ping"}')],
                    reasoning="Need to call echo first to inspect ping.",
                ),
                AssistantTurn(content="All done: ping.", tool_calls=[], reasoning="Got ping back."),
            ]

        async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None, **kw):
            seen_messages.append([dict(m) for m in messages])
            return self.turns.pop(0)

    await run_agent("test ping", _ReasoningLLM(), ToolRegistry([_EchoTool()]), lambda e: None)
    assert len(seen_messages) == 2
    assistant_with_tool = next(
        m for m in seen_messages[1] if m.get("role") == "assistant" and m.get("tool_calls")
    )
    assert assistant_with_tool["reasoning_content"] == "Need to call echo first to inspect ping."


def test_snapshot_after_run_clears_reasoning_content_for_next_user_turn():
    """Completed-turn snapshots clear `reasoning_content` so a new user turn starts clean."""
    from glyph.agent.carried import snapshot_after_run

    transcript = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "first task"},
        {
            "role": "assistant",
            "content": "",
            "reasoning_content": "deep internal thoughts from turn 1",
            "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "shell", "arguments": "{}"}}],
        },
        {"role": "tool", "tool_call_id": "c1", "content": "ok"},
    ]
    snap = snapshot_after_run(transcript, 0, None, "finished")
    assert all("reasoning_content" not in m for m in snap["messages"])
    assert any(m.get("tool_calls") for m in snap["messages"])


def test_compact_run_messages_drops_old_reasoning_content_first():
    """`_estimate_tokens` accounts for `reasoning_content`, and compaction strips old
    `reasoning_content` before touching recent steps."""
    from glyph.agent.loop import _compact_run_messages, _estimate_tokens

    old_reasoning = "x" * 8000
    recent_reasoning = "y" * 400
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "do work"},
        {
            "role": "assistant", "content": "", "reasoning_content": old_reasoning,
            "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "shell", "arguments": "{}"}}],
        },
        {"role": "tool", "tool_call_id": "c1", "content": "ok"},
        {
            "role": "assistant", "content": "", "reasoning_content": recent_reasoning,
            "tool_calls": [{"id": "c2", "type": "function", "function": {"name": "shell", "arguments": "{}"}}],
        },
        {"role": "tool", "tool_call_id": "c2", "content": "ok"},
    ]
    before = _estimate_tokens(msgs)
    assert before >= 2000  # includes old_reasoning (8000 / 4)

    trimmed = _compact_run_messages(msgs, limit=2500, keep_recent=2, engage_at=0.75, depth=0.35)
    assert trimmed is True
    assert "reasoning_content" not in msgs[2]
    assert msgs[4]["reasoning_content"] == recent_reasoning


async def test_llm_client_strips_reasoning_content_when_server_rejects_it():
    """If a provider explicitly rejects `reasoning_content` in `messages` with 400/422,
    OllamaClient strips it, retries, and remembers for that server."""
    from types import SimpleNamespace
    import glyph.agent.llm as _llm

    _llm._reset_effort_support()
    c = _llm.OllamaClient("m", base_url="http://strict-server.local/v1")
    sent_payloads: list[list[dict]] = []

    async def fake_create(**kw):
        sent_payloads.append([dict(m) for m in kw["messages"]])
        if any("reasoning_content" in m for m in kw["messages"]):
            raise RuntimeError("Error code: 400 - invalid field 'reasoning_content' in messages")
        return _fake_stream([FakeChunk(FakeDelta(content="ok"))])

    c._client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=fake_create)))
    msgs = [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "", "reasoning_content": "thinking...", "tool_calls": []},
        {"role": "tool", "tool_call_id": "1", "content": "res"},
    ]
    turn1 = await c.complete(msgs, [])
    assert turn1.content == "ok"
    assert len(sent_payloads) == 2
    assert "reasoning_content" in sent_payloads[0][1]
    assert "reasoning_content" not in sent_payloads[1][1]

    # Second call remembers the server's rejection and strips upfront (1 attempt, no 400)
    turn2 = await c.complete(msgs, [])
    assert turn2.content == "ok"
    assert len(sent_payloads) == 3
    assert "reasoning_content" not in sent_payloads[2][1]


async def test_slipstream_held_tokens_chunk_does_not_raise_name_error():
    """Regression: Slipstream sends `slipstream.held_tokens` heartbeat chunks before visible text;
    recording `first_token_at` must not fail with `name 't0' is not defined`."""
    from types import SimpleNamespace
    import glyph.agent.llm as _llm

    held_chunk = SimpleNamespace(choices=[], usage=None, slipstream={"held_tokens": 12})
    text_chunk = FakeChunk(FakeDelta(content="hello"))
    c = _llm.OllamaClient("m", base_url="http://slipstream.local/v1")

    async def fake_create(**kw):
        return _fake_stream([held_chunk, text_chunk])

    c._client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=fake_create)))
    turn = await c.complete([{"role": "user", "content": "hi"}], [])
    assert turn.content == "hello"
    assert turn.first_token_at is not None


async def test_text_only_model_strips_image_url_parts_while_vision_model_keeps_them():
    """Models advertising `vision: false` on `/v1/models` (e.g. Muse-Glimmer, Inkling) must have
    `image_url` parts replaced with a text note before hitting the wire, while vision-capable (and
    unadvertised) models receive the image parts unchanged."""
    from types import SimpleNamespace
    from glyph import model_servers
    import glyph.agent.llm as _llm

    base = "http://slipstream-vision:8080/v1"
    srv = model_servers.ModelServer("slip", "Slip", base, "", 4)
    # Populate cache via _chat_models (same path as /v1/models)
    listed = model_servers._chat_models(srv, {"data": [
        {"id": "Muse-Glimmer-1.5-30B", "kind": "llm", "vision": False, "capabilities": ["completion", "tools", "thinking"]},
        {"id": "GLM-5.3-Flash-2.5bpw", "kind": "llm", "vision": True, "capabilities": ["completion", "tools", "thinking", "vision"]},
    ]})
    assert [m.vision for m in listed] == [False, True]
    assert model_servers.model_supports_vision(base, "Muse-Glimmer-1.5-30B") is False
    assert model_servers.model_supports_vision(base, "GLM-5.3-Flash-2.5bpw") is True

    img_msg = {
        "role": "user",
        "content": [
            {"type": "text", "text": "Inspect this screenshot"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
        ],
    }

    sent_muse: list[list[dict]] = []
    sent_glm: list[list[dict]] = []

    async def fake_muse(**kw):
        sent_muse.append(kw["messages"])
        return _fake_stream([FakeChunk(FakeDelta(content="ok"))])

    async def fake_glm(**kw):
        sent_glm.append(kw["messages"])
        return _fake_stream([FakeChunk(FakeDelta(content="ok"))])

    try:
        c_muse = _llm.OllamaClient("Muse-Glimmer-1.5-30B", base_url=base)
        c_muse._client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=fake_muse)))
        await c_muse.complete([img_msg], [])

        c_glm = _llm.OllamaClient("GLM-5.3-Flash-2.5bpw", base_url=base)
        c_glm._client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=fake_glm)))
        await c_glm.complete([img_msg], [])

        muse_parts = sent_muse[0][0]["content"]
        assert all(p.get("type") == "text" for p in muse_parts)
        assert any("does not support vision" in p.get("text", "") for p in muse_parts)
        # Caller's original message was not mutated, and GLM received the image untouched.
        glm_parts = sent_glm[0][0]["content"]
        assert any(p.get("type") == "image_url" for p in glm_parts)
    finally:
        model_servers.reset_chat_listing()
