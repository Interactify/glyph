"""`POST/PUT/DELETE /api/model-servers…`: add, edit and remove ONE model server (plan CLI B3, Task 2).

The only other way to change the servers is the full `PUT /api/settings`, which also moves every
role model, search, image generation and the Godot backend. The inline CLI's `/servers add|edit|
remove` changes one server, so it gets three narrow routes that save the servers exactly as the
full save does — through the same helpers (`_servers_in_memory`, `_store_servers`,
`removed_server_warnings`), so the two cannot drift — and nothing else.

A key is the delicate part. Each route sends `model_servers.normalize` every row WITH its id, so
every stored key stays with the server that owns it (the owner rule), a new server can never take
another's key by standing at its address, and no route ever returns a key.
"""
from __future__ import annotations

import copy
import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from glyph import config, model_servers as ms
from glyph.key_mask import KEY_MASK

KEY_A, KEY_B, NEW_KEY = "sk-a-primary", "sk-b-mac", "sk-new-typed"


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    from glyph import server
    saved = copy.deepcopy(server.LLM_SETTINGS)
    monkeypatch.setattr(config, "EXECUTION_MODEL", config.EXECUTION_MODEL)
    monkeypatch.setattr(ms, "_FROM_ENV", {})
    yield
    server.LLM_SETTINGS.clear()
    server.LLM_SETTINGS.update(saved)


def _setting(tmp_path, key):
    with sqlite3.connect(tmp_path / "s.db") as con:
        row = con.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row[0] if row else None


def _stored(tmp_path) -> list[dict]:
    return json.loads(_setting(tmp_path, "llm_model_servers"))


class _Spy:
    def __init__(self, result=None):
        self.calls = []
        self.result = result

    def __call__(self, *a, **k):
        self.calls.append((a, k))

        async def done():
            return self.result
        return done()


@pytest.fixture
def client(monkeypatch, tmp_path):
    """Two servers saved through the full save (keys KEY_A, KEY_B; mac sent with the `kv_pool` an
    older client knew, which is ignored), and every
    side effect a full save can have that a server route must not replaced by a spy."""
    from glyph import server
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "s.db"))

    async def no_listing(*a, **k):
        return None
    monkeypatch.setattr(server, "_list_models", no_listing)
    with TestClient(server.app) as c:
        body = dict(c.get("/api/settings").json())
        body.update(model="glm", verification_model="mac::qwen-27b", escalation_model="mac::big")
        body["model_servers"] = [
            {"id": "primary", "name": "Sparks", "base_url": "http://sparks:8000/v1",
             "api_key": KEY_A, "parallel": 4},
            {"id": "mac", "name": "Mac", "base_url": "http://mac:1234/v1", "api_key": KEY_B,
             "parallel": 1, "kv_pool": 200_000}]
        assert c.put("/api/settings", json=body).json()["ok"] is True
        spies = {name: _Spy() for name in ("_reload_mcp", "_save_search_settings",
                                           "_save_role_models")}
        for name, spy in spies.items():
            monkeypatch.setattr(server, name, spy)
        woken = _Spy()
        monkeypatch.setattr(server, "_settings_changed", woken)
        c.spies, c.woken = spies, woken
        yield c


def _no_side_effects(c):
    for name, spy in c.spies.items():
        assert not spy.calls, f"{name} was called"


def _keys(settings=None) -> dict[str, str]:
    from glyph import server
    return {s.id: s.api_key for s in ms.servers_from_settings(settings or server.LLM_SETTINGS)}


