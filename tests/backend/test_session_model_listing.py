"""The per-session model picker's listing: GET /api/models/chat (fakes only, no real server)."""
from __future__ import annotations

import asyncio
import copy
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from glyph import model_servers as ms
from glyph.model_servers import ModelServer

ROUTER = {"data": [
    {"id": "GLM", "kind": "llm", "status": "ready", "max_model_len": 850000,
     "concurrent_with_video": False},
    {"id": "Qwen", "kind": "llm", "status": "stopped", "max_model_len": 262144,
     "concurrent_with_video": True},
    {"id": "H3", "kind": "video"},
    {"id": "Qwen-Image", "kind": "image"},
]}
PLAIN = {"data": [{"id": "gpt-x"}, {"id": "other", "max_model_len": 8192}]}
SERVERS = [ModelServer("router", "chip", "http://router/v1"), ModelServer("mac", "Mac", "http://mac/v1")]


@pytest.fixture(autouse=True)
def _fresh():
    ms.reset_chat_listing()
    yield
    ms.reset_chat_listing()


def fake(calls=None, slow=()):
    async def handler(req: httpx.Request):
        if calls is not None:
            calls.append(req.url.host)
        if req.url.host in slow:
            await asyncio.sleep(10)
        return httpx.Response(200, json=ROUTER if req.url.host == "router" else PLAIN)
    return httpx.MockTransport(handler)


def listing(**kw):
    return asyncio.run(ms.list_chat_models(SERVERS, transport=fake(), **kw))


def test_chat_models_keep_llm_and_kindless_and_drop_video_and_image():
    router, mac = listing()
    assert [m.id for m in router.models] == ["GLM", "Qwen"]
    assert [m.id for m in mac.models] == ["gpt-x", "other"]
    assert router.reachable and mac.reachable


def test_router_extras_are_passed_through_and_absent_ones_are_null():
    router, mac = listing()
    glm, qwen = router.models
    assert (glm.status, glm.context, glm.concurrent_with_video) == ("ready", 850000, False)
    assert (qwen.status, qwen.context, qwen.concurrent_with_video) == ("stopped", 262144, True)
    gpt, other = mac.models
    assert (gpt.status, gpt.context, gpt.concurrent_with_video) == (None, None, None)
    assert other.context == 8192


def test_refs_are_qualified_with_the_server_id():
    router, mac = listing()
    assert router.models[0].ref == "router::GLM"
    assert mac.models[0].ref == "mac::gpt-x"


def test_an_unreachable_server_is_listed_unreachable_and_never_hangs():
    t0 = time.monotonic()
    router, mac = asyncio.run(ms.list_chat_models(SERVERS, transport=fake(slow={"mac"})))
    assert time.monotonic() - t0 < 3.5
    assert router.reachable and not mac.reachable and mac.models == []


def test_the_listing_is_cached_for_30_seconds():
    calls: list[str] = []
    clock = [100.0]

    async def go():
        for at in (100.0, 120.0, 131.0):
            clock[0] = at
            await ms.list_chat_models(SERVERS, transport=fake(calls), now=lambda: clock[0])
    asyncio.run(go())
    assert calls.count("router") == 2 and calls.count("mac") == 2   # 100 and 131; 120 was cached


@pytest.fixture
def route(monkeypatch):
    from glyph import server

    saved = copy.deepcopy(server.LLM_SETTINGS)
    ms.LISTER._cache.clear()
    server.LLM_SETTINGS["model_servers"] = [
        {"id": "router", "name": "chip", "base_url": "http://router/v1"},
        {"id": "mac", "name": "Mac", "base_url": "http://mac/v1"}]
    server.LLM_SETTINGS["base_url"] = "http://router/v1"
    real = ms.list_chat_models
    slow: set = set()

    async def faked(servers, **kw):
        return await real(servers, transport=fake(slow=slow), **kw)
    monkeypatch.setattr(ms, "list_chat_models", faked)
    try:
        with TestClient(server.app) as c:
            def get(model, **settings):
                ms.reset_chat_listing()
                server.LLM_SETTINGS["model"] = model
                server.LLM_SETTINGS.update(settings)
                return c.get("/api/models/chat").json()
            get.slow = slow
            yield get
    finally:
        server.LLM_SETTINGS.clear()
        server.LLM_SETTINGS.update(saved)
        ms.LISTER._cache.clear()
        ms.reset_chat_listing()


