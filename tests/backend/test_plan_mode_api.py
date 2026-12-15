# tests/backend/test_plan_mode_api.py — mirror the auto_approve test
from fastapi.testclient import TestClient
from glyph import config, server


def _client(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "p.db"))
    return TestClient(server.app)


def test_set_plan_mode_persists(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as client:
        p = client.post("/api/projects", json={"name": "P"}).json()
        s = client.post(f"/api/projects/{p['id']}/sessions", json={"title": "S"}).json()
        assert client.post(f"/api/sessions/{s['id']}/plan-mode", json={"enabled": True}).json()["plan_mode"] is True
        sessions = client.get(f"/api/projects/{p['id']}/sessions").json()
        assert any(x["id"] == s["id"] and x.get("plan_mode") for x in sessions)
