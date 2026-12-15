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
