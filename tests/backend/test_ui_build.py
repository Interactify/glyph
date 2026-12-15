"""The served interface (frontend/dist) knows which commit it was built from, the app says when the
frontend on disk has moved past it, and a local-only button rebuilds it — one build at a time.

On 2026-10-09 four features merged while dist was still the previous day's build: a generated
video had no player, and nothing on screen said the interface was old."""
import asyncio
import json
import os
import shutil
import subprocess as sp
import sys

import pytest
from fastapi.testclient import TestClient

from glyph import server, ui_build

REAL_FRONTEND = os.path.join(ui_build.REPO_ROOT, "frontend")


def _sh(cwd, *a):
    return sp.run(a, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path):
    _sh(tmp_path, "git", "init", "-q", "-b", "master")
    _sh(tmp_path, "git", "config", "user.email", "t@t")
    _sh(tmp_path, "git", "config", "user.name", "t")
    (tmp_path / "frontend" / "src").mkdir(parents=True)
    (tmp_path / "backend").mkdir()
    (tmp_path / "frontend" / "src" / "App.tsx").write_text("1\n")
    (tmp_path / "backend" / "a.py").write_text("1\n")
    _sh(tmp_path, "git", "add", "-A")
    _sh(tmp_path, "git", "commit", "-qm", "one")
    return tmp_path


def _commit(repo, rel, text):
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    _sh(repo, "git", "add", rel)
    _sh(repo, "git", "commit", "-qm", rel)
    return _sh(repo, "git", "rev-parse", "HEAD")


def _stamp(repo, commit):
    dist = repo / "frontend" / "dist"
    dist.mkdir(parents=True, exist_ok=True)
    (dist / "index.html").write_text("<html></html>")
    (dist / "build.json").write_text(json.dumps({"commit": commit, "dirty": False, "built_at": "x"}))


# ---- detection --------------------------------------------------------------------------------
def test_a_build_from_the_current_frontend_is_fresh(repo):
    head = _sh(repo, "git", "rev-parse", "HEAD")
    _stamp(repo, head)
    assert ui_build.ui_status(str(repo)) == {"ui_built": head[:8], "ui_stale": False}


def test_a_frontend_commit_after_the_build_makes_it_stale(repo):
    built = _sh(repo, "git", "rev-parse", "HEAD")
    _stamp(repo, built)
    _commit(repo, "frontend/src/Video.tsx", "player\n")
    assert ui_build.ui_status(str(repo)) == {"ui_built": built[:8], "ui_stale": True}


def test_commits_that_are_not_in_the_bundle_do_not_ask_for_a_rebuild(repo):
    _stamp(repo, _sh(repo, "git", "rev-parse", "HEAD"))
    _commit(repo, "backend/b.py", "2\n")                     # the backend is `stale`'s business
    _commit(repo, "frontend/src/App.test.tsx", "test\n")     # tests are not shipped
    _commit(repo, "frontend/scripts/perf.mjs", "x\n")        # nor the build's own scripts
    assert ui_build.ui_status(str(repo))["ui_stale"] is False


def test_a_dist_without_a_stamp_is_stale_and_no_dist_is_not(repo):
    assert ui_build.ui_status(str(repo)) == {"ui_built": None, "ui_stale": False}
    (repo / "frontend" / "dist").mkdir()
    (repo / "frontend" / "dist" / "index.html").write_text("old")
    assert ui_build.ui_status(str(repo)) == {"ui_built": None, "ui_stale": True}


def test_version_reports_the_interface_beside_the_backend(monkeypatch):
    monkeypatch.setattr(ui_build, "ui_status", lambda root: {"ui_built": "abcd1234", "ui_stale": True})
    data = TestClient(server.app).get("/api/version").json()
    assert data["ui_built"] == "abcd1234" and data["ui_stale"] is True
    assert data["ui_rebuilding"] is False
    monkeypatch.setattr(ui_build, "ui_status", lambda root: {"ui_built": "abcd1234", "ui_stale": False})
    assert TestClient(server.app).get("/api/version").json()["ui_stale"] is False


# ---- the stamp is written by the real build config -------------------------------------------
@pytest.mark.skipif(not os.path.isdir(os.path.join(REAL_FRONTEND, "node_modules")),
                    reason="frontend/node_modules is not installed")
def test_vite_build_writes_the_stamp(tmp_path):
    out = tmp_path / "dist"
    sp.run([os.path.join(REAL_FRONTEND, "node_modules", ".bin", "vite"), "build", "--outDir", str(out),
            "--emptyOutDir", "--logLevel", "error"], cwd=REAL_FRONTEND, check=True, timeout=110)
    stamp = json.loads((out / "build.json").read_text())
    assert stamp["commit"] == _sh(REAL_FRONTEND, "git", "rev-parse", "HEAD")
    assert isinstance(stamp["dirty"], bool) and stamp["built_at"]


