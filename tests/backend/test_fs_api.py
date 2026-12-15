"""Server-side folder browsing and creation endpoints for the in-app folder picker."""
from fastapi.testclient import TestClient

from glyph import server


def _client(monkeypatch, tmp_path):
    monkeypatch.setattr(server.config, "DB_PATH", str(tmp_path / "s.db"))
    monkeypatch.setattr(server.config, "GLYPH_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(server.config, "GLOBAL_DIR", str(tmp_path / "home"))
    return TestClient(server.app)


def test_list_fs_dirs_lists_sorted_subfolders_and_respects_show_hidden(monkeypatch, tmp_path):
    root = tmp_path / "workspace"
    root.mkdir()
    (root / "Zebra").mkdir()
    (root / "alpha").mkdir()
    (root / ".hidden").mkdir()
    (root / "notes.txt").write_text("hi")

    with _client(monkeypatch, tmp_path) as client:
        res = client.get("/api/fs/dirs", params={"path": str(root)})
        assert res.status_code == 200
        body = res.json()
        assert body["path"] == str(root)
        assert body["parent"] == str(tmp_path)
        assert [d["name"] for d in body["dirs"]] == ["alpha", "Zebra"]

        hidden = client.get("/api/fs/dirs", params={"path": str(root), "show_hidden": "1"})
        assert hidden.status_code == 200
        assert [d["name"] for d in hidden.json()["dirs"]] == [".hidden", "alpha", "Zebra"]


def test_list_fs_dirs_missing_and_fallback(monkeypatch, tmp_path):
    existing = tmp_path / "existing"
    existing.mkdir()
    missing = existing / "not-there" / "yet"
    plain_file = existing / "file.txt"
    plain_file.write_text("x")

    with _client(monkeypatch, tmp_path) as client:
        assert client.get("/api/fs/dirs", params={"path": str(missing)}).status_code == 404
        assert client.get("/api/fs/dirs", params={"path": str(plain_file)}).status_code == 400

        fb = client.get("/api/fs/dirs", params={"path": str(missing), "fallback": "1"})
        assert fb.status_code == 200
        assert fb.json()["path"] == str(existing)


def test_create_fs_dir_creates_folder_and_validates_errors(monkeypatch, tmp_path):
    parent = tmp_path / "projects"
    parent.mkdir()

    with _client(monkeypatch, tmp_path) as client:
        ok = client.post("/api/fs/mkdir", json={"parent": str(parent), "name": "my-app"})
        assert ok.status_code == 200
        assert ok.json() == {"ok": True, "path": str(parent / "my-app"), "name": "my-app"}
        assert (parent / "my-app").is_dir()

        # Duplicate
        dup = client.post("/api/fs/mkdir", json={"parent": str(parent), "name": "my-app"})
        assert dup.status_code == 409

        # Invalid names (empty, dot traversal, path separators)
        for bad in ("", "   ", ".", "..", "a/b", "a\\b"):
            r = client.post("/api/fs/mkdir", json={"parent": str(parent), "name": bad})
            assert r.status_code == 400, bad

        # Missing parent
        missing_parent = client.post("/api/fs/mkdir", json={"parent": str(tmp_path / "nope"), "name": "ok"})
        assert missing_parent.status_code == 404
