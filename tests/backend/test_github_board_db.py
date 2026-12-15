"""Issue-board data model: issue→run link, PR outcome capture, latest-run-per-issue query."""
import pytest_asyncio
from glyph.persistence.db import Database


@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    try:
        yield d
    finally:
        await d.close()


async def _gh_session(db, sid, issue=None, action=None):
    await db.create_session(sid, "github__o/n", sid, kind="github")
    if issue is not None:
        await db.set_session_github(sid, issue=issue, action=action)


async def test_latest_run_per_issue_wins(db):
    await db.create_project("github__o/n", "o/n")
    await _gh_session(db, "s-old", issue=42, action="fix")
    await _gh_session(db, "s-new", issue=42, action="fix")  # same second → rowid breaks the tie
    runs = await db.github_runs_for_project("github__o/n")
    assert runs[42]["session_id"] == "s-new"


async def test_pr_outcome_captured(db):
    await db.create_project("github__o/n", "o/n")
    await _gh_session(db, "s1", issue=42, action="fix")
    await db.set_session_github("s1", pr_number=123, pr_url="https://github.com/o/n/pull/123")
    runs = await db.github_runs_for_project("github__o/n")
    assert runs[42]["pr"] == {"number": 123, "url": "https://github.com/o/n/pull/123"}
    assert runs[42]["action"] == "fix"


async def test_running_issue_has_no_pr(db):
    await db.create_project("github__o/n", "o/n")
    await _gh_session(db, "s1", issue=7, action="triage")
    await db.set_session_status("s1", "running")
    runs = await db.github_runs_for_project("github__o/n")
    assert runs[7]["pr"] is None and runs[7]["status"] == "running"


async def test_issue_without_run_absent(db):
    await db.create_project("github__o/n", "o/n")
    await _gh_session(db, "s1", issue=42, action="fix")
    runs = await db.github_runs_for_project("github__o/n")
    assert 99 not in runs  # an issue with no dispatched run has no entry


async def test_capture_github_pr_parses_number(db):
    from types import SimpleNamespace
    from glyph.agent.engine import Engine
    await db.create_project("github__o/n", "o/n")
    await _gh_session(db, "s1", issue=42, action="fix")
    events = [
        SimpleNamespace(type="tool_call_result", tool="files", result={"ok": True}),
        SimpleNamespace(type="tool_call_result", tool="github",
                        result={"ok": True, "pr_url": "https://github.com/o/n/pull/77"}),
    ]
    await Engine._capture_github_pr(SimpleNamespace(db=db), "s1", events)
    runs = await db.github_runs_for_project("github__o/n")
    assert runs[42]["pr"] == {"number": 77, "url": "https://github.com/o/n/pull/77"}


async def test_capture_github_pr_noop_without_pr(db):
    from types import SimpleNamespace
    from glyph.agent.engine import Engine
    await db.create_project("github__o/n", "o/n")
    await _gh_session(db, "s1", issue=42, action="triage")
    events = [SimpleNamespace(type="tool_call_result", tool="github", result={"ok": True})]
    await Engine._capture_github_pr(SimpleNamespace(db=db), "s1", events)
    runs = await db.github_runs_for_project("github__o/n")
    assert runs[42]["pr"] is None


async def test_partial_update_keeps_existing(db):
    await db.create_project("github__o/n", "o/n")
    await _gh_session(db, "s1", issue=42, action="fix")
    await db.set_session_github("s1", pr_url="https://github.com/o/n/pull/5", pr_number=5)
    runs = await db.github_runs_for_project("github__o/n")
    # issue/action from the first call survive the PR-only second call
    assert runs[42]["action"] == "fix"
    assert runs[42]["pr"]["number"] == 5
