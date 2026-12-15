"""Questions at the point of use (docs/harness.md: "asks for what cannot [be derived], once, at the
moment the answer matters. Answers are remembered with their date and source").

A question from a run nobody is watching waits for the person instead of being guessed; an answer
says where it was given; and evidence can contradict an answer, which is then asked again quoting
that evidence.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from glyph.knowledge.business_picture import Claim, Picture, PictureStore, Source
from glyph.knowledge.project_facts import BUSINESS_KEYS, ProjectFacts, ask_once
from glyph.tools.business_picture import BusinessPictureArgs, BusinessPictureTool


class Asker:
    def __init__(self, answer="small design studios"):
        self.answer = answer
        self.calls: list[tuple[str, list[str]]] = []

    async def __call__(self, question, options=None, multi=False, extra=None):
        self.calls.append((question, list(options or [])))
        return self.answer


async def _tool(db, tmp_path, *, asker=None, unattended=False) -> BusinessPictureTool:
    await db.create_project("p1", "Acme")
    root = tmp_path / "site"
    root.mkdir()
    (root / "index.html").write_text("<h1>Sync every file</h1>\n<p>For small design studios.</p>\n")
    await db.create_part("p1", "site", str(root))
    gdir = tmp_path / "g"
    gdir.mkdir()
    t = BusinessPictureTool()
    t.db, t.project_id, t.project_dir = db, "p1", str(gdir)
    t.asker = asker
    t.unattended = lambda: unattended
    t.session_id = "s1"
    return t


def _ask(key="audience", decides="which idea to file first", options=None):
    return BusinessPictureArgs(action="ask", key=key, decides=decides, options=options or [])


async def test_attended_ask_asks_once_and_remembers_where(db, tmp_path):
    asker = Asker()
    t = await _tool(db, tmp_path, asker=asker)
    out = await t.run(_ask())
    assert out["ok"] is True and out["value"] == "small design studios"
    assert len(asker.calls) == 1
    assert "Who are the most important customers or users?" in asker.calls[0][0]
    fact = ProjectFacts(t.project_dir).get("audience")
    assert fact.where == "in the conversation" and fact.source == "asked"
    assert ProjectFacts(t.project_dir).describe(fact).endswith("in the conversation")
    again = await t.run(_ask())
    assert again["value"] == "small design studios" and len(asker.calls) == 1


async def test_the_picture_recommends_an_answer_it_holds(db, tmp_path):
    asker = Asker()
    t = await _tool(db, tmp_path, asker=asker)
    pic = Picture(project_id="p1", claims=[Claim.make("audience", [
        Source("web", "https://example.org/r", "Loved by small design studios everywhere.", "2026-09-25")])])
    PictureStore(t.project_dir).save(pic)
    await t.run(_ask(options=["agencies"]))
    # The recommendation is the source's own words, never a sentence a model wrote.
    assert asker.calls[0][1][0] == "Loved by small design studios everywhere. (recommended)"
    assert "agencies" in asker.calls[0][1]


async def test_unattended_ask_records_an_open_question_and_never_calls_the_asker(db, tmp_path):
    asker = Asker()
    t = await _tool(db, tmp_path, asker=asker, unattended=True)
    out = await t.run(_ask(options=["studios", "agencies"]))
    assert out["ok"] is False and out["pending"] is True
    assert "do not assume an answer" in out["note"]
    assert asker.calls == []
    facts = ProjectFacts(t.project_dir)
    assert facts.get("audience") is None
    [q] = facts.open_questions()
    assert q["key"] == "audience" and q["decides"] == "which idea to file first"
    assert q["options"] == ["studios", "agencies"] and q["asked_by"]


async def test_a_missing_asker_records_the_question_too(db, tmp_path):
    t = await _tool(db, tmp_path, asker=None)
    out = await t.run(_ask())
    assert out["pending"] is True
    assert ProjectFacts(t.project_dir).open_questions()


def test_asking_again_replaces_the_open_question(tmp_path):
    facts = ProjectFacts(str(tmp_path))
    facts.open_question("audience", "Who?", ["a"], "first idea", "s1")
    facts.open_question("audience", "Who?", ["b"], "second idea", "s2")
    facts.open_question("pays_for", "What?", [], "pricing idea", "s2")
    qs = facts.open_questions()
    assert [(q["key"], q["decides"]) for q in qs] == [("audience", "second idea"), ("pays_for", "pricing idea")]


def test_answering_in_the_overview_closes_the_question_and_says_where(tmp_path):
    facts = ProjectFacts(str(tmp_path))
    facts.open_question("audience", "Who?", [], "first idea", "s1")
    fact = facts.answer("audience", "hairdressers", where="in the project overview")
    assert facts.open_questions() == []
    assert fact.source == "asked" and fact.where == "in the project overview"
    assert facts.describe(facts.get("audience")) == f"the person said on {fact.at} in the project overview"


async def test_a_contested_answer_is_asked_again_quoting_the_evidence(tmp_path):
    facts = ProjectFacts(str(tmp_path))
    facts.answer("audience", "hairdressers", where="in the conversation")
    facts.contest("audience", ref="site/index.html:2", quote="For small design studios.")
    assert facts.get("audience").contested["ref"] == "site/index.html:2"
    asker = Asker("design studios")
    fact = await ask_once(facts, "audience", "Who are the most important customers or users?", [],
                          asker=asker)
    assert len(asker.calls) == 1
    q = asker.calls[0][0]
    assert "You said 'hairdressers' on" in q
    assert "site/index.html:2 says 'For small design studios.'" in q
    assert "Is 'hairdressers' still right?" in q
    assert fact.value == "design studios" and fact.contested is None


async def test_contest_with_a_quote_not_in_its_source_is_refused(db, tmp_path):
    t = await _tool(db, tmp_path, asker=Asker())
    facts = ProjectFacts(t.project_dir)
    facts.answer("audience", "hairdressers", where="in the conversation")
    bad = await t.run(BusinessPictureArgs(action="contest", key="audience", ref="site/index.html:2",
                                          quote="For large enterprises."))
    assert bad["ok"] is False and facts.get("audience").contested is None
    good = await t.run(BusinessPictureArgs(action="contest", key="audience", ref="site/index.html:2",
                                           quote="For small design studios."))
    assert good["ok"] is True and facts.get("audience").contested["quote"] == "For small design studios."
    # A picture claim's id is evidence too, when the quote is its source's.
    facts.answer("audience", "hairdressers", where="in the conversation")
    c = Claim.make("audience", [Source("web", "https://e.org", "This tool is loved by small studios.", "2026-09-25")])
    PictureStore(t.project_dir).save(Picture(project_id="p1", claims=[c]))
    assert (await t.run(BusinessPictureArgs(action="contest", key="audience", ref=c.id,
                                            quote="This tool is loved by agencies")))["ok"] is False
    # "the" must never void what the person said (final review M7).
    assert (await t.run(BusinessPictureArgs(action="contest", key="audience", ref=c.id,
                                            quote="loved")))["ok"] is False
    assert facts.get("audience").contested is None
    assert (await t.run(BusinessPictureArgs(action="contest", key="audience", ref=c.id,
                                            quote="This tool is loved by small studios")))["ok"] is True


async def test_unknown_key_refused(db, tmp_path):
    asker = Asker()
    t = await _tool(db, tmp_path, asker=asker)
    out = await t.run(_ask(key="favourite_colour"))
    assert out["ok"] is False and "audience" in out["error"]
    assert asker.calls == [] and ProjectFacts(t.project_dir).open_questions() == []


async def test_ask_without_decides_refused(db, tmp_path):
    asker = Asker()
    t = await _tool(db, tmp_path, asker=asker)
    out = await t.run(_ask(decides="  "))
    assert out["ok"] is False and "say what it decides" in out["error"]
    assert asker.calls == []


def test_old_project_facts_files_still_load(tmp_path):
    (tmp_path / "project_facts.json").write_text(json.dumps({
        "website_part": {"value": "site", "source": "asked", "at": "2026-09-01"}}))
    facts = ProjectFacts(str(tmp_path))
    fact = facts.get("website_part")
    assert (fact.value, fact.source, fact.at, fact.where, fact.contested) == ("site", "asked", "2026-09-01", "", None)
    assert facts.describe(fact) == "the person said on 2026-09-01"
    assert facts.open_questions() == []


def test_the_business_keys_are_the_four():
    assert set(BUSINESS_KEYS) == {"audience", "pays_for", "priorities", "website_part"}


def test_forget_removes_the_answer(monkeypatch, tmp_path):
    from glyph import server
    monkeypatch.setattr(server, "_picture_means", lambda: (None, None))
    with TestClient(server.app) as client:
        pid = client.post("/api/projects", json={"name": "Acme"}).json()["id"]
        facts = ProjectFacts(server.project_dir(pid))
        facts.open_question("audience", "Who?", ["studios"], "which idea", "s1")
        r = client.post(f"/api/projects/{pid}/picture/answers", json={"key": "audience", "value": "studios"})
        assert r.status_code == 200 and r.json()["ok"]
        assert facts.get("audience").where == "in the project overview"
        assert facts.open_questions() == []
        assert client.post(f"/api/projects/{pid}/picture/answers",
                           json={"key": "shoe_size", "value": "44"}).status_code == 400
        assert client.post(f"/api/projects/{pid}/picture/answers",
                           json={"key": "pays_for", "value": "seats", "where": "in a dream"}).status_code == 400
        client.post(f"/api/projects/{pid}/picture/answers",
                    json={"key": "pays_for", "value": "seats", "where": "on the command line"})
        assert facts.describe(facts.get("pays_for")).endswith("on the command line")
        r = client.delete(f"/api/projects/{pid}/picture/answers/audience")
        assert r.status_code == 200 and facts.get("audience") is None
        body = client.get(f"/api/projects/{pid}/picture").json()
        assert body["open_questions"] == []


def test_the_picture_carries_open_questions(monkeypatch, tmp_path):
    from glyph import server
    monkeypatch.setattr(server, "_picture_means", lambda: (None, None))
    with TestClient(server.app) as client:
        pid = client.post("/api/projects", json={"name": "Acme"}).json()["id"]
        ProjectFacts(server.project_dir(pid)).open_question("pays_for", "What do they pay for?", [],
                                                             "the pricing idea", "s1")
        body = client.get(f"/api/projects/{pid}/picture").json()
        assert [q["key"] for q in body["open_questions"]] == ["pays_for"]


async def test_a_contested_answer_is_marked_in_the_picture(tmp_path):
    """M6: a contested answer showed as a plain 'you said'."""
    from glyph.business.picture import ensure_picture
    facts = ProjectFacts(str(tmp_path))
    facts.answer("audience", "hairdressers", where="in the conversation")
    facts.contest("audience", ref="site/index.html:2", quote="For small design studios everywhere.")
    pic = await ensure_picture("p", [], str(tmp_path))
    [c] = [c for c in pic.claims if c.side == "answer"]
    assert c.contested["ref"] == "site/index.html:2"
    from glyph.tools.business_picture import render
    assert render(pic)["claims"]["answer"][0]["contested"]["quote"] == "For small design studios everywhere."


async def test_release_gap_asks_again_when_its_website_answer_is_contested(tmp_path, monkeypatch):
    """M11: release gap's `contested` check was untested — a contested website answer must not hold."""
    import shutil as _sh
    from tests.backend.test_release_gap import _commit, _repo, D1, D3, D4
    from glyph.tools import release_gap as rg
    real = _sh.which
    monkeypatch.setattr(rg.shutil, "which", lambda n, *a, **k: None if n == "gh" else real(n, *a, **k))
    for name in ("alpha", "beta"):
        r = _repo(tmp_path / name)
        _commit(r, "notes.md", "# Notes\n", "notes", D1)
        _commit(r, "tool.txt", "x", "feat: tool", D4)
    parts = [{"name": n, "root_dir": str(tmp_path / n)} for n in ("alpha", "beta")]
    gdir = tmp_path / "g"
    facts = ProjectFacts(str(gdir))
    facts.set(rg.FACT_KEY, "alpha", source="asked")
    facts.set(rg.PARTS_KEY, '["alpha", "beta"]', source="asked")
    asker = Asker("beta")
    await rg.gather_release_gap(parts, str(gdir), asker=asker)
    assert asker.calls == []                            # the remembered answer holds
    facts.contest(rg.FACT_KEY, ref="beta/notes.md:1", quote="The public website lives in this one")
    await rg.gather_release_gap(parts, str(gdir), asker=asker)
    assert len(asker.calls) == 1                        # contested: asked again, not reused
    assert facts.get(rg.FACT_KEY).value == "beta" and facts.get(rg.FACT_KEY).contested is None
