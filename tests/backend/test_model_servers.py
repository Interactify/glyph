"""Several model servers, each with its own number of parallel calls.

The person runs their main model on vLLM across two multi-node GPU servers (four sequences at once) and a second
model on their Mac. Until now Glyph had ONE base URL and ONE process-wide lock, so a second server was
impossible and the Sparks answered one call at a time. A server is now a row with its own address, key
and `parallel`; a model reference may name its server (`"mac::qwen3.8"`); every model call waits on its
OWN server's limiter.
"""
import asyncio
import copy
import json

import pytest
from fastapi.testclient import TestClient

from glyph import config, model_servers as ms
from glyph.agent import llm as _llm
from glyph.agent.llm import OllamaClient
from glyph.model_servers import ModelServer


PRIMARY = ModelServer("primary", "Primary", "http://sparks:8000/v1", "k-sparks", 4)
MAC = ModelServer("mac", "Mac", "http://mac:1234/v1", "k-mac", 1)


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    """Fresh limiters and listing cache per test; the live settings dict restored afterwards."""
    from glyph import server
    monkeypatch.setattr(ms, "_limiters", {})
    monkeypatch.setattr(ms, "LISTER", ms.CachedLister())
    saved = copy.deepcopy(server.LLM_SETTINGS)
    yield
    server.LLM_SETTINGS.clear()
    server.LLM_SETTINGS.update(saved)


# ---- migration and references --------------------------------------------------------------------

def test_old_settings_become_one_primary_server():
    old = {"base_url": "http://localhost:1234/v1", "api_key": "sk"}
    want = [ModelServer("primary", "Primary", "http://localhost:1234/v1", "sk", 1)]
    assert ms.servers_from_settings(old) == want
    assert ms.servers_from_settings({**old, "model_servers": []}) == want


def test_the_primary_follows_the_top_level_address_every_old_reader_uses():
    s = {"base_url": "http://new:8000/v1", "api_key": "new",
         "model_servers": [{"id": "primary", "name": "Sparks", "base_url": "http://old/v1",
                            "api_key": "old", "parallel": 4},
                           {"id": "mac", "name": "Mac", "base_url": "http://mac:1234/v1",
                            "api_key": "k-mac", "parallel": 1}]}
    servers = ms.servers_from_settings(s)
    assert servers[0] == ModelServer("primary", "Sparks", "http://new:8000/v1", "new", 4)
    assert servers[1] == MAC


def test_parallel_is_bounded():
    s = {"base_url": "u", "api_key": "",
         "model_servers": [{"id": "p", "name": "P", "base_url": "u", "parallel": 99},
                           {"id": "q", "name": "Q", "base_url": "v", "parallel": 0}]}
    assert [x.parallel for x in ms.servers_from_settings(s)] == [16, 1]


def test_split_ref():
    assert ms.split_ref("mac::qwen3.8") == ("mac", "qwen3.8")
    assert ms.split_ref("glm") == (None, "glm")
    assert ms.split_ref("qwen3.8:27b-mlx") == (None, "qwen3.8:27b-mlx")   # Ollama's one colon is a tag


async def test_a_qualified_reference_goes_to_its_server():
    async def lister(_s):
        raise AssertionError("a qualified reference never needs a listing")
    assert await ms.resolve("mac::qwen", [PRIMARY, MAC], lister) == (MAC, "qwen")
    # an id nobody has any more: the primary, with the plain model — not a crash
    assert await ms.resolve("gone::qwen", [PRIMARY, MAC], lister) == (PRIMARY, "qwen")


async def test_an_unqualified_reference_goes_to_the_first_server_that_lists_it():
    listings = {"primary": {"glm"}, "mac": {"qwen", "glm"}}

    async def lister(s):
        return listings[s.id]
    assert await ms.resolve("qwen", [PRIMARY, MAC], lister) == (MAC, "qwen")
    assert await ms.resolve("glm", [PRIMARY, MAC], lister) == (PRIMARY, "glm")   # primary first
    assert await ms.resolve("nowhere", [PRIMARY, MAC], lister) == (PRIMARY, "nowhere")


async def test_a_down_server_lists_nothing_and_never_raises():
    calls = []

    async def fetch(server, timeout):
        calls.append(server.id)
        if server.id == "mac":
            raise ConnectionError("refused")
        return ["glm"], {}
    lister = ms.CachedLister(fetch=fetch)
    assert await lister(MAC) == set()
    assert await ms.resolve("qwen", [PRIMARY, MAC], lister) == (PRIMARY, "qwen")


async def test_listings_are_cached_for_a_minute():
    now = [0.0]
    calls = []

    async def fetch(server, timeout):
        calls.append(server.id)
        return ["glm"], {}
    lister = ms.CachedLister(fetch=fetch, clock=lambda: now[0])
    await lister(PRIMARY)
    await lister(PRIMARY)
    assert calls == ["primary"]
    now[0] = 61.0
    await lister(PRIMARY)
    assert calls == ["primary", "primary"]


# ---- the limiter ---------------------------------------------------------------------------------

