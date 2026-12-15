"""`PUT /api/settings/roles`: one role's model, and nothing else (plan CLI B2, Task 4).

The only other way to set a role's model is the full `PUT /api/settings`, which also moves the
servers and their keys, the search provider, image generation and the Godot backend. The inline
CLI's `/model <role>` changes ONE field, so it gets an endpoint that does exactly what the full save
does for that field — through the same helper, so the two cannot drift — and nothing else.
"""
from __future__ import annotations

import copy
import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from glyph import config, model_servers as ms


ROLES = ("model", "utility_model", "execution_model", "decomposition_model",
         "verification_model", "escalation_model")


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    from glyph import server
    saved = copy.deepcopy(server.LLM_SETTINGS)
    monkeypatch.setattr(config, "EXECUTION_MODEL", config.EXECUTION_MODEL)
    yield
    server.LLM_SETTINGS.clear()
    server.LLM_SETTINGS.update(saved)


def _setting(tmp_path, key):
    with sqlite3.connect(tmp_path / "s.db") as con:
        row = con.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row[0] if row else None


class _Spy:
    def __init__(self):
        self.calls = []

    def __call__(self, *a, **k):
        self.calls.append((a, k))

        async def done():
            return None
        return done()


@pytest.fixture
def client(monkeypatch, tmp_path):
    """A server with two model servers saved (keys "a" and "b"), and every side effect a full
    settings save can have replaced by a spy."""
    from glyph import server
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "s.db"))

    async def no_listing(*a, **k):
        return None
    monkeypatch.setattr(server, "_list_models", no_listing)
    with TestClient(server.app) as c:
        body = dict(c.get("/api/settings").json())
        body["model"] = "glm"
        body["model_servers"] = [
            {"id": "primary", "name": "Sparks", "base_url": "http://sparks:8000/v1", "api_key": "a",
             "parallel": 4},
            {"id": "mac", "name": "Mac", "base_url": "http://mac:1234/v1", "api_key": "b",
             "parallel": 1}]
        assert c.put("/api/settings", json=body).json()["ok"] is True
        spies = {name: _Spy() for name in ("_reload_mcp", "_save_search_settings",
                                           "_provisioned_mcp_configs")}
        from glyph.plugins.godot import provisioning
        for name, spy in spies.items():
            monkeypatch.setattr(provisioning if name == "_provisioned_mcp_configs" else server, name, spy)
        search_start = []
        monkeypatch.setattr(server, "_start_search_browser_now", lambda: search_start.append(1))
        spies["_start_search_browser_now"] = search_start
        listed = _Spy()
        monkeypatch.setattr(server, "_list_models", listed)
        spies["_list_models"] = listed
        c.spies = spies
        yield c


def _no_side_effects(c):
    for name, spy in c.spies.items():
        calls = spy.calls if isinstance(spy, _Spy) else spy
        assert not calls, f"{name} was called"


@pytest.mark.parametrize("role", ROLES)
def test_a_qualified_model_is_set_and_persisted_with_no_other_side_effect(client, tmp_path, role):
    from glyph import server
    r = client.put("/api/settings/roles", json={"role": role, "model": "mac::qwen-27b"})
    assert r.status_code == 200, r.text
    assert r.json() == {"ok": True, "role": role, "model": "mac::qwen-27b"}
    assert server.LLM_SETTINGS[role] == "mac::qwen-27b"
    assert _setting(tmp_path, f"llm_{role}") == "mac::qwen-27b"
    _no_side_effects(client)


def test_the_servers_and_their_keys_are_untouched(client, tmp_path):
    from glyph import server
    before = _setting(tmp_path, "llm_model_servers")
    r = client.put("/api/settings/roles", json={"role": "verification_model", "model": "mac::q"})
    assert r.json() == {"ok": True, "role": "verification_model", "model": "mac::q"}   # no key
    assert _setting(tmp_path, "llm_model_servers") == before
    assert _setting(tmp_path, "llm_api_key") == "a"
    assert [(s.id, s.base_url, s.api_key) for s in ms.servers_from_settings(server.LLM_SETTINGS)] \
        == [("primary", "http://sparks:8000/v1", "a"), ("mac", "http://mac:1234/v1", "b")]


@pytest.mark.parametrize("role", [r for r in ROLES if r != "model"])
def test_empty_means_inherit_the_main_model(client, tmp_path, role):
    from glyph import server
    client.put("/api/settings/roles", json={"role": role, "model": "mac::qwen"})
    r = client.put("/api/settings/roles", json={"role": role, "model": ""})
    assert r.status_code == 200 and r.json()["ok"] is True
    assert server.LLM_SETTINGS[role] == ""
    assert _setting(tmp_path, f"llm_{role}") == ""


def test_the_main_model_cannot_inherit(client, tmp_path):
    """Settings offers no empty choice for the main model ("Select a model…" is disabled):
    there is nothing for it to inherit from."""
    from glyph import server
    r = client.put("/api/settings/roles", json={"role": "model", "model": ""})
    assert r.status_code == 400 and r.json()["ok"] is False
    assert server.LLM_SETTINGS["model"] == "glm"


