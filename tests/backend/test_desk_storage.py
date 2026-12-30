"""Storage and settings for the issue desk: one setting per repository (Off by default), a row per
issue the desk holds, a stable id for this Glyph, and the routes and CLI that change them."""
import httpx
import pytest
import pytest_asyncio
from fastapi.testclient import TestClient

from glyph import cli, server
from glyph.persistence.db import Database
from tests.backend.test_cli import _stub_client


@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    try:
        yield d
    finally:
        await d.close()


async def _repo(db, slug="o__r"):
    await db.add_github_repo(slug, f"https://github.com/{slug.replace('__', '/')}", "/tmp/x", "main")


async def test_a_repo_starts_off(db):
    await _repo(db)
    r = await db.get_github_repo("o__r")
    assert r["desk_mode"] == "off" and r["desk_scope"] == "all" and r["desk_branch"] == ""


async def test_set_desk_and_list(db):
    await _repo(db)
    await _repo(db, "o__other")
    await db.set_desk("o__r", mode="investigate", scope="new", branch="beta", project_id="p1")
    rows = await db.list_desk_repos()
    assert [(r["slug"], r["desk_mode"], r["desk_scope"], r["desk_branch"], r["desk_project_id"])
            for r in rows] == [("o__r", "investigate", "new", "beta", "p1")]


async def test_desk_issue_upsert(db):
    await db.put_desk_issue("o__r", 7, state="queued")
    await db.put_desk_issue("o__r", 7, round=2)
    row = await db.get_desk_issue("o__r", 7)
    assert row["state"] == "queued" and row["round"] == 2
    assert [r["number"] for r in await db.list_desk_issues("o__r", state="queued")] == [7]
    assert await db.get_desk_issue("o__r", 8) is None


async def test_instance_id_is_stable(db):
    a = await db.desk_instance_id()
    b = await db.desk_instance_id()
    assert a == b and len(a) == 32 and int(a, 16) >= 0


async def test_project_worker_model(db):
    await db.create_project("p1", "P")
    await db.set_project_desk_worker("p1", "srv::m")
    assert (await db.get_project("p1"))["desk_worker_model"] == "srv::m"


