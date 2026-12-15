import json
import pytest

from glyph.improve.initiatives import make_initiative_finder
from glyph.knowledge.improve import Proposal, ProposalStore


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
async def test_finder_produces_initiative_proposals():
    payload = json.dumps([
        {"title": "Add a contact form", "rationale": "visitors can't reach you → serves lead goal",
         "planned_change": "add /contact with a form", "effort": "medium"},
        {"title": "Refresh the blog", "rationale": "latest post is 2 years old", "planned_change": "add posts", "effort": "large"},
        {"title": "", "rationale": "no title", "planned_change": "x", "effort": "small"},   # dropped
    ])
    find = make_initiative_finder(FakeLLM(payload))
    props = await find("SaaS selling video localization; goal = more demo bookings",
                       None, "Home. Pricing. About.")
    assert len(props) == 2
    assert all(p.category == "initiative" and p.tier == "subjective" and p.area == "" for p in props)
    assert {p.source["effort"] for p in props} == {"medium", "large"}
    assert props[0].est_risk == "med" and props[1].est_risk == "high"   # effort→risk mapping
    assert len({p.id for p in props}) == 2                              # stable, unique ids


@pytest.mark.asyncio
async def test_finder_no_goal_skips_llm():
    llm = FakeLLM("[]")
    find = make_initiative_finder(llm)
    props = await find("", None, "text")
    assert props == [] and llm.calls == []                             # no anchor → no model call


@pytest.mark.asyncio
async def test_finder_sends_screenshots_as_images():
    llm = FakeLLM("[]")
    find = make_initiative_finder(llm)
    await find("goal", [{"label": "desktop", "data_url": "data:image/png;base64,AAAA"}], "text")
    content = llm.calls[0][1]["content"]                               # user message is multimodal
    assert any(part.get("type") == "image_url" for part in content)


def test_replace_initiatives_dedups_caps_and_preserves_inflight(tmp_path):
    store = ProposalStore(str(tmp_path))
    # an initiative already building (non-proposed) must be preserved AND suppress a fresh dupe
    store.save([Proposal(id="a", category="initiative", area="", title="Add a contact form",
                         rationale="r", planned_change="c", tier="subjective", source={}, est_risk="med",
                         status="review")])

    def _mk(t):
        return Proposal(id=t, category="initiative", area="", title=t, rationale="r", planned_change="c",
                        tier="subjective", source={}, est_risk="med", status="proposed")
    fresh = [_mk("Add a contact form"), *[_mk(f"idea {i}") for i in range(10)]]
    result = store.replace_initiatives(fresh, cap=6)
    titles = [p.title for p in result]
    assert "Add a contact form" in titles and titles.count("Add a contact form") == 1  # inflight kept, dupe suppressed
    assert sum(1 for p in result if p.status == "proposed") == 6                         # capped
    assert next(p for p in result if p.title == "Add a contact form").status == "review"  # untouched
