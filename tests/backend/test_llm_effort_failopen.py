import pytest

from glyph.agent.llm import OllamaClient


class _Rejects:
    """A server that 400s on reasoning_effort, then succeeds without it."""

    def __init__(self):
        self.calls: list[dict] = []

    async def create(self, **kw):
        self.calls.append(kw)
        if "reasoning_effort" in kw:
            raise Exception("400 invalid_request_error: unknown parameter 'reasoning_effort'")
        return _EmptyStream()


class _EmptyStream:
    def __aiter__(self):
        return self

    async def __anext__(self):
        raise StopAsyncIteration


async def test_a_rejected_effort_is_dropped_and_the_request_is_retried():
    c = OllamaClient("m")
    c.set_effort("high")
    fake = _Rejects()
    c._client.chat.completions.create = fake.create

    await c._stream_once([{"role": "user", "content": "hi"}], [], None, None, None, {})

    assert len(fake.calls) == 2, "should retry once without the field"
    assert "reasoning_effort" in fake.calls[0]
    assert "reasoning_effort" not in fake.calls[1]
    assert c.supports_effort is False, "the provider is remembered as incapable"


async def test_a_rejection_is_remembered_so_later_calls_never_send_it():
    c = OllamaClient("m")
    c.set_effort("high")
    fake = _Rejects()
    c._client.chat.completions.create = fake.create

    await c._stream_once([{"role": "user", "content": "hi"}], [], None, None, None, {})
    fake.calls.clear()
    await c._stream_once([{"role": "user", "content": "again"}], [], None, None, None, {})

    assert len(fake.calls) == 1, "no retry needed the second time"
    assert "reasoning_effort" not in fake.calls[0]


async def test_an_unrelated_error_is_not_swallowed():
    c = OllamaClient("m")
    c.set_effort("high")

    async def boom(**kw):
        raise Exception("500 internal server error")

    c._client.chat.completions.create = boom
    with pytest.raises(Exception, match="500"):
        await c._stream_once([{"role": "user", "content": "hi"}], [], None, None, None, {})
    assert c.supports_effort is True, "an unrelated failure must not disable the feature"


# ---- the lesson has to outlive the client that learned it ------------------------------------
# build_llm() constructs a FRESH OllamaClient for every run. When supports_effort was a plain
# per-instance attribute the rejection was forgotten the moment the run ended, so the next run
# 400-ed again — and, worse, run_agent saw supports_effort True while building the system prompt
# and therefore never appended the /no_think fallback. The flag is now remembered per base_url
# for the process.

async def test_a_rejection_is_remembered_by_the_NEXT_client_for_the_same_server():
    first = OllamaClient("m", base_url="http://server-a/v1")
    first.set_effort("high")
    fake = _Rejects()
    first._client.chat.completions.create = fake.create
    await first._stream_once([{"role": "user", "content": "hi"}], [], None, None, None, {})
    assert first.supports_effort is False

    # a brand-new client, exactly as build_llm makes one for the next run
    second = OllamaClient("m", base_url="http://server-a/v1")
    second.set_effort("high")
    assert second.supports_effort is False, "the next run must not have to relearn the rejection"
    assert second._effort_kwargs() == {}, "and it must not put the field back on the wire"


async def test_a_rejection_by_one_server_does_not_disable_the_field_for_another():
    """Capability is a property of the server, not a global. LM Studio 400-ing must not stop an
    Ollama endpoint from getting the field."""
    lm = OllamaClient("m", base_url="http://lm-studio/v1")
    lm.set_effort("high")
    fake = _Rejects()
    lm._client.chat.completions.create = fake.create
    await lm._stream_once([{"role": "user", "content": "hi"}], [], None, None, None, {})
    assert lm.supports_effort is False

    ollama = OllamaClient("m", base_url="http://ollama/v1")
    ollama.set_effort("high")
    assert ollama.supports_effort is True
    assert ollama._effort_kwargs() == {"reasoning_effort": "high"}


def test_constructing_a_client_does_not_clear_a_learned_rejection():
    """__init__ used to assign supports_effort = True, which would wipe the map on every new
    client and make the whole thing a no-op."""
    a = OllamaClient("m", base_url="http://server-b/v1")
    a.supports_effort = False
    OllamaClient("other-model", base_url="http://server-b/v1")
    assert a.supports_effort is False
