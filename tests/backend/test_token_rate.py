"""How fast a model WRITES, per model server — and only when that was measured.

`gen_ms` runs from owning a server slot to the end of the call, so it includes the model READING
the prompt (prefill) before it writes a single token. With 20-60k-token prompts that dominates:
completion_tokens / gen_ms reads as a slow model when it is a long prompt. So the call notes when
its first streamed token (answer OR reasoning) arrives — `ttft_ms`, from owning the slot — and the
writing speed is completion_tokens over the time AFTER that.

A speed is a measurement or nothing: a call that saw no token, whose server reported no
completion_tokens (Glyph's own chars/4 estimate is not a measurement), that arrived in one piece,
that was retried (two prompts read inside one window), or whose writing was too short to time
(fewer than 8 tokens, or under 250 ms) gives no sample at all. The first token is the END of the
read, so the speed counts the tokens written after it: (completion - 1) / writing time.

Every clock here is a fake (`llm._now`): the claims are arithmetic on timestamps, and a sleeping
test would measure the machine running the suite.
"""
from __future__ import annotations

import pytest

import glyph.agent.llm as _llm
from glyph import model_servers as ms
from glyph.agent.llm import OllamaClient


# ---- a streaming server on a fake clock -------------------------------------------------------

class _Delta:
    def __init__(self, content=None, reasoning_content=None, tool_calls=None):
        self.content = content
        self.reasoning_content = reasoning_content
        self.tool_calls = tool_calls
        self.model_extra = {}


class _Choice:
    def __init__(self, delta, finish_reason=None):
        self.delta = delta
        self.finish_reason = finish_reason


class _Chunk:
    def __init__(self, delta=None, finish_reason=None, usage=None):
        self.choices = [_Choice(delta, finish_reason)] if delta is not None else []
        self.usage = usage


class _Usage:
    def __init__(self, prompt_tokens, completion_tokens):
        self.prompt_tokens = prompt_tokens
        self.completion_tokens = completion_tokens


class _Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def clock(monkeypatch):
    c = _Clock()
    monkeypatch.setattr(_llm, "_now", c)
    monkeypatch.setattr(ms, "_limiters", {})
    monkeypatch.setattr(ms, "default_server",
                        lambda: ms.ModelServer("primary", "Primary", "", "", 1))
    return c


def _server(client: OllamaClient, clock: _Clock, steps):
    """`steps` is a list of (seconds to advance before it, chunk). The server's own work — reading
    the prompt, writing each token — is the clock moving between chunks."""
    async def _stream():
        for dt, chunk in steps:
            clock.t += dt
            yield chunk

    async def create(**kw):
        return _stream()
    client._client.chat.completions.create = create


def _client() -> OllamaClient:
    return OllamaClient("glm-flash", base_url="http://127.0.0.1:1/v1", api_key="k")


def _answer(prefill: float, n: int, per: float, completion: int | None, first="content"):
    """Prefill for `prefill` s, then `n` deltas `per` s apart, then (maybe) the usage chunk."""
    steps = []
    for i in range(n):
        d = _Delta(content="tok ") if (first == "content" or i) else _Delta(reasoning_content="hm ")
        steps.append((prefill if i == 0 else per, _Chunk(d)))
    steps.append((0.0, _Chunk(_Delta(), finish_reason="stop")))
    if completion is not None:
        steps.append((0.0, _Chunk(usage=_Usage(30_000, completion))))
    return steps


MSGS = [{"role": "user", "content": "hi"}]


# ---- the call: time to first token, and the writing speed after it ------------------------------

async def test_the_prompt_read_is_not_counted_as_writing(clock):
    c = _client()
    # 2.0 s reading a long prompt, then 5 deltas 0.125 s apart: the last lands 2.5 s in.
    _server(c, clock, _answer(prefill=2.0, n=5, per=0.125, completion=40))
    turn = await c.complete(MSGS, [])
    assert turn.usage["ttft_ms"] == 2000
    assert turn.usage["gen_ms"] == 2500
    # 39 tokens after the first over the 0.5 s of writing = 78 tok/s. Over the whole 2.5 s it
    # would read 16.
    sp = _llm.llm_speed()["primary"]
    assert sp["tok_s"] == 78.0
    assert sp["ttft_ms"] == 2000
    assert sp["model"] == "glm-flash" and sp["samples"] == 1


