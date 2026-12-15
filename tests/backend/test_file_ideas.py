"""`file_ideas`: an idea is filed only when it stands on a source that checks out in code.

Every source is one of: a picture claim id whose source holds the quote; a URL a search in THIS run
returned, whose snippet holds the quote; or a `part/rel:line` whose file holds the quote. Anything
else is stripped and counted, and an idea left with no source is refused. Ideas are initiatives the
autopilot never builds on its own.
"""
from __future__ import annotations

import numpy as np
import pytest

from glyph.improve.attention import AWAITING_CAP
from glyph.improve.dispatch import loop_can_take
from glyph.knowledge.business_picture import Claim, Picture, PictureStore, Source
from glyph.knowledge.improve import Proposal, ProposalStore
from glyph.tools import file_ideas as fi_mod
from glyph.tools.file_ideas import FileIdeasArgs, FileIdeasTool

CLAIM = Claim.make("promise", [
    Source("page", "site/index.html:3", "Sync every file in seconds", "2026-09-25")])
URL = "https://example.org/studios"
SNIPPET = "Design studios share large files\nMost small design studios lose hours to slow uploads."


@pytest.fixture
async def tool(db, tmp_path, monkeypatch):
    gdir = tmp_path / "glyph-project"
    gdir.mkdir()
    monkeypatch.setattr(fi_mod, "_proposals_dir", lambda pid: str(gdir))
    site = tmp_path / "site"
    site.mkdir()
    (site / "index.html").write_text("<html>\n<body>\n<h1>Sync every file in seconds</h1>\n"
                                     "<p>Share a folder with your whole team.</p>\n</body></html>\n")
    api = tmp_path / "api"
    api.mkdir()
    (api / "README.md").write_text("# API\n")
    await db.create_project("p1", "Acme")
    await db.create_part("p1", "site", str(site))
    await db.create_part("p1", "api", str(api))
    PictureStore(str(gdir)).save(Picture(project_id="p1", claims=[CLAIM]))
    t = FileIdeasTool()
    t.db, t.project_id, t.project_dir, t.session_id = db, "p1", str(gdir), "s-ideas"
    t.seen_sources = {URL: SNIPPET}
    t.rhythm = "every Monday morning"
    return t


def _idea(**over):
    base = dict(title="Resumable uploads for studios", for_whom="small design studios",
                parts=["api"], how_we_know="large uploads finish after a dropped connection",
                why="resumable uploads: studios lose hours to slow uploads",
                sources=[{"ref": CLAIM.id, "quote": "Sync every file in seconds"}])
    base.update(over)
    return base


async def _file(tool, *ideas):
    return await tool.run(FileIdeasArgs(ideas=list(ideas)))


def _written(tool) -> list[Proposal]:
    return [p for p in ProposalStore(tool.project_dir).load() if p.source.get("kind") == "idea"]


async def test_a_picture_claim_source_is_accepted(tool):
    out = await _file(tool, _idea())
    assert [w["title"] for w in out["written"]] == ["Resumable uploads for studios"]
    [p] = _written(tool)
    assert p.category == "initiative" and p.found_by == "model" and p.status == "proposed"
    assert p.part == "api"
    src = p.source
    assert src["for_whom"] == "small design studios" and src["parts"] == ["api"]
    assert src["how_we_know"].startswith("large uploads finish")
    assert src["sources"] == [{"ref": CLAIM.id, "quote": "Sync every file in seconds", "kind": "claim",
                               "cites": "site/index.html:3"}]
    assert src["rhythm"] == "every Monday morning" and src["session_id"] == "s-ideas"
    assert src["outside_view"] == []


async def test_a_quote_not_in_the_claims_source_is_stripped(tool):
    out = await _file(tool, _idea(sources=[{"ref": CLAIM.id, "quote": "Trusted by five hundred agencies"},
                                           {"ref": URL, "quote": "lose hours to slow uploads"}]))
    [p] = _written(tool)
    assert [s["ref"] for s in p.source["sources"]] == [URL]
    assert out["stripped"] == [{"idea": "Resumable uploads for studios", "ref": CLAIM.id,
                                "why": "the quote is not in that claim's source"}]


async def test_a_url_not_seen_in_this_run_is_stripped(tool):
    out = await _file(tool, _idea(sources=[{"ref": "https://elsewhere.example/x",
                                            "quote": "anything at all that is long enough"}]))
    assert out["written"] == [] and _written(tool) == []
    assert out["stripped"][0]["why"] == "this run's searches did not return that URL"
    assert "no source" in out["refused"][0]["error"]


async def test_a_url_seen_with_its_snippet_quote_is_accepted(tool):
    await _file(tool, _idea(sources=[{"ref": URL, "quote": "Most small design studios lose hours"}]))
    [p] = _written(tool)
    assert p.source["sources"][0]["kind"] == "web"
    assert p.source["outside_view"] == [URL]


async def test_a_file_line_source_is_checked_against_the_file(tool):
    ok = await _file(tool, _idea(title="Team folders", sources=[
        {"ref": "site/index.html:4", "quote": "Share a folder with your whole team."}]))
    assert [w["title"] for w in ok["written"]] == ["Team folders"]
    bad = await _file(tool, _idea(title="Team folders two", sources=[
        {"ref": "site/index.html:4", "quote": "Used by a large shipping company"},
        {"ref": "site/index.html:3", "quote": "Share a folder with your whole team."},
        {"ref": "site/missing.html:1", "quote": "a quote that is long enough"},
        {"ref": "site/index.html:400", "quote": "Share a folder with your whole team."}]))
    assert bad["written"] == []
    assert [s["why"] for s in bad["stripped"]] == [
        "the quote is not at that line of the file", "the quote is not at that line of the file",
        "no such file", "that line does not exist"]


