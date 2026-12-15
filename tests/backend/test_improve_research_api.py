import pytest

from glyph.persistence.db import Database
from glyph.knowledge.improve import Proposal, ProposalStore


@pytest.mark.asyncio
async def test_improve_research_endpoint_produces_research_proposals(tmp_path, monkeypatch):
    from glyph import server
    import glyph.improve.research as rmod
    code = tmp_path / "code"; code.mkdir(); (code / "a.py").write_text("x = 1\n")
    pdir = tmp_path / "app" / "p1"; pdir.mkdir(parents=True)
    db = await Database.connect(str(tmp_path / "db.sqlite")); await db.create_project("p1", "P", root_dir=str(code))
    server.app.state.db = db
    monkeypatch.setattr(server, "project_dir", lambda pid: str(tmp_path / "app" / pid))
    monkeypatch.setattr(server, "build_llm", lambda *a, **k: object())

    def fake_make(llm, search):
        async def research_area(area, code_):
            return [Proposal(id="r1", category="research", area=area, title="Adopt X", rationale="per docs",
                             planned_change="use X", tier="subjective",
                             source={"area": area, "url": "https://ex/x"}, est_risk="med", status="proposed")]
        return research_area
    monkeypatch.setattr(rmod, "make_researcher", fake_make)

    res = await server.improve_research("p1", server.ImproveResearch(area="a.py"))
    assert res["ok"] is True and res["reviewed"] == 1
    assert any(p["category"] == "research" and p["tier"] == "subjective" for p in res["proposals"])
    assert any(p.category == "research" for p in ProposalStore(str(pdir)).load())     # persisted


@pytest.mark.asyncio
async def test_improve_research_no_project_dir(tmp_path, monkeypatch):
    from glyph import server
    db = await Database.connect(str(tmp_path / "db.sqlite")); await db.create_project("p1", "P")
    server.app.state.db = db
    monkeypatch.setattr(server, "project_dir", lambda pid: str(tmp_path / "app" / pid))
    res = await server.improve_research("p1", server.ImproveResearch(area="a.py"))
    assert res["ok"] is False
