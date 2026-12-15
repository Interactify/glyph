"""Settings the model server now owns are gone from Glyph. An older client (CLI, TUI, a stale tab)
that still sends one is not refused: the key is ignored and has no effect."""
from __future__ import annotations

import copy

import pytest
from fastapi.testclient import TestClient

from glyph import config


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    from glyph import server
    saved = copy.deepcopy(server.LLM_SETTINGS)
    yield
    server.LLM_SETTINGS.clear()
    server.LLM_SETTINGS.update(saved)


@pytest.fixture
def client(monkeypatch, tmp_path):
    from glyph import server
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "s.db"))

    async def nothing(*a, **k):
        return None
    monkeypatch.setattr(server, "_list_models", nothing)
    monkeypatch.setattr(server, "_reload_mcp", lambda *a, **k: nothing())
    monkeypatch.setattr(server, "_save_search_settings", lambda *a, **k: nothing())
    with TestClient(server.app) as c:
        yield c


def _put(client, **extra):
    body = client.get("/api/settings").json()
    body.update(extra)
    r = client.put("/api/settings", json=body)
    assert r.status_code == 200, r.text
    return client.get("/api/settings").json()


def test_removed_keys_from_an_older_client_are_ignored(client):
    got = _put(client, temperature=0.9, sampling_profiles={"coding": {"temperature": 2}})
    assert "temperature" not in got and "sampling_profiles" not in got
    from glyph import server
    assert "temperature" not in server.LLM_SETTINGS
    assert "sampling_profiles" not in server.LLM_SETTINGS


def test_the_sampling_profile_routes_are_gone(client):
    assert client.get("/api/sampling-profiles").status_code in (404, 405)
    assert client.put("/api/sampling-profiles", json={}).status_code in (404, 405)


def test_a_global_effort_from_an_older_client_is_ignored(client):
    got = _put(client, reasoning_effort="high")
    assert "reasoning_effort" not in got
    from glyph import server
    assert "reasoning_effort" not in server.LLM_SETTINGS


# ---- a section save keeps what Glyph learned about the main model's window ----------------------
# With no pin, the window learned from a rejection is the only protection a server that advertises
# its architecture's ceiling leaves. Saving an unrelated section must not throw it away.

def test_a_save_that_keeps_the_main_model_keeps_its_learned_window(client):
    from glyph import model_servers, server
    main = model_servers.plain(client.get("/api/settings").json()["model"])
    server._ctx_learned[main] = 38_400
    try:
        _put(client, max_steps=7)
        assert server._ctx_learned.get(main) == 38_400
    finally:
        server._ctx_learned.pop(main, None)


def test_choosing_another_main_model_re_detects_its_window(client):
    """Choosing a model is when its window is looked at afresh — what was kept is its own."""
    from glyph import server
    server._ctx_learned["some-other-model"] = 38_400
    try:
        _put(client, model="some-other-model")
        assert "some-other-model" not in server._ctx_learned
    finally:
        server._ctx_learned.pop("some-other-model", None)
