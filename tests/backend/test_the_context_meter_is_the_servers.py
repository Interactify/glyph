"""The context bar read "350,899 / 150,000" on a run whose prompts oMLX logged at ~40,000 tokens.

No server ever said 350,899. An OpenAI-compatible stream only carries `usage` when the request asks
for it (`stream_options.include_usage`), and Glyph never asked — so every "prompt_tokens" it showed,
learned a calibration factor from, and stored in turn_metric as "what the server said" was its own
fallback, `len(str(content)) // 4`. For a message holding a screenshot that is the base64 itself: a
1280x720 frame reads as ~330,000 tokens. And the text-only readings taught the factor 0.65 where the
server's own counts put it near 1.2, so every estimate showed about half the real prompt.
"""
import base64

import pytest

from glyph.agent import events as ev
from glyph.agent import llm as llm_mod
from glyph.agent.llm import AssistantTurn, OllamaClient
from glyph.agent.loop import _CTX_CALIB, context_calibration, run_agent
from glyph.tools.base import ToolRegistry


class _Delta:
    def __init__(self, content=None):
        self.content, self.reasoning_content, self.tool_calls, self.model_extra = content, None, None, {}


class _Choice:
    def __init__(self, delta, finish_reason=None):
        self.delta, self.finish_reason = delta, finish_reason


class _Chunk:
    def __init__(self, content=None, finish=None, usage=None, choices=True):
        self.choices = [_Choice(_Delta(content), finish)] if choices else []
        self.usage = usage


class _Usage:
    def __init__(self, prompt, completion):
        self.prompt_tokens, self.completion_tokens = prompt, completion


async def _stream(chunks):
    for c in chunks:
        yield c


