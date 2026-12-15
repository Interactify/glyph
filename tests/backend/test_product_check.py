"""What an Improve button did, asked for in words or put on the rhythm — the same code the button ran.

Scan, audit the running site, walk its routes, review its design, test it as a user: each was a
button that sent the server off to do one thing. `product_check` reaches the SAME core function the
button's endpoint calls. What a model judges goes through the second check before it is listed;
a user test is started only when the person asks for one; a check that has nothing to look at says
why not.
"""
import pytest

#: what a check says when there is no running app to look at (server._surface_for)
server_no_url = "this project's app is not running — start it in the project's Dev env tab (Glyph reads its address from the dev server's own output)"

from glyph import server
from glyph.agent.second_opinion import CheckResult, Verdict
from glyph.improve.finding_check import CheckLog
from glyph.knowledge.improve import Proposal, ProposalStore
from glyph.persistence.db import Database
from glyph.tools.product_check import ProductCheckArgs, ProductCheckTool

KINDS = ("scan", "audit", "uxwalk", "design", "usertest")


async def _project(tmp_path, monkeypatch, *, preview_url="http://app.test"):
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    (tmp_path / "code").mkdir(exist_ok=True)
    await db.create_project("p1", "P", root_dir=str(tmp_path / "code"))
    if preview_url:
        await db.set_project_preview_url("p1", preview_url)
    monkeypatch.setattr(server.app.state, "db", db, raising=False)
    pdir = tmp_path / "app" / "p1"
    monkeypatch.setattr(server, "project_dir", lambda pid: str(pdir))
    return db, pdir


def _tool(unattended=False):
    tool = ProductCheckTool()
    tool.project_id = "p1"
    tool.runner = server._product_check_runner
    tool.unattended = lambda: unattended

    async def said():             # the person's own messages: every quote these tests pass
        return ["check the site, review the design, walk the site, test it, check it, scan it"]
    tool.messages_provider = said
    return tool


def _spies(monkeypatch):
    """Every core replaced by a spy that records who reached it."""
    seen: list = []
    names = ["_improve_scan_core", "_improve_review_core", "_improve_research_core",
             "_improve_design_review_core", "_improve_initiatives_core", "_improve_audit_core",
             "_improve_uxwalk_core", "_improve_usertest_core"]
    for name in names:
        def make(n):
            async def spy(*a, **kw):
                seen.append((n, kw.get("checked", False)))
                return {"ok": True, "found": 0, "proposals": []}
            return spy
        monkeypatch.setattr(server, name, make(name))
    return seen


async def test_each_kind_calls_the_same_core_the_endpoint_calls(tmp_path, monkeypatch):
    db, _ = await _project(tmp_path, monkeypatch)
    seen = _spies(monkeypatch)
    try:
        # The eight buttons' endpoints, each through its core.
        await server.improve_scan("p1", server.ImproveScan(categories=["bugfix"]))
        await server.improve_review("p1", server.ImproveReview(area="src", categories=["ux"]))
        await server.improve_research("p1", server.ImproveResearch(area="src"))
        await server.improve_design_review("p1", server.ImproveDesignReview(area="", categories=[]))
        await server.find_project_initiatives("p1")
        await server.improve_audit("p1")
        await server.improve_uxwalk("p1")
        await server.improve_usertest("p1")
        by_endpoint = [n for n, _c in seen]
        assert by_endpoint == ["_improve_scan_core", "_improve_review_core", "_improve_research_core",
                               "_improve_design_review_core", "_improve_initiatives_core",
                               "_improve_audit_core", "_improve_uxwalk_core", "_improve_usertest_core"]
        # ...and the button's own path is not second-checked (it is unchanged until the buttons go).
        assert not any(c for _n, c in seen)

        seen.clear()
        for kind in KINDS:
            res = await _tool().run(ProductCheckArgs(kind=kind, quote="check the site"))
            assert res["ok"] is True, res
        assert seen == [("_improve_scan_core", False), ("_improve_audit_core", False),
                        ("_improve_uxwalk_core", True), ("_improve_design_review_core", True),
                        ("_improve_usertest_core", False)]
    finally:
        await db.close()


class _Engine:
    """A second check that refutes anything titled 'Wrong'."""

    def __init__(self):
        self.seen: list = []

    async def check_findings(self, project_id, proposals, **kw):
        self.seen.append([p.title for p in proposals])
        return CheckResult({p.id: Verdict("refuted" if p.title == "Wrong" else "confirmed",
                                          "src/a.tsx:1", "read it") for p in proposals},
                           "same model, fresh context")


