"""The video routes: status, the session's clip served with ranges, auth, and the player surviving a
reload (has_video on the tool row)."""
import pytest
from fastapi.testclient import TestClient

import glyph.server as server
from glyph.model_servers import ModelServer
from glyph.phone.proxied import ProxiedApp
from glyph.media import discovery, gate
from glyph.persistence.videos import video_path
from glyph.plugins.video import routes as video_routes

DATA = bytes(range(256)) * 8     # 2048 bytes, every byte value distinct per position mod 256


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setattr(server.config, "DB_PATH", str(tmp_path / "s.db"))
    monkeypatch.setattr(server.config, "GLYPH_HOME", str(tmp_path / "home"))
    d = tmp_path / "home" / "videos" / "sess1"
    d.mkdir(parents=True)
    (d / "call_1.mp4").write_bytes(DATA)
    with TestClient(server.app) as c:
        yield c


def _found(exclusive=True):
    s = ModelServer(id="router", name="Router", base_url="http://x/v1", api_key="")
    return discovery.Found(server=s, model="MiniMax-H3", exclusive=exclusive,
                           waiting_models=["glm"] if exclusive else [])


def test_status_disabled(client, monkeypatch):
    monkeypatch.setitem(server.LLM_SETTINGS, "video_gen_enabled", False)
    assert client.get("/api/video/status").json() == {
        "enabled": False, "server": None, "model": None, "exclusive": False, "rendering": None}


def test_status_enabled_but_no_server_offers_video(client, monkeypatch):
    monkeypatch.setitem(server.LLM_SETTINGS, "video_gen_enabled", True)

    async def none(kind, servers):
        return None
    monkeypatch.setattr(video_routes.discovery, "find", none)
    out = client.get("/api/video/status").json()
    assert out["enabled"] is True and out["server"] is None and out["model"] is None


def test_status_names_the_servers_that_could_not_be_asked(client, monkeypatch):
    monkeypatch.setitem(server.LLM_SETTINGS, "video_gen_enabled", True)

    async def none(kind, servers):
        return None
    monkeypatch.setattr(video_routes.discovery, "find", none)
    monkeypatch.setattr(video_routes.discovery, "unanswered",
                        lambda servers: [ModelServer(id="r", name="Router", base_url="http://x/v1", api_key="")])
    assert client.get("/api/video/status").json()["unreachable"] == ["Router"]


def test_status_found_and_rendering(client, monkeypatch):
    monkeypatch.setitem(server.LLM_SETTINGS, "video_gen_enabled", True)

    async def found(kind, servers):
        return _found()
    monkeypatch.setattr(video_routes.discovery, "find", found)
    monkeypatch.setattr(video_routes.gate, "rendering",
                        lambda sid: {"session_id": "sess1", "started_at": 5.0} if sid == "router" else None)
    assert client.get("/api/video/status").json() == {
        "enabled": True, "server": {"id": "router", "name": "Router"}, "model": "MiniMax-H3",
        "exclusive": True, "waiting_models": ["glm"],
        "rendering": {"session_id": "sess1", "started_at": 5.0}}


def test_the_video_route_serves_ranges(client):
    r = client.get("/api/sessions/sess1/videos/call_1.mp4", headers={"Range": "bytes=0-99"})
    assert r.status_code == 206
    assert r.content == DATA[:100]
    assert r.headers["content-range"] == f"bytes 0-99/{len(DATA)}"
    assert r.headers["content-type"] == "video/mp4"
    r = client.get("/api/sessions/sess1/videos/call_1.mp4", headers={"Range": "bytes=5000-"})
    assert r.status_code == 416


def test_the_whole_video_is_a_200(client):
    r = client.get("/api/sessions/sess1/videos/call_1.mp4")
    assert r.status_code == 200 and r.content == DATA
    assert r.headers["content-type"] == "video/mp4"


@pytest.mark.parametrize("path", [
    "/api/sessions/sess1/videos/nope.mp4",
    "/api/sessions/nope/videos/call_1.mp4",
    "/api/sessions/sess1/videos/..%2F..%2Fsess1%2Fcall_1.mp4",
    "/api/sessions/..%2Fsess1/videos/call_1.mp4",
    "/api/sessions/sess1/videos/%2e%2e.mp4",
])
def test_missing_or_traversing_ids_are_404(client, path):
    assert client.get(path).status_code == 404


def test_the_helper_refuses_unsafe_ids(client):
    assert video_path("sess1", "call_1") is not None
    for bad in ("..", "a/b", "", "a.b"):
        assert video_path("sess1", bad) is None
        assert video_path(bad, "call_1") is None


def test_unauthenticated_through_the_proxied_listener_is_401(monkeypatch, tmp_path):
    monkeypatch.setattr(server.config, "DB_PATH", str(tmp_path / "s.db"))
    monkeypatch.setattr(server.config, "GLYPH_HOME", str(tmp_path / "home"))
    d = tmp_path / "home" / "videos" / "sess1"
    d.mkdir(parents=True)
    (d / "call_1.mp4").write_bytes(DATA)
    with TestClient(server.app):
        prox = TestClient(ProxiedApp(server.app), base_url="https://testserver")
        assert prox.get("/api/sessions/sess1/videos/call_1.mp4").status_code == 401
        assert prox.get("/api/video/status").status_code == 401


async def test_has_video_round_trips_through_the_timeline(tmp_path):
    from glyph.persistence.db import Database
    db = await Database.connect(str(tmp_path / "t.db"))
    await db.create_project("p1", "Media", root_dir="")
    await db.create_session("s1", "p1", "S")
    await db.add_tool_event("t1", "s1", "video", "{}", "{}", True, seq=1, has_video=True)
    await db.add_tool_event("t2", "s1", "shell", "{}", "{}", True, seq=2)
    rows = {i["id"]: i for i in await db.get_timeline("s1") if i["kind"] == "tool"}
    assert rows["t1"]["has_video"] == 1 and rows["t2"]["has_video"] == 0
    await db.close()


def test_the_waiting_video_state_reaches_the_queue_api(client):
    from glyph.agent import llm
    llm._llm_set("c1", "qwen", "waiting_media", "router", kind="video")
    try:
        calls = client.get("/api/llm-queue").json()["calls"]
        assert [(c["id"], c["state"], c["server"]) for c in calls] == [("c1", "waiting_media", "router")]
        load = {s["id"]: s for s in client.get("/api/model-servers/load").json()["servers"]}
        if "router" in load:
            assert load["router"]["queued"] == 1
    finally:
        llm._llm_clear("c1")
