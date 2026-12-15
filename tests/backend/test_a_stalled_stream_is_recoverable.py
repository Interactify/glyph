"""A model stream that goes silent is bounded, can be stopped, and ends honestly.

On 2026-10-10 a call streamed one reasoning token ("The") and then nothing for minutes while the
router answered /health in 12 ms. Nothing in Glyph bounded a silent stream — the SDK's 600 s read
timeout was the only limit — and Stop was read only when a chunk arrived, so Stop did nothing
either. The person watched an answer stop mid-sentence with no way out.

Now: Stop is read on a short timer while the call waits; no chunk for STREAM_STALL_S after the
first token (STREAM_FIRST_TOKEN_S before it) closes the stream; a stalled call is retried once as a
fresh request and only then ends as an error that says what happened.

The clock is a fake (`llm._now`): a stall is the clock jumping while the stream waits.
"""
from __future__ import annotations

import asyncio

import pytest

import glyph.agent.llm as _llm
from glyph import config as _cfg
from glyph import model_servers as ms
from glyph.agent import events as ev
from glyph.agent.llm import AssistantTurn, ModelStalled, OllamaClient
from glyph.agent.loop import MODEL_FAILED_PREFIX, model_failure_message, run_agent
from glyph.media import gate as _video_gate
from glyph.tools.base import ToolRegistry

from tests.backend.test_token_rate import _Chunk, _Clock, _Delta, _Usage

STALL = 90.0
FIRST = 300.0


@pytest.fixture
def clock(monkeypatch):
    c = _Clock()
    monkeypatch.setattr(_llm, "_now", c)
    monkeypatch.setattr(_llm, "_STREAM_POLL_S", 0.002)
    monkeypatch.setattr(_cfg, "STREAM_STALL_S", STALL)
    monkeypatch.setattr(_cfg, "STREAM_FIRST_TOKEN_S", FIRST)
    monkeypatch.setattr(ms, "_limiters", {})
    monkeypatch.setattr(ms, "default_server",
                        lambda: ms.ModelServer("primary", "Primary", "", "", 1))
    _llm._reset_speed_samples()
    return c


class _Stall:
    """A step that moves the clock `dt` and then waits: forever (`resume=False`), or long enough for
    the call to look at it a few times and then carries on."""
    def __init__(self, dt: float, resume: bool = False):
        self.dt, self.resume = dt, resume


class _Server:
    """Each create() serves the next script. A script is a list of chunks and _Stall steps."""
    def __init__(self, client: OllamaClient, clock: _Clock, *scripts):
        self.clock, self.scripts, self.calls, self.closed = clock, list(scripts), 0, 0
        client._client.chat.completions.create = self.create

    async def create(self, **kw):
        script = self.scripts[self.calls]
        self.calls += 1

        async def _stream():
            try:
                for step in script:
                    if isinstance(step, _Stall):
                        self.clock.t += step.dt
                        if not step.resume:
                            await asyncio.Event().wait()
                        await asyncio.sleep(0.03)       # a dozen polls see the silence
                        continue
                    yield step
            finally:
                self.closed += 1
        return _stream()


def _client() -> OllamaClient:
    return OllamaClient("glm-flash", base_url="http://127.0.0.1:1/v1", api_key="k")


def _tok(text: str, reasoning=False) -> _Chunk:
    return _Chunk(_Delta(reasoning_content=text) if reasoning else _Delta(content=text))


def _answer(*words: str) -> list:
    return [_tok(w) for w in words] + [_Chunk(_Delta(), finish_reason="stop"),
                                       _Chunk(usage=_Usage(100, len(words)))]


MSGS = [{"role": "user", "content": "hi"}]


async def _bounded(aw, seconds=3.0):
    """A hang is a red test, not a hung suite."""
    async with asyncio.timeout(seconds):
        return await aw


# ---- (a) a stall after one token is retried, and the retry's answer is the turn ----------------

async def test_a_stall_after_the_first_token_is_retried_once(clock):
    c = _client()
    srv = _Server(c, clock, [_tok("The", reasoning=True), _Stall(STALL + 1)],
                  _answer("All ", "good ", "here."))
    turn = await _bounded(c.complete(MSGS, []))
    assert srv.calls == 2, "a fresh request after the stall"
    assert srv.closed == 2, "the stalled stream was closed, not left hanging"
    assert turn.content == "All good here."
    assert turn.attempts == 2
    assert _llm.llm_speed() == {}, "a retried call is not a writing-speed sample"


async def test_a_silence_shorter_than_the_bound_is_waited_out(clock):
    c = _client()
    srv = _Server(c, clock, [_tok("The "), _Stall(STALL - 1, resume=True), *_answer("end.")])
    turn = await _bounded(c.complete(MSGS, []))
    assert srv.calls == 1 and turn.content == "The end." and turn.attempts == 1


async def test_before_the_first_token_the_bound_is_looser(clock):
    """Prefill of a big prompt, or a model swap on the router, legitimately takes minutes."""
    c = _client()
    srv = _Server(c, clock, [_Stall(FIRST - 1, resume=True), *_answer("read ", "it.")])
    turn = await _bounded(c.complete(MSGS, []))
    assert srv.calls == 1 and turn.content == "read it."


