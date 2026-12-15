"""The reasoning loop-detector runs on a stride, not on every delta.

Why this file exists: until Ollama's `reasoning` field was read (commit 72eb9d6) the reasoning
branch of _stream_once was dead on Ollama, so its per-delta _looping() call cost nothing. Once it
went live it became real work on every token. Measured: a 40 000-char `high` chain arrives as
~10 000 deltas of ~4 chars, and _looping costs ~0.37 ms a call — 3.7 s of synchronous work blocking
the event loop for ONE turn. Striding at 200 accumulated chars brings that to ~0.07 s.

A stride is only safe if it does not lose detections, so both properties are pinned here:
detection still works, and the scan count is bounded.
"""
import glyph.agent.llm as llm_mod
import pytest

from glyph import config as _cfg
from glyph.agent.llm import OllamaClient


class FakeDelta:
    def __init__(self, reasoning_content=None, content=None):
        self.content = content
        self.reasoning_content = reasoning_content
        self.tool_calls = None
        self.model_extra = None


class FakeChoice:
    def __init__(self, delta):
        self.delta = delta
        self.finish_reason = None


class FakeChunk:
    def __init__(self, delta):
        self.choices = [FakeChoice(delta)]
        self.usage = None


class FakeStream:
    def __init__(self, chunks):
        self.chunks = chunks
        self.i = 0

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self.i >= len(self.chunks):
            raise StopAsyncIteration
        self.i += 1
        return self.chunks[self.i - 1]

    async def close(self):
        pass


def _client(chunks) -> OllamaClient:
    c = OllamaClient("m")
    stream = FakeStream(chunks)

    async def create(**_):
        return stream

    c._client.chat.completions.create = create
    return c


def _reasoning_deltas(text: str, size: int):
    return [FakeChunk(FakeDelta(reasoning_content=text[i:i + size]))
            for i in range(0, len(text), size)]


_WORDS = ("the model weighs whether balancing three against three narrows candidates enough to "
          "identify which ball differs and in what direction so enumerate twelve cases carefully "
          "before committing to any single weighing plan or discarding a promising branch").split()


def _prose(n_chars: int, seed: int = 7) -> str:
    """Realistic, genuinely non-repeating deliberation. Shuffled word order matters: a template
    like f'step {i} does X' repeats an 8-word phrase every line and trips _phrase_looping, which
    would make the test measure the detector firing rather than the stride."""
    import random
    rnd = random.Random(seed)
    out: list[str] = []
    total = 0
    while total < n_chars:
        w = rnd.choice(_WORDS)
        out.append(w)
        total += len(w) + 1
    return " ".join(out)[:n_chars]


@pytest.fixture(autouse=True)
def _loop_detect_on(monkeypatch):
    monkeypatch.setattr(_cfg, "LOOP_DETECT", True)


@pytest.fixture
def scans(monkeypatch):
    """Count how many times _looping actually runs, on either channel."""
    calls = {"n": 0}
    real = llm_mod._looping

    def counting(text, **kw):
        calls["n"] += 1
        return real(text, **kw)

    monkeypatch.setattr(llm_mod, "_looping", counting)
    return calls


# ---- the detection still works -----------------------------------------------------------------

async def test_a_looping_reasoning_chain_is_still_flagged():
    """A model stuck repeating a block inside its chain-of-thought is caught, exactly as before."""
    block = "I should check the balance again and then reconsider the odd ball. "  # 66 chars
    chunks = _reasoning_deltas(block * 40, 4)                                      # ~2 600 chars
    r = await _client(chunks)._stream_once([{"role": "user", "content": "hi"}], [],
                                           None, None, None, {})
    assert r["looped"] is True


async def test_a_loop_in_a_short_burst_is_caught_by_the_end_of_stream_sweep():
    """A chain that ends before the next stride boundary must still be judged — the sweep after the
    stream is what makes striding lossless rather than merely cheaper."""
    block = "x" * 45
    text = block * 5                     # 225 chars: detectable, but only 25 past one stride
    chunks = _reasoning_deltas(text, 4)
    r = await _client(chunks)._stream_once([{"role": "user", "content": "hi"}], [],
                                           None, None, None, {})
    assert r["looped"] is True


async def test_progressing_reasoning_is_not_flagged():
    """The guard against over-eager detection: long, non-repeating deliberation is fine."""
    chunks = _reasoning_deltas(_prose(20_000), 4)
    r = await _client(chunks)._stream_once([{"role": "user", "content": "hi"}], [],
                                           None, None, None, {})
    assert r["looped"] is False


# ---- and it is now bounded work ---------------------------------------------------------------

async def test_a_40k_reasoning_chain_scans_a_bounded_number_of_times(scans):
    """The actual fix. 10 000 deltas used to mean 10 000 scans (~3.7 s of blocking); the stride
    makes it ~200 (~0.07 s). Asserted with headroom rather than exactly, so the stride constant can
    be tuned without churning the test — but a regression to per-delta scanning fails it loudly."""
    chunks = _reasoning_deltas(_prose(40_000), 4)
    assert len(chunks) == 10_000, "sanity: this is the realistic one-token-per-delta shape"

    r = await _client(chunks)._stream_once([{"role": "user", "content": "hi"}], [],
                                            None, None, None, {})
    assert r["looped"] is False
    assert scans["n"] <= 250, f"expected ~200 strided scans, got {scans['n']} (per-delta regression?)"
    assert scans["n"] >= 100, "sanity: it must still be scanning regularly, not never"


async def test_content_is_still_checked_on_every_delta(scans):
    """Explicitly unchanged: answers are short and streamed to the user, so they keep per-token
    resolution. Only the reasoning channel strides."""
    words = _prose(400).split()[:50]
    chunks = [FakeChunk(FakeDelta(content=w + " ")) for w in words]
    await _client(chunks)._stream_once([{"role": "user", "content": "hi"}], [],
                                        None, None, None, {})
    assert scans["n"] == 50
