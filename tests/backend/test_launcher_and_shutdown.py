"""Tests for the no-Electron app launcher (`glyph app`, `glyph install-app`) and `POST /api/shutdown`."""
from __future__ import annotations

import os
import stat
from pathlib import Path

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


def test_launch_app_opens_browser_immediately_when_already_running():
    opened: list[str] = []
    started: list[int] = []
    code = launcher.launch_app(
        is_up=lambda: True,
        opener=opened.append,
        run_server=lambda: started.append(1),
        rebuild_ui=lambda: started.append(2),
    )
    assert code == 0
    assert opened == [launcher.app_url()]
    assert started == []


def test_launch_app_foreground_rebuilds_starts_server_and_opens(monkeypatch):
    opened: list[str] = []
    events: list[str] = []
    monkeypatch.setattr(launcher, "wait_until_ready", lambda url, **kw: True)

    def fake_server():
        events.append("server")

    code = launcher.launch_app(
        is_up=lambda: False,
        rebuild_ui=lambda: events.append("ui"),
        opener=opened.append,
        run_server=fake_server,
    )
    assert code == 0
    assert events == ["ui", "server"]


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
    assert (app / "Contents" / "Resources" / "icon.icns").read_bytes() == b"icns"
    exe = app / "Contents" / "MacOS" / "Glyph"
    assert exe.is_file()
    assert exe.stat().st_mode & stat.S_IXUSR
    assert "app --background" in exe.read_text(encoding="utf-8")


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
    assert "app --background" in body
    assert str(repo / "electron" / "icon.png") in body
    assert os.access(desktop, os.X_OK)
