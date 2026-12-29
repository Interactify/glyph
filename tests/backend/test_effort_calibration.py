"""What the person picks must mean what it says on the model actually configured.

Measured 2026-10-15 on GLM-5.3-Flash (vengine on llm-server.local): its chat template reads only `low` and
`high` as reasoning_effort, and treats anything else — `minimal`, `medium`, or no field — as its
max. Sent under their own names, `high` thought less than `medium`, and a deep review asked for at
`high` came back shallow. Glyph now measures each model once (effort_calibration) and sends, for
each level, the wire value that measured that deep.
"""
import asyncio
import hashlib
import json

import pytest

from glyph.agent import effort_calibration as cal
from glyph.agent.llm import OllamaClient


class _Delta:
    def __init__(self, reasoning_content=None, content=None):
        self.content = content
        self.reasoning_content = reasoning_content
        self.tool_calls = None
        self.model_extra = None


class _Choice:
    def __init__(self, delta, finish_reason=None):
        self.delta = delta
        self.finish_reason = finish_reason


class _Chunk:
    def __init__(self, delta, finish_reason=None):
        self.choices = [_Choice(delta, finish_reason)]
        self.usage = None


class _Stream:
    def __init__(self, chunks):
        self.chunks, self.i = chunks, 0

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self.i >= len(self.chunks):
            raise StopAsyncIteration
        self.i += 1
        await asyncio.sleep(0)
        return self.chunks[self.i - 1]

    async def close(self):
        pass


def _glm_thinking(kw: dict) -> int:
    """GLM-5.3's template: off closes <think> empty; low / high are read; anything else is max."""
    if ((kw.get("extra_body") or {}).get("chat_template_kwargs") or {}).get("enable_thinking") is False:
        return 0
    return {"low": 120, "high": 1100}.get(kw.get("reasoning_effort"), 9000)


def _prose(n: int) -> str:
    """n chars of thinking that never repeats — Glyph's loop detector cuts a repeated one short."""
    out, h = [], b"seed"
    while sum(map(len, out)) < n:
        h = hashlib.sha256(h).digest()
        out.append(h.hex() + " ")
    return "".join(out)[:n]


class _GLM:
    """A fake GLM server: records every request, thinks as the template would."""

    def __init__(self, fail: bool = False):
        self.calls: list[dict] = []
        self.fail = fail

    async def create(self, **kw):
        self.calls.append(kw)
        if self.fail:
            raise Exception("503 the model server is down")
        n = _glm_thinking(kw)
        text = _prose(n)
        chunks = [_Chunk(_Delta(reasoning_content=text[i:i + 500])) for i in range(0, n, 500)]
        return _Stream(chunks + [_Chunk(_Delta(content="ok"), finish_reason="stop")])


def _client(fake, model="GLM-5.3-Flash", base_url="http://llm-server.local:8080/v1") -> OllamaClient:
    c = OllamaClient(model, base_url=base_url)
    c._client.chat.completions.create = fake.create
    return c


def _probes(fake) -> list[dict]:
    return [k for k in fake.calls if k["messages"][-1]["content"] == cal.PROMPT]


# ---- the measurement ---------------------------------------------------------------------------

async def test_a_measurement_sends_each_wire_value_as_a_run_would():
    fake = _GLM()
    result = await cal.measure(_client(fake))

    sent = [k.get("reasoning_effort", "") for k in _probes(fake)]
    for wire in ("low", "minimal", "medium", "high", ""):
        assert sent.count(wire) == cal.SAMPLES, f"{wire!r} measured {cal.SAMPLES} times"
    offs = [k for k in _probes(fake)
            if (k.get("extra_body") or {}).get("chat_template_kwargs") == {"enable_thinking": False}]
    assert len(offs) == cal.SAMPLES, "off is measured the way a run sends it: none + the template switch"
    assert result["wire"] == {"low": "low", "medium": "high", "high": ""}
    assert result["off_thinks"] is False