def _fake_stream(state):
    """A transport that records how many calls are inside the server at once. The first call in
    waits (bounded) for a second to arrive: with room for two they meet; with room for one the
    second can only start after the first gave up waiting."""
    async def stream(self, *a, **kw):
        state["active"] += 1
        state["peak"] = max(state["peak"], state["active"])
        if state["active"] >= 2:
            state["met"].set()
        try:
            await asyncio.wait_for(state["met"].wait(), timeout=0.3)
        except asyncio.TimeoutError:
            pass
        state["active"] -= 1
        return {"content": "x", "reasoning": "", "tool_calls": [], "finish_reason": "stop",
                "usage": {"prompt": 1, "completion": 1, "prompt_last": 1},
                "looped": False}
    return stream


async def _two_calls(monkeypatch, server_a, server_b=None):
    state = {"active": 0, "peak": 0, "met": asyncio.Event()}
    monkeypatch.setattr(_llm.OllamaClient, "_stream_with_load_retry", _fake_stream(state))
    a = OllamaClient("m", base_url="http://127.0.0.1:1/v1", api_key="k", server=server_a)
    b = OllamaClient("m", base_url="http://127.0.0.1:1/v1", api_key="k",
                     server=server_b if server_b is not None else server_a)
    msgs = [{"role": "user", "content": "hi"}]
    await asyncio.gather(a.complete(msgs, []), b.complete(msgs, []))
    return state["peak"]


async def test_two_calls_overlap_on_a_server_that_takes_two(monkeypatch):
    two = ModelServer("sparks", "Sparks", "http://sparks:8000/v1", "", 2)
    assert await _two_calls(monkeypatch, two) == 2


async def test_two_calls_queue_on_a_server_that_takes_one(monkeypatch):
    one = ModelServer("lmstudio", "LM Studio", "http://localhost:1234/v1", "", 1)
    assert await _two_calls(monkeypatch, one) == 1


async def test_serial_servers_do_not_hold_each_other_up(monkeypatch):
    a = ModelServer("a", "A", "http://a/v1", "", 1)
    b = ModelServer("b", "B", "http://b/v1", "", 1)
    assert await _two_calls(monkeypatch, a, b) == 2


async def test_a_client_built_without_a_server_waits_on_the_primarys_limiter(monkeypatch):
    from glyph import server
    server.LLM_SETTINGS["model_servers"] = []
    assert await _two_calls(monkeypatch, None) == 1           # migrated primary: parallel 1
    server.LLM_SETTINGS["model_servers"] = [
        {"id": "primary", "name": "P", "base_url": server.LLM_SETTINGS["base_url"], "parallel": 2}]
    assert await _two_calls(monkeypatch, None) == 2


async def test_resizing_hands_new_calls_a_new_limiter_and_leaves_callers_in_flight_alone():
    s1 = ModelServer("s", "S", "http://s/v1", "", 1)
    old = ms.limiter_for(s1)
    await old.acquire()                     # a call in flight on the old size
    assert ms.limiter_for(s1) is old        # same size → same limiter
    new = ms.limiter_for(ModelServer("s", "S", "http://s/v1", "", 3))
    assert new is not old
    for _ in range(3):
        await asyncio.wait_for(new.acquire(), timeout=0.2)   # the new size is available at once
    old.release()                           # the in-flight call releases what it took


# ---- build_llm -----------------------------------------------------------------------------------

def _two_server_settings(server, **extra):
    server.LLM_SETTINGS.update(
        base_url=PRIMARY.base_url, api_key=PRIMARY.api_key, model="glm",
        model_servers=[{"id": "primary", "name": "Sparks", "base_url": PRIMARY.base_url,
                        "api_key": PRIMARY.api_key, "parallel": 4},
                       {"id": "mac", "name": "Mac", "base_url": MAC.base_url,
                        "api_key": MAC.api_key, "parallel": 1}],
        **extra)


def test_single_model_still_honours_a_role_on_another_server():
    from glyph import server
    _two_server_settings(server, single_model=True, verification_model="mac::qwen")
    c = server.build_llm("mac::qwen")
    assert (c.model, c.server.id, c._base_url) == ("qwen", "mac", MAC.base_url)
    # an unqualified role still collapses onto the main model, on the main model's server
    c = server.build_llm("other-model")
    assert (c.model, c.server.id, c._base_url) == ("glm", "primary", PRIMARY.base_url)
    # a role qualified with the MAIN model's own server collapses too
    c = server.build_llm("primary::other-model")
    assert (c.model, c.server.id) == ("glm", "primary")


def test_without_single_model_a_qualified_role_builds_on_its_server():
    from glyph import server
    _two_server_settings(server, single_model=False)
    c = server.build_llm("mac::qwen")
    assert (c.model, c.server, c._base_url) == ("qwen", ms.servers_from_settings(server.LLM_SETTINGS)[1],
                                                MAC.base_url)
    c = server.build_llm()
    assert (c.model, c.server.id, c.server.parallel) == ("glm", "primary", 4)


def test_one_server_install_builds_exactly_as_before():
    from glyph import server
    server.LLM_SETTINGS.update(base_url="http://localhost:11434/v1", api_key="", model="qwen3.8:27b",
                               model_servers=[], single_model=False)
    c = server.build_llm("qwen3.8:27b")
    assert (c.model, c._base_url, c.server.id, c.server.parallel) == (
        "qwen3.8:27b", "http://localhost:11434/v1", "primary", 1)


