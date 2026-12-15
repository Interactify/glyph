import json
import pytest

from glyph.persistence.db import Database
from glyph.knowledge.improve import ProposalStore
from glyph.improve.design_review import make_design_reviewer


class _T:
    def __init__(self, c):
        self.content = c


class FakeLLM:
    """Records the messages it was asked to complete so we can assert an image was actually sent."""
    def __init__(self, content):
        self._c = content
        self.seen = None

    async def complete(self, m, t, on_token=None):
        self.seen = m
        return _T(self._c)


_SHOTS = [{"label": "desktop", "data_url": "data:image/png;base64,AAAA"}]


async def _one_shot(url, accounts=None, account=""):
    return list(_SHOTS)


# ---- core reviewer ----------------------------------------------------------

@pytest.mark.asyncio
async def test_design_reviewer_sends_image_and_parses_proposals():
    payload = json.dumps([{"category": "design", "title": "Raise the contrast on the primary button",
                           "rationale": "it's low contrast", "planned_change": "darken the accent"}])
    llm = FakeLLM(payload)
    review = make_design_reviewer(llm)
    out = await review("", "http://localhost:5173", _SHOTS, ["design", "ux"])
    assert len(out) == 1
    p = out[0]
    assert p.category == "design" and p.tier == "subjective"
    assert p.source["visual"] is True and p.source["url"] == "http://localhost:5173"
    # the model actually received an image_url part (this is the whole point of visual review)
    parts = llm.seen[1]["content"]
    assert any(isinstance(x, dict) and x.get("type") == "image_url" for x in parts)


@pytest.mark.asyncio
async def test_design_reviewer_empty_when_no_screenshot():
    llm = FakeLLM("[]")
    review = make_design_reviewer(llm)
    assert await review("", "http://x", [], ["design"]) == []
    assert llm.seen is None                    # never calls the model without a rendered screen


@pytest.mark.asyncio
async def test_design_reviewer_ignores_non_visual_categories():
    llm = FakeLLM("[]")
    review = make_design_reviewer(llm)
    assert await review("", "http://x", _SHOTS, ["bugfix", "security"]) == []
    assert llm.seen is None


# ---- endpoint ---------------------------------------------------------------

@pytest.mark.asyncio
async def test_design_review_endpoint(tmp_path, monkeypatch):
    from glyph import server
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P", root_dir=str(tmp_path / "code"))
    await db.set_project_preview_url("p1", "http://localhost:5173")
    server.app.state.db = db
    monkeypatch.setattr(server, "project_dir", lambda pid: str(tmp_path / "app" / pid))
    monkeypatch.setattr(server, "_capture_design", _one_shot)
    payload = json.dumps([{"category": "ui", "title": "Tighten the header spacing",
                           "rationale": "cramped", "planned_change": "add 8px"}])
    monkeypatch.setattr(server, "build_llm", lambda *a, **k: FakeLLM(payload))

    res = await server.improve_design_review("p1", server.ImproveDesignReview(area="", categories=["ui"]))
    assert res["ok"] is True and res["reviewed"] == 1
    assert any(p["source"].get("visual") for p in res["proposals"])
    assert any(p.tier == "subjective" for p in ProposalStore(str(tmp_path / "app" / "p1")).load())


@pytest.mark.asyncio
async def test_design_review_requires_preview_url(tmp_path, monkeypatch):
    from glyph import server
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P", root_dir=str(tmp_path / "code"))   # no preview_url
    server.app.state.db = db
    monkeypatch.setattr(server, "project_dir", lambda pid: str(tmp_path / "app" / pid))
    res = await server.improve_design_review("p1", server.ImproveDesignReview(area="", categories=["ui"]))
    assert res["ok"] is False and "Dev env" in res["error"]


@pytest.mark.asyncio
async def test_design_review_unreachable_url_is_a_clear_error_not_a_crash(tmp_path, monkeypatch):
    from glyph import server
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P", root_dir=str(tmp_path / "code"))
    await db.set_project_preview_url("p1", "http://localhost:9")   # nothing listening
    server.app.state.db = db
    monkeypatch.setattr(server, "project_dir", lambda pid: str(tmp_path / "app" / pid))

    async def _no_shots(url, accounts=None, account=""):    # capture returns [] when the app can't be loaded
        return []
    monkeypatch.setattr(server, "_capture_design", _no_shots)
    res = await server.improve_design_review("p1", server.ImproveDesignReview(area="", categories=["ui"]))
    assert res["ok"] is False and "could not load" in res["error"]


def test_replace_area_visual_and_code_reviews_do_not_clobber(tmp_path):
    from glyph.knowledge.improve import Proposal, ProposalStore
    store = ProposalStore(str(tmp_path))

    def mk(pid, visual):
        return Proposal(id=pid, category="design", area="frontend", title=f"t-{pid}",
                        rationale="", planned_change="", tier="subjective",
                        source={"area": "frontend", **({"visual": True} if visual else {})},
                        est_risk="med", status="proposed")

    # a code-based Review area already produced a proposal; now a Design review runs (visual=True)
    store.save([mk("code1", visual=False)])
    after_design = store.replace_area("frontend", {"design"}, [mk("vis1", visual=True)], visual=True)
    ids = {p.id for p in after_design}
    assert "code1" in ids and "vis1" in ids            # design review kept the code-review proposal

    # a second code review (visual=False) must keep the visual one and refresh only the code one
    after_code = store.replace_area("frontend", {"design"}, [mk("code2", visual=False)], visual=False)
    ids = {p.id for p in after_code}
    assert "vis1" in ids and "code2" in ids and "code1" not in ids
