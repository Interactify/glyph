"""A model key can come from the environment (`GLYPH_API_KEYS`) and is then never stored.

A scratch Glyph booted for a benchmark must be able to call the person's model servers without a key
ever being copied into its database. The only path is this variable: it puts keys into memory at
boot, and a settings save writes every key that came from it back as "" — so the key lives in the
process and in the environment that started it, nowhere else.
"""
import asyncio
import copy
import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from glyph import config, model_servers as ms

SENTINEL = "SENTINEL-ENV-KEY-7f3a"


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    """The live settings and the remembered env keys restored after each test."""
    from glyph import server
    saved = copy.deepcopy(server.LLM_SETTINGS)
    before = dict(ms._FROM_ENV)
    monkeypatch.setattr(ms, "LISTER", ms.CachedLister())
    yield
    server.LLM_SETTINGS.clear()
    server.LLM_SETTINGS.update(saved)
    ms._FROM_ENV.clear()
    ms._FROM_ENV.update(before)


def _no_listing(monkeypatch):
    from glyph import server

    async def none(*a, **k):
        return None
    monkeypatch.setattr(server, "_list_models", none)


def _seed(path, rows: dict[str, str]):
    from glyph.persistence.db import Database

    async def go():
        db = await Database.connect(str(path))
        try:
            for k, v in rows.items():
                await db.set_setting(k, v)
        finally:
            await db.close()
    asyncio.run(go())


def _servers_row(primary_key="", mac_key=""):
    return json.dumps([
        {"id": "sparks", "name": "Sparks", "base_url": "http://sparks:8000/v1",
         "api_key": primary_key, "parallel": 4},
        {"id": "mac", "name": "Mac", "base_url": "http://mac:1234/v1", "api_key": mac_key,
         "parallel": 1}])


def _booted(monkeypatch, tmp_path, env: str | None, stored_primary="", scratch=True):
    """A lifespan on a seeded DB. `scratch`: booted as a benchmark scratch (GLYPH_BENCH_SCRATCH=1),
    the only kind of instance that honours GLYPH_API_KEYS."""
    from glyph import server
    db = tmp_path / "s.db"
    monkeypatch.setattr(config, "DB_PATH", str(db))
    _seed(db, {"llm_base_url": "http://sparks:8000/v1", "llm_api_key": stored_primary,
               "llm_model_servers": _servers_row(primary_key=stored_primary, mac_key=stored_primary)})
    if env is None:
        monkeypatch.delenv("GLYPH_API_KEYS", raising=False)
    else:
        monkeypatch.setenv("GLYPH_API_KEYS", env)
    if scratch:
        monkeypatch.setenv("GLYPH_BENCH_SCRATCH", "1")
    else:
        monkeypatch.delenv("GLYPH_BENCH_SCRATCH", raising=False)
    return TestClient(server.app)


# ---- parsing -------------------------------------------------------------------------------------

def test_env_keys_accepts_a_map_or_a_bare_primary_key():
    assert ms.env_keys(json.dumps({"primary": "a", "mac": "b"})) == {"primary": "a", "mac": "b"}
    assert ms.env_keys("sk-bare-key") == {"primary": "sk-bare-key"}
    assert ms.env_keys("  sk-bare-key \n") == {"primary": "sk-bare-key"}
    assert ms.env_keys(None) == {}
    assert ms.env_keys("") == {}
    assert ms.env_keys("   ") == {}


@pytest.mark.parametrize("raw", [
    '{"primary": "' + SENTINEL + '"',             # malformed JSON
    '["' + SENTINEL + '"]',                        # JSON, but not an object
    '{"primary": ["' + SENTINEL + '"]}',           # an object whose value is not a string
    '{"primary": 12, "x": "' + SENTINEL + '"}',
])
def test_malformed_env_keys_are_ignored_without_echoing_them(raw, capsys):
    assert ms.env_keys(raw) == {}
    out = capsys.readouterr()
    said = out.out + out.err
    assert "GLYPH_API_KEYS is not a JSON object" in said
    assert SENTINEL not in said


def test_an_unknown_server_id_is_named_and_its_key_is_not(capsys):
    settings = {"base_url": "u", "api_key": "", "model_servers": []}
    ms.apply_env_keys(settings, {"nosuch": SENTINEL})
    said = capsys.readouterr().out
    assert "GLYPH_API_KEYS names no server 'nosuch'" in said
    assert SENTINEL not in said
    assert settings["api_key"] == ""


def test_primary_addresses_the_first_server_whatever_its_id():
    settings = {"base_url": "http://sparks:8000/v1", "api_key": "",
                "model_servers": json.loads(_servers_row())}
    ms.apply_env_keys(settings, {"primary": "k1", "mac": "k2"})
    servers = ms.servers_from_settings(settings)
    assert [(s.id, s.api_key) for s in servers] == [("sparks", "k1"), ("mac", "k2")]
    assert settings["api_key"] == "k1"
    assert ms._FROM_ENV == {"sparks": "k1", "mac": "k2"}


def test_persistable_blanks_only_env_keys():
    ms.apply_env_keys({"base_url": "u", "api_key": "", "model_servers": []}, {"primary": "envk"})
    kept = ms.persistable([ms.ModelServer("primary", "P", "u", "envk"),
                           ms.ModelServer("mac", "M", "m", "typed")])
    assert [(s.id, s.api_key) for s in kept] == [("primary", ""), ("mac", "typed")]