# ---- add --------------------------------------------------------------------------------------
def test_add_stores_the_key_under_its_own_id_only(client, tmp_path):
    from glyph import server
    before = _stored(tmp_path)
    r = client.post("/api/model-servers", json={"name": "Mac Studio", "base_url": "http://studio:8000/v1",
                                                "api_key": NEW_KEY, "parallel": 2})
    assert r.status_code == 200, r.text
    assert NEW_KEY not in r.text                                      # the answer never has a key
    assert r.json() == {"ok": True, "warnings": [], "server": {
        "id": "mac-studio", "name": "Mac Studio", "base_url": "http://studio:8000/v1",
        "parallel": 2, "api_key": KEY_MASK, "api_key_set": True}}
    after = _stored(tmp_path)
    assert after[:2] == before                                        # every other row byte-identical
    assert after[2]["id"] == "mac-studio" and after[2]["api_key"] == NEW_KEY
    assert _setting(tmp_path, "llm_api_key") == KEY_A                 # not the primary: unchanged
    assert _keys() == {"primary": KEY_A, "mac": KEY_B, "mac-studio": NEW_KEY}
    assert server.LLM_SETTINGS["api_key"] == KEY_A
    assert client.woken.calls                                         # the workers see `parallel`
    _no_side_effects(client)


def test_add_at_an_existing_address_never_takes_that_servers_key(client, tmp_path):
    """The key-theft case: a row without an id at mac's address would take mac's id — and its key.
    The route always sends the new row its own id."""
    r = client.post("/api/model-servers", json={"name": "Mac", "base_url": "http://mac:1234/v1"})
    assert r.json()["server"]["id"] == "mac-2"
    assert r.json()["server"]["api_key_set"] is False
    assert _keys()["mac-2"] == "" and _keys()["mac"] == KEY_B
    assert [row["api_key"] for row in _stored(tmp_path)] == [KEY_A, KEY_B, ""]


@pytest.mark.parametrize("body", [{"name": "", "base_url": "http://x/v1"},
                                  {"name": "X", "base_url": "  "}])
def test_add_needs_a_name_and_an_address(client, tmp_path, body):
    before = _stored(tmp_path)
    r = client.post("/api/model-servers", json=body)
    assert r.status_code == 400 and r.json()["ok"] is False and r.json()["error"]
    assert _stored(tmp_path) == before


def test_a_key_from_the_environment_is_never_stored_by_a_route(client, tmp_path, monkeypatch):
    monkeypatch.setattr(ms, "_FROM_ENV", {"mac": KEY_B})              # mac's key came from GLYPH_API_KEYS
    client.post("/api/model-servers", json={"name": "Other", "base_url": "http://o/v1"})
    assert _stored(tmp_path)[1]["api_key"] == ""                      # persistable(): stored as ""
    assert _keys()["mac"] == KEY_B                                    # ...and still used in memory


# ---- edit -------------------------------------------------------------------------------------
@pytest.mark.parametrize("sent, kept", [(None, KEY_B), (KEY_MASK, KEY_B), ("", ""),
                                        (NEW_KEY, NEW_KEY)])
def test_edit_keeps_every_key_by_id(client, tmp_path, sent, kept):
    body = {"name": "Mac Studio"} if sent is None else {"api_key": sent}
    r = client.put("/api/model-servers/mac", json=body)
    assert r.status_code == 200 and r.json()["ok"] is True
    assert NEW_KEY not in r.text and KEY_B not in r.text
    assert _keys() == {"primary": KEY_A, "mac": kept}
    assert _stored(tmp_path)[1]["api_key"] == kept
    assert _setting(tmp_path, "llm_api_key") == KEY_A
    _no_side_effects(client)


def test_edit_address_keeps_the_key_unless_told(client, tmp_path):
    r = client.put("/api/model-servers/mac", json={"base_url": "http://mac.lan:1234/v1"})
    assert r.json()["server"] == {"id": "mac", "name": "Mac", "base_url": "http://mac.lan:1234/v1",
                                  "parallel": 1, "api_key": KEY_MASK,
                                  "api_key_set": True}
    assert _keys()["mac"] == KEY_B
    client.put("/api/model-servers/mac", json={"base_url": "http://mac2:1234/v1", "api_key": ""})
    assert _keys()["mac"] == ""


def test_edit_the_primary_moves_base_url_and_api_key(client, tmp_path):
    from glyph import server
    client.put("/api/model-servers/primary", json={"base_url": "http://sparks2:8000/v1",
                                                   "api_key": NEW_KEY})
    assert server.LLM_SETTINGS["base_url"] == "http://sparks2:8000/v1"
    assert server.LLM_SETTINGS["api_key"] == NEW_KEY
    assert _setting(tmp_path, "llm_base_url") == "http://sparks2:8000/v1"
    assert _setting(tmp_path, "llm_api_key") == NEW_KEY
    assert _keys() == {"primary": NEW_KEY, "mac": KEY_B}


