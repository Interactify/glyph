"""Reclaim the server port on startup so a restart always wins.

The recurring papercut: an orphaned ``glyph.server`` (started in a terminal, or a
sidecar that outlived its parent) keeps holding the port, so every "restart" silently
talks to stale code. On startup the server kills any *previous Glyph server* on its
port — and only those (matched by command line), never some unrelated process.
"""
from __future__ import annotations

import os
import signal
import socket
import subprocess
import time
from typing import Callable


def _pids_on_port(port: int) -> list[int]:
    try:
        out = subprocess.run(
            ["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"],
            capture_output=True, text=True, timeout=5,
        ).stdout
    except Exception:
        return []
    return [int(p) for p in out.split() if p.strip().isdigit()]


def _cmdline(pid: int) -> str:
    try:
        return subprocess.run(
            ["ps", "-o", "command=", "-p", str(pid)],
            capture_output=True, text=True, timeout=5,
        ).stdout.strip()
    except Exception:
        return ""


def port_is_free(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        return s.connect_ex((host, port)) != 0


def reclaim_port(port: int, *, marker: str = "glyph.server",
                 find_pids: Callable[[int], list[int]] = _pids_on_port,
                 cmdline: Callable[[int], str] = _cmdline,
                 kill: Callable[[int, int], None] = os.kill,
                 log: Callable[[str], None] = print) -> list[int]:
    """Kill any previous Glyph server holding ``port``. Returns the PIDs killed.

    Only processes whose command line contains ``marker`` are touched, and never
    this process itself — so an unrelated service on the port is left alone.
    """
    killed: list[int] = []
    me = os.getpid()
    for pid in find_pids(port):
        if pid == me or marker not in cmdline(pid):
            continue
        try:
            kill(pid, signal.SIGTERM)
            killed.append(pid)
            log(f"Glyph: stopped previous server (PID {pid}) on port {port}.")
        except ProcessLookupError:
            pass
        except PermissionError:
            log(f"Glyph: could not stop PID {pid} (insufficient permissions).")
    return killed


def reclaim_and_wait(port: int, timeout: float = 5.0,
                     log: Callable[[str], None] = print) -> list[int]:
    """Reclaim the port, then wait for it to actually free up, escalating to
    SIGKILL if a stubborn process won't release it before ``timeout``.

    ``log`` is injectable so a caller that reports the outcome itself (the CLI's `glyph stop`)
    can silence this layer instead of printing the same kill twice."""
    killed = reclaim_port(port, log=log)
    if not killed:
        return killed
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if port_is_free(port):
            return killed
        time.sleep(0.2)
    # still held — hit the survivors harder
    for pid in _pids_on_port(port):
        if "glyph.server" in _cmdline(pid) and pid != os.getpid():
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
    return killed
