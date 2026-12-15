"""One release PR per repository, from the branch Glyph works on into the default branch — kept up to
date by code after every Glyph merge, and never merged by Glyph."""
from __future__ import annotations

import pytest_asyncio

from glyph.github import desk_release
from glyph.persistence.db import Database
from tests.backend.desk_fakes import FakeGH


@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    yield d
    await d.close()


REPO = {"slug": "o__r", "desk_branch": "beta", "default_branch": "main"}


def _merged(gh, n, issue):
    gh.prs[n] = {"head": f"glyph/fix-{issue}", "base": "beta", "title": f"Fix #{issue}: thing {issue} (#{n})",
                 "body": "", "merged": True}


async def test_opens_release_when_ahead(db):
    gh = FakeGH()
    _merged(gh, 101, 3)
    await db.put_desk_issue("o__r", 3, state="shipped", pr_number=101, fix_sha="merge101")
    await desk_release.refresh(gh, REPO, db=db)
    rel = [n for n, p in gh.prs.items() if p["head"] == "beta" and p["base"] == "main"]
    assert len(rel) == 1 and gh.prs[rel[0]]["title"] == "Release: beta → main"
    assert "- #3 thing 3 (#101)" in gh.prs[rel[0]]["body"]


async def test_rewrites_body_listing_fixes(db):
    gh = FakeGH()
    _merged(gh, 101, 3)
    await db.put_desk_issue("o__r", 3, state="shipped", pr_number=101, fix_sha="merge101")
    await desk_release.refresh(gh, REPO, db=db)
    _merged(gh, 102, 4)
    gh.prs[102]["title"] = "an ordinary commit"
    await desk_release.refresh(gh, REPO, db=db)
    rel = [n for n, p in gh.prs.items() if p["head"] == "beta"]
    assert len(rel) == 1
    body = gh.prs[rel[0]]["body"]
    assert "- #3 thing 3 (#101)" in body and "1 other commit(s)" in body


async def test_nothing_when_not_ahead(db):
    gh = FakeGH()
    await desk_release.refresh(gh, REPO, db=db)
    assert gh.prs == {}


async def test_never_for_default_branch(db):
    gh = FakeGH()
    _merged(gh, 101, 3)
    await desk_release.refresh(gh, {**REPO, "desk_branch": "main"}, db=db)
    assert not [p for p in gh.prs.values() if p["head"] == "main"]


async def test_release_is_never_merged(db):
    gh = FakeGH()
    _merged(gh, 101, 3)
    await desk_release.refresh(gh, REPO, db=db)
    await desk_release.refresh(gh, REPO, db=db)
    assert not any(c[0] == "merge" for c in gh.calls)
