"""Native desktop window launcher and OS app shortcuts (no Electron required).

`glyph app` starts the local Glyph gateway (if not already running) and opens it inside a
lightweight native desktop window via `pywebview` (WKWebView on macOS, WebKitGTK on Linux).
Closing the window (⌘Q / window close) — or clicking Quit in the top bar — cleanly stops the
local server. Pass `--browser` to open in your default browser instead.

`glyph install-app` creates a native OS launcher:
- macOS: /Applications/Glyph.app (falls back to ~/Applications/Glyph.app if not writable)
- Linux: ~/.local/share/applications/glyph.desktop
"""
from __future__ import annotations

import os
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

from glyph import config

_LOADING_HTML = """<!doctype html>
<html>
<head>
<meta charset="utf-8" />
<title>Glyph</title>
<style>
  html, body { height: 100%; margin: 0; background: #0c1011; color: #e6edf0;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", system-ui, sans-serif;
    display: flex; align-items: center; justify-content: center; }
  .wrap { text-align: center; }
  .mark { display: inline-flex; align-items: center; gap: 10px; font-weight: 700;
    letter-spacing: 3px; font-size: 16px; margin-bottom: 12px; }
  .sub { font-size: 12px; color: #8c9ca1; }
</style>
</head>
<body>
  <div class="wrap">
    <div class="mark">
      <svg width="20" height="20" viewBox="0 0 6 6" shape-rendering="crispEdges">
        <rect x="0" y="0" width="2" height="2" fill="#7aa2f7"/>
        <rect x="4" y="0" width="2" height="2" fill="#bb9af7"/>
        <rect x="2" y="2" width="2" height="2" fill="#7dcfff"/>
        <rect x="0" y="4" width="2" height="2" fill="#bb9af7"/>
        <rect x="4" y="4" width="2" height="2" fill="#7aa2f7"/>
      </svg>
      GLYPH
    </div>
    <div class="sub">Starting local server…</div>
  </div>
</body>
</html>
"""


def _error_html(url: str, log_path: Path) -> str:
    return f"""<!doctype html>
<html>
<head>
<meta charset="utf-8" />
<title>Glyph</title>
<style>
  html, body {{ height: 100%; margin: 0; background: #0c1011; color: #e6edf0;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", system-ui, sans-serif;
    display: flex; align-items: center; justify-content: center; }}
  .box {{ max-width: 440px; padding: 24px; border: 1px solid #2a3336; background: #141a1c; }}
  h1 {{ font-size: 15px; margin: 0 0 8px; color: #f7768e; }}
  p {{ font-size: 12px; color: #9fb0b5; margin: 0 0 8px; line-height: 1.5; }}
  code {{ font-family: ui-monospace, monospace; color: #e6edf0; }}
</style>
</head>
<body>
  <div class="box">
    <h1>Could not start Glyph</h1>
    <p>The local server at <code>{url}</code> did not become ready in time.</p>
    <p>Check the log for details: <code>{log_path}</code></p>
  </div>
</body>
</html>
"""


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