async def test_no_first_token_within_its_bound_is_a_stall_too(clock):
    c = _client()
    srv = _Server(c, clock, [_Stall(FIRST + 1)], _answer("ok."))
    turn = await _bounded(c.complete(MSGS, []))
    assert srv.calls == 2 and turn.content == "ok." and turn.attempts == 2


# ---- (b) a stall that repeats ends in the honest error ----------------------------------------

async def test_two_stalls_end_in_an_error_that_says_so(clock):
    c = _client()
    srv = _Server(c, clock, [_tok("The"), _Stall(STALL + 1)], [_tok("The"), _Stall(STALL + 1)])
    with pytest.raises(ModelStalled) as caught:
        await _bounded(c.complete(MSGS, []))
    assert srv.calls == 2, "retried once — not more"
    assert srv.closed == 2
    said = model_failure_message(caught.value, c)
    assert said.startswith(MODEL_FAILED_PREFIX)
    assert "stopped responding mid-answer" in said
    assert "90 s" in said and "retr" in said
    assert "done" not in said.lower()


async def test_two_stalls_before_any_token_say_it_never_started(clock):
    c = _client()
    _Server(c, clock, [_Stall(FIRST + 1)], [_Stall(FIRST + 1)])
    with pytest.raises(ModelStalled) as caught:
        await _bounded(c.complete(MSGS, []))
    assert "300 s" in str(caught.value)
    assert "mid-answer" not in str(caught.value)


async def test_the_loop_ends_the_run_with_the_stall_and_does_not_drop_a_screenshot():
    """A stall is not the server refusing the image: no 'screenshot omitted', no third request."""
    class _Stalls:
        calls = 0

        async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
            _Stalls.calls += 1
            raise ModelStalled("it stopped responding mid-answer: nothing for 90 s")

    history = [{"role": "user", "content": [
        {"type": "text", "text": "Screenshot from the tool you just called:"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,iVBORw0KGgo="}}]}]
    events = []
    await run_agent("look", _Stalls(), ToolRegistry([]), events.append, max_steps=2,
                    history=history, context_limit=150_000, verify_before_done=False)
    assert _Stalls.calls == 1
    assert not [e for e in events if isinstance(e, ev.Notice) and "Screenshot" in e.message]
    errors = [e.message for e in events if isinstance(e, ev.RunError)]
    assert errors and "mid-answer" in errors[0]
    assert not [e for e in events if isinstance(e, ev.AssistantMessageComplete) and e.content]


# ---- (c) Stop during a stall returns at once --------------------------------------------------

async def test_stop_during_a_stall_returns_promptly(clock):
    c = _client()
    srv = _Server(c, clock, [_tok("The"), _Stall(0)])
    stopped = []
    turn = await _bounded(c.complete(MSGS, [], on_token=lambda d: stopped.append(d),
                                     should_stop=lambda: bool(stopped)), seconds=1.0)
    assert turn.content == "The"
    assert srv.calls == 1, "a stopped call is not retried"
    assert srv.closed == 1


async def test_the_runs_stop_is_read_during_a_stall_too(clock):
    c = _client()
    _Server(c, clock, [_tok("The"), _Stall(0)])
    seen = []
    token = _video_gate.run_stopped.set(lambda: bool(seen))
    try:
        turn = await _bounded(c.complete(MSGS, [], on_token=seen.append), seconds=1.0)
    finally:
        _video_gate.run_stopped.reset(token)
    assert turn.content == "The"


async def test_stop_while_the_request_is_still_being_sent(clock):
    """Some servers answer the request only once prefill is done: Stop must not wait for that."""
    c = _client()
    hung = asyncio.Event()

    async def create(**kw):
        await hung.wait()
    c._client.chat.completions.create = create
    flag = []
    asyncio.get_running_loop().call_later(0.02, flag.append, 1)
    turn = await _bounded(c.complete(MSGS, [], should_stop=lambda: bool(flag)), seconds=1.0)
    assert isinstance(turn, AssistantTurn) and turn.content == "" and turn.tool_calls == []


async def test_a_cancel_during_a_stall_is_not_swallowed(clock):
    c = _client()
    srv = _Server(c, clock, [_tok("The"), _Stall(0)])
    task = asyncio.ensure_future(c.complete(MSGS, []))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await _bounded(task, seconds=1.0)
    assert srv.closed == 1


def test_the_bounds_are_config_with_env_overrides():
    import os
    import subprocess
    import sys
    env = {**os.environ, "GLYPH_STREAM_STALL_S": "45", "GLYPH_STREAM_FIRST_TOKEN_S": "120"}
    out = subprocess.run([sys.executable, "-c", "import glyph.config as c; "
                          "print(c.STREAM_STALL_S, c.STREAM_FIRST_TOKEN_S)"],
                         env=env, capture_output=True, text=True, timeout=60)
    assert out.stdout.split() == ["45.0", "120.0"], out.stderr