async def test_a_reasoning_token_is_a_first_token(clock):
    c = _client()
    _server(c, clock, _answer(prefill=1.5, n=4, per=0.25, completion=30, first="reasoning"))
    turn = await c.complete(MSGS, [])
    assert turn.usage["ttft_ms"] == 1500
    assert _llm.llm_speed()["primary"]["tok_s"] == 38.7       # 29 tokens / 0.75 s


async def test_no_reported_completion_tokens_is_no_sample(clock):
    """The server sent no usage, so `completion` is Glyph's chars/4 guess: not a speed."""
    c = _client()
    _server(c, clock, _answer(prefill=1.0, n=5, per=0.1, completion=None))
    turn = await c.complete(MSGS, [])
    assert turn.usage.get("estimated") is True
    assert turn.usage["ttft_ms"] == 1000, "the first token was still seen, and is still true"
    assert _llm.llm_speed() == {}


async def test_zero_reported_completion_tokens_is_no_sample(clock):
    c = _client()
    _server(c, clock, _answer(prefill=1.0, n=3, per=0.1, completion=0))
    await c.complete(MSGS, [])
    assert _llm.llm_speed() == {}


async def test_a_call_that_saw_no_token_has_no_ttft_and_no_sample(clock):
    c = _client()
    # Only a tool call, delivered whole, then usage: there was never a content or reasoning token.
    class _Fn:
        name, arguments = "shell", "{}"

    class _TC:
        index, id, function = 0, "c1", _Fn()
    _server(c, clock, [(3.0, _Chunk(_Delta(tool_calls=[_TC()]))),
                       (0.0, _Chunk(_Delta(), finish_reason="tool_calls")),
                       (0.0, _Chunk(usage=_Usage(100, 12)))])
    turn = await c.complete(MSGS, [])
    assert "ttft_ms" not in turn.usage
    assert _llm.llm_speed() == {}


async def test_an_answer_that_arrived_in_one_piece_is_no_sample(clock):
    """One delta has no writing interval to divide by — it would read as thousands of tok/s."""
    c = _client()
    _server(c, clock, _answer(prefill=2.0, n=1, per=0.0, completion=200))
    turn = await c.complete(MSGS, [])
    assert turn.usage["ttft_ms"] == 2000
    assert _llm.llm_speed() == {}


async def test_a_retried_turn_is_no_sample(clock, monkeypatch):
    """A loop retry reads a second prompt inside the same window, and the first attempt's tokens
    are an estimate: completion / (gen - ttft) would describe neither attempt."""
    async def looped(self, *a, **k):
        clock.t += 1.0
        first = _llm._now()
        clock.t += 1.0
        return {"content": "x x x", "reasoning": "", "tool_calls": [], "finish_reason": "",
                "usage": {"prompt": 10, "completion": 50, "prompt_last": 10}, "looped": True, "first_token_at": first, "token_deltas": 9}

    async def retry(self, *a, **k):
        clock.t += 2.0
        first = _llm._now()
        clock.t += 1.0
        return {"content": "ok", "reasoning": "", "tool_calls": [], "finish_reason": "stop",
                "usage": {"prompt": 10, "completion": 20, "prompt_last": 10}, "looped": False, "first_token_at": first, "token_deltas": 5}

    monkeypatch.setattr(OllamaClient, "_stream_with_load_retry", looped)
    monkeypatch.setattr(OllamaClient, "_stream_once", retry)
    turn = await _client().complete(MSGS, [])
    assert turn.usage["ttft_ms"] == 1000, "the call's first token is the first attempt's"
    assert _llm.llm_speed() == {}


def test_the_speed_formula():
    # 99 tokens after the first, over 2 s of writing
    assert _llm.writing_speed({"completion": 100, "gen_ms": 3000, "ttft_ms": 1000}) == 49.5
    assert _llm.writing_speed({"completion": 100, "gen_ms": 3000}) is None
    assert _llm.writing_speed({"completion": 100, "gen_ms": 1000, "ttft_ms": 1000}) is None
    assert _llm.writing_speed({"completion": 0, "gen_ms": 3000, "ttft_ms": 1000}) is None
    assert _llm.writing_speed({"completion": 100, "gen_ms": 3000, "ttft_ms": 1000,
                               "estimated": True}) is None