def test_edit_an_unknown_server_is_a_404(client, tmp_path):
    before = _stored(tmp_path)
    r = client.put("/api/model-servers/nope", json={"name": "x"})
    assert r.status_code == 404 and "nope" in r.json()["error"]
    assert _stored(tmp_path) == before


def test_an_old_clients_kv_pool_is_never_stored(client, tmp_path):
    client.put("/api/model-servers/primary", json={"parallel": 8})
    client.put("/api/model-servers/mac", json={"name": "Mac Studio"})
    assert [(r["id"], r["parallel"]) for r in _stored(tmp_path)] == [("primary", 8), ("mac", 1)]
    assert not any("kv_pool" in r for r in _stored(tmp_path))


# ---- remove -----------------------------------------------------------------------------------
def test_remove_the_primary_is_refused(client, tmp_path):
    before = _stored(tmp_path)
    r = client.delete("/api/model-servers/primary")
    assert r.status_code == 400
    assert r.json() == {"ok": False, "error": "The primary server cannot be removed — its address "
                                              "and key are the connection"}
    assert _stored(tmp_path) == before


def test_remove_an_unknown_server_is_a_404(client):
    assert client.delete("/api/model-servers/nope").status_code == 404


def test_remove_warns_about_each_role_on_it(client, tmp_path):
    """The exact wording the full save gives when a save removes a server a role names."""
    r = client.delete("/api/model-servers/mac")
    assert r.status_code == 200
    assert r.json() == {"ok": True, "warnings": [
        "Verification model uses a server that was removed — it will run on the primary",
        "Escalation model uses a server that was removed — it will run on the primary"]}
    assert [row["id"] for row in _stored(tmp_path)] == ["primary"]
    assert _keys() == {"primary": KEY_A}
    assert client.woken.calls
    _no_side_effects(client)


def test_the_full_put_says_the_same_warnings(client):
    from glyph import server
    body = dict(client.get("/api/settings").json())
    body["model_servers"] = [body["model_servers"][0]]
    out = client.put("/api/settings", json=body).json()
    assert out["warnings"][:2] == server.removed_server_warnings(
        ms.servers_from_settings(server.LLM_SETTINGS),
        {"Verification model": "mac::qwen-27b", "Escalation model": "mac::big"})


# ---- one set of helpers -------------------------------------------------------------------------
def test_the_full_put_and_the_routes_share_the_helpers(client, monkeypatch):
    from glyph import server
    seen: list[str] = []
    for name in ("_servers_in_memory", "_store_servers", "removed_server_warnings"):
        real = getattr(server, name)

        def spy(*a, _real=real, _name=name, **k):
            seen.append(_name)
            return _real(*a, **k)
        monkeypatch.setattr(server, name, spy)
    client.post("/api/model-servers", json={"name": "New", "base_url": "http://n/v1"})
    client.put("/api/model-servers/new", json={"parallel": 3})
    client.delete("/api/model-servers/new")
    routes = list(seen)
    seen.clear()
    body = dict(client.get("/api/settings").json())
    assert client.put("/api/settings", json=body).json()["ok"] is True
    assert routes == ["_servers_in_memory", "_store_servers"] * 2 + [
        "_servers_in_memory", "_store_servers", "removed_server_warnings"]
    assert seen == ["_servers_in_memory", "_store_servers", "removed_server_warnings"]


def test_no_route_reloads_mcp_stops_images_or_saves_search(client):
    client.post("/api/model-servers", json={"name": "New", "base_url": "http://n/v1",
                                            "api_key": NEW_KEY})
    client.put("/api/model-servers/new", json={"base_url": "http://n2/v1"})
    client.delete("/api/model-servers/new")
    _no_side_effects(client)