async def test_an_unqualified_model_only_the_second_server_has_is_sent_there(monkeypatch):
    """build_llm is synchronous and cannot ask the servers what they hold, so a cold listing
    builds on the primary and the client settles its server before its first call."""
    from glyph import server
    _two_server_settings(server, single_model=False)

    async def fetch(s, timeout):
        return (["qwen"] if s.id == "mac" else ["glm"]), {}
    monkeypatch.setattr(ms, "LISTER", ms.CachedLister(fetch=fetch))
    seen = {}

    async def stream(self, *a, **kw):
        seen["base_url"] = self._base_url
        seen["server"] = self.server.id
        return {"content": "x", "reasoning": "", "tool_calls": [], "finish_reason": "stop",
                "usage": {}, "looped": False}
    monkeypatch.setattr(_llm.OllamaClient, "_stream_with_load_retry", stream)
    c = server.build_llm("qwen")
    await c.complete([{"role": "user", "content": "hi"}], [])
    assert seen == {"base_url": MAC.base_url, "server": "mac"}
    # once the listing is known, the next client is built on the right server straight away
    assert server.build_llm("qwen").server.id == "mac"


def test_resolve_models_keeps_a_utility_role_on_another_server_under_single_model():
    from glyph import server
    _two_server_settings(server, single_model=True, utility_model="mac::small")
    assert server.resolve_models({}) == ("glm", "mac::small")
    server.LLM_SETTINGS["utility_model"] = "small"
    assert server.resolve_models({}) == ("glm", "glm")


# ---- context windows probe the model's own server ------------------------------------------------

async def test_the_context_window_is_probed_on_the_models_own_server(monkeypatch):
    from glyph import server
    from glyph.agent import context_detect
    _two_server_settings(server, single_model=False)
    asked = []

    async def probe(base_url, model, **kw):
        asked.append((base_url, model))
        return 65536, True
    monkeypatch.setattr(context_detect, "probe", probe)
    monkeypatch.setattr(server, "_ctx_learned", {})
    monkeypatch.setattr(server, "_ctx_cache", {})
    assert await server.resolve_context_window("mac::qwen") == 65536
    assert await server.resolve_context_window("glm") == 65536
    assert asked == [(MAC.base_url, "qwen"), (PRIMARY.base_url, "glm")]
    assert set(server._ctx_cache) == {"qwen", "glm"}      # keyed by the plain model id, as before


async def test_recheck_probes_the_models_own_server(monkeypatch):
    from glyph import server
    from glyph.agent import context_detect
    _two_server_settings(server, single_model=False)
    asked = []

    async def probe(base_url, model, **kw):
        asked.append((base_url, model))
        return 131072, True

    async def forget(model):
        server._ctx_learned.pop(model, None)
    monkeypatch.setattr(context_detect, "probe", probe)
    monkeypatch.setattr(server, "_forget_learned_window", forget)
    monkeypatch.setattr(server, "_ctx_learned", {"qwen": 8192})
    monkeypatch.setattr(server, "_ctx_cache", {})
    assert await server.recheck_context_window("mac::qwen", 100) == 131072
    assert asked == [(MAC.base_url, "qwen")]


# ---- the settings API ----------------------------------------------------------------------------

def _client(monkeypatch, tmp_path):
    from glyph import server
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "s.db"))
    return TestClient(server.app)


def _no_listing(monkeypatch):
    from glyph import server

    async def none(*a, **k):
        return None
    monkeypatch.setattr(server, "_list_models", none)


def test_settings_round_trip_servers_and_never_return_their_keys(monkeypatch, tmp_path):
    """Every key behaves like Brave's: GET shows the mask (or "") and a flag, never the key; a save
    that sends the mask back keeps it; "" clears it."""
    from glyph import server
    from glyph.key_mask import KEY_MASK
    _no_listing(monkeypatch)
    with _client(monkeypatch, tmp_path) as c:
        server.LLM_SETTINGS["model_servers"] = []
        server.LLM_SETTINGS["api_key"] = ""
        body = dict(c.get("/api/settings").json())
        assert body["model_servers"] == [{"id": "primary", "name": "Primary",
                                          "base_url": body["base_url"], "parallel": 1,
                                          "api_key": "", "api_key_set": False}]
        assert (body["api_key"], body["api_key_set"]) == ("", False)
        body["model_servers"] = [
            {"id": "primary", "name": "Sparks", "base_url": "http://sparks:8000/v1",
             "api_key": "k-sparks", "parallel": 4},
            {"name": "Mac Qwen", "base_url": "http://mac:1234/v1", "api_key": "k-mac", "parallel": 1}]
        assert c.put("/api/settings", json=body).json()["ok"] is True

        got = c.get("/api/settings").json()
        assert "k-mac" not in json.dumps(got) and "k-sparks" not in json.dumps(got)
        assert [(s["id"], s["name"], s["parallel"], s["api_key"], s["api_key_set"])
                for s in got["model_servers"]] == [
            ("primary", "Sparks", 4, KEY_MASK, True), ("mac-qwen", "Mac Qwen", 1, KEY_MASK, True)]
        # the top-level key — the primary's, which every old reader uses — is masked the same way
        assert (got["api_key"], got["api_key_set"]) == (KEY_MASK, True)
        assert (got["base_url"], server.LLM_SETTINGS["api_key"]) == ("http://sparks:8000/v1", "k-sparks")

        # saving the screen back as GET showed it keeps every stored key
        assert c.put("/api/settings", json=got).json()["ok"] is True
        servers = ms.servers_from_settings(server.LLM_SETTINGS)
        assert [(s.id, s.api_key) for s in servers] == [("primary", "k-sparks"), ("mac-qwen", "k-mac")]
        stored = json.loads(_setting(tmp_path, "llm_model_servers"))
        assert [s["api_key"] for s in stored] == ["k-sparks", "k-mac"]
        assert _setting(tmp_path, "llm_api_key") == "k-sparks"

        # "" clears one key and leaves the other
        again = c.get("/api/settings").json()
        again["model_servers"][1]["api_key"] = ""
        c.put("/api/settings", json=again)
        servers = ms.servers_from_settings(server.LLM_SETTINGS)
        assert [(s.id, s.api_key) for s in servers] == [("primary", "k-sparks"), ("mac-qwen", "")]


