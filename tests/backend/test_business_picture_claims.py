"""Claims that quote their source: the reading pass and the web leg.

A model may PROPOSE a claim; code keeps it only when its quote is in the source it names and its
side fits that source. The web leg says when search could not run — never "the web had nothing" for a
search nobody answered (memory `search-blocked-not-empty`). Fake models and fake search providers
only: no network, no model server.
"""
from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from glyph.business import picture as bp
from glyph.business.extract import LabeledText, extract_claims, file_source
from glyph.search import ProviderUnavailable

from tests.backend.test_business_picture import _commit, _d, _no_gh, _repo, two  # noqa: F401

MONDAY = datetime(2026, 9, 21, 9, 0, tzinfo=timezone.utc)

PAGE = ("<html><head><title>Acme Sync | fast files</title></head>\n<body>\n"
        "<h1>Sync every file in seconds</h1>\n<p>Words.</p>\n"
        "<p>Your whole team sees the same folder,\nalways up to date.</p>\n</body></html>\n")


class FakeLLM:
    """Answers with claims built from the prompt: `make(prompt) -> list[dict]`."""

    def __init__(self, make=None, *, delay: float = 0.0, raises: Exception | None = None):
        self.make = make or (lambda prompt: [])
        self.delay, self.raises = delay, raises
        self.calls = 0
        self.prompts: list[str] = []

    async def complete(self, messages, tools, response_schema=None, **kw):
        self.calls += 1
        prompt = messages[-1]["content"]
        self.prompts.append(prompt)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.raises:
            raise self.raises
        return SimpleNamespace(content=json.dumps({"claims": self.make(prompt)}))


def label_of(prompt: str, kind: str, ref_part: str, holding: str = "") -> str:
    """The label of the first source of `kind` whose ref contains `ref_part` and whose text holds
    `holding`."""
    for m in re.finditer(rf"^\[(S\d+)\] {kind} (\S+)\n(.*?)(?=^\[S\d+\] |</sources>)", prompt,
                         re.MULTILINE | re.DOTALL):
        if ref_part in m.group(2) and holding in m.group(3):
            return m.group(1)
    raise AssertionError((kind, ref_part, holding, prompt[:2000]))


class FakeProvider:
    def __init__(self, name, hits=None, raises: str | None = None):
        self.name, self.hits, self.raises = name, hits or [], raises
        self.calls: list[str] = []

    async def search(self, query, n, page):
        self.calls.append(query)
        if self.raises:
            raise ProviderUnavailable(self.raises)
        return list(self.hits)


def _page_source(tmp_path) -> LabeledText:
    root = tmp_path / "site"
    root.mkdir()
    (root / "index.html").write_text(PAGE)
    text = "Acme Sync | fast files\nSync every file in seconds\nWords.\nYour whole team sees the same folder, always up to date."
    s = file_source("page", "site", str(root), "index.html", text, "2026-09-25")
    return s


# ---- the reading pass --------------------------------------------------------------------------------

async def test_a_claim_whose_quote_is_in_its_source_is_kept_with_the_line_code_found(tmp_path):
    src = _page_source(tmp_path)
    llm = FakeLLM(lambda p: [{"side": "promise", "text": "Everyone on a team sees one current folder",
                              "source": "S1",
                              "quote": "Your whole team sees the same folder, always up to date."}])
    res = await extract_claims(llm, [src])
    assert not res.failed and res.dropped == {}
    [c] = res.claims
    assert c.side == "promise"
    assert c.sources[0].ref == "site/index.html:5"         # found by code, not given by the model
    assert c.text == c.sources[0].quote == "Your whole team sees the same folder, always up to date."


async def test_a_claim_whose_quote_is_not_in_its_source_is_dropped_and_counted(tmp_path):
    src = _page_source(tmp_path)
    web = LabeledText(kind="web", ref="https://example.org/r",
                      text="A review\nFiles sync quickly across every device.", at="2026-09-25")
    llm = FakeLLM(lambda p: [
        {"side": "promise", "text": "Trusted by 500 agencies", "source": "S1",
         "quote": "Trusted by five hundred agencies"},
        {"side": "promise", "text": "Fast sync", "source": "S1", "quote": "Sync every file in seconds"},
        {"side": "audience", "text": "Loved by Acme Corp", "source": "S2",
         "quote": "Acme Corp loves it every single day"},
        {"side": "adjacent", "text": "Syncing", "source": "S2",
         "quote": "Files sync quickly across every device."}])
    res = await extract_claims(llm, [src, web])
    assert [c.text for c in res.claims] == ["Sync every file in seconds",
                                            "Files sync quickly across every device."]
    assert res.dropped == {"website": 1, "web": 1}


