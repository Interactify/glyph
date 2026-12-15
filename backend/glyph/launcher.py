"""One-command app launcher and native OS desktop shortcuts (no Electron required).

`glyph app` starts the local Glyph gateway (if not already running) and opens the web UI
automatically. Closing works either from the Quit button in the top bar (which hits the
loopback-only POST /api/shutdown) or via Ctrl+C / `glyph stop`.

`glyph install-app` creates a lightweight native launcher:
- macOS: ~/Applications/Glyph.app (~100 KB bundle with Glyph's icon, searchable in Spotlight)
- Linux: ~/.local/share/applications/glyph.desktop
"""
from __future__ import annotations

import os
import shlex
import shutil
import stat
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

from glyph import config


def app_url() -> str:
    host = config.SERVER_HOST
    if host in ("0.0.0.0", "::", ""):
        host = "127.0.0.1"
    return f"http://{host}:{config.SERVER_PORT}"


def wait_until_ready(url: str, *, timeout: float = 30.0, interval: float = 0.2) -> bool:
    """Poll `<url>/health` until HTTP 200 or `timeout` seconds elapse."""
    import httpx

    deadline = time.monotonic() + timeout
    health = f"{url.rstrip('/')}/health"
    while time.monotonic() < deadline:
        try:
            if httpx.get(health, timeout=1.5).status_code == 200:
                return True
        except Exception:
            pass
        time.sleep(interval)
    return False