async def test_a_sample_that_thinks_without_end_is_cut_at_the_cap(monkeypatch):
    monkeypatch.setattr(cal, "CAP_CHARS", 2000)
    fake = _GLM()
    result = await cal.measure(_client(fake))
    for n in result["samples"][""]:          # the template's max: 9000 chars uncapped
        assert 2000 <= n <= 2000 + 500, "stopped at the cap, one delta past it at most"


async def test_a_measurement_is_stored_and_read_back_per_server_and_model():
    await cal.measure_and_store(_client(_GLM()))

    assert cal.levels_for("http://llm-server.local:8080/v1", "GLM-5.3-Flash") == \
        {"low": "low", "medium": "high", "high": ""}
    assert cal.levels_for("http://llm-server.local:8080/v1/", "GLM-5.3-Flash"), "a trailing slash is the same server"
    assert cal.levels_for("http://llm-server.local:8080/v1", "qwen3.8") is None
    assert cal.levels_for("http://other:8080/v1", "GLM-5.3-Flash") is None
    saved = json.loads(open(cal.path()).read())
    assert list(saved) == ["http://llm-server.local:8080/v1|GLM-5.3-Flash"]


# ---- what a run sends --------------------------------------------------------------------------

async def test_a_measured_model_is_sent_the_wire_value_that_measured_that_deep():
    await cal.measure_and_store(_client(_GLM()))
    c = _client(_GLM())

    c.set_effort("high")
    assert "reasoning_effort" not in c._effort_kwargs(), "GLM thinks most with the field left out"
    c.set_effort("medium")
    assert c._effort_kwargs()["reasoning_effort"] == "high"
    c.set_effort("low")
    assert c._effort_kwargs()["reasoning_effort"] == "low"
    c.set_effort("off")
    kw = c._effort_kwargs()
    assert kw["reasoning_effort"] == "none"
    assert kw["extra_body"] == {"chat_template_kwargs": {"enable_thinking": False}}


async def test_an_unmeasured_model_is_sent_the_level_s_own_name():
    c = _client(_GLM())
    c.set_effort("medium")
    assert c._effort_kwargs()["reasoning_effort"] == "medium"


async def test_an_unmeasured_model_is_measured_once_in_the_background(monkeypatch):
    monkeypatch.setattr(cal, "AUTO", True)
    fake = _GLM()
    c = _client(fake)
    c.set_effort("high")

    await c._stream_once([{"role": "user", "content": "review this"}], [], None, None, None, {})
    await c._stream_once([{"role": "user", "content": "and this"}], [], None, None, None, {})
    await cal.settled()

    assert len(_probes(fake)) == 6 * cal.SAMPLES, "measured once, not once per call"
    assert cal.levels_for("http://llm-server.local:8080/v1", "GLM-5.3-Flash") == \
        {"low": "low", "medium": "high", "high": ""}
    c.set_effort("high")
    assert "reasoning_effort" not in c._effort_kwargs(), "the next call already sends the measured value"


@pytest.mark.parametrize("level", ["", "off"])
async def test_no_level_or_off_measures_nothing(monkeypatch, level):
    monkeypatch.setattr(cal, "AUTO", True)
    fake = _GLM()
    c = _client(fake)
    c.set_effort(level)
    await c._stream_once([{"role": "user", "content": "hi"}], [], None, None, None, {})
    await cal.settled()
    assert _probes(fake) == []


async def test_a_failed_measurement_stores_nothing_and_is_not_retried(monkeypatch):
    monkeypatch.setattr(cal, "AUTO", True)
    fake = _GLM(fail=True)
    c = _client(fake)
    c.set_effort("high")
    cal.ensure(c)
    await cal.settled()
    tried = len(fake.calls)
    cal.ensure(c)
    await cal.settled()

    assert tried >= 1
    assert len(fake.calls) == tried, "one failure per process is enough; a restart tries again"
    assert cal.levels_for("http://llm-server.local:8080/v1", "GLM-5.3-Flash") is None


# ---- what the dial says ------------------------------------------------------------------------

async def test_the_dial_says_what_each_level_measured():
    await cal.measure_and_store(_client(_GLM()))
    hints = cal.describe("http://llm-server.local:8080/v1", "GLM-5.3-Flash")
    assert hints["off"] == "no thinking"
    assert hints["low"] == "barely thinks"
    assert hints["medium"] == "thinks ~1.1k chars"
    assert hints["high"] == "thinks ~9k chars"