async def test_an_audience_claim_citing_a_page_is_dropped(tmp_path):
    src = _page_source(tmp_path)
    llm = FakeLLM(lambda p: [{"side": "audience", "text": "Teams", "source": "S1",
                              "quote": "Your whole team sees the same folder, always up to date."}])
    res = await extract_claims(llm, [src])
    assert res.claims == []
    assert res.dropped == {"website": 1}


async def test_extraction_timeout_marks_failed_and_keeps_deterministic_claims(two):
    parts, gdir = two
    llm = FakeLLM(delay=5.0)
    pic = await bp.ensure_picture("p1", parts, gdir, llm_for_extraction=llm, extract_timeout=0.05)
    assert llm.calls == 1
    for leg in ("website", "product"):
        assert pic.legs[leg].status == "failed"
        assert "timed out" in pic.legs[leg].why
    assert pic.legs["record"].status == "ok"
    assert {c.text for c in pic.claims if c.side == "promise"} >= {"Sync every file in seconds"}
    assert {c.text for c in pic.claims if c.side == "capability"} >= {"Upload files of any size"}


async def test_a_model_error_marks_failed_never_raises(two):
    parts, gdir = two
    pic = await bp.ensure_picture("p1", parts, gdir, llm_for_extraction=FakeLLM(raises=RuntimeError("x")))
    assert pic.legs["website"].status == "failed"
    assert "model error" in pic.legs["website"].why


async def test_the_reading_pass_adds_verified_claims_to_their_legs(two):
    parts, gdir = two

    def make(prompt):
        return [{"side": "capability", "text": "Uploads resume", "source": label_of(prompt, "commit", "api@", "resumable"),
                 "quote": "feat: resumable uploads"},
                {"side": "promise", "text": "Invented", "source": label_of(prompt, "page", "index.html"),
                 "quote": "Loved by every Fortune 500 company"}]
    pic = await bp.ensure_picture("p1", parts, gdir, llm_for_extraction=FakeLLM(make))
    caps = [c for c in pic.claims if c.side == "capability" and c.text == "feat: resumable uploads"]
    assert caps and caps[0].sources[0].kind == "commit" and caps[0].sources[0].ref.startswith("api@")
    assert pic.dropped["website"] == 1
    assert pic.legs["website"].status == "ok"


# ---- the web leg -------------------------------------------------------------------------------------

async def test_every_provider_unavailable_reads_unavailable_never_empty(two):
    parts, gdir = two
    providers = [FakeProvider("browser", raises="challenged"),
                 FakeProvider("searxng", raises="every engine refused")]
    pic = await bp.ensure_picture("p1", parts, gdir, llm_for_extraction=FakeLLM(), providers=providers,
                                  now=MONDAY)
    leg = pic.legs["web"]
    assert leg.status == "unavailable"
    assert "browser: challenged" in leg.why and "searxng: every engine refused" in leg.why
    assert "nothing" not in leg.why


async def test_an_empty_answer_reads_ok_with_zero_hits(two):
    parts, gdir = two
    pic = await bp.ensure_picture("p1", parts, gdir, llm_for_extraction=FakeLLM(),
                                  providers=[FakeProvider("searxng")], now=MONDAY)
    leg = pic.legs["web"]
    assert leg.status == "ok"
    assert leg.why.startswith("the web had nothing for: Acme Sync")
    assert not [c for c in pic.claims if c.leg == "web"]


async def test_web_hits_become_audience_claims_that_quote_a_snippet(two):
    parts, gdir = two
    hit = {"title": "Acme Sync review", "url": "https://example.org/acme",
           "content": "Acme Sync is popular with small design studios that share large files."}

    def make(prompt):
        return [{"side": "audience", "text": "Small design studios", "source":
                 label_of(prompt, "web", "example.org/acme"),
                 "quote": "Acme Sync is popular with small design studios that share large files."}]
    pic = await bp.ensure_picture("p1", parts, gdir, llm_for_extraction=FakeLLM(make),
                                  providers=[FakeProvider("searxng", [hit])], now=MONDAY)
    [c] = [c for c in pic.claims if c.side == "audience"]
    assert c.sources[0].kind == "web" and c.sources[0].ref == "https://example.org/acme"
    assert pic.legs["web"].status == "ok"