def _spawn_server_process() -> tuple[subprocess.Popen, Path]:
    """Start `python -m glyph.server` in its own session, logging to `~/.glyph/server.log`."""
    home = Path(config.GLYPH_HOME)
    home.mkdir(parents=True, exist_ok=True)
    log_path = home / "server.log"
    backend_dir = Path(config.GLYPH_ROOT) / "backend"
    with open(log_path, "ab") as log_file:
        proc = subprocess.Popen(
            [sys.executable, "-m", "glyph.server"],
            cwd=str(backend_dir) if backend_dir.is_dir() else None,
            stdin=subprocess.DEVNULL,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    return proc, log_path


def _stop_process(proc: subprocess.Popen | None, *, timeout: float = 15.0) -> None:
    """Gracefully terminate a server subprocess we spawned."""
    if proc is None or proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except OSError:
        try:
            proc.terminate()
        except OSError:
            return
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            try:
                proc.kill()
            except OSError:
                pass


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


def open_native_window(url: str, *, owned_proc: subprocess.Popen | None = None,
                       log_path: Path | None = None) -> None:
    """Open Glyph in a native OS webview window (WKWebView on macOS, WebKitGTK on Linux).

    When `owned_proc` is supplied, the window opens immediately with a dark loading view, switches
    to `url` as soon as `/health` answers, closes if the user clicks Quit inside the UI, and
    cleanly shuts down `owned_proc` when the user closes the window.
    """
    import webview

    webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True
    webview.settings["ALLOW_DOWNLOADS"] = True

    storage = Path(config.GLYPH_HOME) / "webview"
    storage.mkdir(parents=True, exist_ok=True)
    icon_png = Path(config.GLYPH_ROOT) / "electron" / "icon.png"
    icon_arg = str(icon_png) if icon_png.is_file() else None

    if owned_proc is None:
        win = webview.create_window(
            "Glyph",
            url=url,
            width=1280,
            height=820,
            min_size=(800, 560),
            background_color="#0c1011",
            text_select=True,
        )
        startup = None
    else:
        win = webview.create_window(
            "Glyph",
            html=_LOADING_HTML,
            width=1280,
            height=820,
            min_size=(800, 560),
            background_color="#0c1011",
            text_select=True,
        )

        def startup(w) -> None:
            if wait_until_ready(url, timeout=30.0):
                w.load_url(url)
                # If the user clicks Quit in the UI, the server exits via SIGTERM — close the
                # native window automatically instead of leaving a dead "stopped" screen behind.
                def _watch_exit() -> None:
                    owned_proc.wait()
                    try:
                        w.destroy()
                    except Exception:
                        pass

                threading.Thread(target=_watch_exit, daemon=True).start()
            else:
                w.load_html(_error_html(url, log_path or (Path(config.GLYPH_HOME) / "server.log")))

    try:
        webview.start(
            startup,
            win if startup is not None else (),
            private_mode=False,
            storage_path=str(storage),
            icon=icon_arg,
        )
    finally:
        _stop_process(owned_proc)


def launch_app(*, browser: bool = False, background: bool = False, window: bool = False,
               rebuild_ui=None, is_up=None, opener=None, native_opener=None,
               run_server=None) -> int:
    """Start Glyph (if needed) and open it.

    - Default: native desktop window via `pywebview`. Closing the window stops the server we started.
      Falls back to a browser window if a native webview is unavailable (e.g. headless Linux).
    - `--browser`: open in the user's web browser (keeps server in foreground unless `--background`).
    - `--background`: detach the server and open in the browser (or chromeless `--window`).
    """
    from glyph import cli

    url = app_url()
    _open = opener or (lambda u: open_url(u, window=window))
    _native = native_opener or open_native_window
    _up = is_up or cli.server_up

    already_up = _up()
    if not already_up:
        if rebuild_ui is not None:
            rebuild_ui()
        else:
            cli._rebuild_stale_ui()

    # Native desktop window mode (default)
    if not browser and not background and not window:
        owned_proc = None
        log_path = None
        if not already_up:
            owned_proc, log_path = _spawn_server_process()
        try:
            _native(url, owned_proc=owned_proc, log_path=log_path)
            return 0
        except Exception as exc:
            # No GUI backend (e.g. headless Linux or missing WebKitGTK) → fall back to browser.
            print(f"Native window unavailable ({exc}); opening in browser instead.", file=sys.stderr)
            if owned_proc is not None and owned_proc.poll() is None:
                if wait_until_ready(url, timeout=30.0):
                    _open(url)
                    return 0
                _stop_process(owned_proc)
                return 1
            if already_up:
                _open(url)
                return 0
            return 1

    if already_up:
        print(f"Glyph is already running at {url} — opening it…")
        _open(url)
        return 0

    if background:
        proc, log_path = _spawn_server_process()
        if wait_until_ready(url, timeout=30.0):
            _open(url)
            print(f"Glyph started at {url} (log: {log_path})")
            return 0
        _stop_process(proc)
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
            "# Generated by `glyph install-app` — opens Glyph in its own native desktop window.\n"
            'export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:$PATH"\n'
            'mkdir -p "$HOME/.glyph"\n'
            f'exec {shlex.quote(str(shim))} app >> "$HOME/.glyph/launcher.log" 2>&1\n'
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
    apps_dir_linux = home_dir / ".local" / "share" / "applications"
    apps_dir_linux.mkdir(parents=True, exist_ok=True)
    desktop_file = apps_dir_linux / "glyph.desktop"
    icon_png = repo_root / "electron" / "icon.png"
    lines = [
        "[Desktop Entry]",
        "Type=Application",
        "Name=Glyph",
        "Comment=Local-LLM agent workspace",
        f"Exec={shlex.quote(str(shim))} app",
        "Terminal=false",
        "Categories=Development;Utility;",
    ]
    if icon_png.is_file():
        lines.append(f"Icon={icon_png}")
    desktop_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    desktop_file.chmod(desktop_file.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return desktop_file