def test_the_dial_says_plainly_when_a_level_does_nothing_different(monkeypatch):
    cal._write({cal.key("http://s/v1", "m"): {
        "wire": {"low": "low", "medium": "high", "high": "high"}, "same_as": {"medium": "high"},
        "chars": {"off": 9000, "low": 100, "medium": 8000, "high": 8000}, "off_thinks": True}})
    hints = cal.describe("http://s/v1", "m")
    assert hints["medium"] == "same as high on this model"
    assert hints["off"] == "has no effect on this model: still thinks ~9k chars"


def test_an_unmeasured_model_has_no_hints():
    assert cal.describe("http://s/v1", "never-measured") == {}


async def test_settings_carry_the_configured_model_s_measured_levels(monkeypatch):
    import glyph.server as srv
    monkeypatch.setitem(srv.LLM_SETTINGS, "base_url", "http://llm-server.local:8080/v1")
    monkeypatch.setitem(srv.LLM_SETTINGS, "model", "GLM-5.3-Flash")
    monkeypatch.setitem(srv.LLM_SETTINGS, "model_servers", [])
    await cal.measure_and_store(_client(_GLM()))

    async def nothing(*a, **k):
        return None, False
    monkeypatch.setattr("glyph.agent.context_detect.probe", nothing)
    got = await srv.get_settings()
    assert got["effort_levels"]["high"] == "thinks ~9k chars"

    monkeypatch.setitem(srv.LLM_SETTINGS, "model", "never-measured")
    assert (await srv.get_settings())["effort_levels"] == {}


def test_a_level_that_measured_almost_no_thinking_says_so_in_words():
    # GLM-5.3-Flash `low`, measured 2026-10-15: 126, 0, 0 chars — "thinks ~0 chars" reads like a bug.
    cal._write({cal.key("http://s/v1", "m"): {
        "wire": {"low": "low", "medium": "high", "high": ""}, "same_as": {},
        "chars": {"off": 0, "low": 0, "medium": 1142, "high": 16001}, "off_thinks": False}})
    assert cal.describe("http://s/v1", "m")["low"] == "barely thinks"


def test_stored_samples_are_recalibrated_on_read():
    # Stale file on disk mapped low -> "" (0 chars) even though raw samples show "low" thinks ~534 chars.
    cal._write({cal.key("http://omlx:8080/v1", "Qwen4-35B-A3B"): {
        "wire": {"low": "", "medium": "minimal", "high": "high"},
        "chars": {"off": 0, "low": 0, "medium": 1820, "high": 16002},
        "same_as": {},
        "off_thinks": False,
        "samples": {
            "off": [0, 0, 0], "": [0, 0, 0], "low": [315, 16003, 534],
            "minimal": [1820, 1532, 1963], "medium": [8851, 11542, 16000], "high": [16002, 10033, 16004],
        },
    }})
    levels = cal.levels_for("http://omlx:8080/v1", "Qwen4-35B-A3B")
    assert levels["low"] == "low"
    assert cal.describe("http://omlx:8080/v1", "Qwen4-35B-A3B")["low"] == "thinks ~534 chars"


def test_pinned_calibration_entry_is_not_overwritten_on_read():
    cal._write({cal.key("http://s/v1", "GLM-5.3-Flash-2.5bpw"): {
        "pinned": True,
        "wire": {"low": "low", "medium": "high", "high": ""},
        "chars": {"off": 0, "low": 269, "medium": 456, "high": 16002},
        "same_as": {},
        "off_thinks": False,
        "samples": {
            "off": [0, 0, 0], "": [16014, 1710, 16002], "low": [269, 509, 192],
            "high": [456, 928, 355], "medium": [14738, 1585, 9366], "minimal": [4696, 16005, 16001],
        },
    }})
    assert cal.levels_for("http://s/v1", "GLM-5.3-Flash-2.5bpw") == {
        "low": "low", "medium": "high", "high": ""
    }