def test_an_old_client_that_sends_the_masked_key_back_keeps_it(monkeypatch, tmp_path):
    from glyph import server
    _no_listing(monkeypatch)
    with _client(monkeypatch, tmp_path) as c:
        body = {k: v for k, v in c.get("/api/settings").json().items() if k != "model_servers"}
        body["api_key"] = "sk-real"
        c.put("/api/settings", json=body)
        old = {k: v for k, v in c.get("/api/settings").json().items() if k != "model_servers"}
        assert old["api_key"] != "sk-real"
        c.put("/api/settings", json=old)
        assert server.LLM_SETTINGS["api_key"] == "sk-real"


def test_a_model_list_asked_with_the_mask_uses_the_stored_key(monkeypatch, tmp_path):
    """Settings lists a provider's models with the key GET gave it — now the mask. The provider must
    be asked with the real key of the server at that address, not with eight dots — and an address
    no configured server has gets NO key: the mask must never send a stored key somewhere else.

    A `server_id` in the request no longer decides anything (final review, item 2): the frontend
    stopped sending it, and it carried a server's key to whatever address came with it."""
    from glyph import server
    from glyph.key_mask import KEY_MASK
    asked = []

    async def fake(base_url, api_key=""):
        asked.append((base_url, api_key))
        return {"ok": True, "models": []}
    monkeypatch.setattr(server, "_models_response", fake)
    _no_listing(monkeypatch)
    with _client(monkeypatch, tmp_path) as c:
        body = dict(c.get("/api/settings").json())
        body["model_servers"] = [
            {"id": "primary", "name": "Sparks", "base_url": "http://sparks:8000/v1", "api_key": "a"},
            {"id": "mac", "name": "Mac", "base_url": "http://mac:1234/v1", "api_key": "b"}]
        c.put("/api/settings", json=body)
        c.post("/api/models", json={"base_url": "http://mac:1234/v1", "api_key": KEY_MASK})
        c.post("/api/models", json={"base_url": "http://unknown/v1", "api_key": KEY_MASK})
        c.post("/api/models", json={"base_url": "http://mac:1234/v1", "api_key": "typed"})
        c.get("/api/models", params={"base_url": "http://sparks:8000/v1", "api_key": KEY_MASK})
        c.post("/api/models", json={"base_url": "http://mac:1234/v1", "api_key": KEY_MASK,
                                    "server_id": "mac"})
        c.post("/api/models", json={"base_url": "http://elsewhere/v1", "api_key": KEY_MASK,
                                    "server_id": "mac"})     # that server's address, being edited
        c.post("/api/models", json={"base_url": "http://mac:1234/v1", "api_key": KEY_MASK,
                                    "server_id": "gone"})
    assert asked == [("http://mac:1234/v1", "b"), ("http://unknown/v1", ""),
                     ("http://mac:1234/v1", "typed"), ("http://sparks:8000/v1", "a"),
                     ("http://mac:1234/v1", "b"), ("http://elsewhere/v1", ""),
                     ("http://mac:1234/v1", "b")]


def _setting(tmp_path, key):
    import sqlite3
    with sqlite3.connect(tmp_path / "s.db") as con:
        row = con.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row[0] if row else None


def test_an_old_client_that_sends_only_base_url_moves_the_primary(monkeypatch, tmp_path):
    from glyph import server
    _no_listing(monkeypatch)
    with _client(monkeypatch, tmp_path) as c:
        body = dict(c.get("/api/settings").json())
        body["model_servers"] = [
            {"id": "primary", "name": "Sparks", "base_url": "http://sparks:8000/v1", "api_key": "a",
             "parallel": 4},
            {"id": "mac", "name": "Mac", "base_url": "http://mac:1234/v1", "api_key": "b", "parallel": 1}]
        c.put("/api/settings", json=body)
        old = {k: v for k, v in c.get("/api/settings").json().items() if k != "model_servers"}
        old["base_url"] = "http://elsewhere:8000/v1"
        old["api_key"] = "z"
        assert c.put("/api/settings", json=old).json()["ok"] is True
        servers = ms.servers_from_settings(server.LLM_SETTINGS)
        assert [(s.id, s.base_url, s.api_key, s.parallel) for s in servers] == [
            ("primary", "http://elsewhere:8000/v1", "z", 4), ("mac", "http://mac:1234/v1", "b", 1)]
        stored = json.loads(_setting(tmp_path, "llm_model_servers"))
        assert stored[0]["base_url"] == "http://elsewhere:8000/v1"


