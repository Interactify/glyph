from fastapi.testclient import TestClient
from glyph import server


def _client(monkeypatch, tmp_path):
    monkeypatch.setattr(server.config, "DB_PATH", str(tmp_path / "s.db"))
    monkeypatch.setattr(server.config, "GLYPH_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(server.config, "GLOBAL_DIR", str(tmp_path / "home"))
    return TestClient(server.app)


def _fake_github(monkeypatch, fake=None):
    """Point server._github_auth at a fake GitHub — a status check must never reach the real one."""
    from glyph.github.app_auth import GithubAuth
    from tests.backend.github_app_fakes import FakeGitHubApp
    fake = fake or FakeGitHubApp()
    auth = GithubAuth(lambda: server.LLM_SETTINGS.get("github_apps") or {},
                      lambda: server.LLM_SETTINGS.get("github_bot_token", ""),
                      pat_identity_getter=server._pat_identity, transport=fake.transport,
                      save_app=server._save_github_app)
    monkeypatch.setattr(server, "_GITHUB_AUTH", auth)
    return fake


def test_token_set_and_status(monkeypatch, tmp_path):
    # The PUT writes the process-wide server.LLM_SETTINGS; pin the key so monkeypatch restores it —
    # a leaked token made every later test in this worker see a configured GitHub credential.
    monkeypatch.setitem(server.LLM_SETTINGS, "github_bot_token", "")
    monkeypatch.setitem(server.LLM_SETTINGS, "github_apps", {})
    _fake_github(monkeypatch).pat_good = "ghp_x"
    with _client(monkeypatch, tmp_path) as client:
        st = client.get("/api/github/status").json()
        assert st["configured"] is False
        assert client.put("/api/github/token", json={"token": "ghp_x"}).json()["ok"] is True
        st2 = client.get("/api/github/status").json()
        assert st2["configured"] is True
        assert "token" not in st2                    # never echoed back


def test_repos_list_empty(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as client:
        assert client.get("/api/github/repos").json() == []


def test_sync_route_404s_on_unknown_slug(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as client:
        res = client.post("/api/github/repos/does__notexist/sync")
        assert res.status_code == 404
        assert res.json()["ok"] is False


def test_autonomy_route_validates_value(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as client:
        # a bad level is rejected...
        bad = client.put("/api/github/repos/a__b/autonomy", json={"level": "nope"})
        assert bad.status_code == 400
        # ...a good level on a not-yet-cloned slug is an idempotent no-op UPDATE (200 ok)
        good = client.put("/api/github/repos/a__b/autonomy", json={"level": "auto"})
        assert good.status_code == 200 and good.json()["ok"] is True


def test_list_repo_issues(monkeypatch, tmp_path):
    class M:
        async def list_issues(self, slug, state="open"):
            return {"ok": True, "issues": [{"number": 1, "title": "t"}]}
    with _client(monkeypatch, tmp_path) as client:
        monkeypatch.setattr(server, "_repo_manager", lambda: M())
        r = client.get("/api/github/repos/o__r/issues")
        assert r.status_code == 200
        assert r.json()["issues"][0]["number"] == 1


def test_dispatch_issue_action(monkeypatch, tmp_path):
    async def fake_dispatch(db, engine, slug, number, action):
        return "sess1"
    with _client(monkeypatch, tmp_path) as client:
        monkeypatch.setattr("glyph.github.dispatch.dispatch_issue_run", fake_dispatch)
        r = client.post("/api/github/repos/o__r/issues/4/fix")
        assert r.status_code == 200 and r.json()["session_id"] == "sess1"
        assert r.json()["project_id"]  # returned so the UI can open the session
        bad = client.post("/api/github/repos/o__r/issues/4/nope")
        assert bad.status_code == 400


def test_list_repo_pulls(monkeypatch, tmp_path):
    class M:
        async def list_prs(self, slug, state="open"):
            return {"ok": True, "pulls": [{"number": 7, "title": "feat"}]}
    with _client(monkeypatch, tmp_path) as client:
        monkeypatch.setattr(server, "_repo_manager", lambda: M())
        r = client.get("/api/github/repos/o__r/pulls")
        assert r.status_code == 200 and r.json()["pulls"][0]["number"] == 7


def test_dispatch_pr_action(monkeypatch, tmp_path):
    async def fake(db, engine, slug, number, action):
        return "prsess"
    with _client(monkeypatch, tmp_path) as client:
        monkeypatch.setattr("glyph.github.dispatch.dispatch_pr_run", fake)
        r = client.post("/api/github/repos/o__r/pulls/7/review")
        assert r.status_code == 200 and r.json()["session_id"] == "prsess"
        assert client.post("/api/github/repos/o__r/pulls/7/nope").status_code == 400


def test_dispatch_review(monkeypatch, tmp_path):
    async def fake(db, engine, slug):
        return "revsess"
    with _client(monkeypatch, tmp_path) as client:
        monkeypatch.setattr("glyph.github.dispatch.dispatch_review_run", fake)
        r = client.post("/api/github/repos/o__r/review")
        assert r.status_code == 200 and r.json()["session_id"] == "revsess"


def test_repo_manager_uses_workspace_setting(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as client:  # noqa: F841 (client sets app.state.db)
        monkeypatch.setitem(server.LLM_SETTINGS, "workspace", "/tmp/custom-ws")
        assert server._repo_manager().workspace == "/tmp/custom-ws"
        monkeypatch.setitem(server.LLM_SETTINGS, "workspace", "")   # empty → default
        assert server._repo_manager().workspace == server.config.DEFAULT_WORKSPACE


def test_saving_the_token_names_the_bot_on_glyphs_commits(monkeypatch, tmp_path):
    from glyph.github import coauthor
    from glyph.github.manager import RepoManager
    for k in ("github_bot_token", "github_bot_login", "github_bot_id"):
        monkeypatch.setitem(server.LLM_SETTINGS, k, "")

    async def identity(self, **_kw):
        return ("glyphy-bot", 32930355)
    monkeypatch.setattr(RepoManager, "identity", identity)
    with _client(monkeypatch, tmp_path) as client:
        res = client.put("/api/github/token", json={"token": "ghp_x"}).json()
        assert res["bot_login"] == "glyphy-bot"
        assert coauthor.trailer() == (
            "Co-Authored-By: Glyph <32930355+glyphy-bot@users.noreply.github.com>")

        async def offline(self, **_kw):
            return None
        monkeypatch.setattr(RepoManager, "identity", offline)
        # a new token GitHub cannot confirm: the old account is not this token's, so no line
        client.put("/api/github/token", json={"token": "ghp_other"})
        assert coauthor.trailer() == ""
    coauthor.configure(None, None)


async def test_an_offline_boot_keeps_the_cached_bot(monkeypatch):
    from glyph.github import coauthor
    from glyph.github.manager import RepoManager
    monkeypatch.setitem(server.LLM_SETTINGS, "github_bot_login", "glyphy-bot")
    monkeypatch.setitem(server.LLM_SETTINGS, "github_bot_id", "7")

    async def offline(self, **_kw):
        return None
    monkeypatch.setattr(RepoManager, "identity", offline)
    server._apply_bot_identity()
    assert await server._refresh_bot_identity(keep_on_failure=True) == "glyphy-bot"
    assert coauthor.trailer().endswith("<7+glyphy-bot@users.noreply.github.com>")
    coauthor.configure(None, None)


def test_status_reports_rejected_token_not_connected(monkeypatch, tmp_path):
    monkeypatch.setitem(server.LLM_SETTINGS, "github_bot_token", "ghp_dead")
    monkeypatch.setitem(server.LLM_SETTINGS, "github_apps", {})
    _fake_github(monkeypatch)
    with _client(monkeypatch, tmp_path) as client:
        st = client.get("/api/github/status").json()
        assert st["configured"] is False
        assert st["connections"] == [{"kind": "token", "owner": "", "state": "rejected", "bot_login": None}]


async def test_a_rejected_boot_clears_the_cached_bot(monkeypatch):
    from glyph.github import coauthor
    from glyph.github.manager import RepoManager
    from glyph.github.app_auth import AppError
    monkeypatch.setitem(server.LLM_SETTINGS, "github_bot_login", "glyphy-bot")
    monkeypatch.setitem(server.LLM_SETTINGS, "github_bot_id", "7")
    monkeypatch.setitem(server.LLM_SETTINGS, "github_apps", {})

    async def rejected(self, *, raise_rejected=False):
        if raise_rejected:
            raise AppError("rejected", "HTTP 401")
        return None
    monkeypatch.setattr(RepoManager, "identity", rejected)
    server._apply_bot_identity()
    monkeypatch.setattr(server.app.state, "db", _NoDB(), raising=False)
    assert await server._refresh_bot_identity(keep_on_failure=True) is None
    assert server.LLM_SETTINGS["github_bot_login"] == "" and coauthor.trailer() == ""
    coauthor.configure(None, None)


class _NoDB:
    async def set_setting(self, *_a):
        return None


def test_apps_never_in_settings_response(monkeypatch, tmp_path):
    from tests.backend.github_app_fakes import FakeGitHubApp
    fake = FakeGitHubApp()
    monkeypatch.setitem(server.LLM_SETTINGS, "github_apps", {"o": fake.record("o")})
    with _client(monkeypatch, tmp_path) as client:
        got = client.get("/api/settings").json()
        assert "github_apps" not in got and fake.pem.splitlines()[1] not in str(got)
        assert got["github_apps_set"] is True


def test_status_lists_repo_connection(monkeypatch, tmp_path):
    from tests.backend.github_app_fakes import FakeGitHubApp
    fake = FakeGitHubApp()
    fake.install("o", ["o/a"])
    monkeypatch.setitem(server.LLM_SETTINGS, "github_bot_token", "")
    monkeypatch.setitem(server.LLM_SETTINGS, "github_apps", {"o": fake.record("o")})
    _fake_github(monkeypatch, fake)
    with _client(monkeypatch, tmp_path) as client:
        db = server.app.state.db
        client.portal.call(db.add_github_repo, "o__a", "https://github.com/o/a", "/tmp/a", "main")
        client.portal.call(db.add_github_repo, "o__b", "https://github.com/o/b", "/tmp/b", "main")
        st = client.get("/api/github/status").json()
        assert st["repos"] == {"o__a": "app", "o__b": "none"}
        assert st["configured"] is True
        assert st["connections"][0]["state"] == "ok" and st["connections"][0]["repos"] == 1


async def test_one_app_names_glyphs_commits(monkeypatch):
    from glyph.github import coauthor
    from tests.backend.github_app_fakes import FakeGitHubApp
    fake = FakeGitHubApp()
    monkeypatch.setitem(server.LLM_SETTINGS, "github_bot_login", "glyphy-bot")
    monkeypatch.setitem(server.LLM_SETTINGS, "github_bot_id", "7")
    monkeypatch.setitem(server.LLM_SETTINGS, "github_apps", {"o": fake.record("o")})
    server._apply_bot_identity()
    assert coauthor.trailer() == "Co-Authored-By: Glyph <900+glyph-o[bot]@users.noreply.github.com>"
    monkeypatch.setitem(server.LLM_SETTINGS, "github_apps", {"o": fake.record("o"), "p": fake.record("p")})
    server._apply_bot_identity()
    assert coauthor.trailer().endswith("<7+glyphy-bot@users.noreply.github.com>")
    coauthor.configure(None, None)


async def test_saving_an_app_stores_it_as_a_setting(monkeypatch, tmp_path):
    import json
    from tests.backend.github_app_fakes import FakeGitHubApp
    fake = FakeGitHubApp()
    monkeypatch.setitem(server.LLM_SETTINGS, "github_apps", {})
    saved = {}

    class DB:
        async def set_setting(self, k, v):
            saved[k] = v
    monkeypatch.setattr(server.app.state, "db", DB(), raising=False)
    await server._save_github_app(fake.record("ExampleOrg"))
    assert "exampleorg" in server.LLM_SETTINGS["github_apps"]
    assert json.loads(saved["llm_github_apps"])["exampleorg"]["slug"] == fake.slug
    dropped = await server._drop_github_app("EXAMPLEORG")
    assert dropped["owner"] == "ExampleOrg" and server.LLM_SETTINGS["github_apps"] == {}