def test_a_one_millisecond_window_is_no_speed():
    """gen_ms is truncated and ttft_ms rounded, so a burst can leave a 1 ms window: 50 000 tok/s."""
    assert _llm.writing_speed({"completion": 50, "gen_ms": 2001, "ttft_ms": 2000}) is None


def test_a_few_tokens_in_a_few_milliseconds_is_no_speed():
    assert _llm.writing_speed({"completion": 3, "gen_ms": 1020, "ttft_ms": 1000}) is None


def test_the_floors_are_eight_tokens_and_a_quarter_second():
    assert _llm.writing_speed({"completion": 7, "gen_ms": 2000, "ttft_ms": 1000}) is None
    assert _llm.writing_speed({"completion": 8, "gen_ms": 2000, "ttft_ms": 1000}) == 7.0
    assert _llm.writing_speed({"completion": 500, "gen_ms": 1249, "ttft_ms": 1000}) is None
    assert _llm.writing_speed({"completion": 501, "gen_ms": 1250, "ttft_ms": 1000}) == 2000.0


async def test_a_short_burst_through_a_real_call_is_no_sample(clock):
    c = _client()
    _server(c, clock, _answer(prefill=2.0, n=3, per=0.005, completion=3))
    turn = await c.complete(MSGS, [])
    assert turn.usage["ttft_ms"] == 2000
    assert _llm.llm_speed() == {}


async def test_overlapping_calls_on_one_server_each_measure_their_own(monkeypatch):
    """Two calls share a parallel=2 server and one clock; each gets its own ttft and sample."""
    import asyncio
    clock = _Clock()
    monkeypatch.setattr(_llm, "_now", clock)
    monkeypatch.setattr(ms, "_limiters", {})
    duo = ms.ModelServer("duo", "Duo", "", "", 2)

    def scripted(client):
        q: asyncio.Queue = asyncio.Queue()

        async def _stream():
            while (item := await q.get()) is not None:
                yield item

        async def create(**kw):
            return _stream()
        client._client.chat.completions.create = create
        return q

    a = OllamaClient("m", base_url="http://127.0.0.1:1/v1", api_key="k", server=duo)
    b = OllamaClient("m", base_url="http://127.0.0.1:1/v1", api_key="k", server=duo)
    qa, qb = scripted(a), scripted(b)
    ta = asyncio.create_task(a.complete(MSGS, []))
    tb = asyncio.create_task(b.complete(MSGS, []))
    async with asyncio.timeout(2):
        while sum(c["state"] == "running" for c in _llm._llm_calls.values()) < 2:
            await asyncio.sleep(0)

    async def at(t, q, *items):
        clock.t = t
        for it in items:
            await q.put(it)
        for _ in range(20):          # let that call take it (and finish, after the last item)
            await asyncio.sleep(0)

    await at(1001.0, qa, _Chunk(_Delta(content="a")))
    await at(1001.25, qb, _Chunk(_Delta(content="b")))
    await at(1001.5, qa, _Chunk(_Delta(content="a")))
    await at(1002.0, qa, _Chunk(usage=_Usage(10, 21)), None)
    await at(1002.25, qb, _Chunk(_Delta(content="b")))
    await at(1003.25, qb, _Chunk(usage=_Usage(10, 81)), None)
    turn_a, turn_b = await asyncio.gather(ta, tb)

    assert (turn_a.usage["ttft_ms"], turn_a.usage["gen_ms"]) == (1000, 2000)   # 20 tok / 1 s
    assert (turn_b.usage["ttft_ms"], turn_b.usage["gen_ms"]) == (1250, 3250)   # 80 tok / 2 s
    sp = _llm.llm_speed()["duo"]
    assert (sp["tok_s"], sp["ttft_ms"], sp["samples"]) == (30.0, 1125, 2)
    # both ran beside each other, though b ended alone: each counts the most that ran at once
    assert sp["streams"] == 2
    # the server's total: 20 + 80 tokens over the 2.25 s it was writing (1001 → 1003.25)
    assert sp["total_tok_s"] == 44.4


# ---- the rolling window per server --------------------------------------------------------------

def test_the_window_keeps_the_last_five_calls():
    for s in (10, 10, 20, 30, 40, 50, 60):
        _llm.record_speed("a", "m", float(s), 1000)
    sp = _llm.llm_speed()["a"]
    assert sp["samples"] == 5
    assert sp["tok_s"] == 40.0                              # mean of 20..60


