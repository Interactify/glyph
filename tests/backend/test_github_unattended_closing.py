"""merge_pr and close_issue in a run nobody is watching: refused unless the repository's own ship
switch — the one that already lets autopilot merge (project delivery='ship' AND the repo at 'auto')
— is on. A heavier write than a comment keeps the person's existing yes; it gets no new implicit one.
No GitHub is contacted: these tests drive the approver alone."""
from __future__ import annotations

import pytest
import pytest_asyncio

from glyph.agent.github_gate import make_github_approver
from glyph.persistence.db import Database


@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    try:
        yield d
    finally:
        await d.close()


def _approver(db, *, unattended: bool, notices: list):
    from glyph.agent.engine import answer_unattended
    return make_github_approver(
        db=db, approvals=None, emit=notices.append, is_auto_approved=lambda: unattended,
        unattended=(lambda gate, what: answer_unattended(notices.append, gate, what))
        if unattended else None,
        is_unattended=lambda: unattended)


async def _repo(db, *, level="auto", ship=False):
    await db.add_github_repo("o__r", "https://github.com/o/r", "/x", "main", autonomy_level=level,
                             project_id="p1")
    await db.set_autopilot("p1", delivery="ship" if ship else "branch")


@pytest.mark.parametrize("action", ["merge_pr", "close_issue"])
async def test_unattended_closing_writes_are_refused_without_the_ship_switch(db, action):
    await _repo(db, level="auto", ship=False)
    notices = []
    assert await _approver(db, unattended=True, notices=notices)("o__r", action, "#7") is False
    assert any("ship" in getattr(n, "message", "") for n in notices)


@pytest.mark.parametrize("action", ["merge_pr", "close_issue"])
async def test_unattended_closing_writes_need_the_repo_at_auto_too(db, action):
    await _repo(db, level="propose", ship=True)
    assert await _approver(db, unattended=True, notices=[])("o__r", action, "#7") is False


@pytest.mark.parametrize("action", ["merge_pr", "close_issue"])
async def test_unattended_closing_writes_pass_when_the_ship_switch_is_on(db, action):
    await _repo(db, level="auto", ship=True)
    assert await _approver(db, unattended=True, notices=[])("o__r", action, "#7") is True


async def test_lighter_writes_keep_the_unattended_yes(db):
    await _repo(db, level="propose", ship=False)
    assert await _approver(db, unattended=True, notices=[])("o__r", "comment_issue", "#7") is True


@pytest.mark.parametrize("action", ["merge_pr", "close_issue"])
async def test_an_attended_auto_repo_still_merges(db, action):
    await _repo(db, level="auto", ship=False)
    assert await _approver(db, unattended=False, notices=[])("o__r", action, "#7") is True


def test_the_engine_wires_is_unattended_into_the_github_gate():
    import inspect

    from glyph.agent import engine
    src = inspect.getsource(engine)
    i = src.index("github_approver = make_github_approver(")
    assert "is_unattended=" in src[i:i + 600]