def _client(monkeypatch, tmp_path):
    monkeypatch.setattr(server.config, "DB_PATH", str(tmp_path / "s.db"))
    monkeypatch.setattr(server.config, "GLYPH_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(server.config, "GLOBAL_DIR", str(tmp_path / "home"))
    return TestClient(server.app)


def test_investigate_needs_a_branch(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as client:
        r = client.put("/api/github/repos/o__r/desk",
                       json={"mode": "investigate", "scope": "all", "branch": "", "project_id": "p1"})
        assert r.json() == {"ok": False, "error": "pick the branch Glyph works on first"}
        bad = client.put("/api/github/repos/o__r/desk",
                         json={"mode": "auto", "scope": "all", "branch": "beta", "project_id": "p1"})
        assert bad.status_code == 400


def test_autopilot_is_fix_issues_that_also_hunts(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as client:
        client.portal.call(_repo, server.app.state.db)
        db = server.app.state.db
        body = {"scope": "all", "branch": "beta", "project_id": "p1"}
        assert client.put("/api/github/repos/o__r/desk", json={"mode": "autopilot", **body}).json()["ok"]
        r = client.portal.call(db.get_github_repo, "o__r")
        assert r["desk_mode"] == "fix" and r["desk_hunt"] == 1
        client.put("/api/github/repos/o__r/desk", json={"mode": "fix", **body})
        r = client.portal.call(db.get_github_repo, "o__r")
        assert r["desk_mode"] == "fix" and r["desk_hunt"] == 0
        client.put("/api/github/repos/o__r/desk", json={"mode": "autopilot", **body})
        client.put("/api/github/repos/o__r/desk", json={"mode": "investigate", **body})
        assert client.portal.call(db.get_github_repo, "o__r")["desk_hunt"] == 0    # only on fix


def test_set_desk_route_round_trips(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as client:
        client.portal.call(_repo, server.app.state.db)
        r = client.put("/api/github/repos/o__r/desk",
                       json={"mode": "investigate", "scope": "new", "branch": "beta", "project_id": "p1"})
        assert r.json() == {"ok": True, "desk": {"mode": "investigate", "scope": "new",
                                                 "branch": "beta", "project_id": "p1"}}


class _Branches:
    def __init__(self, names):
        self.names = names

    async def list_branches(self, slug):
        return {"ok": True, "branches": self.names}


def test_branches_suggests_only_when_unambiguous(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as client:
        monkeypatch.setattr(server, "_repo_manager", lambda: _Branches(["main", "beta"]))
        r = client.get("/api/github/repos/o__r/branches").json()
        assert r == {"ok": True, "branches": ["main", "beta"], "suggested": "beta"}
        monkeypatch.setattr(server, "_repo_manager", lambda: _Branches(["main", "beta", "dev"]))
        assert client.get("/api/github/repos/o__r/branches").json()["suggested"] == ""


class _Creates:
    def __init__(self, *, default=None, made=None):
        self.default = default or {"ok": True, "default_branch": "main"}
        self.made = made or {"ok": True, "created": True}
        self.calls = []

    async def repo_default_branch(self, slug):
        return self.default

    async def ensure_branch(self, slug, branch, from_branch):
        self.calls.append((slug, branch, from_branch))
        return self.made


def test_create_branch_starts_at_the_live_default_and_leaves_the_desk_alone(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as client:
        db = server.app.state.db
        client.portal.call(_repo, db)
        before = client.portal.call(db.get_github_repo, "o__r")
        mgr = _Creates(default={"ok": True, "default_branch": "trunk"})
        monkeypatch.setattr(server, "_repo_manager", lambda: mgr)
        r = client.post("/api/github/repos/o__r/branches", json={"name": " beta "}).json()
        assert r == {"ok": True, "branch": "beta", "from": "trunk", "created": True}
        assert mgr.calls == [("o__r", "beta", "trunk")]
        assert client.portal.call(db.get_github_repo, "o__r") == before


def test_create_branch_that_exists_is_not_an_error(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as client:
        monkeypatch.setattr(server, "_repo_manager", lambda: _Creates(made={"ok": True, "created": False}))
        r = client.post("/api/github/repos/o__r/branches", json={"name": "beta"}).json()
        assert r["ok"] and r["created"] is False


def test_create_branch_says_what_github_said(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as client:
        for mgr in (_Creates(default={"ok": False, "error": "HTTP 401"}),
                    _Creates(made={"ok": False, "error": "HTTP 401"})):
            monkeypatch.setattr(server, "_repo_manager", lambda m=mgr: m)
            assert client.post("/api/github/repos/o__r/branches", json={"name": "beta"}).json() == {
                "ok": False, "error": "HTTP 401"}


@pytest.mark.parametrize("name", ["", "  ", "a b", "../main", "a..b", "a//b", "/a", "a/", "-a", "a?ref=b", "a#b",
                                  "a.lock", "a.", "a/.b", "a.lock/b", "glyph", "glyph/fix-1"])
def test_create_branch_refuses_a_bad_name_before_github_is_asked(monkeypatch, tmp_path, name):
    with _client(monkeypatch, tmp_path) as client:
        mgr = _Creates()
        monkeypatch.setattr(server, "_repo_manager", lambda: mgr)
        r = client.post("/api/github/repos/o__r/branches", json={"name": name})
        assert r.status_code == 400 and r.json()["ok"] is False and r.json()["error"]
        assert mgr.calls == []


def test_glyph_desk_sends_the_setting(monkeypatch, capsys):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json as _json
        calls.append((request.method, request.url.path,
                      _json.loads(request.content) if request.content else None))
        if request.method == "GET":     # the CLI reads the current setting to fill what was not given
            return httpx.Response(200, json=[{"slug": "o__r", "desk_mode": "off", "desk_scope": "all",
                                              "desk_branch": "", "desk_project_id": ""}])
        return httpx.Response(200, json={"ok": True, "desk": {"mode": "investigate", "scope": "all",
                                                              "branch": "beta", "project_id": "p1"}})

    _stub_client(monkeypatch, handler)
    args = cli.build_parser().parse_args(["desk", "o__r", "--mode", "investigate", "--branch", "beta",
                                          "--project", "p1"])
    args.func(args)
    assert [c for c in calls if c[0] == "PUT"] == [("PUT", "/api/github/repos/o__r/desk",
                      {"mode": "investigate", "scope": "all", "branch": "beta", "project_id": "p1"})]


def test_glyph_desk_branches_creates_one(monkeypatch, capsys):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json as _json
        calls.append((request.method, request.url.path, _json.loads(request.content)))
        return httpx.Response(200, json={"ok": True, "branch": "beta", "from": "main", "created": True})

    _stub_client(monkeypatch, handler)
    args = cli.build_parser().parse_args(["desk-branches", "o__r", "--create", "beta"])
    args.func(args)
    assert calls == [("POST", "/api/github/repos/o__r/branches", {"name": "beta"})]
    assert capsys.readouterr().out == "created beta from main\n"


def test_investigate_needs_a_project(monkeypatch, tmp_path):
    """Sessions must land in a project the person looks at — never under project ''."""
    with _client(monkeypatch, tmp_path) as client:
        r = client.put("/api/github/repos/o__r/desk",
                       json={"mode": "investigate", "scope": "all", "branch": "beta", "project_id": ""})
        assert r.json() == {"ok": False, "error": "say which project this repository is investigated for"}


# ---- steps 3–5: Fix on beta, the Tester, deploys, hunts ----------------------------------------
async def test_fix_mode_is_listed(db):
    await _repo(db)
    await _repo(db, "o__off")
    await db.set_desk("o__r", mode="fix", scope="all", branch="beta", project_id="p1")
    assert [r["slug"] for r in await db.list_desk_repos()] == ["o__r"]


async def test_issue_desk_fix_fields(db):
    await db.put_desk_issue("o__r", 1, fix_round=2, pr_number=7, fix_sha="abc", go_login="tas",
                            go_categories="migrations", reason="too large")
    row = await db.get_desk_issue("o__r", 1)
    assert (row["fix_round"], row["pr_number"], row["fix_sha"], row["go_login"], row["go_categories"],
            row["reason"]) == (2, 7, "abc", "tas", "migrations", "too large")
    import pytest
    with pytest.raises(ValueError):
        await db.put_desk_issue("o__r", 1, nope=1)


async def test_tester_model(db):
    await db.create_project("p1", "P")
    await db.set_project_desk_tester("p1", "srv::m")
    assert (await db.get_project("p1"))["desk_tester_model"] == "srv::m"


async def test_deploy_rows(db):
    await db.put_desk_deploy(id="d1", project_id="p1", folder="/x/deploy-beta", command="./deploy.sh",
                             beta_url="https://beta.example.com", fingerprint="f" * 64,
                             parts=["acme-api", "acme-hive"], confirmed_at=1.0)
    rows = await db.list_desk_deploys("p1")
    assert rows[0]["parts"] == ["acme-api", "acme-hive"] and rows[0]["state"] == "ok"
    await db.set_desk_deploy_state("d1", "failed")
    assert (await db.list_desk_deploys("p1"))[0]["state"] == "failed"
    await db.delete_desk_deploy("d1")
    assert await db.list_desk_deploys("p1") == []


async def test_deploy_run_rows(db):
    await db.add_deploy_run(id="r1", deploy_id="d1", started_at=1.0, commits={"api": "abc"},
                            issues=[["o__r", 3]], state="running")
    await db.finish_deploy_run("r1", ended_at=2.0, exit_code=0, tail="ok", state="ok")
    got = await db.list_deploy_runs("d1")
    assert got[0]["state"] == "ok" and got[0]["commits"] == {"api": "abc"} and got[0]["issues"] == [["o__r", 3]]
    assert await db.list_deploy_runs("d1", state="running") == []


async def test_hunt_rows(db):
    await db.create_project("github__o__r", "o/r")
    await _repo(db)
    await db.put_desk_hunt("o__r", "site", 5.0, "nothing proven")
    assert (await db.list_desk_hunts("o__r"))[0]["result"] == "nothing proven"
    await db.purge_repo_state("o__r", "github__o__r")
    assert await db.list_desk_hunts("o__r") == []


def test_fix_needs_a_branch(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as client:
        r = client.put("/api/github/repos/o__r/desk",
                       json={"mode": "fix", "scope": "all", "branch": "", "project_id": "p1"})
        assert r.json() == {"ok": False, "error": "pick the branch Glyph works on first"}
        bad = client.put("/api/github/repos/o__r/desk",
                         json={"mode": "bogus", "scope": "all", "branch": "beta", "project_id": "p1"})
        assert bad.status_code == 400
        client.portal.call(_repo, server.app.state.db)
        ok = client.put("/api/github/repos/o__r/desk",
                        json={"mode": "fix", "scope": "all", "branch": "beta", "project_id": "p1"})
        assert ok.json()["desk"]["mode"] == "fix"


def test_hunts_route_lists_a_repositorys_hunts(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as client:
        client.portal.call(_repo, server.app.state.db)

        async def seed(db):
            await db.put_desk_hunt("o__r", "site", 5.0, "filed #31")
        client.portal.call(seed, server.app.state.db)
        got = client.get("/api/github/repos/o__r/hunts").json()
        assert got["ok"] is True
        assert got["hunts"] == [{"part": "site", "last_at": 5.0, "result": "filed #31"}]
        assert got["status"]["state"] == "off"

        # Triggering Hunt now refuses while Autopilot is off, then queues when enabled.
        refused = client.post("/api/github/repos/o__r/hunts/now")
        assert refused.status_code == 400
        client.put("/api/github/repos/o__r/desk",
                   json={"mode": "autopilot", "scope": "all", "branch": "beta", "project_id": "p1"})
        triggered = client.post("/api/github/repos/o__r/hunts/now").json()
        assert triggered["ok"] is True and triggered["queued"] is True
        assert triggered["status"]["state"] == "ready"


def test_the_lifespan_builds_the_whole_desk(monkeypatch, tmp_path):
    """TestClient state hides lifespan bugs: assert on what the lifespan BUILT."""
    from glyph.github.desk_beta import BetaStage
    from glyph.github.desk_deploy import DeployStage
    from glyph.github.desk_fix import FixStage
    from glyph.github.desk_hunt import HuntStage
    from glyph.github.desk_test import TestStage
    with _client(monkeypatch, tmp_path):
        desk = server.app.state.issue_desk
        assert isinstance(desk.fix, FixStage) and isinstance(desk.tester, TestStage)
        assert isinstance(desk.deploy, DeployStage) and isinstance(desk.beta, BetaStage)
        assert isinstance(desk.hunt, HuntStage)
        assert desk.fix.on_track1 == desk.fix.test_local
