import asyncio

from glyph.agent.llm import AssistantTurn
from glyph.agent.router import route_prompt
from glyph import config


class ReplyLLM:
    def __init__(self, content):
        self.content = content
        self.seen = None

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        self.seen = messages
        return AssistantTurn(content=self.content, tool_calls=[])


CATS = [{"name": "kode", "model": "big-coder"}, {"name": "research", "model": "med"}]


async def test_routes_to_the_named_category():
    assert await route_prompt("ret denne bug", CATS, ReplyLLM("kode")) == "kode"


async def test_tolerates_prose_around_the_name():
    assert await route_prompt("find kilder", CATS, ReplyLLM("Kategori: research.")) == "research"


async def test_no_match_returns_none():
    assert await route_prompt("hej", CATS, ReplyLLM("banana")) is None


async def test_no_categories_returns_none_without_calling_model():
    llm = ReplyLLM("kode")
    assert await route_prompt("x", [], llm) is None
    assert llm.seen is None  # never bothered the model


async def test_streams_reasoning_to_callback():
    captured: list[str] = []

    class ReasoningLLM:
        async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
            if on_reasoning:
                on_reasoning("overvejer kategori…")
            return AssistantTurn(content="kode", tool_calls=[])

    await route_prompt("x", CATS, ReasoningLLM(), on_reasoning=captured.append)
    assert "overvejer kategori…" in "".join(captured)


class _StallLLM:
    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        await asyncio.sleep(5)   # never returns in time
        return AssistantTurn(content="kode", tool_calls=[])


async def test_router_returns_none_on_timeout(monkeypatch):
    monkeypatch.setattr(config, "ROUTER_TIMEOUT", 0.05)
    cats = [{"name": "kode"}, {"name": "research"}]
    out = await route_prompt("skriv en funktion", cats, _StallLLM())
    assert out is None   # a stalled router must not hang — it falls back to default
