import os
from pathlib import Path
from fastapi.testclient import TestClient
from glyph.server import app


def test_delete_project_endpoint_removes_db_and_dir(tmp_path, monkeypatch):
    with TestClient(app) as client:
        from glyph import config
        pid = client.post("/api/projects", json={"name": "Doomed"}).json()["id"]
        # create its on-disk dir so we can assert it's gone
        pdir = os.path.join(config.GLYPH_HOME, "projects", pid)
        os.makedirs(pdir, exist_ok=True)

        r = client.delete(f"/api/projects/{pid}")
        assert r.status_code == 200 and r.json()["ok"] is True

        ids = [p["id"] for p in client.get("/api/projects").json()]
        assert pid not in ids
        assert not os.path.exists(pdir)


def test_delete_project_preserves_source_checkouts(tmp_path):
    from glyph import config
    source = tmp_path / "source"
    checkout = tmp_path / "checkout"
    source.mkdir()
    checkout.mkdir()
    (source / ".git").mkdir()
    (source / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    (checkout / "keep.txt").write_text("keep")

    with TestClient(app) as client:
        pid = client.post("/api/projects", json={
            "name": "Doomed", "root_dir": str(source),
        }).json()["id"]
        assert client.post(f"/api/projects/{pid}/parts", json={
            "name": "checkout", "root_dir": str(checkout),
        }).json()["ok"] is True
        assert client.post(f"/api/projects/{pid}/sessions", json={"title": "work"}).status_code == 200
        pdir = Path(os.path.join(config.GLYPH_HOME, "projects", pid))
        os.makedirs(pdir, exist_ok=True)
        (pdir / "knowledge.json").write_text("glyph data")

        response = client.delete(f"/api/projects/{pid}")
        assert response.status_code == 200 and response.json()["ok"] is True
        assert not os.path.exists(pdir)
        assert (source / ".git" / "HEAD").read_text() == "ref: refs/heads/main\n"
        assert (checkout / "keep.txt").read_text() == "keep"
        assert client.get(f"/api/projects/{pid}/sessions").json() == []
        assert client.get(f"/api/projects/{pid}/parts").json() == {"parts": []}


def test_delete_project_rejects_unknown_and_source_overlapping_projects(tmp_path):
    from glyph import config
    with TestClient(app) as client:
        response = client.delete("/api/projects/not-a-project")
        assert response.status_code == 404
        assert response.json()["ok"] is False

        pid = client.post("/api/projects", json={"name": "Doomed"}).json()["id"]
        pdir = Path(os.path.join(config.GLYPH_HOME, "projects", pid))
        assert client.patch(f"/api/projects/{pid}", json={"root_dir": str(pdir)}).json()["ok"] is True
        os.makedirs(pdir / ".git", exist_ok=True)
        (pdir / ".git" / "HEAD").write_text("keep")

        response = client.delete(f"/api/projects/{pid}")
        assert response.status_code == 409
        assert response.json()["ok"] is False
        assert (pdir / ".git" / "HEAD").read_text() == "keep"
        assert any(p["id"] == pid for p in client.get("/api/projects").json())


def test_delete_project_keeps_autopilot_start_safeguard():
    from glyph import server
    with TestClient(app) as client:
        pid = client.post("/api/projects", json={"name": "Busy"}).json()["id"]
        server._autopilot_tasks[pid] = None
        try:
            response = client.delete(f"/api/projects/{pid}")
        finally:
            server._autopilot_tasks.pop(pid, None)
        assert response.status_code == 409
        assert response.json()["ok"] is False
        assert any(p["id"] == pid for p in client.get("/api/projects").json())
