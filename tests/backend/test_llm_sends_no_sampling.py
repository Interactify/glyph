"""The model server decides sampling. Glyph sends no temperature, top_p, top_k, min_p or penalty of
its own on a chat request: for a model like GLM, Glyph's Qwen values overrode what the router set."""

import pytest

from glyph.agent.llm import OllamaClient

_NATIVE = ("temperature", "top_p", "presence_penalty", "frequency_penalty")
_EXTRA = {"top_k", "min_p", "repeat_penalty"}


class _Stream:
    def __aiter__(self):
        return self

    async def __anext__(self):
        raise StopAsyncIteration


class _Server:
    def __init__(self):
        self.calls: list[dict] = []

    async def create(self, **kw):
        self.calls.append(kw)
        return _Stream()


async def _sent(c: OllamaClient, extra: dict | None = None) -> dict:
    fake = _Server()
    c._client.chat.completions.create = fake.create
    await c._stream_once([{"role": "user", "content": "hi"}], [], None, None, None, extra or {})
    return fake.calls[0]


def _no_sampling(kw: dict) -> None:
    for k in _NATIVE:
        assert k not in kw, k
    assert not _EXTRA & set(kw.get("extra_body") or {})


async def test_a_chat_request_carries_no_sampling_fields():
    _no_sampling(await _sent(OllamaClient("glm", base_url="http://ns-a/v1", api_key="k")))


async def test_a_request_with_effort_still_carries_no_sampling():
    c = OllamaClient("glm", base_url="http://ns-b/v1")
    c.set_effort("high")
    kw = await _sent(c)
    assert kw["reasoning_effort"] == "high"
    _no_sampling(kw)


async def test_the_callers_own_extra_still_reaches_the_request():
    """An extra the caller passes (e.g. an answer schema's) is the caller's, not a profile's: it still goes out."""
    c = OllamaClient("glm", base_url="http://ns-c/v1")
    kw = await _sent(c, {"extra_body": {"repetition_penalty": 1.3}})
    assert kw["extra_body"] == {"repetition_penalty": 1.3}


def test_the_client_has_no_sampling_surface():
    c = OllamaClient("glm")
    for name in ("use_profile", "sampling", "profiles", "temperature", "_sampling_kwargs"):
        assert not hasattr(c, name), name


def test_build_llm_passes_no_sampling():
    from glyph import server
    llm = server.build_llm()
    assert not hasattr(llm, "use_profile") and not hasattr(llm, "sampling")


def test_the_sampling_module_is_gone():
    with pytest.raises(ImportError):
        import glyph.agent.sampling  # noqa: F401


# ---- effort (kept from the old sampling tests; the profile layer is gone) -------------------

def test_effort_kwargs_omitted_when_nothing_is_set():
    assert "reasoning_effort" not in OllamaClient("m")._effort_kwargs()


def test_effort_off_maps_to_none_and_asks_the_template_for_no_thinking():
    c = OllamaClient("m")
    c.set_effort("off")
    assert c._effort_kwargs() == {"reasoning_effort": "none",
                                  "extra_body": {"chat_template_kwargs": {"enable_thinking": False}}}


def test_effort_suppressed_once_the_provider_has_rejected_it():
    c = OllamaClient("m", base_url="http://ns-d/v1")
    c.set_effort("high")
    c.supports_effort = False
    assert c._effort_kwargs() == {}


@pytest.mark.parametrize("junk", ["ultra", "xhigh", "max", "banana", "HIGH!", "  "])
def test_an_off_ladder_task_effort_sends_no_key_at_all(junk):
    c = OllamaClient("m")
    c.set_effort(junk)
    assert c._effort_kwargs() == {}


def test_case_and_whitespace_are_tolerated_on_a_real_level():
    c = OllamaClient("m")
    c.set_effort("  High ")
    assert c._effort_kwargs() == {"reasoning_effort": "high"}


# ---- no global effort: a task's or project's, or none ---------------------------------------

async def test_no_effort_anywhere_sends_no_field():
    kw = await _sent(OllamaClient("glm", base_url="http://ns-e/v1"))
    assert "reasoning_effort" not in kw
    assert "chat_template_kwargs" not in (kw.get("extra_body") or {})


def test_build_llm_has_no_global_effort():
    from glyph import server
    llm = server.build_llm()
    assert not hasattr(llm, "default_effort")
    assert llm.effective_effort() == ""


def test_a_stored_global_effort_is_not_loaded_or_shown(monkeypatch):
    from glyph import server
    assert "reasoning_effort" not in server.LLM_SETTINGS
