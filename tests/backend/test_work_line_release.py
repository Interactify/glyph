"""Bringing the working line home.

The line's whole purpose is that work accumulates somewhere testable and then goes to production in
one reviewed step. Nothing in the code offered that step: `grep work_branch` found the branch being
set, cut from, targeted and counted — and never merged back. The user was left to do it by hand, in
every repository, which is exactly the "release line nobody merges back" the counter was added to
warn about. Warning about a dead end is not the same as opening the door.

A PR per repository, never an automatic merge: this is the one moment the change reaches
production, and it is the human's to approve.
"""
import pytest

from glyph.persistence.db import Database


class FakeRM:
    def __init__(self, ok=True):
        self.ok = ok
        self.calls = []

    async def push_and_open_pr(self, slug, branch, title, body, base=None):
        self.calls.append({"slug": slug, "head": branch, "base": base, "body": body})
        return ({"ok": True, "pr_url": f"https://github.com/{slug}/pull/9"} if self.ok
                else {"ok": False, "error": "no write access"})


@pytest.fixture
async def project(tmp_path, monkeypatch):
    from glyph import server
    code = tmp_path / "code"; code.mkdir()
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P", root_dir=str(code))
    await db.create_part("p1", "api", str(code), repo_slug="o__api")
    await db.set_autopilot("p1", work_branch="beta")
    server.app.state.db = db
    monkeypatch.setattr(server, "project_dir", lambda pid: str(tmp_path / "app"))
    return server


def _git(ahead):
    async def rc(argv, cwd):
        if argv[:2] == ["git", "symbolic-ref"]:
            return "refs/remotes/origin/main\n"
        if argv[:2] == ["git", "rev-parse"] and "--verify" in argv:
            return "abc\n"
        if argv[:3] == ["git", "rev-list", "--count"]:
            return f"{ahead}\n"
        return ""
    return rc


async def test_a_line_with_work_on_it_opens_a_pr_into_the_default_branch(project, monkeypatch):
    server = project
    monkeypatch.setattr(server, "_run_command", _git(4))
    rm = FakeRM()
    monkeypatch.setattr(server, "_repo_manager", lambda: rm)

    res = await server.release_work_branch("p1")
    assert res["ok"] is True
    assert rm.calls[0]["head"] == "beta" and rm.calls[0]["base"] == "main"
    assert res["opened"] and res["opened"][0]["part"] == "api"


async def test_a_line_with_nothing_on_it_opens_nothing(project, monkeypatch):
    server = project
    monkeypatch.setattr(server, "_run_command", _git(0))
    rm = FakeRM()
    monkeypatch.setattr(server, "_repo_manager", lambda: rm)

    res = await server.release_work_branch("p1")
    assert rm.calls == []
    assert res["ok"] is True and res["opened"] == []
    assert "nothing" in (res.get("note") or "").lower()


async def test_a_repository_that_refuses_the_push_is_named_not_swallowed(project, monkeypatch):
    server = project
    monkeypatch.setattr(server, "_run_command", _git(2))
    monkeypatch.setattr(server, "_repo_manager", lambda: FakeRM(ok=False))

    res = await server.release_work_branch("p1")
    assert res["ok"] is False
    assert any("api" in p and "no write access" in p for p in res["problems"])


async def test_a_project_with_no_line_has_nothing_to_release(project, monkeypatch):
    server = project
    await server.app.state.db.set_autopilot("p1", work_branch="")
    monkeypatch.setattr(server, "_run_command", _git(4))
    rm = FakeRM()
    monkeypatch.setattr(server, "_repo_manager", lambda: rm)

    res = await server.release_work_branch("p1")
    assert res["ok"] is False and rm.calls == []


async def test_release_can_be_limited_to_the_repositories_that_have_the_line(project, monkeypatch):
    """One repository without the line on GitHub hid Release for the whole project, including the
    ones that had it. The panel now releases the ready ones by name — and only those: a part that
    was not named is skipped, not pushed and opened behind the user's back."""
    server = project
    await server.app.state.db.create_part("p1", "web", str(server.project_dir("p1")), repo_slug="o__web")
    monkeypatch.setattr(server, "_run_command", _git(4))
    rm = FakeRM()
    monkeypatch.setattr(server, "_repo_manager", lambda: rm)

    res = await server.release_work_branch("p1", server.WorkLineRelease(parts=["api"]))
    assert [c["slug"] for c in rm.calls] == ["o__api"]
    assert [o["part"] for o in res["opened"]] == ["api"]
    assert "web" in res["skipped"]
