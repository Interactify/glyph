"""The gate's verdict tracks the router: discovery is primed when video is on, re-read on a settings
save and every minute, and a removed server stops being exclusive."""
import asyncio

import httpx
import pytest
from fastapi.testclient import TestClient

from glyph import server
from glyph.media import discovery, gate
from glyph.media import lifecycle

LLM = {"id": "qwen", "kind": "llm"}
VID = {"id": "MiniMax-H3", "kind": "video"}


@pytest.fixture(autouse=True)
def _clean():
    discovery.reset()
    yield
    discovery.reset()
    gate.set_exclusive_check(None)


class Router:
    def __init__(self, body):
        self.body, self.calls = body, 0

    def __call__(self, req):
        self.calls += 1
        return httpx.Response(200, json=self.body)


def settings(enabled=True, url="http://chip.test/v1"):
    return {"video_gen_enabled": enabled, "base_url": url, "api_key": ""}


async def _run_watch(s, transport, *, refresh_s=60.0, until, wake=True):
    lifecycle._wake = asyncio.Event() if wake else None
    task = asyncio.ensure_future(lifecycle.watch(lambda: s, refresh_s=refresh_s, tick_s=0.01,
                                                 transport=transport))
    try:
        for _ in range(500):
            if until():
                return
            await asyncio.sleep(0.01)
        raise AssertionError("the watcher never got there")
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        lifecycle._wake = None


async def test_the_watcher_primes_discovery_when_video_is_on():
    r = Router({"data": [LLM, VID], "concurrent_kinds": False})
    await _run_watch(settings(), httpx.MockTransport(r), until=lambda: r.calls >= 1)
    assert discovery.exclusive_for("primary") is True


async def test_the_watcher_reads_nothing_while_video_is_off():
    r = Router({"data": [LLM, VID]})
    s = settings(enabled=False)
    lifecycle._wake = asyncio.Event()
    task = asyncio.ensure_future(lifecycle.watch(lambda: s, tick_s=0.01,
                                                 transport=httpx.MockTransport(r)))
    await asyncio.sleep(0.1)
    assert r.calls == 0
    s["video_gen_enabled"] = True                       # switched on: read at once
    for _ in range(100):
        if r.calls:
            break
        await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    lifecycle._wake = None
    assert r.calls == 1


async def test_a_nudge_rereads_so_the_gate_lets_go_when_chat_fits_beside_video():
    r = Router({"data": [LLM, VID], "concurrent_kinds": False})
    s = settings()
    lifecycle._wake = asyncio.Event()
    task = asyncio.ensure_future(lifecycle.watch(lambda: s, tick_s=0.01,
                                                 transport=httpx.MockTransport(r)))
    try:
        for _ in range(100):
            if r.calls:
                break
            await asyncio.sleep(0.01)
        assert discovery.exclusive_for("primary", "qwen") is True
        await asyncio.sleep(0.05)
        assert r.calls == 1                             # the cache holds between refreshes
        r.body = {"data": [{**LLM, discovery._flag_field("video"): True}, VID], "concurrent_kinds": True}
        lifecycle.nudge()
        for _ in range(100):
            if r.calls >= 2:
                break
            await asyncio.sleep(0.01)
        assert discovery.exclusive_for("primary", "qwen") is False
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        lifecycle._wake = None


async def test_the_minute_refresh_rereads_without_a_nudge():
    r = Router({"data": [LLM, VID]})
    await _run_watch(settings(), httpx.MockTransport(r), refresh_s=0.02, until=lambda: r.calls >= 3)


async def test_an_edited_server_list_is_read_at_the_next_tick():
    r = Router({"data": [LLM, VID]})
    s = settings()
    seen_urls = []

    def handler(req):
        seen_urls.append(req.url.host)
        return r(req)
    lifecycle._wake = None                              # no nudge: only the version can tell
    task = asyncio.ensure_future(lifecycle.watch(lambda: s, tick_s=0.01,
                                                 transport=httpx.MockTransport(handler)))
    try:
        for _ in range(100):
            if seen_urls:
                break
            await asyncio.sleep(0.01)
        s["base_url"] = "http://other.test/v1"
        for _ in range(100):
            if "other.test" in seen_urls:
                break
            await asyncio.sleep(0.01)
        assert "other.test" in seen_urls
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


async def test_a_settings_read_that_raises_does_not_end_the_watcher(monkeypatch):
    from glyph import model_servers
    r = Router({"data": [LLM, VID]})
    calls = []
    real = model_servers.servers_from_settings

    def flaky(s):
        calls.append(1)
        if len(calls) <= 2:
            raise ValueError("a row the parser chokes on")
        return real(s)
    monkeypatch.setattr(model_servers, "servers_from_settings", flaky)
    lifecycle._wake = asyncio.Event()
    s = settings()
    task = asyncio.ensure_future(lifecycle.watch(lambda: s, tick_s=0.01,
                                                 transport=httpx.MockTransport(r)))
    try:
        for _ in range(200):
            if r.calls:
                break
            await asyncio.sleep(0.01)
        assert len(calls) > 2 and r.calls == 1 and not task.done()
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        lifecycle._wake = None


