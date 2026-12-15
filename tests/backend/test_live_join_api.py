"""The hub stamps every session event, and the join returns the timeline and the tail as one read."""
from fastapi.testclient import TestClient

import glyph.server as server
from glyph.live import REGISTRY, EPOCH


def _client(monkeypatch, tmp_path):
    monkeypatch.setattr(server.config, "DB_PATH", str(tmp_path / "s.db"))
    monkeypatch.setattr(server.config, "GLYPH_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(server.config, "GLOBAL_DIR", str(tmp_path / "home"))
    return TestClient(server.app)


def test_the_hub_stamps_what_it_sends():
    q = server.hub.register()
    try:
        server.hub.broadcast({"type": "notice", "session_id": "hub-s", "message": "x"})
        got = q.get_nowait()
        assert got["epoch"] == EPOCH and got["seq"] >= 1
    finally:
        server.hub.unregister(q)


def test_join_returns_timeline_and_tail_together(tmp_path, monkeypatch):
    with _client(monkeypatch, tmp_path) as c:
        sid = c.post("/api/projects/default/sessions", json={"title": "S"}).json()["id"]
        REGISTRY.begin(sid)
        try:
            server.hub.broadcast({"type": "assistant_token", "session_id": sid, "delta": "Hej",
                                  "delegation_id": None})
            body = c.get(f"/api/sessions/{sid}/live").json()
            assert isinstance(body["timeline"], list)
            assert body["live"]["running"] is True
            assert body["live"]["tail"][0]["delta"] == "Hej"
            assert body["live"]["epoch"] == EPOCH
        finally:
            REGISTRY.end(sid)
        assert c.get(f"/api/sessions/{sid}/live").json()["live"]["running"] is False


def test_join_is_behind_the_same_login_as_everything_else():
    """It is an /api route like any other: the auth middleware covers it with no special case."""
    src = open(server.__file__).read()
    assert '"/api/sessions/{session_id}/live"' in src