def test_servers_come_back_after_a_restart(monkeypatch, tmp_path):
    from glyph import server
    _no_listing(monkeypatch)
    with _client(monkeypatch, tmp_path) as c:
        body = dict(c.get("/api/settings").json())
        body["model_servers"] = [
            {"id": "primary", "name": "Sparks", "base_url": "http://sparks:8000/v1", "api_key": "a",
             "parallel": 4},
            {"id": "mac", "name": "Mac", "base_url": "http://mac:1234/v1", "api_key": "b", "parallel": 1}]
        c.put("/api/settings", json=body)
    server.LLM_SETTINGS["model_servers"] = []
    with _client(monkeypatch, tmp_path):
        assert [s.id for s in ms.servers_from_settings(server.LLM_SETTINGS)] == ["primary", "mac"]


def test_a_servers_models_are_listed_with_their_windows(monkeypatch, tmp_path):
    from glyph import server
    _no_listing(monkeypatch)
    asked = []

    async def fetch(s, timeout):
        asked.append((s.id, s.base_url, timeout))
        if s.id == "mac":
            raise ConnectionError("connection refused")
        return ["glm", "glm-air"], {"glm": 850000, "glm-air": None}
    monkeypatch.setattr(ms, "fetch_models", fetch)
    with _client(monkeypatch, tmp_path) as c:
        body = dict(c.get("/api/settings").json())
        body["model_servers"] = [
            {"id": "primary", "name": "Sparks", "base_url": "http://sparks:8000/v1", "parallel": 4},
            {"id": "mac", "name": "Mac", "base_url": "http://mac:1234/v1", "parallel": 1}]
        c.put("/api/settings", json=body)
        assert c.get("/api/model-servers/primary/models").json() == {
            "ok": True, "models": ["glm", "glm-air"], "context": {"glm": 850000, "glm-air": None}}
        down = c.get("/api/model-servers/mac/models").json()
        assert down["ok"] is False and "refused" in down["error"]
        assert c.get("/api/model-servers/nope/models").status_code == 404
    assert asked[0] == ("primary", "http://sparks:8000/v1", 10.0)


# ---- fix round 1 ---------------------------------------------------------------------------------

def _two_servers_saved(c):
    body = dict(c.get("/api/settings").json())
    body["model_servers"] = [
        {"id": "primary", "name": "Sparks", "base_url": "http://sparks:8000/v1", "api_key": "a",
         "parallel": 4},
        {"id": "mac", "name": "Mac", "base_url": "http://mac:1234/v1", "api_key": "b", "parallel": 1}]
    c.put("/api/settings", json=body)


def test_a_client_that_spreads_get_and_changes_base_url_moves_the_primary(monkeypatch, tmp_path):
    """Onboarding and the Settings store send GET's body back with one field changed. The rows came
    along untouched, so the changed top-level field is the one the person meant."""
    from glyph import server
    _no_listing(monkeypatch)
    with _client(monkeypatch, tmp_path) as c:
        _two_servers_saved(c)
        body = dict(c.get("/api/settings").json())
        body["base_url"] = "http://moved:8000/v1"
        c.put("/api/settings", json=body)
        servers = ms.servers_from_settings(server.LLM_SETTINGS)
        assert [(s.id, s.base_url, s.api_key) for s in servers] == [
            ("primary", "http://moved:8000/v1", "a"), ("mac", "http://mac:1234/v1", "b")]
        assert c.get("/api/settings").json()["model_servers"][0]["base_url"] == "http://moved:8000/v1"


def test_a_client_that_spreads_get_and_changes_api_key_changes_the_primarys_key(monkeypatch, tmp_path):
    from glyph import server
    _no_listing(monkeypatch)
    with _client(monkeypatch, tmp_path) as c:
        _two_servers_saved(c)
        body = dict(c.get("/api/settings").json())
        body["api_key"] = "new-key"
        c.put("/api/settings", json=body)
        servers = ms.servers_from_settings(server.LLM_SETTINGS)
        assert [(s.id, s.api_key) for s in servers] == [("primary", "new-key"), ("mac", "b")]
        assert server.LLM_SETTINGS["api_key"] == "new-key"


def test_an_edited_primary_row_wins_over_the_top_level_fields(monkeypatch, tmp_path):
    from glyph import server
    _no_listing(monkeypatch)
    with _client(monkeypatch, tmp_path) as c:
        _two_servers_saved(c)
        body = dict(c.get("/api/settings").json())
        body["model_servers"][0] = {**body["model_servers"][0], "base_url": "http://row:8000/v1",
                                    "api_key": "row-key"}
        body["base_url"] = "http://top:8000/v1"
        body["api_key"] = "top-key"
        c.put("/api/settings", json=body)
        p = ms.servers_from_settings(server.LLM_SETTINGS)[0]
        assert (p.base_url, p.api_key) == ("http://row:8000/v1", "row-key")


def test_omitting_the_top_level_key_keeps_it(monkeypatch, tmp_path):
    from glyph import server
    _no_listing(monkeypatch)
    with _client(monkeypatch, tmp_path) as c:
        _two_servers_saved(c)
        body = {k: v for k, v in c.get("/api/settings").json().items() if k != "api_key"}
        c.put("/api/settings", json=body)
        assert server.LLM_SETTINGS["api_key"] == "a"


