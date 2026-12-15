"""What is worth proposing comes from the business picture, and ranking follows what an item serves.

A night of findings is only worth the person's few minutes when each item serves something: what
they asked for, a defect, a promise the website makes, an active requirement, a cost, an idea. The
model may claim a promise or a requirement only by naming it (a claim id, a requirement id), and a
defect or cost only with its evidence; the words shown are always derived. With no ready picture
the gate switches itself off, so a project without one behaves exactly as before.
"""
import pytest

import glyph.tools.propose_improvements as pit_mod
from glyph.improve.attention import rank_key
from glyph.improve.serves import (SERVES_NOTHING, Serves, picture_ready, serves_of, validate_serves,
                                  worth_working)
from glyph.knowledge.business_picture import Claim, Leg, Picture, PictureStore, Source
from glyph.knowledge.improve import Proposal, ProposalStore
from glyph.knowledge.requirements import Ledger, LedgerStore, Requirement
from glyph.tools.propose_improvements import ProposeImprovementsArgs, ProposeImprovementsTool
from tests.backend.second_check_fakes import confirm_all

_ALL_CATS = {c: "propose" for c in ("bugfix", "security", "dependencies", "performance", "ui",
                                    "ux", "design", "improvement", "research")}

LANDING = Claim.make("promise", [Source("page", "web/index.html:3", "Book a table in ten seconds", "2026-09-20")])
BLOG = Claim.make("promise", [Source("page", "web/blog/launch.md:1", "Our new menu is live", "2026-09-20")])
SHIPPED = Claim.make("shipped", [Source("pr", "https://example.org/pr/1", "Add booking", "2026-09-20")])


def _picture(ready=True):
    legs = {"website": Leg("ok" if ready else "none", "" if ready else "no website")}
    return Picture(project_id="p1", legs=legs, claims=[LANDING, BLOG, SHIPPED])


class FakeDB:
    async def list_parts(self, project_id):
        return []

    async def get_improve_config(self, project_id):
        return dict(_ALL_CATS)

    async def get_project(self, project_id):
        return {"id": project_id, "root_dir": self.root}

    async def list_sessions(self, project_id):
        return []


def _tool(tmp_path, monkeypatch, *, picture=None, kind=""):
    monkeypatch.setattr(pit_mod, "_project_dir", lambda pid: str(tmp_path))
    if picture is not None:
        PictureStore(str(tmp_path)).save(picture)
    code = tmp_path / "code"
    (code / "src").mkdir(parents=True, exist_ok=True)
    (code / "src" / "book.py").write_text("def book():\n    raise NotImplementedError\n")
    tool = ProposeImprovementsTool()
    tool.checker = confirm_all        # the second check, confirming everything (explicit)
    tool.db = FakeDB()
    tool.db.root = str(code)
    tool.project_id = "p1"
    tool.session_kind = kind
    return tool


def _item(title, serves=None, **kw):
    base = dict(part="", area="src", category="bugfix", tier="verifiable", title=title,
                rationale="r", planned_change="c")
    if serves is not None:
        base["serves"] = serves
    base.update(kw)
    return base


def _req_ledger(tmp_path, status="active"):
    LedgerStore(str(tmp_path)).save("booking", Ledger(requirements=[
        Requirement(id="r1", area="a1", text="A guest can book without an account",
                    quote="people should book without signing up", status=status)]))


# ---- what the model may claim --------------------------------------------------------------------

def test_a_promise_must_name_a_claim_in_the_picture(tmp_path):
    pic = _picture()
    got = validate_serves({"kind": "promise", "ref": LANDING.id}, None, pic, str(tmp_path))
    assert got == Serves("promise", LANDING.id, "Book a table in ten seconds")   # the claim's own words
    assert isinstance(validate_serves({"kind": "promise", "ref": "c-nope"}, None, pic, str(tmp_path)), str)
    # a shipped item is not a promise
    assert isinstance(validate_serves({"kind": "promise", "ref": SHIPPED.id}, None, pic, str(tmp_path)), str)
    # asked / idea are code's to set
    assert isinstance(validate_serves({"kind": "asked"}, None, pic, str(tmp_path)), str)


