import json
import pytest

from glyph.improve.research import make_researcher


class T:
    def __init__(self, c):
        self.content = c


class FakeLLM:
    def __init__(self, content):
        self._c = content
        self.calls = []

    async def complete(self, messages, tools, on_token=None):
        self.calls.append(messages)
        return T(self._c)


async def _search_hit(q):
    return [{"title": "Adopt suspense-based data fetching", "url": "https://ex/suspense", "content": "React 18 …"}]


async def _search_empty(q):
    return []


@pytest.mark.asyncio
async def test_research_area_produces_research_proposals():
    payload = json.dumps([
        {"category": "research", "title": "Use Suspense for data fetching", "rationale": "per React 18 docs",
         "planned_change": "wrap in <Suspense>", "url": "https://ex/suspense"},
    ])
    research = make_researcher(FakeLLM(payload), _search_hit)
    props = await research("frontend/src/Foo.tsx", "code")
    assert len(props) == 1
    p = props[0]
    assert p.category == "research" and p.tier == "subjective"
    assert p.source["url"] == "https://ex/suspense" and "https://ex/suspense" in p.source["research_urls"]


@pytest.mark.asyncio
async def test_research_area_no_web_results_skips_llm():
    llm = FakeLLM("[]")
    research = make_researcher(llm, _search_empty)
    props = await research("area", "code")
    assert props == [] and llm.calls == []          # no web grounding → no model call


@pytest.mark.asyncio
async def test_research_area_empty_topic_returns_empty():
    llm = FakeLLM("[]")
    research = make_researcher(llm, _search_hit)
    assert await research("", "code") == [] and llm.calls == []