async def test_lowering_parallel_in_settings_makes_an_old_clients_calls_serial(monkeypatch):
    """The size comes from the LIVE settings, not the snapshot a client was built with — a client
    built while the server took four must not keep four slots after the person set one."""
    from glyph import server
    _two_server_settings(server, single_model=False)
    old = server.build_llm("glm")
    assert old.server.parallel == 4
    server.LLM_SETTINGS["model_servers"][0]["parallel"] = 1
    state = {"active": 0, "peak": 0, "met": asyncio.Event()}
    monkeypatch.setattr(_llm.OllamaClient, "_stream_with_load_retry", _fake_stream(state))
    new = server.build_llm("glm")
    msgs = [{"role": "user", "content": "hi"}]
    await asyncio.gather(old.complete(msgs, []), new.complete(msgs, []), old.complete(msgs, []))
    assert state["peak"] == 1


async def test_alternating_snapshots_do_not_mint_fresh_limiters(monkeypatch):
    from glyph import server
    _two_server_settings(server, single_model=False)
    snap4 = ms.servers_from_settings(server.LLM_SETTINGS)[0]
    snap1 = ModelServer(snap4.id, snap4.name, snap4.base_url, snap4.api_key, 1)
    assert ms.limiter_for(snap4) is ms.limiter_for(snap1) is ms.limiter_for(snap4)


async def test_resolve_asks_the_primary_first_and_the_rest_only_when_it_lacks_the_model():
    asked = []

    async def lister(s):
        asked.append(s.id)
        return {"glm"} if s.id == "primary" else {"qwen"}
    assert await ms.resolve("glm", [PRIMARY, MAC], lister) == (PRIMARY, "glm")
    assert asked == ["primary"]
    assert await ms.resolve("qwen", [PRIMARY, MAC], lister) == (MAC, "qwen")
    assert asked == ["primary", "primary", "mac"]


async def test_concurrent_cold_lookups_share_one_fetch():
    calls = []
    gate = asyncio.Event()

    async def fetch(server, timeout):
        calls.append(server.id)
        await gate.wait()
        return ["glm"], {}
    lister = ms.CachedLister(fetch=fetch)
    tasks = [asyncio.create_task(lister(PRIMARY)) for _ in range(3)]
    await asyncio.sleep(0)
    gate.set()
    assert [await t for t in tasks] == [{"glm"}] * 3
    assert calls == ["primary"]


async def test_the_single_model_decision_does_not_depend_on_a_warm_cache(monkeypatch):
    """The main model lives on the Mac. With a cold cache a synchronous guess says "primary", which
    would call a role qualified with the Mac "another server" and honour it. The run-start decision
    asks."""
    from glyph import server
    _two_server_settings(server, single_model=True)
    server.LLM_SETTINGS["model"] = "qwen"

    async def fetch(s, timeout):
        return (["qwen"] if s.id == "mac" else ["glm"]), {}
    monkeypatch.setattr(ms, "LISTER", ms.CachedLister(fetch=fetch))
    assert await ms.honoured_role_async("mac::small", server.LLM_SETTINGS) is False
    assert await ms.honoured_role_async("primary::glm", server.LLM_SETTINGS) is True
    # and having asked, the synchronous callers (build_llm) now agree
    assert ms.honoured_role("mac::small", server.LLM_SETTINGS) is False


async def test_two_first_calls_settle_the_server_once(monkeypatch):
    from glyph import server
    _two_server_settings(server, single_model=False)
    fetches = []

    async def fetch(s, timeout):
        fetches.append(s.id)
        await asyncio.sleep(0.01)
        return (["qwen"] if s.id == "mac" else ["glm"]), {}
    monkeypatch.setattr(ms, "LISTER", ms.CachedLister(fetch=fetch))
    settles = []
    c = server.build_llm("qwen")
    late = c._late_server

    async def counting():
        settles.append(1)
        return await late()
    c._late_server = counting

    sent_to = []

    async def stream(self, *a, **kw):
        sent_to.append(self._base_url)
        return {"content": "x", "reasoning": "", "tool_calls": [], "finish_reason": "stop",
                "usage": {}, "looped": False}
    monkeypatch.setattr(_llm.OllamaClient, "_stream_with_load_retry", stream)
    msgs = [{"role": "user", "content": "hi"}]
    await asyncio.gather(c.complete(msgs, []), c.complete(msgs, []))
    assert settles == [1]
    assert sent_to == [MAC.base_url, MAC.base_url], "the second call waited for the first to settle"


def test_a_row_without_an_id_keeps_the_id_of_the_server_at_its_address():
    previous = [PRIMARY, MAC]
    rows = [{"name": "Renamed", "base_url": PRIMARY.base_url},
            {"name": "Mac Studio", "base_url": MAC.base_url}]
    assert [s.id for s in ms.normalize(rows, previous)] == ["primary", "mac"]



def test_a_first_row_without_an_id_at_another_address_inherits_nothing():
    """Position is not identity (final review, item 2). A first row that brings no id and names an
    address no stored server has is a NEW server: it takes neither the primary's id nor its key —
    or the mask would carry the primary's key to that address."""
    from glyph.key_mask import KEY_MASK
    previous = [PRIMARY, MAC]
    rows = [{"name": "Sparks", "base_url": "http://moved/v1", "api_key": KEY_MASK}]
    [s] = ms.normalize(rows, previous)
    assert (s.id, s.api_key) == ("sparks", "")
    # …nor by its name: "Primary" slugs to the stored primary's id, and must not borrow its key
    rows = [{"name": "Primary", "base_url": "http://elsewhere/v1", "api_key": KEY_MASK}]
    [s] = ms.normalize(rows, previous)
    assert s.id != "primary" and s.api_key == ""