# ---- through the real lifespan -------------------------------------------------------------------

def test_a_booted_server_uses_the_env_key(monkeypatch, tmp_path):
    from glyph import server
    _no_listing(monkeypatch)
    with _booted(monkeypatch, tmp_path, json.dumps({"primary": SENTINEL, "mac": SENTINEL + "-mac"})) as c:
        servers = ms.servers_from_settings(server.LLM_SETTINGS)
        assert [(s.id, s.api_key) for s in servers] == [
            ("sparks", SENTINEL), ("mac", SENTINEL + "-mac")]
        assert server.LLM_SETTINGS["api_key"] == SENTINEL
        got = c.get("/api/settings").json()
        assert SENTINEL not in json.dumps(got), "GET still masks every key"
        assert got["api_key_set"] is True


def test_saving_settings_never_writes_an_env_key(monkeypatch, tmp_path):
    from glyph import server
    _no_listing(monkeypatch)
    with _booted(monkeypatch, tmp_path, json.dumps({"primary": SENTINEL, "mac": SENTINEL})) as c:
        body = c.get("/api/settings").json()
        assert c.put("/api/settings", json=body).json()["ok"] is True
        # the running process still authenticates with it
        assert [s.api_key for s in ms.servers_from_settings(server.LLM_SETTINGS)] == [SENTINEL] * 2
    con = sqlite3.connect(tmp_path / "s.db")
    try:
        rows = con.execute("SELECT key FROM settings WHERE value LIKE ?", (f"%{SENTINEL}%",)).fetchall()
    finally:
        con.close()
    assert rows == []


def test_a_key_typed_in_settings_is_still_stored(monkeypatch, tmp_path):
    _no_listing(monkeypatch)
    with _booted(monkeypatch, tmp_path, json.dumps({"primary": SENTINEL})) as c:
        body = c.get("/api/settings").json()
        body["model_servers"][1]["api_key"] = "typed-mac-key"
        assert c.put("/api/settings", json=body).json()["ok"] is True
    con = sqlite3.connect(tmp_path / "s.db")
    try:
        stored = json.loads(con.execute(
            "SELECT value FROM settings WHERE key='llm_model_servers'").fetchone()[0])
        primary = con.execute("SELECT value FROM settings WHERE key='llm_api_key'").fetchone()[0]
    finally:
        con.close()
    assert [(s["id"], s["api_key"]) for s in stored] == [("sparks", ""), ("mac", "typed-mac-key")]
    assert primary == ""


def test_with_the_variable_unset_a_stored_key_behaves_as_before(monkeypatch, tmp_path):
    from glyph import server
    _no_listing(monkeypatch)
    with _booted(monkeypatch, tmp_path, None, stored_primary="stored-k") as c:
        assert server.LLM_SETTINGS["api_key"] == "stored-k"
        body = c.get("/api/settings").json()
        assert c.put("/api/settings", json=body).json()["ok"] is True
    con = sqlite3.connect(tmp_path / "s.db")
    try:
        primary = con.execute("SELECT value FROM settings WHERE key='llm_api_key'").fetchone()[0]
    finally:
        con.close()
    assert primary == "stored-k"


# ---- the variable is read once, by a benchmark scratch only --------------------------------------

def test_the_key_variable_leaves_the_environment_when_it_is_read(monkeypatch, tmp_path):
    """Every command the agent runs, every dev server and MCP server inherits the server's
    environment. A key left there is a key `env` prints into a tool result, the scratch DB and the
    answer (review C1)."""
    import os
    _no_listing(monkeypatch)
    with _booted(monkeypatch, tmp_path, json.dumps({"primary": SENTINEL})):
        assert "GLYPH_API_KEYS" not in os.environ
        assert SENTINEL not in json.dumps(dict(os.environ))


def test_a_normal_install_ignores_the_variable_and_a_save_keeps_its_stored_keys(monkeypatch,
                                                                                tmp_path, capsys):
    """Only a benchmark scratch honours GLYPH_API_KEYS. On the person's own install a stray
    variable must neither replace a key nor, through `persistable`, blank a stored one on save."""
    import os
    from glyph import server
    _no_listing(monkeypatch)
    with _booted(monkeypatch, tmp_path, json.dumps({"primary": SENTINEL, "mac": SENTINEL}),
                 stored_primary="stored-k", scratch=False) as c:
        assert [s.api_key for s in ms.servers_from_settings(server.LLM_SETTINGS)] == ["stored-k"] * 2
        assert "GLYPH_API_KEYS" not in os.environ
        body = c.get("/api/settings").json()
        assert c.put("/api/settings", json=body).json()["ok"] is True
    con = sqlite3.connect(tmp_path / "s.db")
    try:
        primary = con.execute("SELECT value FROM settings WHERE key='llm_api_key'").fetchone()[0]
        rows = json.loads(con.execute(
            "SELECT value FROM settings WHERE key='llm_model_servers'").fetchone()[0])
    finally:
        con.close()
    assert primary == "stored-k"
    assert [r["api_key"] for r in rows] == ["stored-k", "stored-k"]
    assert SENTINEL not in capsys.readouterr().out
