from fastapi.testclient import TestClient
from glyph import server


def _client(monkeypatch, tmp_path):
    monkeypatch.setattr(server.config, "DB_PATH", str(tmp_path / "s.db"))
    monkeypatch.setattr(server.config, "GLYPH_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(server.config, "GLOBAL_DIR", str(tmp_path / "home"))
    return TestClient(server.app)


def _session(c) -> str:
    return c.post("/api/projects/default/sessions", json={"title": "S"}).json()["id"]


def test_upload_text_attachment_extracts(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as c:
        sid = _session(c)
        r = c.post(f"/api/sessions/{sid}/attachments",
                   files={"file": ("note.md", b"hello from a doc", "text/markdown")})
        body = r.json()
        assert body["ok"] and body["kind"] == "text" and body["chars"] == len("hello from a doc")


def test_upload_rejects_unknown_type(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as c:
        sid = _session(c)
        r = c.post(f"/api/sessions/{sid}/attachments",
                   files={"file": ("x.exe", b"x", "application/octet-stream")})
        assert r.json()["ok"] is False


def test_upload_unknown_session(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as c:
        r = c.post("/api/sessions/nope/attachments",
                   files={"file": ("a.txt", b"x", "text/plain")})
        assert r.json() == {"ok": False, "error": "no such session"}