def test_a_row_that_keeps_its_id_keeps_its_key_at_a_new_address():
    """The owner's saved edit: the same server (same id), moved. Its key goes with it."""
    from glyph.key_mask import KEY_MASK
    rows = [{"id": "primary", "name": "Sparks", "base_url": "http://moved/v1", "api_key": KEY_MASK},
            {"name": "Mac", "base_url": MAC.base_url, "api_key": KEY_MASK}]
    servers = ms.normalize(rows, [PRIMARY, MAC])
    assert [(s.id, s.base_url, s.api_key) for s in servers] == [
        ("primary", "http://moved/v1", "k-sparks"), ("mac", MAC.base_url, "k-mac")]


# ---- the window probe carries the model's own server's key (final review, item 3) ---------------

def _recording_probe(monkeypatch, result=(65536, True)):
    from glyph.agent import context_detect
    asked = []

    async def probe(base_url, model, **kw):
        asked.append((base_url, model, kw.get("api_key", "")))
        return result
    monkeypatch.setattr(context_detect, "probe", probe)
    return asked


async def test_resolving_a_window_sends_each_servers_own_key(monkeypatch):
    from glyph import server
    _two_server_settings(server, single_model=False)
    asked = _recording_probe(monkeypatch)
    monkeypatch.setattr(server, "_ctx_learned", {})
    monkeypatch.setattr(server, "_ctx_cache", {})
    await server.resolve_context_window("mac::qwen")
    await server.resolve_context_window("glm")
    assert asked == [(MAC.base_url, "qwen", "k-mac"), (PRIMARY.base_url, "glm", "k-sparks")]


async def test_a_recheck_sends_the_models_own_servers_key(monkeypatch):
    from glyph import server
    _two_server_settings(server, single_model=False)
    asked = _recording_probe(monkeypatch, (131072, True))

    async def forget(model):
        server._ctx_learned.pop(model, None)
    monkeypatch.setattr(server, "_forget_learned_window", forget)
    monkeypatch.setattr(server, "_ctx_learned", {"qwen": 8192})
    monkeypatch.setattr(server, "_ctx_cache", {})
    await server.recheck_context_window("mac::qwen", 100)
    assert asked == [(MAC.base_url, "qwen", "k-mac")]


def test_settings_asks_the_main_models_server_with_its_key(monkeypatch, tmp_path):
    from glyph import server
    _no_listing(monkeypatch)
    with _client(monkeypatch, tmp_path) as c:
        _two_servers_saved(c)
        asked = _recording_probe(monkeypatch, (850000, True))
        body = c.get("/api/settings").json()
    assert body["loaded_context"] == 850000
    assert asked and asked[-1][2] == "a"            # the primary's stored key, never the mask


# ---- a role on a removed server is said at save time (final review, item 8) ---------------------

def test_a_role_on_a_server_that_was_removed_gets_a_save_warning(monkeypatch, tmp_path):
    """`resolve` quietly runs an unknown server id on the primary (and logs it). The person should
    hear it where they made the change — on the save that removed the server."""
    _no_listing(monkeypatch)
    with _client(monkeypatch, tmp_path) as c:
        _two_servers_saved(c)
        body = dict(c.get("/api/settings").json())
        body["verification_model"] = "mac::qwen"
        body["execution_model"] = "primary::glm-air"
        body["model_servers"] = [r for r in body["model_servers"] if r["id"] != "mac"]
        warnings = c.put("/api/settings", json=body).json()["warnings"]
    assert ("Verification model uses a server that was removed — it will run on the primary"
            in warnings)
    assert not any("Execution model" in w for w in warnings)


def test_no_warning_while_every_roles_server_exists(monkeypatch, tmp_path):
    _no_listing(monkeypatch)
    with _client(monkeypatch, tmp_path) as c:
        _two_servers_saved(c)
        body = dict(c.get("/api/settings").json())
        body["verification_model"] = "mac::qwen"
        warnings = c.put("/api/settings", json=body).json()["warnings"]
    assert not any("removed" in w for w in warnings)


# ---- a role on another server runs with ITS OWN window (final review, items 1 and 9) -----------
#
# The person's setup: GLM on vLLM across two multi-node GPU servers (850k) is the main model, single-model on,
# and a Qwen 27B on LM Studio on their Mac (a much smaller window) is the Verification role. Every
# judge and sub-agent used to be handed `limit` — resolved for the MAIN model — so the Qwen verifier
# was told 850k, never compacted, and failed at its real window.

def _engine_on_two_servers(server, windows, *, calls=None, context_limit=32768):
    """An Engine (no __init__, as the other engine tests build it) over the person's two servers,
    whose context resolver answers `windows[ref]` and records every reference it is asked for."""
    from glyph.agent.engine import Engine
    _two_server_settings(server, single_model=True, verification_model="mac::qwen")
    e = Engine.__new__(Engine)
    e.db, e._ctx_override, e._ctx_corrected = None, {}, {}
    e.context_learn = e.context_forget = e.context_recheck = None
    e._llm_settings = server.LLM_SETTINGS
    e.context_limit = context_limit
    asked = calls if calls is not None else []

    async def resolver(ref):
        asked.append(ref)
        value = windows[ref]
        if isinstance(value, BaseException):
            raise value
        if value == "hang":
            await asyncio.sleep(3600)
        return value
    e.context_resolver = resolver
    return e, asked