# ---- the rebuild ---------------------------------------------------------------------------------
_FAKE_BUILD = """
import os, sys, time
out = sys.argv[-1]
time.sleep(float(os.environ.get("FAKE_BUILD_SLEEP", "0")))
if os.environ.get("FAKE_BUILD_FAIL"):
    print("error TS2304: Cannot find name 'x'")
    sys.exit(2)
os.makedirs(out, exist_ok=True)
open(os.path.join(out, "index.html"), "w").write("new")
print("built")
"""


@pytest.fixture
def fake_build(tmp_path):
    script = tmp_path / "fake_build.py"
    script.write_text(_FAKE_BUILD)
    (tmp_path / "frontend" / "dist").mkdir(parents=True)
    (tmp_path / "frontend" / "dist" / "index.html").write_text("old")
    return tmp_path, [sys.executable, str(script)]


async def test_a_build_swaps_in_only_when_it_succeeded(fake_build, monkeypatch):
    root, cmd = fake_build
    index = root / "frontend" / "dist" / "index.html"

    monkeypatch.setenv("FAKE_BUILD_FAIL", "1")
    b = ui_build.UiBuilder(str(root), command=cmd)
    assert b.start() is None
    await b._task
    assert b.status.state == "failed" and "code 2" in b.status.error
    assert any("TS2304" in line for line in b.status.view()["tail"])
    assert index.read_text() == "old"                       # the served build is untouched
    assert not (root / "frontend" / "dist.next").exists()

    monkeypatch.delenv("FAKE_BUILD_FAIL")
    assert b.start() is None
    await b._task
    assert b.status.state == "done" and index.read_text() == "new"
    assert not (root / "frontend" / "dist.old").exists()


async def test_a_second_build_while_one_runs_is_refused(fake_build, monkeypatch):
    root, cmd = fake_build
    monkeypatch.setenv("FAKE_BUILD_SLEEP", "0.5")
    b = ui_build.UiBuilder(str(root), command=cmd)
    assert b.start() is None
    assert b.start() == "a rebuild is already running"
    await b._task
    assert b.status.state == "done"


def test_no_node_modules_says_so_instead_of_failing_later(tmp_path):
    (tmp_path / "frontend").mkdir()
    assert "node_modules" in ui_build.UiBuilder(str(tmp_path)).start()


def test_the_endpoint_is_local_only_and_refuses_a_concurrent_build(fake_build, monkeypatch):
    root, cmd = fake_build
    monkeypatch.setenv("FAKE_BUILD_SLEEP", "0.5")
    monkeypatch.setattr(server, "_UI_BUILDER", ui_build.UiBuilder(str(root), command=cmd))
    with TestClient(server.app) as c:
        # TestClient's peer is "testclient": not loopback, i.e. the LAN or the phone door.
        r = c.post("/api/ui/rebuild")
        assert r.status_code == 403 and server._UI_BUILDER.status.state == "idle"

        import glyph.auth
        monkeypatch.setattr(glyph.auth, "peer_is_loopback", lambda conn: True)
        first = c.post("/api/ui/rebuild")
        assert first.status_code == 200 and first.json()["state"] == "running"
        second = c.post("/api/ui/rebuild")
        assert second.status_code == 409 and "already running" in second.json()["error"]
        assert c.get("/api/version").json()["ui_rebuilding"] is True
        # Let it finish inside the client's loop: a build orphaned at shutdown is not this test.
        import time
        deadline = time.monotonic() + 10
        while c.get("/api/ui/rebuild").json()["state"] == "running" and time.monotonic() < deadline:
            time.sleep(0.1)
        assert c.get("/api/ui/rebuild").json()["state"] == "done"


# ---- glyph serve -------------------------------------------------------------------------------
def test_serve_rebuilds_a_stale_interface_first_unless_told_not_to(monkeypatch):
    from glyph import cli
    built = []
    monkeypatch.setattr(ui_build, "build_blocking", lambda **kw: built.append(1) or True)
    monkeypatch.setattr(ui_build, "ui_status", lambda root=None: {"ui_stale": True})
    cli._rebuild_stale_ui(env={"GLYPH_NO_UI_BUILD": "1"}, echo=lambda *_: None)
    assert built == []
    cli._rebuild_stale_ui(env={}, echo=lambda *_: None)
    assert built == [1]
    monkeypatch.setattr(ui_build, "ui_status", lambda root=None: {"ui_stale": False})
    cli._rebuild_stale_ui(env={}, echo=lambda *_: None)
    assert built == [1]
