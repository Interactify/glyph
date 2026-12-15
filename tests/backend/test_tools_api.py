from fastapi.testclient import TestClient
from glyph import server


def _client(monkeypatch, tmp_path):
    monkeypatch.setattr(server.config, "DB_PATH", str(tmp_path / "s.db"))
    monkeypatch.setattr(server.config, "GLYPH_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(server.config, "GLOBAL_DIR", str(tmp_path / "home"))
    return TestClient(server.app)


def test_tools_list_and_toggle(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as c:
        tools = c.get("/api/tools?project_id=default").json()
        names = [t["name"] for t in tools]
        assert "files" in names and "python" in names
        assert next(t for t in tools if t["name"] == "python")["dangerous"] is True
        assert all(t["enabled"] for t in tools)

        c.patch("/api/tools", json={"project_id": "default", "name": "python", "enabled": False})
        tools = c.get("/api/tools?project_id=default").json()
        assert next(t for t in tools if t["name"] == "python")["enabled"] is False


def test_builtin_skill_has_source_and_cannot_be_deleted(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as c:
        skills = c.get("/api/knowledge?project_id=default").json()["skills"]
        b = next(s for s in skills if s["source"] == "builtin")
        assert b["enabled"] is True
        r = c.request("DELETE", "/api/skills",
                      json={"name": b["name"], "tier": "builtin", "project_id": "default"})
        assert r.json().get("ok") is False