def _screenshot_message():
    png = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * 980_000).decode()   # ~1.3 MB of base64
    return [{"role": "user", "content": [
        {"type": "text", "text": "Screenshot from the tool you just called — use the image to answer:"},
        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{png}"}}]}]


@pytest.fixture(autouse=True)
def _fresh_server_memo():
    llm_mod._usage_option_support.clear()
    llm_mod._effort_support.clear()
    yield
    llm_mod._usage_option_support.clear()
    llm_mod._effort_support.clear()


async def test_the_request_asks_the_server_for_usage():
    c = OllamaClient("m", base_url="http://x/v1")
    sent = []

    async def create(**kw):
        sent.append(kw)
        return _stream([_Chunk("hi", "stop"), _Chunk(usage=_Usage(39_841, 12), choices=False)])
    c._client.chat.completions.create = create
    turn = await c.complete([{"role": "user", "content": "x"}], [])
    assert sent[0]["stream_options"] == {"include_usage": True}
    assert turn.usage["prompt_last"] == 39_841 and not turn.usage.get("estimated")


async def test_without_usage_the_fallback_is_marked_and_does_not_count_the_base64():
    c = OllamaClient("m", base_url="http://x/v1")

    async def create(**kw):
        return _stream([_Chunk("hi", "stop")])                  # a server that reports nothing
    c._client.chat.completions.create = create
    turn = await c.complete(_screenshot_message(), [])
    assert turn.usage["estimated"] is True
    assert turn.usage["prompt"] < 10_000, turn.usage            # not ~330,000 from the base64


async def test_a_server_that_refuses_the_option_is_asked_without_it_and_remembered():
    c = OllamaClient("m", base_url="http://strict/v1")
    sent = []

    async def create(**kw):
        sent.append(dict(kw))
        if "stream_options" in kw:
            raise RuntimeError("Error code: 400 - Unknown field: stream_options")
        return _stream([_Chunk("hi", "stop")])
    c._client.chat.completions.create = create
    await c.complete([{"role": "user", "content": "x"}], [])
    later = OllamaClient("m", base_url="http://strict/v1")    # a fresh client, as every run builds
    later._client.chat.completions.create = create
    await later.complete([{"role": "user", "content": "y"}], [])
    assert "stream_options" in sent[0] and "stream_options" not in sent[1]
    assert len(sent) == 3 and "stream_options" not in sent[2]  # the lesson outlives the client


async def test_refusing_both_optional_fields_still_gets_an_answer():
    c = OllamaClient("m", base_url="http://old/v1")
    c.set_effort("high")
    calls = []

    async def create(**kw):
        calls.append(dict(kw))
        if "stream_options" in kw:
            raise RuntimeError("Error code: 400 - invalid parameter stream_options")
        if "reasoning_effort" in kw:
            raise RuntimeError("Error code: 400 - unknown parameter reasoning_effort")
        return _stream([_Chunk("hi", "stop")])
    c._client.chat.completions.create = create
    turn = await c.complete([{"role": "user", "content": "x"}], [])
    assert turn.content == "hi"


class _LLM:
    def __init__(self, usage):
        self.usage, self.supports_effort = usage, True

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        return AssistantTurn(content="Done.", tool_calls=[], usage=dict(self.usage))


async def test_an_estimate_is_not_shown_learned_or_recorded_as_the_servers(monkeypatch):
    _CTX_CALIB.pop("m", None)
    events, recorded, answered, learned = [], [], [], []

    async def record_turn(**kw):
        recorded.append(kw)

    async def on_answered(model, prompt_tokens):
        answered.append(prompt_tokens)

    async def persist(model, factor):
        learned.append(factor)
    llm = _LLM({"prompt": 350_899, "completion": 10, "prompt_last": 350_899, "estimated": True})
    await run_agent("t", llm, ToolRegistry([]), events.append, max_steps=1, model="m",
                    context_limit=150_000, verify_before_done=False, record_turn=record_turn,
                    on_model_answered=on_answered, persist_calib=persist)
    assert not any(isinstance(e, ev.ContextUsage) and e.used == 350_899 for e in events)
    assert learned == [] and "m" not in _CTX_CALIB and context_calibration("m") == 1.0
    assert answered == [0]                              # probed, with no estimate offered as evidence
    assert recorded and recorded[0]["prompt_tokens"] is None


async def test_a_measurement_is_shown_learned_and_recorded():
    _CTX_CALIB.pop("m2", None)
    events, recorded = [], []

    async def record_turn(**kw):
        recorded.append(kw)
    llm = _LLM({"prompt": 3_000, "completion": 10, "prompt_last": 3_000})
    await run_agent("t", llm, ToolRegistry([]), events.append, max_steps=1, model="m2",
                    context_limit=150_000, verify_before_done=False, record_turn=record_turn)
    assert any(isinstance(e, ev.ContextUsage) and e.used == 3_000 for e in events)
    assert recorded and recorded[0]["prompt_tokens"] == 3_000
    _CTX_CALIB.pop("m2", None)


async def test_factors_learned_from_estimates_are_not_loaded(tmp_path):
    """Every factor in the old table was learned from Glyph's own char/4 fallback. They are not read,
    and new ones go where an older checkout sharing the database cannot write."""
    from glyph.persistence.db import Database
    db = await Database.connect(str(tmp_path / "t.db"))
    try:
        await db.conn.execute("INSERT INTO ctx_calib (model, factor) VALUES ('Qwen3.8-Flash-Next-oQ4e-mtp', 0.655)")
        await db.conn.commit()
        assert await db.get_ctx_calib() == {}
        await db.set_ctx_calib("Qwen3.8-Flash-Next-oQ4e-mtp", 1.19)
        assert await db.get_ctx_calib() == {"Qwen3.8-Flash-Next-oQ4e-mtp": 1.19}
        cur = await db.conn.execute("SELECT factor FROM ctx_calib")
        assert [r[0] for r in await cur.fetchall()] == [0.655]         # the old table is left alone
    finally:
        await db.close()


async def test_a_retried_turn_keeps_the_servers_count_for_its_retry(monkeypatch):
    """The loop detector and the reasoning cap close the first stream before the usage chunk, so the
    first attempt is always an estimate — the retry's measured prompt must not inherit that."""
    from glyph import config as cfg
    monkeypatch.setattr(cfg, "LOOP_DETECT", True)
    c = OllamaClient("m", base_url="http://x/v1")

    async def first(*a, **kw):
        return {"content": "x", "reasoning": "", "tool_calls": [], "finish_reason": "stop", "looped": True, "usage": {"prompt": 3_804, "completion": 5, "prompt_last": 3_804,
                                                     "estimated": True}}

    async def second(*a, **kw):
        return {"content": "ok", "reasoning": "", "tool_calls": [], "finish_reason": "stop", "looped": False, "usage": {"prompt": 4_200, "completion": 7, "prompt_last": 4_200}}
    monkeypatch.setattr(c, "_stream_with_load_retry", first)
    monkeypatch.setattr(c, "_stream_once", second)
    turn = await c._complete_locked([{"role": "user", "content": "x"}], [], None, None, None)
    assert turn.usage["prompt_last"] == 4_200 and not turn.usage.get("estimated")
    assert turn.usage["prompt"] == 8_004                        # the spend meter still counts both


async def test_an_error_that_only_mentions_the_option_does_not_switch_usage_off():
    c = OllamaClient("m", base_url="http://mention/v1")
    c.set_effort("high")
    sent = []

    async def create(**kw):
        sent.append(dict(kw))
        if "reasoning_effort" in kw:
            raise RuntimeError("Error code: 400 - unknown parameter reasoning_effort "
                               "(allowed: temperature, stream, stream_options, tools)")
        return _stream([_Chunk("hi", "stop"), _Chunk(usage=_Usage(900, 3), choices=False)])
    c._client.chat.completions.create = create
    turn = await c.complete([{"role": "user", "content": "x"}], [])
    assert turn.usage["prompt_last"] == 900
    assert llm_mod._usage_option_support.get("http://mention/v1", True) is True
    assert "stream_options" in sent[-1]


async def test_an_unmeasured_turn_still_asks_the_provider_what_it_is_loaded_with():
    asked = []

    async def on_answered(model, prompt_tokens):
        asked.append(prompt_tokens)
        return None
    llm = _LLM({"prompt": 2_000, "completion": 10, "prompt_last": 2_000, "estimated": True})
    await run_agent("t", llm, ToolRegistry([]), lambda e: None, max_steps=1, model="m3",
                    context_limit=150_000, verify_before_done=False, on_model_answered=on_answered)
    assert asked == [0]                                         # the probe, with no prompt as evidence


@pytest.mark.parametrize("fmt,kw", [("PNG", {}), ("JPEG", {"quality": 80}), ("WEBP", {}),
                                    ("WEBP", {"lossless": True}), ("GIF", {})])
def test_an_image_is_counted_by_its_pixels_whatever_its_format(fmt, kw):
    Image = pytest.importorskip("PIL.Image")
    import io
    from glyph.agent.loop import _image_tokens
    buf = io.BytesIO()
    Image.new("RGBA" if fmt == "WEBP" and not kw else "RGB", (1280, 720), (10, 20, 30)).save(buf, fmt, **kw)
    url = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()   # labelled png regardless
    assert _image_tokens(url) == 1280 * 720 // 1024


def test_a_jpeg_with_exif_ahead_of_its_frame_header_is_still_read():
    Image = pytest.importorskip("PIL.Image")
    import io
    from glyph.agent.loop import _image_tokens
    img = Image.new("RGB", (1920, 1080))
    exif = img.getexif()
    exif[0x010E] = "x" * 20_000                                  # a large EXIF block before SOF
    buf = io.BytesIO()
    img.save(buf, "JPEG", exif=exif.tobytes())
    assert _image_tokens("data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()) == 1920 * 1080 // 1024


async def test_dropping_the_option_is_only_remembered_when_that_is_what_worked():
    c = OllamaClient("m", base_url="http://flaky/v1")

    async def create(**kw):
        if "stream_options" in kw:
            raise RuntimeError("Error code: 400 - invalid request (stream_options)")
        raise RuntimeError("Error code: 500 - the model crashed")
    c._client.chat.completions.create = create
    with pytest.raises(RuntimeError, match="crashed"):
        await c.complete([{"role": "user", "content": "x"}], [])
    assert llm_mod._usage_option_support.get("http://flaky/v1", True) is True