def test_a_requirement_must_be_active(tmp_path):
    _req_ledger(tmp_path)
    got = validate_serves({"kind": "requirement", "ref": "booking#r1"}, None, _picture(), str(tmp_path))
    assert got == Serves("requirement", "booking#r1", "people should book without signing up")
    _req_ledger(tmp_path, status="dropped")
    assert isinstance(validate_serves({"kind": "requirement", "ref": "booking#r1"}, None, _picture(),
                                      str(tmp_path)), str)
    assert isinstance(validate_serves({"kind": "requirement", "ref": "nothing"}, None, _picture(),
                                      str(tmp_path)), str)


def test_a_defect_needs_its_evidence(tmp_path):
    class _It:
        file = "src/book.py"
        evidence = "raise NotImplementedError"
    got = validate_serves({"kind": "defect"}, _It(), _picture(), str(tmp_path))
    assert got == Serves("defect", "", "raise NotImplementedError")

    class _Bare:
        file = ""
        evidence = ""
    assert "evidence" in validate_serves({"kind": "cost"}, _Bare(), _picture(), str(tmp_path))


# ---- the gate -------------------------------------------------------------------------------------

async def test_with_a_ready_picture_an_item_serving_nothing_is_refused(tmp_path, monkeypatch):
    tool = _tool(tmp_path, monkeypatch, picture=_picture())
    res = await tool.run(ProposeImprovementsArgs(proposals=[
        _item("Serves nothing"),
        _item("Serves the landing page", serves={"kind": "promise", "ref": LANDING.id}),
        _item("Fix booking", serves={"kind": "defect"}, file="src/book.py",
              evidence="raise NotImplementedError")]))
    saved = {p.title: p for p in ProposalStore(str(tmp_path)).load()}
    assert set(saved) == {"Serves the landing page", "Fix booking"}
    assert saved["Serves the landing page"].source["serves"] == {
        "kind": "promise", "ref": LANDING.id, "quote": "Book a table in ten seconds"}
    refused = [r for r in res["rejected"] if r["reason"] == "serves-nothing"]
    assert [r["title"] for r in refused] == ["Serves nothing"]
    assert refused[0]["error"] == SERVES_NOTHING


async def test_without_a_picture_the_gate_is_off_and_the_result_says_so(tmp_path, monkeypatch):
    tool = _tool(tmp_path, monkeypatch)
    res = await tool.run(ProposeImprovementsArgs(proposals=[_item("Serves nothing")]))
    assert [p.title for p in ProposalStore(str(tmp_path)).load()] == ["Serves nothing"]
    assert "no business picture yet — not checked for what it serves" in res["summary"]
    # a picture whose website and product legs were not read is not ready either
    assert not picture_ready(_picture(ready=False))


async def test_a_findings_run_serves_what_the_person_asked(tmp_path, monkeypatch):
    tool = _tool(tmp_path, monkeypatch, picture=_picture(), kind="findings")
    await tool.run(ProposeImprovementsArgs(proposals=[_item("They asked")]))
    (p,) = ProposalStore(str(tmp_path)).load()
    assert serves_of(p).kind == "asked"


# ---- what an item stored with no serves serves -----------------------------------------------------

def _p(pid, **kw):
    base = dict(id=pid, category="bugfix", area="", title=pid, rationale="r", planned_change="c",
                tier="verifiable", source={}, est_risk="low", status="proposed", found_by="")
    base.update(kw)
    return Proposal(**base)


def test_legacy_items_derive_what_they_serve():
    assert serves_of(_p("b", category="build")).kind == "defect"
    assert serves_of(_p("s", found_by="scanner", source={"evidence": "x = 1"})) == Serves("defect", "", "x = 1")
    assert serves_of(_p("a", found_by="audit")).kind == "defect"
    assert serves_of(_p("i", source={"issue_number": 7})) == Serves("asked", "#7", "i")
    assert serves_of(_p("d", source={"kind": "idea"})).kind == "idea"
    assert serves_of(_p("m", found_by="model")).kind == "none"
    assert worth_working(_p("m", found_by="model"), None)                    # no picture: gate off
    assert not worth_working(_p("m", found_by="model"), _picture())