def test_the_routes_are_covered_by_the_inline_cli():
    from tests.backend.test_cli_parity import CLI_COVERED, UI_ONLY
    for method in ("POST",):
        assert CLI_COVERED[(method, "/api/model-servers")] == "glyph (inline) /servers add"
    for method in ("PUT", "DELETE"):
        assert CLI_COVERED[(method, "/api/model-servers/{server_id}")].startswith(
            "glyph (inline) /servers")
    assert ("POST", "/api/models") in UI_ONLY and ("GET", "/api/models") in UI_ONLY


@pytest.mark.parametrize("call", [
    lambda c: c.put("/api/model-servers/primary", json={"base_url": "http://sparks2:8000/v1"}),
    lambda c: c.post("/api/model-servers", json={"name": "N", "base_url": "http://n/v1"}),
    lambda c: c.delete("/api/model-servers/mac"),
])
def test_every_route_forgets_the_cached_context_windows(client, call):
    """Review Minor 9: a window detected on the old address must not outlive the move."""
    from glyph import server
    server._ctx_cache["glm"] = 38_400
    assert call(client).json()["ok"] is True
    assert server._ctx_cache == {}


# ---- a Settings page left open while the servers change elsewhere (CLI B3 Minor 6) ----------------
# The full save writes the server list the page LOADED. Merging by id cannot tell a row the page
# deleted from one the CLI added, nor a stale address from a moved one, so the save that cannot
# lose a key is the one that refuses: GET says which list it showed (`model_servers_version`), the
# save sends it back, and a list that changed since is never overwritten — nothing is written at all.
STALE = "Servers changed elsewhere — reload"


def _page(client) -> dict:
    return dict(client.get("/api/settings").json())


def test_a_page_opened_before_the_cli_added_a_server_is_refused_and_loses_nothing(client, tmp_path):
    from glyph import server
    page = _page(client)
    assert page["model_servers_version"]
    assert client.post("/api/model-servers", json={"name": "Studio", "base_url": "http://s/v1",
                                                   "api_key": NEW_KEY}).json()["ok"] is True
    stored, max_steps = _stored(tmp_path), server.LLM_SETTINGS["max_steps"]
    page["max_steps"] = max_steps + 7
    r = client.put("/api/settings", json=page)
    assert r.status_code == 409 and r.json() == {"ok": False, "error": STALE}
    assert _stored(tmp_path) == stored                               # the CLI's server, and its key
    assert _keys() == {"primary": KEY_A, "mac": KEY_B, "studio": NEW_KEY}
    assert server.LLM_SETTINGS["max_steps"] == max_steps             # nothing else was saved either


def test_a_key_changed_elsewhere_makes_the_page_stale_though_the_mask_looks_the_same(client):
    page = _page(client)
    assert client.put("/api/model-servers/mac", json={"api_key": NEW_KEY}).json()["ok"] is True
    fresh = _page(client)
    assert fresh["model_servers"] == page["model_servers"]           # the mask hides the change...
    assert fresh["model_servers_version"] != page["model_servers_version"]   # ...the version does not
    assert client.put("/api/settings", json=page).status_code == 409
    assert _keys()["mac"] == NEW_KEY


def test_the_version_names_no_key():
    servers = [ms.ModelServer("primary", "P", "http://p/v1", KEY_A)]
    v = ms.servers_version(servers)
    assert KEY_A not in v and v == ms.servers_version(list(servers))
    assert v != ms.servers_version([ms.ModelServer("primary", "P", "http://p/v1", NEW_KEY)])


def test_a_fresh_page_saves_and_learns_the_version_it_wrote(client):
    page = _page(client)
    page["temperature"] = 0.4
    out = client.put("/api/settings", json=page).json()
    assert out["ok"] is True
    assert out["model_servers_version"] == _page(client)["model_servers_version"]
    page["model_servers_version"] = out["model_servers_version"]     # a second save from that page
    assert client.put("/api/settings", json=page).json()["ok"] is True


def test_a_client_that_sends_no_version_is_not_checked(client):
    """An older client (it spreads nothing it did not know) keeps saving as it did."""
    page = _page(client)
    client.post("/api/model-servers", json={"name": "Studio", "base_url": "http://s/v1"})
    page.pop("model_servers_version")
    page.pop("model_servers")
    assert client.put("/api/settings", json=page).json()["ok"] is True
