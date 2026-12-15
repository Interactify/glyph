from fastapi.testclient import TestClient

from glyph import server
from glyph.agent.llm import AssistantTurn
from glyph.tools.base import ToolRegistry
from glyph.tools.shell import ShellTool


def test_cron_api_crud(monkeypatch, tmp_path):
    monkeypatch.setattr(server.config, "DB_PATH", str(tmp_path / "t.db"))
    monkeypatch.setattr(server.config, "GLYPH_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(server.config, "GLOBAL_DIR", str(tmp_path / "home"))
    monkeypatch.setattr(server, "build_llm",
                        lambda model=None: type("L", (), {"complete": staticmethod(
                            lambda *a, **k: AssistantTurn("ok", []))})())
    monkeypatch.setattr(server, "build_registry", lambda: ToolRegistry([ShellTool()]))

    with TestClient(server.app) as client:
        created = client.post("/api/crons", json={
            "project_id": "default", "task_text": "nightly backup", "interval_seconds": 3600,
        }).json()
        assert "id" in created

        crons = client.get("/api/crons", params={"project_id": "default"}).json()
        assert len(crons) == 1
        assert crons[0]["task_text"] == "nightly backup"
        assert crons[0]["enabled"] == 1

        client.patch(f"/api/crons/{created['id']}", json={"enabled": False})
        assert client.get("/api/crons").json()[0]["enabled"] == 0

        client.request("DELETE", f"/api/crons/{created['id']}")
        assert client.get("/api/crons").json() == []
