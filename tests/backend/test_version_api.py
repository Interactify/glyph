"""Tests for GET /api/version — git-based version stamp."""
import pytest
from fastapi.testclient import TestClient
from glyph import server


client = TestClient(server.app)


def test_version_returns_200():
    r = client.get("/api/version")
    assert r.status_code == 200


def test_version_has_required_keys():
    r = client.get("/api/version")
    data = r.json()
    assert "commit" in data
    assert "dirty" in data


def test_version_commit_is_string():
    r = client.get("/api/version")
    data = r.json()
    assert isinstance(data["commit"], str)


def test_version_dirty_is_bool():
    r = client.get("/api/version")
    data = r.json()
    assert isinstance(data["dirty"], bool)


def test_version_never_raises_even_without_git(monkeypatch):
    """The endpoint must be fail-safe: if git is unavailable, return 'unknown'/False."""
    import subprocess
    # Make subprocess.run raise FileNotFoundError (git not found)
    def bad_run(*args, **kwargs):
        raise FileNotFoundError("git not found")
    monkeypatch.setattr(subprocess, "run", bad_run)
    r = client.get("/api/version")
    assert r.status_code == 200
    data = r.json()
    assert data["commit"] == "unknown"
    assert data["dirty"] is False


def test_it_says_which_commit_it_loaded_and_whether_the_backend_moved_since(monkeypatch):
    """A merge after start: the disk says the new commit, the process runs the old one, and every
    new route answers 405. `stale` is what lets the app say "restart" instead of failing quietly."""
    monkeypatch.setattr(server, "_LOADED_COMMIT", "aaaa111")
    monkeypatch.setattr(server, "_head_sha", lambda: "bbbb222")
    monkeypatch.setattr(server, "_backend_changed_since", lambda a, b: (a, b) == ("aaaa111", "bbbb222"))
    data = client.get("/api/version").json()
    assert data["loaded"] == "aaaa111" and data["commit"] == "bbbb222"
    assert data["stale"] is True


def test_only_backend_changes_make_it_stale(tmp_path, monkeypatch):
    import subprocess as sp
    def sh(*a):
        return sp.run(a, cwd=tmp_path, check=True, capture_output=True, text=True).stdout.strip()
    sh("git", "init", "-q", "-b", "master")
    sh("git", "config", "user.email", "t@t"); sh("git", "config", "user.name", "t")
    (tmp_path / "backend").mkdir(); (tmp_path / "frontend").mkdir()
    (tmp_path / "backend" / "a.py").write_text("1\n"); (tmp_path / "frontend" / "a.ts").write_text("1\n")
    sh("git", "add", "-A"); sh("git", "commit", "-qm", "one")
    first = sh("git", "rev-parse", "--short", "HEAD")
    (tmp_path / "frontend" / "a.ts").write_text("2\n"); sh("git", "commit", "-qam", "front")
    front = sh("git", "rev-parse", "--short", "HEAD")
    (tmp_path / "backend" / "a.py").write_text("2\n"); sh("git", "commit", "-qam", "back")
    back = sh("git", "rev-parse", "--short", "HEAD")
    monkeypatch.setattr(server, "_REPO_ROOT", str(tmp_path))
    assert server._backend_changed_since(first, first) is False
    assert server._backend_changed_since(first, front) is False     # the frontend is live already
    assert server._backend_changed_since(first, back) is True
    assert server._backend_changed_since("unknown", back) is False
