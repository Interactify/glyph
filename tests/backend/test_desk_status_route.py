"""GET /api/projects/{id}/desk: what the issue desk saw, does and waits on, for Overview and Parts
(docs/superpowers/specs/2026-11-30-desk-status-design.md)."""
from __future__ import annotations

from fastapi.testclient import TestClient
from glyph import server


def _client(monkeypatch, tmp_path):
    monkeypatch.setattr(server.config, "DB_PATH", str(tmp_path / "s.db"))
    monkeypatch.setattr(server.config, "GLYPH_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(server.config, "GLOBAL_DIR", str(tmp_path / "home"))
    return TestClient(server.app)


async def _setup(db):
    await db.create_project("p1", "Acme")
    await db.create_project("p2", "Other")
    await db.add_github_repo("o__api", "https://github.com/o/api", "/tmp/x-api", "master")
    await db.set_desk("o__api", mode="fix", scope="all", branch="beta", project_id="p1")
    await db.add_github_repo("o__else", "https://github.com/o/else", "/tmp/x-else", "main")
    await db.set_desk("o__else", mode="investigate", scope="all", branch="main", project_id="p2")
    await db.put_desk_issue("o__api", 1, state="investigating", session_id="s1")
    await db.put_desk_issue("o__api", 2, state="proposed", pr_number=7)
    await db.put_desk_issue("o__api", 3, state="seen")
    await db.put_desk_issue("o__api", 4, state="closed")
    await db.put_desk_issue("o__api", 5, state="queued")


def test_it_lists_the_projects_desk_repos_and_their_issues(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as client:
        client.portal.call(_setup, server.app.state.db)
        server.app.state.issue_desk.passes["o__api"] = {
            "checked_at": 1000.0, "ok": True, "error": "", "titles": {1: "Review link", 9: "Stranger"},
            "skipped": {9: "the author has no write access"}, "seen": 1}
        got = client.get("/api/projects/p1/desk").json()
    assert got["ok"] is True and [r["slug"] for r in got["repos"]] == ["o__api"]
    r = got["repos"][0]
    assert (r["mode"], r["branch"], r["checked_at"], r["ok"], r["seen"]) == ("fix", "beta", 1000.0, True, 1)
    assert r["hunt"] is False                                          # Fix issues, not Autopilot
    assert [i["number"] for i in r["issues"]] == [1, 2, 5]           # never seen / closed
    one = r["issues"][0]
    assert one["title"] == "Review link" and one["state"] == "investigating" and one["session_id"] == "s1"
    assert one["url"] == "https://github.com/o/api/issues/1"
    assert r["issues"][1]["title"] == "" and r["issues"][1]["pr_number"] == 7   # a title the pass did not see
    assert r["skipped"] == [{"number": 9, "title": "Stranger", "reason": "the author has no write access",
                             "url": "https://github.com/o/api/issues/9"}]


def test_a_repo_not_yet_checked_says_so(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as client:
        client.portal.call(_setup, server.app.state.db)
        server.app.state.issue_desk.passes.clear()
        r = client.get("/api/projects/p1/desk").json()["repos"][0]
    assert r["checked_at"] is None and r["ok"] is None and r["error"] == ""


def test_it_answers_without_a_desk(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as client:
        client.portal.call(_setup, server.app.state.db)
        desk = server.app.state.issue_desk
        try:
            del server.app.state.issue_desk
            got = client.get("/api/projects/p1/desk").json()
        finally:
            server.app.state.issue_desk = desk
    assert got["ok"] is True and [i["number"] for i in got["repos"][0]["issues"]] == [1, 2, 5]


def test_a_project_with_no_desk_repo_has_none(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as client:
        client.portal.call(_setup, server.app.state.db)
        client.portal.call(server.app.state.db.create_project, "p3", "Empty")
        got = client.get("/api/projects/p3/desk").json()
    assert got == {"ok": True, "poll_seconds": got["poll_seconds"], "error": None, "repos": [],
                   "start_containers": False}


def test_the_environment_and_a_stop_reason_are_shown_here_and_the_setting_saves(monkeypatch, tmp_path):
    """30/11: what the issue never says — how the app came up, why a run stopped — the tab does."""
    async def more(db):
        await _setup(db)
        await db.put_desk_issue("o__api", 6, state="stopped", stopped_why="the app would not start")
        await db.put_desk_issue("o__api", 5, stopped_why="an old stop, before it was queued again")
        await db.put_desk_issue("o__api", 9, state="proposed", stopped_why="the full test suite gave no result")
        await db.put_desk_issue("o__api", 8, state="deploy-wait", stopped_why="not deployed: api is ahead")
    with _client(monkeypatch, tmp_path) as client:
        client.portal.call(more, server.app.state.db)
        server.app.state.issue_desk.apps["o__api"] = {"at": 1000.0, "url": "", "why": "db: not running",
                                                     "containers_down": ["db"]}
        got = client.get("/api/projects/p1/desk").json()
        assert got["start_containers"] is False
        r = got["repos"][0]
        assert r["app"]["containers_down"] == ["db"] and r["app"]["why"] == "db: not running"
        by = {i["number"]: i for i in r["issues"]}
        assert by[6]["stopped_why"] == "the app would not start"
        assert by[5]["stopped_why"] == ""                       # a queued issue has nothing holding it
        assert by[9]["stopped_why"] == "the full test suite gave no result"   # why a person must merge it
        assert by[8]["stopped_why"] == "not deployed: api is ahead"   # why a merged fix is not on beta
        assert client.patch("/api/projects/p1", json={"desk_start_containers": True}).json()["ok"]
        assert client.get("/api/projects/p1/desk").json()["start_containers"] is True
        proj = client.portal.call(server.app.state.db.get_project, "p1")
        assert proj["desk_start_containers"] == 1


def test_it_says_when_the_brake_is_on_and_the_setting_releases_it(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as client:
        db = server.app.state.db

        async def three():
            await _setup(db)
            await db.set_desk("o__api", mode="fix", scope="all", branch="beta", project_id="p1", hunt=True)
            for _ in range(3):
                await db.count_desk_failure("o__api")
        client.portal.call(three)

        def braked():
            return client.get("/api/projects/p1/desk").json()["repos"][0]["braked"]
        assert braked() == 3
        assert client.post("/api/github/repos/o__api/hunts/now").json()["ok"] is False
        client.put("/api/github/repos/o__api/desk", json={"mode": "autopilot", "scope": "all", "branch": "beta",
                                                          "project_id": "p1"})
        assert braked() == 0


def test_the_setup_is_shown_and_can_be_tried_again(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as client:
        client.portal.call(_setup, server.app.state.db)
        assert client.get("/api/projects/p1/desk").json()["repos"][0]["setup"] is None

        async def missing(db):
            await db.put_desk_setup("o__api", state="missing", why="needs PHP 8.3 (composer.json)", at=5.0)
        client.portal.call(missing, server.app.state.db)
        got = client.get("/api/projects/p1/desk").json()["repos"][0]["setup"]
        assert got["state"] == "missing" and got["why"] == "needs PHP 8.3 (composer.json)"
        assert client.post("/api/github/repos/o__api/setup/retry").json() == {"ok": True}
        assert client.get("/api/projects/p1/desk").json()["repos"][0]["setup"] is None
        assert client.post("/api/github/repos/nope/setup/retry").status_code == 404
