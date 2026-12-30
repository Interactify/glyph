from fastapi.testclient import TestClient
from glyph import config, server


def test_overview_includes_project_metadata_and_keeps_no_project(tmp_path):
    source = tmp_path / "source"
    other = tmp_path / "other"
    source.mkdir()
    other.mkdir()

    with TestClient(server.app) as client:
        project = client.post("/api/projects", json={
            "name": "Maintenance", "root_dir": str(source),
        }).json()
        empty = client.post("/api/projects", json={"name": "Empty"}).json()
        for title in ("one", "two"):
            assert client.post(f"/api/projects/{project['id']}/sessions",
                               json={"title": title}).status_code == 200
        for name, root in (("backend", source), ("frontend", other)):
            assert client.post(f"/api/projects/{project['id']}/parts",
                               json={"name": name, "root_dir": str(root)}).json()["ok"] is True

        projects = {p["id"]: p for p in client.get("/api/overview").json()["projects"]}
        maintenance = projects[project["id"]]
        assert maintenance["name"] == "Maintenance"
        assert maintenance["root_dir"] == str(source)
        assert maintenance["session_count"] == 2
        assert maintenance["part_count"] == 2
        assert maintenance["running"] == []
        assert maintenance["queued"] == 0
        assert maintenance["needs_you"] == []

        assert projects[empty["id"]]["root_dir"] == ""
        assert projects[empty["id"]]["session_count"] == 0
        assert projects[empty["id"]]["part_count"] == 0

        no_project = projects[config.NO_PROJECT_ID]
        assert no_project["name"] == "No project"
        assert no_project["root_dir"] == ""
        assert isinstance(no_project["session_count"], int)
        assert isinstance(no_project["part_count"], int)