async def test_a_verifier_on_another_server_gets_that_servers_window():
    from glyph import server
    e, asked = _engine_on_two_servers(server, {"mac::qwen": 38400})
    verifier = server.build_llm("mac::qwen")
    assert await e._window_for_client(verifier, "glm", 850000) == (38400, "mac::qwen")
    assert asked == ["mac::qwen"]          # qualified, so the probe asks the Mac, not the Sparks


async def test_the_main_models_own_client_keeps_the_main_window_and_asks_nothing():
    from glyph import server
    e, asked = _engine_on_two_servers(server, {})
    main = server.build_llm("glm")
    assert await e._window_for_client(main, "glm", 850000) == (850000, "glm")
    # an unqualified role collapses onto the main model under single-model: the same client
    assert await e._window_for_client(server.build_llm("other"), "glm", 850000) == (850000, "glm")
    assert asked == []


async def test_a_server_that_does_not_answer_in_time_gets_the_smaller_safe_window(monkeypatch):
    from glyph import server
    from glyph.agent import engine as eng
    monkeypatch.setattr(eng, "FOREIGN_WINDOW_TIMEOUT_S", 0.05)
    e, _ = _engine_on_two_servers(server, {"mac::qwen": "hang"}, context_limit=32768)
    assert await e._window_for_client(server.build_llm("mac::qwen"), "glm", 850000) == (
        32768, "mac::qwen")          # min(main limit, configured default) — never the 850k


async def test_a_resolver_that_raises_gets_the_smaller_safe_window():
    from glyph import server
    e, _ = _engine_on_two_servers(server, {"mac::qwen": RuntimeError("down")}, context_limit=32768)
    assert await e._window_for_client(server.build_llm("mac::qwen"), "glm", 16000) == (
        16000, "mac::qwen")


async def test_the_window_is_asked_once_per_run():
    from glyph import server
    e, asked = _engine_on_two_servers(server, {"mac::qwen": 38400})
    v = server.build_llm("mac::qwen")
    await e._window_for_client(v, "glm", 850000)
    await e._window_for_client(v, "glm", 850000)
    assert asked == ["mac::qwen"]
    e.clear_corrected_windows()                   # the next run asks afresh
    await e._window_for_client(v, "glm", 850000)
    assert asked == ["mac::qwen", "mac::qwen"]


async def test_the_judge_runs_with_the_verifiers_window_and_key(monkeypatch):
    """`_run_judge` is where the verifier and the second opinion run — both get the judge's window."""
    from glyph import server
    from glyph.agent import loop
    from glyph.agent.manifest import Manifest
    e, _ = _engine_on_two_servers(server, {"mac::qwen": 38400})
    e._stop_sessions = set()
    got = {}

    async def fake_run_agent(task, llm, registry, emit, **kw):
        got.update(context_limit=kw["context_limit"], model=kw["model"])
        return []
    monkeypatch.setattr(loop, "run_agent", fake_run_agent)
    await e._run_judge("v1", "check it", server.build_llm("mac::qwen"), None, lambda ev: None,
                       manifest=Manifest(), sub_cap=10, main_model="glm", limit=850000,
                       session_id="s")
    assert got == {"context_limit": 38400, "model": "mac::qwen"}
    # …and the main model's own judge is exactly as before
    await e._run_judge("v2", "check it", server.build_llm("glm"), None, lambda ev: None,
                       manifest=Manifest(), sub_cap=10, main_model="glm", limit=850000,
                       session_id="s")
    assert got == {"context_limit": 850000, "model": "glm"}


async def test_a_correction_on_another_server_reaches_the_runs_after_it():
    """Item 9: the correction and `_limit_for` file a model on a non-primary server under the SAME
    key — the qualified reference. The judge's loop reports under the key it was given, so a window
    it corrects mid-run reaches the next verification."""
    from glyph import server
    e, _ = _engine_on_two_servers(server, {"mac::qwen": 38400})

    async def recheck(model, prompt_tokens):
        return 65536 if model == "mac::qwen" else None
    e.context_recheck = recheck
    v = server.build_llm("mac::qwen")
    limit, key = await e._window_for_client(v, "glm", 850000)
    assert (limit, key) == (38400, "mac::qwen")
    await e._on_model_answered(key, 1000)            # what the judge's loop calls, with its key
    assert await e._window_for_client(v, "glm", 850000) == (65536, "mac::qwen")
    assert e._limit_for("mac::qwen", 38400) == 65536


async def test_a_main_model_on_another_server_files_corrections_where_sub_runs_read_them():
    """A decomposition model placed on the Mac becomes the plan run's main model ("mac::qwen"). The
    main loop reported corrections under the client's plain id ("qwen") while every sub-run read
    `_limit_for("mac::qwen")` — the correction never arrived."""
    from glyph import server
    e, _ = _engine_on_two_servers(server, {})
    main = server.build_llm("mac::qwen")
    assert e._client_window_key(main, "mac::qwen") == e._window_key("mac::qwen") == "mac::qwen"
    e._remember_corrected_window(e._client_window_key(main, "mac::qwen"), 65536)
    assert e._limit_for("mac::qwen", 38400) == 65536
    # the primary keeps its plain ids: a qualified and a plain reference are one key there
    assert e._window_key("primary::glm") == e._window_key("glm") == "glm"