def test_the_window_rounds_to_one_decimal_and_averages_ttft():
    _llm.record_speed("a", "m", 10.0, 1000)
    _llm.record_speed("a", "m", 10.0, 2000)
    _llm.record_speed("a", "m", 11.0, 4000)
    sp = _llm.llm_speed()["a"]
    assert sp["tok_s"] == 10.3
    assert sp["ttft_ms"] == 2333


def test_servers_keep_their_own_windows():
    _llm.record_speed("a", "m1", 30.0, 500)
    _llm.record_speed("b", "m2", 90.0, 100)
    sp = _llm.llm_speed()
    assert (sp["a"]["tok_s"], sp["a"]["model"]) == (30.0, "m1")
    assert (sp["b"]["tok_s"], sp["b"]["model"]) == (90.0, "m2")


def test_each_model_on_a_server_keeps_its_own_window():
    """A mean over two models describes neither, yet would be shown beside one's name. So a server
    shows the window of the model that made its LATEST sample — and switching roles on one server
    back and forth does not wipe the other model's calls."""
    _llm.record_speed("a", "small", 120.0, 100)
    _llm.record_speed("a", "big", 20.0, 3000)
    _llm.record_speed("a", "small", 100.0, 300)
    sp = _llm.llm_speed()["a"]
    assert (sp["tok_s"], sp["ttft_ms"], sp["model"], sp["samples"]) == (110.0, 200, "small", 2)
    _llm.record_speed("a", "big", 30.0, 5000)
    sp = _llm.llm_speed()["a"]
    assert (sp["tok_s"], sp["ttft_ms"], sp["model"], sp["samples"]) == (25.0, 4000, "big", 2)


def test_the_speed_says_when_it_was_last_measured(monkeypatch):
    """`at` (epoch seconds) is the latest sample's time, so a stale number can be seen as stale."""
    monkeypatch.setattr(_llm, "_wall", lambda: 1_700_000_000.0)
    _llm.record_speed("a", "m", 10.0, 100)
    monkeypatch.setattr(_llm, "_wall", lambda: 1_700_000_090.0)
    _llm.record_speed("a", "m", 20.0, 100)
    assert _llm.llm_speed()["a"]["at"] == 1_700_000_090.0


async def test_a_finished_call_pushes_the_speed_with_the_queue(clock):
    """The web's top bar is fed by the `llm_queue` push; the speed rides on it so it is live."""
    sent: list[dict] = []
    _llm.set_llm_broadcast(sent.append)
    try:
        c = _client()
        _server(c, clock, _answer(prefill=1.0, n=3, per=0.5, completion=25))
        await c.complete(MSGS, [])
    finally:
        _llm.set_llm_broadcast(None)
    assert sent[-1]["type"] == "llm_queue" and sent[-1]["calls"] == []
    assert sent[-1]["speed"]["primary"]["tok_s"] == 24.0     # 24 tokens after the first / 1.0 s


async def test_the_llm_queue_route_carries_the_speed():
    from glyph import server
    _llm.record_speed("primary", "m", 12.5, 800)
    out = await server.llm_queue()
    assert out["speed"]["primary"]["tok_s"] == 12.5


# ---- per stream vs. the server's total (9/10: "15 tok/s" with four streams was per stream) --------

def test_the_per_stream_mean_only_mixes_calls_made_at_the_same_load():
    """A call that ran alone writes faster than one of four sharing the server; a mean over both
    describes neither. The window shown is the latest load's."""
    _llm.record_speed("a", "m", 60.0, 500, streams=1)
    _llm.record_speed("a", "m", 58.0, 500, streams=1)
    for s in (16.0, 17.0, 18.0):
        _llm.record_speed("a", "m", s, 5000, streams=4)
    sp = _llm.llm_speed()["a"]
    assert (sp["tok_s"], sp["streams"], sp["samples"]) == (17.0, 4, 3)


def test_the_total_is_every_stream_s_tokens_over_the_time_the_server_was_writing(monkeypatch):
    t = {"now": 1010.0}
    monkeypatch.setattr(_llm, "_now", lambda: t["now"])
    for _ in range(4):                                   # four streams writing side by side
        _llm.record_write("a", start=1000.0, end=1010.0, tokens=170)
    assert _llm.llm_speed_total("a") == 68.0             # 4 × 170 / 10 s


