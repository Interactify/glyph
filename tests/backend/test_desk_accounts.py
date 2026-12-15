"""Glyph's own accounts on beta (steps 3–5 design §6): made once in a session the person watches; the
passwords are made by code and reach the shell as variables, so the model never sees them; an account
is kept only after code signed in with it; nothing ever returns a value."""
from __future__ import annotations

import json
import uuid
from types import SimpleNamespace

import pytest_asyncio
from fastapi.testclient import TestClient

from glyph import server
from glyph.github import desk_accounts
from glyph.knowledge.surfaces import Account, Surface, dump, parse
from glyph.persistence.db import Database
from tests.backend.desk_fakes import FakeEngine

DEPLOY = {"id": "d1", "folder": "/srv/deploy-beta", "command": "./deploy.sh", "beta_url": "https://beta.example.com"}


@pytest_asyncio.fixture
async def env(tmp_path):
    db = await Database.connect(str(tmp_path / "t.db"))
    await db.create_project("p1", "Acme")
    try:
        yield SimpleNamespace(db=db, engine=FakeEngine(db))
    finally:
        await db.close()


async def test_start_stores_secret_passwords_and_starts_attended_session(env):
    sid = await desk_accounts.start_accounts_session(env.db, env.engine, "p1", DEPLOY)
    vars_ = {v["key"]: v for v in await env.db.list_project_vars("p1")}
    user, admin = vars_["GLYPH_BETA_USER_PASSWORD"], vars_["GLYPH_BETA_ADMIN_PASSWORD"]
    assert user["secret"] and admin["secret"] and len(user["value"]) >= 20 and user["value"] != admin["value"]
    s = await env.db.get_session(sid)
    assert s["kind"] == "beta_accounts" and s["working_dir"] == "/srv/deploy-beta"
    assert sid not in env.engine.unattended
    text = env.engine.runs[0][2]
    assert "$GLYPH_BETA_USER_PASSWORD" in text and user["value"] not in text and admin["value"] not in text
    assert "glyph-user@beta.example.com" in text and "https://beta.example.com" in text
    assert "enable the app's main modules/features" in text and "realistic sample data" in text
    assert await env.db.get_setting("desk_accounts_session:p1") == sid


async def test_prove_keeps_only_accounts_that_sign_in(env):
    await env.db.set_project_surfaces("p1", dump([Surface(name="app", url="https://x")],
                                                 [Account(name="tas", username="t", password="own")]))
    await env.db.set_project_var("p1", "GLYPH_BETA_USER_PASSWORD", "pw-user-123456", secret=True)
    await env.db.set_project_var("p1", "GLYPH_BETA_ADMIN_PASSWORD", "pw-admin-123456", secret=True)
    tried = []

    async def sign_in(acc):
        tried.append((acc.name, acc.username, acc.password, acc.sign_in_url))
        return acc.name == "glyph-user"
    got = await desk_accounts.prove_and_store(env.db, "p1", {
        "sign_in_url": "https://beta.example.com/login", "user_username": "glyph-user@beta.example.com",
        "admin_username": "glyph-admin@beta.example.com"}, beta_url="https://beta.example.com", sign_in=sign_in)
    assert got == {"user": True, "admin": False}
    assert ("glyph-user", "glyph-user@beta.example.com", "pw-user-123456", "https://beta.example.com/login") in tried
    surfaces, accounts = parse((await env.db.get_project("p1"))["surfaces"])
    assert sorted(a.name for a in accounts) == ["glyph-user", "tas"]
    assert any(s.name == "beta" and s.url == "https://beta.example.com" and s.account == "glyph-user" for s in surfaces)


async def test_finish_pending_proves_after_the_session_ends(env):
    sid = await desk_accounts.start_accounts_session(env.db, env.engine, "p1", DEPLOY)
    rep = {"sign_in_url": "https://beta.example.com/login", "user_username": "u@x", "admin_username": "a@x"}
    await env.db.add_tool_event(uuid.uuid4().hex, sid, "report_accounts", json.dumps(rep),
                                json.dumps({"ok": True, "report": rep}), True)
    await env.db.set_session_status(sid, "done")

    async def sign_in(acc):
        return True
    await desk_accounts.finish_pending(env.db, ["p1"], deploys={"p1": DEPLOY}, sign_in=sign_in)
    _s, accounts = parse((await env.db.get_project("p1"))["surfaces"])
    assert sorted(a.name for a in accounts) == ["glyph-admin", "glyph-user"]
    assert not await env.db.get_setting("desk_accounts_session:p1")


def test_get_beta_accounts_never_returns_values(monkeypatch, tmp_path):
    monkeypatch.setattr(server.config, "DB_PATH", str(tmp_path / "s.db"))
    monkeypatch.setattr(server.config, "GLYPH_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(server.config, "GLOBAL_DIR", str(tmp_path / "home"))
    with TestClient(server.app) as client:
        async def seed(db):
            await db.create_project("p1", "V")
            await db.set_project_surfaces("p1", dump([], [Account(name="glyph-user", username="glyph-user@b",
                                                                  password="pw-secret-987")]))
        client.portal.call(seed, server.app.state.db)
        r = client.get("/api/projects/p1/beta-accounts")
        assert r.json() == {"ok": True, "user": "ok", "admin": "missing"}
        assert "pw-secret-987" not in r.text and "glyph-user@b" not in r.text



async def test_a_sign_in_url_off_beta_is_refused(env):
    """I5: the sign-in page the model reported must be on beta — code types the password there."""
    await env.db.set_project_var("p1", "GLYPH_BETA_USER_PASSWORD", "pw-user-123456", secret=True)
    tried = []

    async def sign_in(acc):
        tried.append(acc.sign_in_url)
        return True
    got = await desk_accounts.prove_and_store(env.db, "p1", {
        "sign_in_url": "https://evil.example/login", "user_username": "u@x"},
        beta_url="https://beta.example.com", sign_in=sign_in)
    assert got == {"user": False, "admin": False} and tried == []