async def test_an_idea_with_no_verified_source_is_refused(tool):
    out = await _file(tool, _idea(sources=[]))
    assert out["written"] == [] and out["refused"][0]["error"].startswith("no source")


async def test_unknown_part_refused(tool):
    out = await _file(tool, _idea(parts=["mobile-app"]))
    assert out["written"] == [] and "mobile-app" in out["refused"][0]["error"]


async def test_for_whom_and_how_we_know_are_required(tool):
    out = await _file(tool, _idea(for_whom=" "), _idea(title="B", how_we_know=""))
    assert len(out["refused"]) == 2 and out["written"] == []


async def test_at_most_three_per_call(tool):
    out = await _file(tool, *[_idea(title=f"Resumable uploads, take {w}") for w in ("one", "two", "three", "four")])
    assert len(out["written"]) == 3
    assert out["refused"][-1]["error"].startswith("at most 3")


async def test_an_idea_similar_to_a_dismissed_one_is_refused(tool):
    class Same:
        def embed(self, texts):
            return [np.ones(3, dtype=np.float32) for _ in texts]
    tool.embedder = Same()
    store = ProposalStore(tool.project_dir)
    store.save(store.load() + [Proposal(
        id="old", category="initiative", area="", title="Resumable uploads", rationale="",
        planned_change="Let uploads resume", tier="subjective", source={}, est_risk="med",
        status="dismissed", dismissed_reason="not our market")])
    out = await _file(tool, _idea())
    assert out["written"] == []
    assert out["refused"][0]["reason"] == "dismissed" and "not our market" in out["refused"][0]["error"]


async def test_a_full_list_refuses_by_rank(tool):
    store = ProposalStore(tool.project_dir)
    waiting = [Proposal(id=f"w{i}", category="security", area="a", title=f"w{i}", rationale="r",
                        planned_change="p", tier="verifiable", source={"file": "f", "line": 1,
                                                                        "evidence": "e"},
                        est_risk="low", status="proposed", found_by="scanner")
               for i in range(AWAITING_CAP)]
    store.save(waiting)
    out = await _file(tool, _idea())
    assert out["written"] == [] and out["refused"][0]["reason"] == "full"


def test_autopilot_never_takes_an_idea():
    idea = Proposal(id="i", category="initiative", area="", title="t", rationale="", planned_change="",
                    tier="subjective", source={"kind": "idea"}, est_risk="med")
    plain = Proposal(id="j", category="initiative", area="", title="t", rationale="", planned_change="",
                     tier="subjective", source={}, est_risk="med")
    assert loop_can_take(idea) is False
    assert loop_can_take(plain) is True


async def test_the_result_says_what_was_written_refused_and_stripped(tool):
    out = await _file(tool, _idea(), _idea(title="Nothing behind it", sources=[
        {"ref": "bogus", "quote": "a quote long enough to be checked"}]))
    assert out["ok"] is True
    assert [w["title"] for w in out["written"]] == ["Resumable uploads for studios"]
    assert [r["title"] for r in out["refused"]] == ["Nothing behind it"]
    assert out["stripped"][0]["why"] == "not a claim id, a URL from this run, or part/rel:line"
    assert "1 written" in out["summary"] and "1 refused" in out["summary"] and "1 source stripped" in out["summary"]


# ---- C1: an idea stands on real quotes; its numbers and names must be in them --------------------

async def test_the_one_letter_source_probe_is_refused(tool):
    """The final review's probe: a 1-character 'quote' from a real file carried an invented idea."""
    out = await _file(tool, _idea(title="Customers like Maersk asked for it",
                                  why="Maersk and 400 enterprises told us they would pay 2x",
                                  sources=[{"ref": "api/README.md:1", "quote": "A"}]))
    assert out["written"] == [] and _written(tool) == []


async def test_a_name_or_number_not_in_a_quoted_source_drops_the_idea(tool):
    out = await _file(tool, _idea(why="Maersk and 400 enterprises told us they would pay 2x; "
                                      "resumable uploads would help"))
    assert out["written"] == []
    [r] = out["refused"]
    assert r["reason"] == "unsourced_fact"
    assert "Maersk" in r["error"] and "400" in r["error"]
    assert "1 dropped" in out["summary"]


async def test_a_name_and_number_in_a_quoted_source_are_allowed(tool):
    tool.seen_sources = {URL: "Studios on Vimeo\nMost small design studios upload 40 GB a week to Vimeo."}
    out = await _file(tool, _idea(title="Resumable uploads for Vimeo exports",
                                  why="studios upload 40 GB a week; resumable uploads would save them hours",
                                  sources=[{"ref": URL,
                                            "quote": "Most small design studios upload 40 GB a week to Vimeo."}]))
    assert [w["title"] for w in out["written"]] == ["Resumable uploads for Vimeo exports"]


async def test_a_quote_under_twenty_characters_is_stripped(tool):
    out = await _file(tool, _idea(sources=[{"ref": CLAIM.id, "quote": "Sync every file"}]))
    assert out["written"] == []
    assert out["stripped"][0]["why"].startswith("a quote must be at least 20 characters")