def test_an_idle_gap_is_not_counted_as_writing_time(monkeypatch):
    t = {"now": 1040.0}
    monkeypatch.setattr(_llm, "_now", lambda: t["now"])
    _llm.record_write("a", start=1000.0, end=1010.0, tokens=100)
    _llm.record_write("a", start=1030.0, end=1040.0, tokens=100)
    assert _llm.llm_speed_total("a") == 10.0             # 200 tokens / 20 s writing, not / 40 s


def test_only_the_last_minute_counts_and_a_straddling_call_counts_its_share(monkeypatch):
    t = {"now": 1100.0}
    monkeypatch.setattr(_llm, "_now", lambda: t["now"])
    _llm.record_write("a", start=900.0, end=950.0, tokens=5000)     # long gone
    _llm.record_write("a", start=1030.0, end=1050.0, tokens=200)    # half inside [1040, 1100]
    assert _llm.llm_speed_total("a") == 10.0             # 100 tokens over 10 s
    t["now"] = 1200.0
    assert _llm.llm_speed_total("a") is None             # nothing written in the last minute


def test_the_speed_says_its_total_beside_its_per_stream_figure(monkeypatch):
    t = {"now": 1010.0}
    monkeypatch.setattr(_llm, "_now", lambda: t["now"])
    _llm.record_speed("a", "m", 17.0, 5000, streams=4)
    _llm.record_write("a", start=1000.0, end=1010.0, tokens=680)
    sp = _llm.llm_speed()["a"]
    assert (sp["tok_s"], sp["streams"], sp["total_tok_s"]) == (17.0, 4, 68.0)


async def test_live_combined_speed_sums_all_active_streams_while_in_flight(monkeypatch):
    """While 4 streams are actively writing at 20 tok/s each, the top bar must show ~80 tok/s
    immediately (not wait for all 4 to finish, and never drop to 20 tok/s when the first finishes)."""
    import asyncio
    clock = _Clock()
    monkeypatch.setattr(_llm, "_now", clock)
    monkeypatch.setattr(ms, "_limiters", {})
    quad = ms.ModelServer("quad", "Quad", "", "", 4)
    sent: list[dict] = []
    _llm.set_llm_broadcast(sent.append)

    def scripted(client):
        q: asyncio.Queue = asyncio.Queue()

        async def _stream():
            while (item := await q.get()) is not None:
                yield item

        async def create(**kw):
            return _stream()
        client._client.chat.completions.create = create
        return q

    clients = [OllamaClient("Qwen4", base_url="http://127.0.0.1:1/v1", api_key="k", server=quad) for _ in range(4)]
    qs = [scripted(c) for c in clients]
    tasks = [asyncio.create_task(c.complete(MSGS, [])) for c in clients]
    try:
        async with asyncio.timeout(2):
            while sum(c["state"] == "running" for c in _llm._llm_calls.values()) < 4:
                await asyncio.sleep(0)

        # First token on all 4 streams at t=1000.0, then 26 deltas over 1.3 s (20 tok/s each).
        clock.t = 1000.0
        for q in qs:
            await q.put(_Chunk(_Delta(content="a")))
        for _ in range(20):
            await asyncio.sleep(0)
        for step in range(1, 27):
            clock.t = 1000.0 + step * 0.05
            for q in qs:
                await q.put(_Chunk(_Delta(content="x")))
            for _ in range(10):
                await asyncio.sleep(0)

        sp = _llm.llm_speed()["quad"]
        assert sp["live"] is True
        assert sp["streams"] == 4
        assert sp["total_tok_s"] == 80.0
        assert sp["tok_s"] == 20.0
        assert any(
            e.get("speed", {}).get("quad", {}).get("live")
            and (e["speed"]["quad"].get("total_tok_s") or 0) >= 68.0
            for e in sent
        )

        # Stream 0 finishes while streams 1..3 keep writing — must stay at combined 60 tok/s, not 20!
        clock.t = 1001.3
        await qs[0].put(_Chunk(_Delta(), finish_reason="stop"))
        await qs[0].put(_Chunk(usage=_Usage(10, 27)))
        await qs[0].put(None)
        await tasks[0]

        sp_mid = _llm.llm_speed()["quad"]
        assert sp_mid["live"] is True
        assert sp_mid["streams"] == 3
        assert sp_mid["total_tok_s"] == 60.0

        # Finish remaining 3 streams.
        for i in (1, 2, 3):
            await qs[i].put(_Chunk(_Delta(), finish_reason="stop"))
            await qs[i].put(_Chunk(usage=_Usage(10, 27)))
            await qs[i].put(None)
        await asyncio.gather(*tasks[1:])

        sp_done = _llm.llm_speed()["quad"]
        assert sp_done.get("live") is not True
        assert sp_done["total_tok_s"] == 80.0
    finally:
        _llm.set_llm_broadcast(None)
        for q in qs:
            await q.put(None)
        await asyncio.gather(*tasks, return_exceptions=True)