def test_the_route_names_what_follow_settings_resolves_to(route):
    body = route("mac::gpt-x")
    assert body["follow"] == {"ref": "mac::gpt-x"}
    assert [s["id"] for s in body["servers"]] == ["router", "mac"]
    assert body["servers"][0]["models"][0]["ref"] == "router::GLM"
    assert route("GLM")["follow"] == {"ref": "router::GLM"}
    assert route("gpt-x")["follow"] == {"ref": "mac::gpt-x"}


def test_a_dead_server_and_an_unqualified_model_stay_within_the_listing_bound(route):
    route.slow.add("router")
    t0 = time.monotonic()
    body = route("gpt-x")
    assert time.monotonic() - t0 < 3.5
    assert body["follow"] == {"ref": "mac::gpt-x"}
    assert body["servers"][0]["reachable"] is False


def test_single_model_collapses_follow_onto_the_main_model(route):
    body = route("GLM", single_model=True, execution_model="mac::gpt-x")
    assert body["follow"] == {"ref": "router::GLM"}


def test_a_model_on_no_server_falls_back_without_crashing(route):
    assert route("ghost")["follow"] == {"ref": "router::ghost"}


def test_an_unset_model_follows_nothing(route):
    assert route("")["follow"] == {"ref": ""}


def test_an_unreachable_row_is_cached_only_briefly():
    calls: list[str] = []

    async def handler(req: httpx.Request):
        calls.append(req.url.host)
        if req.url.host == "mac":
            return httpx.Response(503)
        return httpx.Response(200, json=ROUTER)

    async def go():
        for at in (100.0, 103.0, 106.0):
            await ms.list_chat_models(SERVERS, transport=httpx.MockTransport(handler),
                                      now=lambda: at)
    asyncio.run(go())
    assert calls.count("router") == 1          # healthy: 30 s
    assert calls.count("mac") == 2             # down: re-asked once ~5 s have passed (100, 106)


def test_listing_one_server_keeps_the_others_cached():
    """A run checks only its chosen server; that must not evict the picker's other rows."""
    calls: list[str] = []

    async def go():
        await ms.list_chat_models(SERVERS, transport=fake(calls), now=lambda: 100.0)
        await ms.list_chat_models(SERVERS[:1], transport=fake(calls), now=lambda: 101.0)
        await ms.list_chat_models(SERVERS, transport=fake(calls), now=lambda: 102.0)
    asyncio.run(go())
    assert calls.count("router") == 1 and calls.count("mac") == 1


def test_old_entries_are_pruned_by_age():
    async def go():
        await ms.list_chat_models(SERVERS, transport=fake(), now=lambda: 100.0)
        await ms.list_chat_models(SERVERS[:1], transport=fake(), now=lambda: 200.0)
    asyncio.run(go())
    assert {k[0] for k in ms._chat_cache} == {"router"}


def test_the_listing_never_carries_a_server_key(monkeypatch):
    from glyph import server
    monkeypatch.setitem(server.LLM_SETTINGS, "model_servers", [
        {"id": "router", "name": "chip", "base_url": "http://router/v1",
         "api_key": "sk-secret-test-key"}])
    monkeypatch.setitem(server.LLM_SETTINGS, "base_url", "http://router/v1")
    monkeypatch.setitem(server.LLM_SETTINGS, "model", "GLM")
    real = ms.list_chat_models

    async def faked(servers, **kw):
        return await real(servers, transport=fake(), **kw)
    monkeypatch.setattr(ms, "list_chat_models", faked)
    with TestClient(server.app) as c:
        r = c.get("/api/models/chat")
    assert r.status_code == 200 and r.json()["servers"][0]["models"]
    assert "sk-secret-test-key" not in r.text and "api_key" not in r.text


def test_the_listing_is_behind_login_through_the_phone_listener(monkeypatch):
    from glyph import server
    from glyph.auth import hash_password
    from glyph.phone.proxied import ProxiedApp

    async def faked(servers, **kw):
        return []
    monkeypatch.setattr(ms, "list_chat_models", faked)
    monkeypatch.setitem(server.LLM_SETTINGS, "auth_username", "u")
    monkeypatch.setitem(server.LLM_SETTINGS, "auth_password_hash", hash_password("pw"))
    with TestClient(server.app):
        prox = TestClient(ProxiedApp(server.app), base_url="https://testserver")
        assert prox.get("/api/models/chat").status_code == 401
        assert prox.post("/api/login", json={"username": "u", "password": "pw"}).status_code == 200
        assert prox.get("/api/models/chat").status_code == 200