async def test_web_leg_is_not_searched_again_inside_its_ttl(two):
    parts, gdir = two
    spy = FakeProvider("searxng", [{"title": "t", "url": "https://e.org", "content": "c"}])
    await bp.ensure_picture("p1", parts, gdir, llm_for_extraction=FakeLLM(), providers=[spy], now=MONDAY)
    first = len(spy.calls)
    assert first >= 1
    await bp.ensure_picture("p1", parts, gdir, llm_for_extraction=FakeLLM(), providers=[spy],
                            now=MONDAY + timedelta(days=3))
    assert len(spy.calls) == first
    await bp.ensure_picture("p1", parts, gdir, llm_for_extraction=FakeLLM(), providers=[spy],
                            now=MONDAY + timedelta(days=bp.WEB_TTL_DAYS))
    assert len(spy.calls) > first


async def test_an_unavailable_web_is_tried_again_after_a_while(two):
    parts, gdir = two
    down = FakeProvider("browser", raises="challenged")
    await bp.ensure_picture("p1", parts, gdir, llm_for_extraction=FakeLLM(), providers=[down], now=MONDAY)
    n = len(down.calls)
    await bp.ensure_picture("p1", parts, gdir, llm_for_extraction=FakeLLM(), providers=[down],
                            now=MONDAY + timedelta(minutes=5))
    assert len(down.calls) == n
    await bp.ensure_picture("p1", parts, gdir, llm_for_extraction=FakeLLM(), providers=[down],
                            now=MONDAY + timedelta(seconds=bp.RETRY_S + 1))
    assert len(down.calls) > n


async def test_web_queries_are_derived_from_the_site_not_a_model(two):
    parts, gdir = two
    pic = await bp.ensure_picture("p1", parts, gdir)          # no model at all
    assert bp.web_queries(pic, project_name="ignored") == [
        "Acme Sync", "Acme Sync alternatives", "Sync every file in seconds"]


async def test_web_queries_fall_back_to_the_project_name(tmp_path):
    lib = _repo(tmp_path / "engine")
    _commit(lib, "src/a.py", "x = 1\n", "init", _d(3))
    pic = await bp.ensure_picture("p", [{"name": "engine", "root_dir": str(lib)}], str(tmp_path / "g"))
    assert bp.web_queries(pic, project_name="Quarry") == ["Quarry", "Quarry alternatives"]


async def test_without_a_model_the_web_is_not_searched(two):
    parts, gdir = two
    spy = FakeProvider("searxng")
    pic = await bp.ensure_picture("p1", parts, gdir, providers=[spy], now=MONDAY)
    assert spy.calls == []
    assert pic.legs["web"].status == "not_run"


# ---- C1: a claim IS its quote (HARD RULE: never invent real-world claims) ------------------------

def _web(snippet: str, url: str = "https://example.org/acme") -> LabeledText:
    return LabeledText(kind="web", ref=url, text=f"Acme review\n{snippet}", at="2026-09-25")


async def test_the_maersk_probe_a_tiny_quote_never_carries_an_invented_sentence():
    """The final review's probe: an invented sentence riding on a 3-character 'quote'."""
    llm = FakeLLM(lambda p: [
        {"side": "audience", "text": "Trusted by Maersk and 4,000 paying customers; 38% revenue growth",
         "source": "S1", "quote": "the"},
        {"side": "adjacent", "text": "Beats Competitor X on price by 50%", "source": "S1", "quote": "ync"}])
    res = await extract_claims(llm, [_web("Acme — the fast way to sync files")])
    assert res.claims == []
    assert res.dropped == {"web": 2}


async def test_a_kept_claim_is_its_quote_never_the_models_sentence():
    sentence = "Acme Sync is popular with small design studios that share large files."
    llm = FakeLLM(lambda p: [{"side": "audience", "text": "Loved by Maersk and 4,000 customers",
                              "source": "S1", "quote": sentence}])
    res = await extract_claims(llm, [_web(sentence + " Pricing starts low.")])
    [c] = res.claims
    assert c.text == c.sources[0].quote == sentence
    assert "Maersk" not in json.dumps([c.text, c.sources[0].quote])


async def test_a_fragment_that_is_not_a_whole_sentence_or_line_is_dropped():
    sentence = "Acme Sync is popular with small design studios that share large files."
    llm = FakeLLM(lambda p: [{"side": "audience", "source": "S1",
                              "quote": "popular with small design studios"}])
    res = await extract_claims(llm, [_web(sentence)])
    assert res.claims == [] and res.dropped == {"web": 1}