def test_the_lifespan_installs_the_check_and_takes_it_away(monkeypatch, tmp_path):
    monkeypatch.setattr(server.config, "DB_PATH", str(tmp_path / "s.db"))
    monkeypatch.setitem(server.LLM_SETTINGS, "video_gen_enabled", False)
    with TestClient(server.app):
        assert gate._check is discovery.exclusive_for
    assert gate._check is gate._never and lifecycle._task is None


@pytest.fixture
def no_router(monkeypatch):
    """The watcher must never reach a real model server from a test: count its reads instead."""
    reads = []

    async def fake_find(kind, servers, **kw):
        reads.append([s.id for s in servers])
        return None
    monkeypatch.setattr(discovery, "find", fake_find)
    return reads


def test_no_watcher_runs_while_video_is_off(monkeypatch, tmp_path, no_router):
    """Off is the default for everyone: a 2 s tick for a feature nobody turned on is waste."""
    monkeypatch.setattr(server.config, "DB_PATH", str(tmp_path / "s.db"))
    monkeypatch.setitem(server.LLM_SETTINGS, "video_gen_enabled", False)
    with TestClient(server.app):
        assert lifecycle._task is None
    assert no_router == []


def test_the_watcher_runs_from_boot_when_video_is_on(monkeypatch, tmp_path, no_router):
    monkeypatch.setattr(server.config, "DB_PATH", str(tmp_path / "s.db"))
    monkeypatch.setitem(server.LLM_SETTINGS, "video_gen_enabled", True)
    with TestClient(server.app):
        assert lifecycle._task is not None and not lifecycle._task.done()
    assert lifecycle._task is None


def test_the_save_that_switches_video_starts_and_stops_the_watcher(monkeypatch, tmp_path, no_router):
    monkeypatch.setattr(server.config, "DB_PATH", str(tmp_path / "s.db"))
    monkeypatch.setitem(server.LLM_SETTINGS, "video_gen_enabled", False)
    with TestClient(server.app) as c:
        assert lifecycle._task is None
        body = c.get("/api/settings").json()
        body["video_gen_enabled"] = True
        assert c.put("/api/settings", json=body).json()["ok"] is True
        task = lifecycle._task
        assert task is not None and not task.done()
        body["video_gen_enabled"] = False
        assert c.put("/api/settings", json=body).json()["ok"] is True
        assert lifecycle._task is None and task.done()


def test_a_settings_save_nudges_the_watcher(monkeypatch, tmp_path, no_router):
    monkeypatch.setattr(server.config, "DB_PATH", str(tmp_path / "s.db"))
    monkeypatch.setitem(server.LLM_SETTINGS, "video_gen_enabled", True)
    nudged = []
    monkeypatch.setattr(lifecycle, "nudge", lambda: nudged.append(1))
    with TestClient(server.app) as c:
        body = c.get("/api/settings").json()
        assert c.put("/api/settings", json=body).json()["ok"] is True
    assert nudged


async def test_the_watcher_runs_for_images_alone():
    """Images on, video off: the gate must still know which chat models wait for an image."""
    img = {"id": "Qwen-Image-2.1", "kind": "image"}
    r = Router({"data": [LLM, img]})
    s = {"video_gen_enabled": False, "image_gen_enabled": True, "base_url": "http://chip.test/v1",
         "api_key": ""}
    await _run_watch(s, httpx.MockTransport(r), until=lambda: r.calls >= 1)
    assert discovery.exclusive_for("primary", None, "image") is True


async def test_shutdown_drains_the_tools_before_the_gate_forgets_who_is_exclusive(monkeypatch):
    """A stopped image or video call still holds its server's gate until the router answers; the
    exclusive check must outlive that drain, or GLM is let into a render that is still running."""
    from glyph.plugins.images import tool as image_tool
    from glyph.plugins.video import lifecycle as video_lifecycle
    from glyph.plugins.video import tool as video_tool
    order = []

    async def video_drain():
        order.append("video drain")

    async def image_drain():
        order.append("image drain")

    async def media_shutdown(host):
        order.append("media shutdown")
    monkeypatch.setattr(video_tool, "drain", video_drain)
    monkeypatch.setattr(image_tool, "drain", image_drain)
    monkeypatch.setattr(lifecycle, "shutdown", media_shutdown)
    await video_lifecycle.shutdown(object())
    assert order == ["video drain", "image drain", "media shutdown"]
