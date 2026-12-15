"""Effort "off" also asks the chat template for no thinking: some servers (TensorFold's CUDA server) take
reasoning_effort "none" and still think, while `chat_template_kwargs.enable_thinking: false` turns it off.
A server that refuses the field is remembered and asked without it."""

from glyph.agent.llm import OllamaClient


class _Stream:
    def __aiter__(self):
        return self

    async def __anext__(self):
        raise StopAsyncIteration


class _Server:
    def __init__(self, refuse: bool = False):
        self.calls: list[dict] = []
        self.refuse = refuse

    async def create(self, **kw):
        self.calls.append(kw)
        if self.refuse and "chat_template_kwargs" in (kw.get("extra_body") or {}):
            raise Exception("400 invalid_request_error: unknown field 'chat_template_kwargs'")
        return _Stream()


async def _ask(c):
    await c._stream_once([{"role": "user", "content": "hi"}], [], None, None, None, {})


async def test_off_sends_enable_thinking_false_beside_none():
    c = OllamaClient("m", base_url="http://tf-a/v1")
    c.set_effort("off")
    fake = _Server()
    c._client.chat.completions.create = fake.create
    await _ask(c)
    kw = fake.calls[0]
    assert kw["reasoning_effort"] == "none"
    assert kw["extra_body"]["chat_template_kwargs"] == {"enable_thinking": False}


async def test_other_levels_leave_the_template_alone():
    for level in ("low", "high", ""):
        c = OllamaClient("m", base_url="http://tf-b/v1")
        c.set_effort(level)
        fake = _Server()
        c._client.chat.completions.create = fake.create
        await _ask(c)
        assert "chat_template_kwargs" not in (fake.calls[0].get("extra_body") or {}), level


async def test_the_callers_extra_body_keys_survive_beside_it():
    c = OllamaClient("m", base_url="http://tf-c/v1")
    c.set_effort("off")
    fake = _Server()
    c._client.chat.completions.create = fake.create
    await c._stream_once([{"role": "user", "content": "hi"}], [], None, None, None,
                         {"extra_body": {"repetition_penalty": 1.3}})
    assert fake.calls[0]["extra_body"] == {"repetition_penalty": 1.3,
                                           "chat_template_kwargs": {"enable_thinking": False}}


async def test_a_refusal_is_retried_without_it_and_remembered():
    c = OllamaClient("m", base_url="http://tf-d/v1")
    c.set_effort("off")
    fake = _Server(refuse=True)
    c._client.chat.completions.create = fake.create
    await _ask(c)
    assert len(fake.calls) == 2
    assert "chat_template_kwargs" not in (fake.calls[1].get("extra_body") or {})
    assert fake.calls[1]["reasoning_effort"] == "none"
    assert c.supports_effort is True, "reasoning_effort itself was not refused"
    fake.calls.clear()
    later = OllamaClient("m", base_url="http://tf-d/v1")
    later.set_effort("off")
    later._client.chat.completions.create = fake.create
    await _ask(later)
    assert len(fake.calls) == 1 and "extra_body" not in fake.calls[0]


async def test_a_server_without_reasoning_effort_still_gets_the_template_switch():
    c = OllamaClient("m", base_url="http://tf-e/v1")
    c.set_effort("off")
    c.supports_effort = False
    fake = _Server()
    c._client.chat.completions.create = fake.create
    await _ask(c)
    assert "reasoning_effort" not in fake.calls[0]
    assert fake.calls[0]["extra_body"]["chat_template_kwargs"] == {"enable_thinking": False}