def _design_reviewer(titles):
    def make(_llm):
        async def review(area, url, shots, cats):
            return [Proposal(id=f"d-{t}", category="ui", area=area, title=t, rationale="r",
                             planned_change="c", tier="subjective", source={"visual": True},
                             est_risk="low", found_by="model") for t in titles]
        return review
    return make


async def test_model_judged_kinds_pass_through_the_check(tmp_path, monkeypatch):
    db, pdir = await _project(tmp_path, monkeypatch)
    engine = _Engine()
    monkeypatch.setattr(server.app.state, "engine", engine, raising=False)
    monkeypatch.setattr(server, "build_llm", lambda *a, **k: object())

    async def shots(url, accounts=None, account=""):
        return [{"label": "desktop", "b64": "x"}]

    async def dom(url, accounts=None, account=""):
        return {"links": ["http://app.test/pricing"]}
    monkeypatch.setattr(server, "_capture_design", shots)
    monkeypatch.setattr(server, "_audit_fetch_dom", dom)
    monkeypatch.setattr("glyph.improve.design_review.make_design_reviewer",
                        _design_reviewer(["Keep", "Wrong"]))
    try:
        # Unattended, as on the survey rhythm: what the check refutes is held, not listed.
        res = await _tool(unattended=True).run(ProductCheckArgs(kind="design", quote="review the design"))
        assert res["ok"] is True and res["written"] == 1
        assert [h["title"] for h in res["held"]] == ["Wrong"]
        assert "held by the second check (same model, fresh context)" in res["summary"]
        titles = {p.title for p in ProposalStore(str(pdir)).load()}
        assert "Keep" in titles and "Wrong" not in titles

        res = await _tool(unattended=True).run(ProductCheckArgs(kind="uxwalk", quote="walk the site"))
        assert res["ok"] is True
        assert engine.seen[-1] and set(engine.seen[-1]) == {"Keep", "Wrong"}
        ux = [p for p in ProposalStore(str(pdir)).load() if (p.source or {}).get("audit_kind") == "ux"]
        assert [p.title for p in ux] and all("Wrong" not in p.title for p in ux)
        assert any(r["verdict"] == "refuted" and not r["listed"] for r in CheckLog(str(pdir)).load())
    finally:
        await db.close()


async def test_a_person_asking_in_words_still_sees_what_the_check_refuted(tmp_path, monkeypatch):
    """Attended: the person asked, so a refuted finding is listed with its verdict for them to judge."""
    db, pdir = await _project(tmp_path, monkeypatch)
    monkeypatch.setattr(server.app.state, "engine", _Engine(), raising=False)
    monkeypatch.setattr(server, "build_llm", lambda *a, **k: object())

    async def shots(url, accounts=None, account=""):
        return [{"label": "desktop", "b64": "x"}]
    monkeypatch.setattr(server, "_capture_design", shots)
    monkeypatch.setattr("glyph.improve.design_review.make_design_reviewer", _design_reviewer(["Wrong"]))
    try:
        await _tool(unattended=False).run(ProductCheckArgs(kind="design", quote="review the design"))
        (p,) = ProposalStore(str(pdir)).load()
        assert p.source["check"]["verdict"] == "refuted"
    finally:
        await db.close()


async def test_usertest_refused_when_unattended(tmp_path, monkeypatch):
    db, _ = await _project(tmp_path, monkeypatch)
    seen = _spies(monkeypatch)
    try:
        res = await _tool(unattended=True).run(ProductCheckArgs(kind="usertest", quote="test it"))
        assert res == {"ok": False, "error": "a user test is started when the person asks for one"}
        assert seen == []
    finally:
        await db.close()


@pytest.mark.parametrize("kind", ["audit", "uxwalk", "design", "usertest"])
async def test_no_surface_says_why_not(tmp_path, monkeypatch, kind):
    db, _ = await _project(tmp_path, monkeypatch, preview_url="")
    seen = _spies(monkeypatch)
    try:
        res = await _tool().run(ProductCheckArgs(kind=kind, quote="check it"))
        assert res["ok"] is False
        assert res["error"] == f"no {kind} was run: {server_no_url}"
        assert seen == []
    finally:
        await db.close()


async def test_a_scan_needs_no_surface(tmp_path, monkeypatch):
    db, _ = await _project(tmp_path, monkeypatch, preview_url="")
    seen = _spies(monkeypatch)
    try:
        assert (await _tool().run(ProductCheckArgs(kind="scan", quote="scan it")))["ok"] is True
        assert seen == [("_improve_scan_core", False)]
    finally:
        await db.close()


async def test_outside_a_run_the_tool_is_not_available():
    assert (await ProductCheckTool().run(ProductCheckArgs(kind="scan", quote="q")))["ok"] is False