def _open_chromeless(url: str) -> bool:
    """Best-effort launch in a dedicated borderless browser app window (--app=URL)."""
    if sys.platform == "darwin":
        for app_name in ("Google Chrome", "Brave Browser", "Microsoft Edge", "Chromium"):
            app_path = Path("/Applications") / f"{app_name}.app"
            if app_path.exists():
                try:
                    subprocess.Popen(
                        ["open", "-na", app_name, "--args", f"--app={url}"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    return True
                except OSError:
                    continue
        return False

    for binary in ("google-chrome", "chromium", "chromium-browser", "brave-browser", "microsoft-edge"):
        exe = shutil.which(binary)
        if exe:
            try:
                subprocess.Popen(
                    [exe, f"--app={url}"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
                return True
            except OSError:
                continue
    return False


def open_url(url: str, *, window: bool = False) -> None:
    """Open Glyph in the user's browser, or a chromeless app window when `window=True`."""
    if window and _open_chromeless(url):
        return
    webbrowser.open(url)


def launch_app(*, background: bool = False, window: bool = False,
               rebuild_ui=None, is_up=None, opener=None, run_server=None) -> int:
    """Start Glyph if needed and open the web UI.

    - Foreground (default, terminal): opens the browser once healthy and keeps the server in the
      foreground so Ctrl+C OR the UI's Quit button both stop it cleanly.
    - Background (`--background`, used by Glyph.app / .desktop): detaches the server logging to
      `~/.glyph/server.log`, waits for `/health`, opens the browser, and exits.
    """
    from glyph import cli

    url = app_url()
    _open = opener or (lambda u: open_url(u, window=window))
    _up = is_up or cli.server_up

    if _up():
        print(f"Glyph is already running at {url} — opening it…")
        _open(url)
        return 0

    if rebuild_ui is not None:
        rebuild_ui()
    else:
        cli._rebuild_stale_ui()

    if background:
        home = Path(config.GLYPH_HOME)
        home.mkdir(parents=True, exist_ok=True)
        log_path = home / "server.log"
        backend_dir = Path(config.GLYPH_ROOT) / "backend"
        with open(log_path, "ab") as log_file:
            subprocess.Popen(
                [sys.executable, "-m", "glyph.server"],
                cwd=str(backend_dir) if backend_dir.is_dir() else None,
                stdin=subprocess.DEVNULL,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        if wait_until_ready(url, timeout=30.0):
            _open(url)
            print(f"Glyph started at {url} (log: {log_path})")
            return 0
        print(f"Glyph did not become ready at {url} within 30 s — check {log_path}", file=sys.stderr)
        return 1

    def _open_when_ready() -> None:
        if wait_until_ready(url, timeout=30.0):
            _open(url)

    threading.Thread(target=_open_when_ready, daemon=True).start()
    print(f"Starting Glyph at {url} — press Ctrl+C or click Quit in the top bar to stop.")
    if run_server is not None:
        run_server()
    else:
        from glyph.server import main as server_main
        server_main()
    return 0


def _register_macos_app(app_dir: Path) -> None:
    """Tell macOS LaunchServices and Spotlight about the new/updated .app bundle immediately."""
    os.utime(app_dir, None)
    lsregister = "/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"
    if os.path.exists(lsregister):
        try:
            subprocess.run([lsregister, "-f", str(app_dir)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
        except Exception:
            pass
    if shutil.which("mdimport"):
        try:
            subprocess.run(["mdimport", str(app_dir)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
        except Exception:
            pass


def install_desktop_launcher(root: Path | None = None, *, home: Path | None = None,
                             apps_dir: Path | None = None,
                             platform: str | None = None) -> Path:
    """Create a lightweight native OS app shortcut for Glyph (no Electron required).

    - macOS: /Applications/Glyph.app (falls back to ~/Applications/Glyph.app if not writable)
    - Linux: ~/.local/share/applications/glyph.desktop
    """
    repo_root = Path(root or config.GLYPH_ROOT).resolve()
    home_dir = Path(home or Path.home()).resolve()
    plat = platform or sys.platform
    shim = repo_root / "glyph"

    if plat == "darwin":
        if apps_dir is not None:
            target_dir = Path(apps_dir).resolve()
        elif home is not None:
            # Explicit home (e.g. unit tests): stay inside that directory.
            target_dir = home_dir / "Applications"
        elif os.path.isdir("/Applications") and os.access("/Applications", os.W_OK):
            target_dir = Path("/Applications")
        else:
            target_dir = home_dir / "Applications"

        app_dir = target_dir / "Glyph.app"
        macos_dir = app_dir / "Contents" / "MacOS"
        res_dir = app_dir / "Contents" / "Resources"
        macos_dir.mkdir(parents=True, exist_ok=True)
        res_dir.mkdir(parents=True, exist_ok=True)

        icon_src = repo_root / "electron" / "icon.icns"
        if icon_src.is_file():
            shutil.copy2(icon_src, res_dir / "icon.icns")

        plist = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key>
  <string>Glyph</string>
  <key>CFBundleDisplayName</key>
  <string>Glyph</string>
  <key>CFBundleIdentifier</key>
  <string>dk.interactify.glyph.launcher</string>
  <key>CFBundleVersion</key>
  <string>0.1.0</string>
  <key>CFBundleShortVersionString</key>
  <string>0.1.0</string>
  <key>CFBundlePackageType</key>
  <string>APPL</string>
  <key>CFBundleExecutable</key>
  <string>Glyph</string>
  <key>CFBundleIconFile</key>
  <string>icon</string>
</dict>
</plist>
"""
        (app_dir / "Contents" / "Info.plist").write_text(plist, encoding="utf-8")

        launcher_script = (
            "#!/bin/sh\n"
            "# Generated by `glyph install-app` — starts Glyph and opens the web UI.\n"
            'export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:$PATH"\n'
            'mkdir -p "$HOME/.glyph"\n'
            f'exec {shlex.quote(str(shim))} app --background >> "$HOME/.glyph/launcher.log" 2>&1\n'
        )
        exe = macos_dir / "Glyph"
        exe.write_text(launcher_script, encoding="utf-8")
        exe.chmod(exe.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

        if home is None and apps_dir is None and sys.platform == "darwin":
            # If an older copy exists in ~/Applications while installing to /Applications, remove it.
            old_copy = home_dir / "Applications" / "Glyph.app"
            if target_dir == Path("/Applications") and old_copy.exists() and old_copy != app_dir:
                shutil.rmtree(old_copy, ignore_errors=True)
            _register_macos_app(app_dir)
        return app_dir

    # Linux (Freedesktop .desktop entry)
    apps_dir = home_dir / ".local" / "share" / "applications"
    apps_dir.mkdir(parents=True, exist_ok=True)
    desktop_file = apps_dir / "glyph.desktop"
    icon_png = repo_root / "electron" / "icon.png"
    lines = [
        "[Desktop Entry]",
        "Type=Application",
        "Name=Glyph",
        "Comment=Local-LLM agent workspace",
        f"Exec={shlex.quote(str(shim))} app --background",
        "Terminal=false",
        "Categories=Development;Utility;",
    ]
    if icon_png.is_file():
        lines.append(f"Icon={icon_png}")
    desktop_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    desktop_file.chmod(desktop_file.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return desktop_file