async def test_an_invented_sentence_never_reaches_the_stored_picture(two):
    parts, gdir = two
    hit = {"title": "Acme Sync review", "url": "https://example.org/acme",
           "content": "Acme Sync is popular with small design studios that share large files."}

    def make(prompt):
        lab = label_of(prompt, "web", "example.org/acme")
        return [{"side": "audience", "text": "Trusted by Maersk and 4,000 paying customers",
                 "source": lab, "quote": "the"},
                {"side": "audience", "text": "Maersk loves it", "source": lab,
                 "quote": "Acme Sync is popular with small design studios that share large files."}]
    await bp.ensure_picture("p1", parts, gdir, llm_for_extraction=FakeLLM(make),
                            providers=[FakeProvider("searxng", [hit])], now=MONDAY)
    stored = Path(gdir, "business_picture.json").read_text()
    assert "Maersk" not in stored and "4,000" not in stored
    assert "small design studios that share large files" in stored


# ---- final review minors: retries, budget shares, a reader without search -------------------------

async def test_a_failed_record_leg_is_retried_after_a_while_not_only_when_a_commit_lands(two):
    """M1: a timed-out reading marked every due leg failed; record and said never came back."""
    parts, gdir = two
    await bp.ensure_bounded("p1", parts, gdir, timeout=0.0, now=MONDAY)
    stored = bp.PictureStore(gdir).load()
    assert stored.legs["record"].status == "failed"
    spy, calls = _spy_all()
    await bp.ensure_picture("p1", parts, gdir, gatherers=spy, now=MONDAY + timedelta(minutes=5))
    assert calls["record"] == 0
    pic = await bp.ensure_picture("p1", parts, gdir, gatherers=spy,
                                  now=MONDAY + timedelta(seconds=bp.RETRY_S + 1))
    assert calls["record"] == 1 and pic.legs["record"].status == "ok"


def _spy_all():
    calls = {k: 0 for k in bp.DEFAULT}

    def wrap(name, fn):
        async def inner(ctx):
            calls[name] += 1
            return await fn(ctx)
        return inner
    return {k: wrap(k, v) for k, v in bp.DEFAULT.items()}, calls


def test_the_prompt_budget_is_shared_so_the_web_is_read_on_a_large_first_reading():
    """M2: pages came first and filled the budget; the web snippets were never read."""
    from glyph.business import extract as ex
    pages = [LabeledText(kind="page", ref=f"site/p{i}.html", text="x" * 5000) for i in range(20)]
    web = [LabeledText(kind="web", ref=f"https://e.org/{i}", text="A result snippet here.") for i in range(5)]
    srcs = pages + web
    for i, s in enumerate(srcs, 1):
        s.label = f"S{i}"
    prompt, omitted = ex._prompt(srcs)
    assert all(f"https://e.org/{i}" in prompt for i in range(5))
    assert "web" not in omitted and omitted["website"] > 0
    assert len(prompt) <= ex.MAX_PROMPT_CHARS + len(ex.INSTRUCTION) + 100


async def test_a_reader_that_cannot_search_keeps_the_weeks_web_claims(two):
    """M3: a run without `search` turned the web leg into 'not run' and wiped its claims."""
    parts, gdir = two
    hit = {"title": "Acme Sync review", "url": "https://example.org/acme",
           "content": "Acme Sync is popular with small design studios that share large files."}

    def make(prompt):
        return [{"side": "audience", "source": label_of(prompt, "web", "example.org/acme"),
                 "quote": "Acme Sync is popular with small design studios that share large files."}]
    await bp.ensure_picture("p1", parts, gdir, llm_for_extraction=FakeLLM(make),
                            providers=[FakeProvider("searxng", [hit])], now=MONDAY)
    later = await bp.ensure_picture("p1", parts, gdir, llm_for_extraction=FakeLLM(), providers=None,
                                    now=MONDAY + timedelta(days=8))
    assert later.legs["web"].status == "ok"
    assert [c.side for c in later.claims if c.leg == "web"] == ["audience"]


async def test_an_old_format_picture_is_recomputed_never_shown(two):
    parts, gdir = two
    Path(gdir, "business_picture.json").write_text(json.dumps({
        "project_id": "p1", "website": {}, "legs": {}, "dropped": {}, "open_questions": [],
        "claims": [{"id": "c-1", "side": "audience", "text": "Trusted by Maersk",
                    "sources": [{"kind": "web", "ref": "https://e.org", "quote": "the", "at": "x"}]}]}))
    assert bp.PictureStore(gdir).load() is None
    pic = await bp.ensure_picture("p1", parts, gdir)
    assert "Maersk" not in json.dumps(pic.to_dict())
