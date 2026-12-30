"""Connecting GitHub in one flow (GitHub App design §Setup): the manifest Glyph hands the browser, the
two callbacks GitHub sends the browser back to, the manual fallback and Disconnect — against a fake
GitHub, never the real one. No response may ever carry the app's key."""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from glyph import server
from glyph.github.app_auth import GithubAuth
from tests.backend.github_app_fakes import FakeGitHubApp

PERMS = {"contents": "write", "issues": "write", "pull_requests": "write", "metadata": "read",
         "checks": "read", "statuses": "read"}


@pytest.fixture
def gh(monkeypatch, tmp_path):
    monkeypatch.setattr(server.config, "DB_PATH", str(tmp_path / "s.db"))
    monkeypatch.setattr(server.config, "GLYPH_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(server.config, "GLOBAL_DIR", str(tmp_path / "home"))
    monkeypatch.setitem(server.LLM_SETTINGS, "github_apps", {})
    monkeypatch.setitem(server.LLM_SETTINGS, "github_bot_token", "")
    fake = FakeGitHubApp()
    fake.users["exampleorg"] = {"login": "ExampleOrg", "id": 1, "type": "Organization"}
    fake.users["tas"] = {"login": "tas", "id": 2, "type": "User"}
    fake.users[f"{fake.slug}[bot]"] = {"login": f"{fake.slug}[bot]", "id": 4321, "type": "Bot"}
    auth = GithubAuth(lambda: server.LLM_SETTINGS.get("github_apps") or {},
                      lambda: server.LLM_SETTINGS.get("github_bot_token", ""),
                      pat_identity_getter=server._pat_identity, transport=fake.transport,
                      save_app=server._save_github_app)
    monkeypatch.setattr(server, "_GITHUB_AUTH", auth)
    with TestClient(server.app) as client:
        client.fake = fake
        client.seen = []                       # every response text, for the no-key check
        yield client
    from glyph.github import coauthor
    coauthor.configure(None, None)


def _seen(client, res):
    client.seen.append(res.text + json.dumps(dict(res.headers)))
    return res


def _manifest(client, owner="ExampleOrg", origin="http://localhost:8765"):
    return _seen(client, client.post("/api/github/app/manifest", json={"owner": owner, "origin": origin}))


def _state(action: str) -> str:
    return action.split("state=", 1)[1]


def _created(client, owner="ExampleOrg", code="c0de"):
    client.fake.codes[code] = {"id": client.fake.app_id, "slug": client.fake.slug, "client_id": client.fake.client_id,
                               "pem": client.fake.pem, "webhook_secret": None, "owner": {"login": owner}}
    state = _state(_manifest(client, owner).json()["action"])
    return _seen(client, client.get(f"/api/github/app/created?code={code}&state={state}", follow_redirects=False))


def test_manifest_for_org_and_user(gh):
    org = _manifest(gh).json()
    assert org["ok"] and org["action"].startswith("https://github.com/organizations/ExampleOrg/settings/apps/new?state=")
    m = org["manifest"]
    assert m["name"] == "Glyph ExampleOrg" and m["public"] is False
    assert m["default_permissions"] == PERMS
    # GitHub refuses a hook address it cannot reach, even an inactive one; Glyph polls and has no hook.
    assert "hook_attributes" not in m
    assert m["redirect_url"] == "http://localhost:8765/api/github/app/created"
    assert m["setup_url"] == "http://localhost:8765/api/github/app/installed"
    user = _manifest(gh, "tas").json()
    assert user["action"].startswith("https://github.com/settings/apps/new?state=")
    gh.portal.call(server._save_github_app, gh.fake.record("ExampleOrg"))
    assert _manifest(gh).json()["manifest"]["name"] == "Glyph ExampleOrg 2"


def test_manifest_refuses_bad_origin_and_unknown_owner(gh):
    for bad in ("javascript:alert(1)", "http://h/path", "ftp://h", ""):
        assert _manifest(gh, origin=bad).status_code == 400
    assert _manifest(gh, owner="nobody-here").status_code == 400
    assert _manifest(gh, owner="bad owner!").status_code == 400


def test_created_stores_app_and_sends_to_install(gh):
    res = _created(gh)
    assert res.status_code in (302, 303, 307)
    assert res.headers["location"] == f"https://github.com/apps/{gh.fake.slug}/installations/new"
    rec = server.LLM_SETTINGS["github_apps"]["exampleorg"]
    assert rec["owner"] == "ExampleOrg" and rec["owner_type"] == "Organization"
    assert rec["bot_login"] == f"{gh.fake.slug}[bot]" and rec["bot_id"] == 4321
    assert rec["app_id"] == gh.fake.app_id and rec["pem"] == gh.fake.pem
    assert rec["origin"] == "http://localhost:8765" and rec["installation_id"] is None


def test_a_state_works_once(gh):
    gh.fake.codes["a"] = {"id": 1, "slug": "s", "client_id": "c", "pem": gh.fake.pem}
    state = _state(_manifest(gh).json()["action"])
    gh.get(f"/api/github/app/created?code=a&state={state}", follow_redirects=False)
    gh.fake.codes["b"] = {"id": 1, "slug": "s", "client_id": "c", "pem": gh.fake.pem}
    again = gh.get(f"/api/github/app/created?code=b&state={state}", follow_redirects=False)
    assert "github=error" in again.headers["location"]


def test_created_refuses_unknown_state(gh):
    gh.fake.codes["x"] = {"id": 1, "slug": "s", "client_id": "c", "pem": gh.fake.pem}
    res = _seen(gh, gh.get("/api/github/app/created?code=x&state=forged", follow_redirects=False))
    assert res.headers["location"].startswith("/?github=error")
    assert server.LLM_SETTINGS["github_apps"] == {}
    assert "x" in gh.fake.codes                       # the code was never even exchanged


def test_created_replaces_existing_owner_record(gh):
    gh.portal.call(server._save_github_app, {**gh.fake.record("ExampleOrg"), "slug": "old-app"})
    _created(gh)
    assert server.LLM_SETTINGS["github_apps"]["exampleorg"]["slug"] == gh.fake.slug
    assert len(server.LLM_SETTINGS["github_apps"]) == 1


def test_installed_records_installation_and_returns_to_repos(gh):
    _created(gh)
    gh.fake.install("ExampleOrg", ["ExampleOrg/a"], inst_id=55)
    res = _seen(gh, gh.get("/api/github/app/installed?installation_id=55&setup_action=install",
                           follow_redirects=False))
    assert res.headers["location"] == "http://localhost:8765/?github=connected&owner=ExampleOrg"
    assert server.LLM_SETTINGS["github_apps"]["exampleorg"]["installation_id"] == 55


def test_installed_refuses_installation_of_another_account(gh):
    _created(gh)
    gh.fake.install("SomeoneElse", ["SomeoneElse/a"], inst_id=56)
    res = gh.get("/api/github/app/installed?installation_id=56&setup_action=install", follow_redirects=False)
    assert "github=error" in res.headers["location"]
    assert server.LLM_SETTINGS["github_apps"]["exampleorg"]["installation_id"] is None
    res = gh.get("/api/github/app/installed?installation_id=999", follow_redirects=False)
    assert "github=error" in res.headers["location"]


def test_manual_connect(gh):
    gh.fake.install("ExampleOrg", ["ExampleOrg/a"], inst_id=57)
    res = _seen(gh, gh.post("/api/github/app/manual",
                            json={"owner": "ExampleOrg", "app_id": gh.fake.app_id, "pem": gh.fake.pem}))
    assert res.json() == {"ok": True, "owner": "ExampleOrg", "slug": gh.fake.slug,
                          "bot_login": f"{gh.fake.slug}[bot]"}
    rec = server.LLM_SETTINGS["github_apps"]["exampleorg"]
    assert rec["client_id"] == gh.fake.client_id and rec["installation_id"] == 57
    bad = _seen(gh, gh.post("/api/github/app/manual", json={"owner": "ExampleOrg", "app_id": 1, "pem": "nope"}))
    assert bad.status_code == 400 and bad.json()["ok"] is False


def test_disconnect_returns_manage_url(gh):
    _created(gh)
    res = _seen(gh, gh.delete("/api/github/app/exampleorg")).json()
    assert res == {"ok": True, "manage_url": f"https://github.com/organizations/ExampleOrg/settings/apps/{gh.fake.slug}"}
    assert server.LLM_SETTINGS["github_apps"] == {}
    assert gh.delete("/api/github/app/exampleorg").status_code == 404


def test_no_route_response_contains_pem(gh):
    test_created_stores_app_and_sends_to_install(gh)
    gh.fake.install("ExampleOrg", ["ExampleOrg/a"], inst_id=58)
    _seen(gh, gh.get("/api/github/app/installed?installation_id=58", follow_redirects=False))
    _seen(gh, gh.get("/api/github/status"))
    _seen(gh, gh.get("/api/settings"))
    key_line = gh.fake.pem.splitlines()[1]
    assert not any(key_line in text for text in gh.seen)
    assert not any(tok in text for text in gh.seen for tok in gh.fake.minted)


def test_cli_github_status_connect_disconnect(gh, monkeypatch, capsys, tmp_path):
    import argparse
    from contextlib import contextmanager
    from glyph import cli

    @contextmanager
    def client():
        yield gh
    monkeypatch.setattr(cli, "_client", client)
    monkeypatch.setattr(cli, "require_server", lambda: None)
    _created(gh)
    gh.fake.install("ExampleOrg", ["ExampleOrg/a", "ExampleOrg/b"], inst_id=60)
    cli.cmd_github(argparse.Namespace(op="status", owner=None, app_id=None, key_file=None))
    assert f"ExampleOrg  app  ok  {gh.fake.slug}[bot]  2 repositories" in capsys.readouterr().out
    cli.cmd_github(argparse.Namespace(op="connect", owner="ExampleOrg", app_id=None, key_file=None))
    assert "needs a browser" in capsys.readouterr().out
    key = tmp_path / "app.pem"
    key.write_text(gh.fake.pem)
    cli.cmd_github(argparse.Namespace(op="connect", owner="ExampleOrg", app_id=gh.fake.app_id, key_file=str(key)))
    assert f"connected ExampleOrg as {gh.fake.slug}[bot]" in capsys.readouterr().out
    cli.cmd_github(argparse.Namespace(op="disconnect", owner="ExampleOrg", app_id=None, key_file=None))
    out = capsys.readouterr().out
    assert "disconnected ExampleOrg" in out and "settings/apps/" in out
