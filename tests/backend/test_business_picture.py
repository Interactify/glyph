"""The business picture: a code-derived record, a source on every claim, recomputed only when its
sources change (docs/harness.md Ring 3: "A derived picture … Recomputed when its sources change;
never edited by hand"; "Only sourced claims").

Every test runs on temporary git repositories — never a real project — and checks nothing is
written to any of them. No model, no web.
"""
from __future__ import annotations

import asyncio
import html
import os
import re
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from glyph.business import picture as bp
from glyph.knowledge.business_picture import Claim, PictureStore, Source
from glyph.knowledge.project_facts import ProjectFacts
from glyph.tools import release_gap as rg

NOW = datetime.now(timezone.utc)


def _d(days_ago: int) -> str:
    return (NOW - timedelta(days=days_ago)).replace(microsecond=0).isoformat()


def _git(root: Path, *args: str, date: str | None = None) -> str:
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    if date:
        env.update(GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
    return subprocess.run(["git", "-C", str(root), *args], env=env, check=True,
                          capture_output=True, text=True).stdout


def _repo(root: Path) -> Path:
    root.mkdir(parents=True)
    _git(root, "init", "-q", "-b", "main")
    return root


def _commit(root: Path, rel: str, body: str, msg: str, date: str) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(body)
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", msg, date=date)


def _status(root: Path) -> tuple[str, str]:
    return (_git(root, "status", "--porcelain", "--untracked-files=all"), _git(root, "rev-parse", "HEAD"))


@pytest.fixture(autouse=True)
def _no_gh(monkeypatch):
    """No test reaches a real GitHub."""
    real = shutil.which
    monkeypatch.setattr(rg.shutil, "which", lambda name, *a, **k: None if name == "gh" else real(name, *a, **k))


@pytest.fixture
def two(tmp_path):
    site = _repo(tmp_path / "repos" / "acme-site")
    _commit(site, "index.html",
            "<html><head><title>Acme Sync | fast files</title></head>\n<body>\n"
            "<h1>Sync every file in seconds</h1>\n<p>Words.</p>\n<h2>Built for small teams</h2>\n"
            "</body></html>\n", "home", _d(20))
    _commit(site, "about.md", "# About\n\nText here.\n\n## Why we built Acme Sync at all\n\nMore.\n", "about", _d(19))
    api = _repo(tmp_path / "repos" / "api")
    _commit(api, "README.md", "# Acme API\n\n## Upload files of any size\n\nx\n\n## Share links that expire later\n", "readme", _d(30))
    _commit(api, "src/upload.txt", "u", "feat: resumable uploads", _d(10))
    _commit(api, "src/share.txt", "s", "feat: share links expire", _d(5))
    parts = [{"name": "acme-site", "root_dir": str(site)}, {"name": "api", "root_dir": str(api)}]
    glyph_dir = tmp_path / "glyph-project"
    glyph_dir.mkdir()
    return parts, str(glyph_dir)


def _visible(line: str) -> str:
    line = re.sub(r"<[^>]+>", " ", line)
    line = re.sub(r"^\s*#+\s*", "", line)
    return re.sub(r"\s+", " ", html.unescape(line)).strip().casefold()


def _spy(gatherers):
    calls: dict[str, int] = {k: 0 for k in gatherers}

    def wrap(name, fn):
        async def inner(ctx):
            calls[name] += 1
            return await fn(ctx)
        return inner
    return {k: wrap(k, v) for k, v in gatherers.items()}, calls


# ---- what the picture holds ------------------------------------------------------------------------

async def test_two_parts_website_is_derived_and_promises_cite_their_line(two):
    parts, gdir = two
    pic = await bp.ensure_picture("p1", parts, gdir)
    assert pic.website["part"] == "acme-site"
    assert pic.website["source"].startswith("derived")
    assert pic.legs["website"].status == "ok"
    promises = [c for c in pic.claims if c.side == "promise"]
    assert {c.text for c in promises} >= {"Sync every file in seconds", "Built for small teams",
                                          "Why we built Acme Sync at all"}
    # A heading too short to stand as a claim is left out — and the leg says so.
    assert "About" not in {c.text for c in promises}
    assert "1 heading under 20 characters left out" in pic.legs["website"].why
    assert all(c.text == c.sources[0].quote for c in pic.claims)
    for c in pic.claims:
        assert c.sources, c
    for c in promises:
        src = c.sources[0]
        assert src.kind == "page"
        part, rest = src.ref.split("/", 1)
        rel, line = rest.rsplit(":", 1)
        root = next(p["root_dir"] for p in parts if p["name"] == part)
        text = Path(root, rel).read_text().splitlines()[int(line) - 1]
        assert src.quote.casefold() in _visible(text), (src.ref, text)
    caps = {c.text for c in pic.claims if c.side == "capability"}
    assert caps >= {"Upload files of any size", "Share links that expire later"}
    shipped = [c for c in pic.claims if c.side == "shipped"]
    assert [c.text for c in shipped][:2] == ["feat: share links expire", "feat: resumable uploads"]
    assert all(s.sources[0].kind == "commit" and "@" in s.sources[0].ref for s in shipped)
    assert pic.legs["web"].status == "not_run"
    assert PictureStore(gdir).load().to_dict() == pic.to_dict()


async def test_single_repository_site_is_both_website_and_product(tmp_path):
    site = _repo(tmp_path / "shopfront")
    _commit(site, "index.html", "<h1>Handmade shoes from our workshop</h1>\n", "home", _d(3))
    _commit(site, "pages/contact.html", "<h2>Visit the workshop in town</h2>\n", "contact", _d(2))
    _commit(site, "README.md", "# Shopfront, the shop website\n\n## Deploying it to the server\n", "readme", _d(1))
    gdir = tmp_path / "g"
    pic = await bp.ensure_picture("p", [{"name": "shopfront", "root_dir": str(site)}], str(gdir))
    assert pic.website["part"] == "shopfront"
    assert "one repository" in pic.website["source"]
    assert {c.text for c in pic.claims if c.side == "promise"} >= {"Handmade shoes from our workshop",
                                                                   "Visit the workshop in town"}
    assert {c.text for c in pic.claims if c.side == "capability"} >= {"Shopfront, the shop website",
                                                                      "Deploying it to the server"}


async def test_single_repository_that_is_not_a_site_has_no_website_leg(tmp_path):
    lib = _repo(tmp_path / "engine")
    _commit(lib, "src/a.py", "x = 1\n", "init", _d(3))
    _commit(lib, "src/b.py", "y = 2\n", "more", _d(2))
    _commit(lib, "README.md", "# Engine\n", "readme", _d(1))
    gdir = tmp_path / "g"
    pic = await bp.ensure_picture("p", [{"name": "engine", "root_dir": str(lib)}], str(gdir))
    assert pic.website == {}
    leg = pic.legs["website"]
    assert leg.status == "none"
    assert "0% of its files are pages or content" in leg.why
    assert not [c for c in pic.claims if c.side == "promise"]
    # Nobody was asked: no answer and no question was recorded anywhere.
    assert not (gdir / "project_facts.json").exists()


async def test_no_parts_uses_root_dir(db, tmp_path):
    root = _repo(tmp_path / "solo")
    _commit(root, "README.md", "# Solo\n", "readme", _d(1))
    await db.create_project("px", "Solo Project", root_dir=str(root))
    parts = await bp.picture_parts(db, "px")
    assert parts == [{"name": "Solo Project", "root_dir": str(root)}]
    await db.create_part("px", "api", str(root))
    assert [p["name"] for p in await bp.picture_parts(db, "px")] == ["api"]


# ---- recomputed only when its sources change ------------------------------------------------------

async def test_unchanged_sources_recompute_nothing(two):
    parts, gdir = two
    await bp.ensure_picture("p1", parts, gdir)
    spy, calls = _spy(bp.DEFAULT)
    await bp.ensure_picture("p1", parts, gdir, gatherers=spy)
    assert calls == {k: 0 for k in calls}


async def test_a_commit_in_the_api_recomputes_product_and_record_only(two):
    parts, gdir = two
    await bp.ensure_picture("p1", parts, gdir)
    _commit(Path(parts[1]["root_dir"]), "src/new.txt", "n", "feat: shared team folders", _d(0))
    spy, calls = _spy(bp.DEFAULT)
    pic = await bp.ensure_picture("p1", parts, gdir, gatherers=spy)
    assert calls == {"website": 0, "product": 1, "record": 1, "said": 0, "web": 0}
    assert "feat: shared team folders" in {c.text for c in pic.claims if c.side == "shipped"}
    assert {c.text for c in pic.claims if c.side == "promise"}      # kept, not recomputed away


async def test_a_commit_in_the_site_recomputes_the_website_leg(two):
    parts, gdir = two
    await bp.ensure_picture("p1", parts, gdir)
    _commit(Path(parts[0]["root_dir"]), "pricing.md", "# Pricing for teams of any size\n", "pricing", _d(0))
    spy, calls = _spy(bp.DEFAULT)
    pic = await bp.ensure_picture("p1", parts, gdir, gatherers=spy)
    assert calls["website"] == 1 and calls["said"] == 0
    assert "Pricing for teams of any size" in {c.text for c in pic.claims if c.side == "promise"}


async def test_a_new_answer_recomputes_said(two):
    parts, gdir = two
    await bp.ensure_picture("p1", parts, gdir)
    ProjectFacts(gdir).set("audience", "small design studios", source="asked")
    spy, calls = _spy(bp.DEFAULT)
    pic = await bp.ensure_picture("p1", parts, gdir, gatherers=spy)
    assert calls == {"website": 0, "product": 0, "record": 0, "said": 1, "web": 0}
    said = [c for c in pic.claims if c.side == "answer"]
    assert [(c.text, c.sources[0].kind, c.sources[0].ref) for c in said] == [
        ("small design studios", "fact", "audience")]


async def test_two_concurrent_ensures_compute_once(two):
    parts, gdir = two
    spy, calls = _spy(bp.DEFAULT)
    a, b = await asyncio.gather(bp.ensure_picture("p1", parts, gdir, gatherers=spy),
                                bp.ensure_picture("p1", parts, gdir, gatherers=spy))
    assert calls == {k: 1 for k in calls}
    assert a.to_dict() == b.to_dict()


async def test_nothing_is_written_to_any_repository(two):
    parts, gdir = two
    before = {p["name"]: _status(Path(p["root_dir"])) for p in parts}
    await bp.ensure_picture("p1", parts, gdir)
    ProjectFacts(gdir).set("audience", "teams", source="asked")
    await bp.ensure_picture("p1", parts, gdir)
    assert {p["name"]: _status(Path(p["root_dir"])) for p in parts} == before


async def test_a_remembered_website_part_is_honoured(two):
    parts, gdir = two
    facts = ProjectFacts(gdir)
    facts.set(rg.FACT_KEY, "api", source="asked")
    facts.set(rg.PARTS_KEY, '["acme-site", "api"]', source="asked")
    pic = await bp.ensure_picture("p1", parts, gdir)
    assert pic.website["part"] == "api"
    assert pic.website["source"].startswith("the person said on")
    # The product is what is not the website: acme-site's README-less repo gives no capability.
    assert not [c for c in pic.claims if c.side == "capability"]


async def test_corrupt_picture_is_quarantined_and_recomputed(two):
    parts, gdir = two
    Path(gdir, "business_picture.json").write_text("{not json")
    pic = await bp.ensure_picture("p1", parts, gdir)
    assert Path(gdir, "business_picture.json.bak").read_text() == "{not json"
    assert pic.legs["website"].status == "ok"
    assert PictureStore(gdir).load() is not None


def test_claim_without_source_is_impossible():
    with pytest.raises(ValueError):
        Claim(id="c-x", side="promise", text="Fast", sources=())
    with pytest.raises(ValueError):
        Claim.make("promise", [])
    c = Claim.make("promise", [Source("page", "s/index.html:3", "Fast", "2026-09-25")])
    assert c.text == "Fast" and c.id.startswith("c-")
    # A claim IS its quote: a sentence of its own cannot be stored at all.
    with pytest.raises(ValueError):
        Claim(id="c-y", side="promise", text="Trusted by Maersk",
              sources=(Source("page", "s/index.html:3", "Fast", "2026-09-25"),))