async def test_live_speed_handles_multi_token_mtp_chunks_and_calibrates(monkeypatch):
    """Models with MTP / batched SSE deltas (e.g. ~8 chars = ~2 tokens per chunk, like DeepSeek)
    must not be undercounted by 2x while streaming — both before and after calibration."""
    import asyncio
    clock = _Clock()
    monkeypatch.setattr(_llm, "_now", clock)
    monkeypatch.setattr(ms, "_limiters", {})
    srv = ms.ModelServer("mtp", "MTP", "", "", 4)

    def scripted(client):
        q: asyncio.Queue = asyncio.Queue()

        async def _stream():
            while (item := await q.get()) is not None:
                yield item

        async def create(**kw):
            return _stream()
        client._client.chat.completions.create = create
        return q

    # 3 concurrent streams each emitting 10 chunks/sec of 8 chars (~2 tokens/chunk = 20 tok/s/stream → 60 tok/s total).
    clients = [OllamaClient("DeepSeek-MTP", base_url="http://127.0.0.1:1/v1", api_key="k", server=srv) for _ in range(3)]
    qs = [scripted(c) for c in clients]
    tasks = [asyncio.create_task(c.complete(MSGS, [])) for c in clients]
    try:
        async with asyncio.timeout(2):
            while sum(c["state"] == "running" for c in _llm._llm_calls.values()) < 3:
                await asyncio.sleep(0)

        clock.t = 2000.0
        for q in qs:
            await q.put(_Chunk(_Delta(content="start...")))
        for _ in range(20):
            await asyncio.sleep(0)
        for step in range(1, 16):  # 15 chunks over 1.5s = 10 chunks/s * 8 chars = 20 tok/s per stream
            clock.t = 2000.0 + step * 0.1
            for q in qs:
                await q.put(_Chunk(_Delta(content=" two tok")))  # 8 chars (<= 12!)
            for _ in range(10):
                await asyncio.sleep(0)

        sp = _llm.llm_speed()["mtp"]
        assert sp["live"] is True
        assert sp["streams"] == 3
        assert sp["total_tok_s"] == 60.0   # NOT 30.0!
        assert sp["tok_s"] == 20.0

        # Finish stream 0 with real server usage: 31 completion tokens (30 post-first tokens across 120 chars -> 4.0 cpt).
        # Then check calibration works even for a denser tokenizer (e.g. 3.0 chars/token).
        clock.t = 2001.5
        await qs[0].put(_Chunk(_Delta(), finish_reason="stop"))
        await qs[0].put(_Chunk(usage=_Usage(100, 41)))  # 40 written tokens across 120 chars -> 3.0 chars/token
        await qs[0].put(None)
        await tasks[0]

        # Remaining 2 streams now use calibrated 3.0 chars/tok: 120 chars / 3.0 = 40 tok / 1.5s = 26.7 tok/s each -> ~53.3 total
        sp2 = _llm.llm_speed()["mtp"]
        assert sp2["live"] is True
        assert sp2["streams"] == 2
        assert sp2["total_tok_s"] == 53.3

        for i in (1, 2):
            await qs[i].put(_Chunk(_Delta(), finish_reason="stop"))
            await qs[i].put(_Chunk(usage=_Usage(100, 41)))
            await qs[i].put(None)
        await asyncio.gather(*tasks[1:])
    finally:
        for q in qs:
            await q.put(None)
        await asyncio.gather(*tasks, return_exceptions=True)