# ---- the rank ---------------------------------------------------------------------------------------

def test_rank_asked_over_defect_over_promise_over_idea():
    asked = _p("a", source={"issue_number": 1})
    defect = _p("d", found_by="scanner")
    promise = _p("p", found_by="model", source={"serves": {"kind": "promise", "ref": LANDING.id, "quote": "q"}})
    idea = _p("i", source={"kind": "idea"})
    order = sorted([idea, promise, asked, defect], key=lambda p: rank_key(p, _picture()), reverse=True)
    assert [p.id for p in order] == ["a", "d", "p", "i"]


def test_landing_page_promise_outranks_a_blog_promise():
    landing = _p("l", found_by="model", source={"serves": {"kind": "promise", "ref": LANDING.id, "quote": "q"}})
    blog = _p("b", found_by="model", source={"serves": {"kind": "promise", "ref": BLOG.id, "quote": "q"}})
    assert rank_key(landing, _picture()) > rank_key(blog, _picture())


# ---- pick() ----------------------------------------------------------------------------------------

async def _rig(tmp_path, monkeypatch, proposals, picture=None):
    from glyph import server
    from glyph.persistence.db import Database
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    (tmp_path / "code").mkdir(exist_ok=True)
    await db.create_project("p1", "P", root_dir=str(tmp_path / "code"))
    monkeypatch.setattr(server.app.state, "db", db, raising=False)
    pdir = tmp_path / "app" / "p1"
    monkeypatch.setattr(server, "project_dir", lambda pid: str(pdir))
    server._autopilot_logs.pop("p1", None)
    ProposalStore(str(pdir)).save(list(proposals))
    if picture is not None:
        PictureStore(str(pdir)).save(picture)
    return server, db


async def test_pick_withholds_items_serving_nothing_and_counts_them(tmp_path, monkeypatch):
    server, db = await _rig(tmp_path, monkeypatch, [
        _p("opinion1", found_by="model"), _p("opinion2", found_by="model"),
        _p("promise", found_by="model", source={"serves": {"kind": "promise", "ref": LANDING.id, "quote": "q"}}),
    ], picture=_picture())
    try:
        pick, *_ = server._autopilot_deps("p1", str(tmp_path / "code"))
        chosen = await pick(set(), set())
        assert chosen["id"] == "promise"
        logs = [l["text"] for l in server._autopilot_logs.get("p1", [])]
        assert any("withheld 2 — they serve nothing in the business picture" in t for t in logs)
        # With nothing that serves the picture left, nothing is picked: the loop goes idle.
        assert await pick({"promise"}, set()) is None
    finally:
        await db.close()


async def test_pick_without_a_picture_withholds_nothing(tmp_path, monkeypatch):
    server, db = await _rig(tmp_path, monkeypatch, [_p("opinion1", found_by="model")])
    try:
        pick, *_ = server._autopilot_deps("p1", str(tmp_path / "code"))
        assert (await pick(set(), set()))["id"] == "opinion1"
        assert not any("withheld" in l["text"] for l in server._autopilot_logs.get("p1", []))
    finally:
        await db.close()


async def test_pick_keeps_continuations_and_build_first(tmp_path, monkeypatch):
    server, db = await _rig(tmp_path, monkeypatch, [
        _p("asked", source={"issue_number": 3}),
        _p("build", category="build", found_by="scanner"),
        # a continuation serving nothing in the picture is still finished — the gate is for starting
        _p("continuing", found_by="model", status="improving"),
    ], picture=_picture())
    try:
        pick, *_ = server._autopilot_deps("p1", str(tmp_path / "code"))
        await db.set_autopilot("p1", categories=["bugfix", "build"])
        assert (await pick(set(), set()))["id"] == "continuing"
        assert (await pick({"continuing"}, set()))["id"] == "build"
        assert (await pick({"continuing", "build"}, set()))["id"] == "asked"
    finally:
        await db.close()
