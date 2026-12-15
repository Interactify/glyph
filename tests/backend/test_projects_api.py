import os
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
