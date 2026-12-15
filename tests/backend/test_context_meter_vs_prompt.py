"""The session meter and the context bar are two different numbers.

`usage["prompt"]` is a *meter*: when a turn is retried (loop detection, reasoning cap) it sums
every call the turn made, so the tokens the run actually spent are reported honestly. The context
bar and the calibration factor ask a different question — *how big was the prompt the model was
last given* — and summing two calls answers that with roughly double. A user watching the bar saw
`195,380 / 150,000`, and the doubled reading had already been learned as a calibration factor
pinned at the clamp (4.0), which then inflated every later estimate for that model.
"""
import pytest

from glyph import config as _cfg
from glyph.agent.llm import AssistantTurn, OllamaClient
from glyph.agent.loop import _estimate_tokens, context_calibration, run_agent
from glyph.tools.base import ToolRegistry


# ── the client: a retried turn reports both numbers ──────────────────────────────────────────────

def _client() -> OllamaClient:
    return OllamaClient("m", base_url="http://127.0.0.1:1/v1", api_key="k")


def _turn(prompt: int, *, looped: bool = False) -> dict:
    return {"content": "hi", "reasoning": "", "tool_calls": [], "finish_reason": "stop",
            "usage": {"prompt": prompt, "completion": 10, "prompt_last": prompt},
            "looped": looped}


async def test_a_retried_turn_meters_both_calls_but_reports_one_prompt(monkeypatch):
    monkeypatch.setattr(_cfg, "LOOP_DETECT", True)
    c = _client()

    async def first(*a, **kw):
        return _turn(100_000, looped=True)

    async def second(*a, **kw):
        return _turn(100_400)

    monkeypatch.setattr(c, "_stream_with_load_retry", first)
    monkeypatch.setattr(c, "_stream_once", second)

    turn = await c._complete_locked([{"role": "user", "content": "x"}], [], None, None, None)

    assert turn.usage["prompt"] == 200_400, "the meter still counts what both calls cost"
    assert turn.usage["prompt_last"] == 100_400, "the context held one prompt, not their sum"


async def test_an_ordinary_turn_reports_the_same_number_twice(monkeypatch):
    monkeypatch.setattr(_cfg, "LOOP_DETECT", True)
    c = _client()

    async def once(*a, **kw):
        return _turn(4_242)

    monkeypatch.setattr(c, "_stream_with_load_retry", once)
    turn = await c._complete_locked([{"role": "user", "content": "x"}], [], None, None, None)

    assert turn.usage["prompt"] == turn.usage["prompt_last"] == 4_242


# ── the run: the bar and the factor read the prompt, not the meter ───────────────────────────────

class _Doubled:
    """A turn whose meter says 2x because it was retried once."""

    def __init__(self, prompt_last: int | None):
        self.prompt_last = prompt_last
        self.est = 0

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        self.est = _estimate_tokens(messages)      # exactly what run_agent will call `raw`
        # None: the provider counted exactly what we estimated — a true factor of 1.0, whatever
        # size the persona is. (A fixed 1,400 was ≈0.55 of the old 2,550-token persona, and read
        # as a factor of 2.5 once the persona shrank.)
        last = self.est if self.prompt_last is None else self.prompt_last
        return AssistantTurn(content="done", tool_calls=[], usage={
            "prompt": last * 2, "completion": 5, "prompt_last": last})


async def test_the_context_bar_shows_the_prompt_not_the_meter():
    events: list = []
    llm = _Doubled(1_400)

    await run_agent("t", llm, ToolRegistry([]), events.append, max_steps=1,
                    context_limit=150_000, model="m")

    used = [e for e in events if getattr(e, "type", None) == "context_usage"]
    assert used[-1].used == 1_400, "the bar must show the prompt the model was given"
    metered = [e for e in events if getattr(e, "type", None) == "token_usage"]
    assert metered[-1].prompt == 2_800, "the meter is untouched — both calls were paid for"


async def test_the_factor_is_learned_from_the_prompt_not_the_meter():
    learned: list = []

    async def persist(model, factor):
        learned.append(factor)

    llm = _Doubled(None)
    await run_agent("t", llm, ToolRegistry([]), lambda e: None, max_steps=1,
                    context_limit=150_000, model="learned-from-prompt", persist_calib=persist)

    expected = 1.0                               # the provider counted what we estimated
    assert learned == [pytest.approx(expected)]
    assert learned[0] < 2.0, "the summed meter would have taught it roughly double"


# ── an image costs what its pixels cost, not a flat 256 ──────────────────────────────────────────

def _png_data_url(w: int, h: int) -> str:
    """A data URL whose PNG header declares w x h. Only the header is read, so the pixel data
    below it can be anything — the estimator never decodes the image."""
    import base64 as _b64, struct
    ihdr = (b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR"
            + struct.pack(">II", w, h) + b"\x08\x06\x00\x00\x00")
    return "data:image/png;base64," + _b64.b64encode(ihdr + b"\x00" * 4000).decode()


def _image_tokens(url: str) -> int:
    text = {"type": "text", "text": ""}
    img = {"type": "image_url", "image_url": {"url": url}}
    return _estimate_tokens([{"role": "user", "content": [text, img]}])


def test_a_screenshot_is_charged_by_its_pixels():
    """Measured against the local server (Qwen3-VL): 768x432 -> 338 tokens, 1152x648 -> 722,
    1280x720 -> 882, 1920x1080 -> 2042. That is ~1 token per 1024 pixels, and a flat 256 undercounts
    the frames Glyph actually sends by 3-8x — enough on its own to teach a wrong calibration factor."""
    for w, h, measured in [(768, 432, 338), (1152, 648, 722), (1280, 720, 882), (1920, 1080, 2042)]:
        est = _image_tokens(_png_data_url(w, h))
        assert abs(est - measured) < measured * 0.15, f"{w}x{h}: estimated {est}, server said {measured}"


def test_an_unreadable_image_still_costs_something():
    """A JPEG, a truncated header, a URL that is not a data URL at all — charge the old flat rate
    rather than nothing, so an unparsable image can never read as free."""
    for url in ["https://example.invalid/x.png", "data:image/jpeg;base64,/9j/4AAQ", "data:,", ""]:
        assert _image_tokens(url) == 256, url


# ── the factors the old bug already wrote ────────────────────────────────────────────────────────

def test_a_factor_at_the_clamp_is_dropped_on_load():
    """A saved 4.0 is the fingerprint of the summing bug: a real char/4 ratio never reaches it (the
    densest content measured on this server was 1.79). Keeping one would size the first turn of the
    next run against a 4x-inflated estimate and compact away context the model needed. Dropping it
    costs one call — the next answer re-learns the factor from ground truth."""
    from glyph.agent.loop import _CTX_CALIB, load_ctx_calib
    orig = dict(_CTX_CALIB)
    try:
        _CTX_CALIB.clear()
        load_ctx_calib({"poisoned": 4.0, "healthy": 1.3, "also-poisoned": 4.5})
        assert _CTX_CALIB == {"healthy": 1.3}
        assert context_calibration("poisoned") == 1.0     # back to the neutral default
    finally:
        _CTX_CALIB.clear()
        _CTX_CALIB.update(orig)
