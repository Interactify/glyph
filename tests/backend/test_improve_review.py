import json
import pytest

from glyph.improve.review import make_reviewer


class T:
    def __init__(self, content):
        self.content = content


class FakeLLM:
    def __init__(self, content):
        self._c = content
        self.calls = []

    async def complete(self, messages, tools, on_token=None):
        self.calls.append(messages)
        return T(self._c)


@pytest.mark.asyncio
async def test_review_area_produces_subjective_proposals():
    payload = json.dumps([
        {"category": "ux", "title": "Add a loading state", "rationale": "avoid blank flash", "planned_change": "show a spinner"},
        {"category": "design", "title": "Tighten spacing", "rationale": "cramped", "planned_change": "use the spacing token"},
        {"category": "security", "title": "not requested — ignore", "rationale": "x", "planned_change": "y"},
        {"category": "ux", "title": "", "rationale": "no title", "planned_change": "z"},   # dropped
    ])
    review = make_reviewer(FakeLLM(payload))
    props = await review("frontend/src/Foo.tsx", "export const Foo = () => null", ["ux", "design"])
    assert {p.category for p in props} == {"ux", "design"}       # 'security' (not requested) + empty-title dropped
    assert all(p.tier == "subjective" for p in props)
    assert all(p.area == "frontend/src/Foo.tsx" and p.source["area"] == "frontend/src/Foo.tsx" for p in props)
    assert len({p.id for p in props}) == len(props)             # stable, unique ids


@pytest.mark.asyncio
async def test_review_area_no_subjective_categories_skips_llm():
    llm = FakeLLM("[]")
    review = make_reviewer(llm)
    props = await review("a", "code", ["bugfix", "security"])   # not subjective
    assert props == [] and llm.calls == []                     # never called the model


@pytest.mark.asyncio
async def test_review_area_tolerates_junk_output():
    review = make_reviewer(FakeLLM("sorry, I cannot help with that"))
    assert await review("a", "code", ["ux"]) == []
