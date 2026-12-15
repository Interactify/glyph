"""Tests for the native desktop window launcher (`glyph app`, `glyph install-app`) and `POST /api/shutdown`."""
from __future__ import annotations

import os
import stat

from fastapi.testclient import TestClient

from glyph import config, launcher, server


def test_shutdown_refuses_non_loopback(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "s.db"))
    called = []
    monkeypatch.setattr(server, "_trigger_shutdown", lambda: called.append(1))
    with TestClient(server.app) as c:
        # TestClient peer is "testclient" (not loopback) → must be refused.
        r = c.post("/api/shutdown")
        assert r.status_code == 403
        assert r.json()["ok"] is False
        assert called == []


def test_shutdown_triggers_graceful_stop_from_loopback(monkeypatch, tmp_path):
    import glyph.auth

    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "s.db"))
    called = []
    monkeypatch.setattr(server, "_trigger_shutdown", lambda: called.append(1))
    monkeypatch.setattr(glyph.auth, "peer_is_loopback", lambda conn: True)
    with TestClient(server.app) as c:
        r = c.post("/api/shutdown")
        assert r.status_code == 200
        assert r.json() == {"ok": True}


def test_launch_app_opens_native_window_by_default_when_already_running():
    opened: list[tuple] = []
    started: list[int] = []
    code = launcher.launch_app(
        is_up=lambda: True,
        native_opener=lambda url, owned_proc=None, log_path=None: opened.append((url, owned_proc)),
        run_server=lambda: started.append(1),
        rebuild_ui=lambda: started.append(2),
    )
    assert code == 0
    assert opened == [(launcher.app_url(), None)]
    assert started == []


def test_launch_app_browser_mode_foreground_rebuilds_starts_server_and_opens(monkeypatch):
    opened: list[str] = []
    events: list[str] = []
    monkeypatch.setattr(launcher, "wait_until_ready", lambda url, **kw: True)

    def fake_server():
        events.append("server")

    code = launcher.launch_app(
        browser=True,
        is_up=lambda: False,
        rebuild_ui=lambda: events.append("ui"),
        opener=opened.append,
        run_server=fake_server,
    )
    assert code == 0
    assert events == ["ui", "server"]


def test_launch_app_falls_back_to_browser_if_native_window_fails():
    opened: list[str] = []

    def boom(url, owned_proc=None, log_path=None):
        raise RuntimeError("no display")

    code = launcher.launch_app(
        is_up=lambda: True,
        native_opener=boom,
        opener=opened.append,
    )
    assert code == 0
    assert opened == [launcher.app_url()]


def test_install_desktop_launcher_macos(tmp_path):
    repo = tmp_path / "repo"
    (repo / "electron").mkdir(parents=True)
    (repo / "glyph").write_text("#!/bin/sh\n", encoding="utf-8")
    (repo / "electron" / "icon.icns").write_bytes(b"icns")
    home = tmp_path / "home"

    app = launcher.install_desktop_launcher(repo, home=home, platform="darwin")
    assert app == home / "Applications" / "Glyph.app"
    plist = (app / "Contents" / "Info.plist").read_text(encoding="utf-8")
    assert "<string>Glyph</string>" in plist
    assert "LSUIElement" not in plist
    assert (app / "Contents" / "Resources" / "icon.icns").read_bytes() == b"icns"
    exe = app / "Contents" / "MacOS" / "Glyph"
    assert exe.is_file()
    assert exe.stat().st_mode & stat.S_IXUSR
    script = exe.read_text(encoding="utf-8")
    assert " app " in script
    assert "--background" not in script


def test_install_desktop_launcher_linux(tmp_path):
    repo = tmp_path / "repo"
    (repo / "electron").mkdir(parents=True)
    (repo / "glyph").write_text("#!/bin/sh\n", encoding="utf-8")
    (repo / "electron" / "icon.png").write_bytes(b"png")
    home = tmp_path / "home"

    desktop = launcher.install_desktop_launcher(repo, home=home, platform="linux")
    assert desktop == home / ".local" / "share" / "applications" / "glyph.desktop"
    body = desktop.read_text(encoding="utf-8")
    assert "Name=Glyph" in body
    assert "glyph app" in body
    assert "--background" not in body
    assert str(repo / "electron" / "icon.png") in body
    assert os.access(desktop, os.X_OK)