def test_an_unqualified_model_is_what_settings_stores_for_the_primary(client, tmp_path):
    """The Settings picker stores the primary's models unqualified (modelServers.ts `qualify`), and
    the full save accepts any name for a role — so this one does too."""
    from glyph import server
    r = client.put("/api/settings/roles", json={"role": "utility_model", "model": "glm-air"})
    assert r.status_code == 200 and r.json()["ok"] is True
    assert server.LLM_SETTINGS["utility_model"] == "glm-air"
    assert _setting(tmp_path, "llm_utility_model") == "glm-air"


@pytest.mark.parametrize("role", ["narrator_model", "api_key", "base_url", "model_servers",
                                  "", "MODEL"])
def test_an_unknown_role_is_refused_and_changes_nothing(client, tmp_path, role):
    from glyph import server
    before = copy.deepcopy(server.LLM_SETTINGS)
    r = client.put("/api/settings/roles", json={"role": role, "model": "mac::qwen"})
    assert r.status_code == 400 and r.json()["ok"] is False
    assert "role" in r.json()["error"]
    assert server.LLM_SETTINGS == before
    _no_side_effects(client)


def test_a_server_that_is_not_configured_is_refused(client, tmp_path):
    from glyph import server
    r = client.put("/api/settings/roles", json={"role": "verification_model",
                                                "model": "gone::qwen"})
    assert r.status_code == 400 and r.json()["ok"] is False
    assert "gone" in r.json()["error"]
    assert server.LLM_SETTINGS.get("verification_model", "") != "gone::qwen"
    assert _setting(tmp_path, "llm_verification_model") != "gone::qwen"


@pytest.mark.parametrize("model", ["gone::", "::qwen", "::"])
def test_a_malformed_reference_is_refused(client, tmp_path, model):
    """A server or a model missing around the separator is neither qualified nor a model id: the
    route refuses it rather than storing it as an unqualified name (final review Minor 5)."""
    from glyph import server
    before = copy.deepcopy(server.LLM_SETTINGS)
    r = client.put("/api/settings/roles", json={"role": "verification_model", "model": model})
    assert r.status_code == 400 and r.json()["ok"] is False
    assert "Not a model reference" in r.json()["error"]
    assert server.LLM_SETTINGS == before
    assert _setting(tmp_path, "llm_verification_model") != model
    _no_side_effects(client)


def test_the_execution_model_reaches_the_engines_config(client):
    """The engine reads the execution model from config (the full save sets it too)."""
    client.put("/api/settings/roles", json={"role": "execution_model", "model": "mac::small"})
    assert config.EXECUTION_MODEL == "mac::small"


def test_a_new_main_model_forgets_its_learned_window_and_the_cached_ones(client, tmp_path,
                                                                           monkeypatch):
    """What the full save does for the main model: a ceiling learned from an old rejection goes
    (the stored row and the live dict), and so does every cached probe."""
    from glyph import server
    monkeypatch.setattr(server, "_ctx_learned", {"qwen-27b": 8192, "glm": 4096})
    monkeypatch.setattr(server, "_ctx_cache", {"glm": 131072})

    class Eng:
        _ctx_override = {"mac::qwen-27b": 9999, "glm": 1}
    monkeypatch.setattr(server.app.state, "engine", Eng(), raising=False)
    client.put("/api/settings/roles", json={"role": "model", "model": "mac::qwen-27b"})
    assert "qwen-27b" not in server._ctx_learned
    assert server._ctx_learned == {"glm": 4096}          # another model's ceiling stays
    assert _setting(tmp_path, "ctx_learned_qwen-27b") == "0"
    assert server._ctx_cache == {}
    assert Eng._ctx_override == {"glm": 1}


def test_another_roles_model_leaves_the_learned_windows_alone(client, monkeypatch):
    from glyph import server
    monkeypatch.setattr(server, "_ctx_learned", {"qwen-27b": 8192})
    client.put("/api/settings/roles", json={"role": "verification_model",
                                            "model": "mac::qwen-27b"})
    assert server._ctx_learned == {"qwen-27b": 8192}


def test_the_full_save_and_the_role_save_share_one_helper(client, monkeypatch):
    """So the two cannot drift: both set role models through `_save_role_models`."""
    from glyph import server
    seen = []
    real = server._save_role_models

    async def spy(db, models):
        seen.append(dict(models))
        await real(db, models)
    monkeypatch.setattr(server, "_save_role_models", spy)
    client.put("/api/settings/roles", json={"role": "escalation_model", "model": "mac::big"})
    body = dict(client.get("/api/settings").json())
    body["utility_model"] = "mini"
    client.put("/api/settings", json=body)
    assert seen[0] == {"escalation_model": "mac::big"}
    assert seen[1] == {"model": "glm", "utility_model": "mini",
                       "execution_model": body["execution_model"],
                       "decomposition_model": body["decomposition_model"],
                       "verification_model": body["verification_model"],
                       "escalation_model": "mac::big"}
