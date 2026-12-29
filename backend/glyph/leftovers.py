"""Programs a run started that are still running after it ended.

Every shell command a run executes carries the run's mark in its environment (`GLYPH_RUN`), and a
program inherits its parent's environment however far it goes. The process group does not survive
that far: on 2026-09-26 an agent launched Age of Empires IV through Wine to capture its errors,
Wine moved the game into a group of its own under launchd, and the game outlived the run and a
Glyph restart for two hours — until Steam refused the next launch because it was "already running".
The environment is how the game can still be recognised as that run's.

What this cannot see: macOS hides the environment of its own platform programs (`/bin/sleep`,
`/usr/bin/...`), so a system tool left running is not found. Those are rarely what is left behind;
a game, a Wine server, a dev server, a node or python process are all readable.

Nothing here stops anything on its own. `left_running` lists; `stop` acts only on the pids the
person was shown, and only on each one that still carries the mark — a pid the system handed to
another program since is left alone."""
from __future__ import annotations

import ctypes
import os
import signal
import subprocess
import sys
import time
from typing import Optional

MARK = "GLYPH_RUN"

_CTL_KERN, _KERN_PROCARGS2 = 1, 49


def environ(pid: int) -> Optional[dict[str, str]]:
    """The environment `pid` was started with, or None when it cannot be read (gone, another
    user's, or a platform program macOS keeps closed)."""
    try:
        if sys.platform == "darwin":
            return _darwin_environ(pid)
        with open(f"/proc/{pid}/environ", "rb") as f:
            raw = f.read()
        return dict(p.decode(errors="replace").split("=", 1) for p in raw.split(b"\0") if b"=" in p)
    except (OSError, ValueError):
        return None


def _darwin_environ(pid: int) -> Optional[dict[str, str]]:
    libc = ctypes.CDLL(None, use_errno=True)
    mib = (ctypes.c_int * 3)(_CTL_KERN, _KERN_PROCARGS2, pid)
    size = ctypes.c_size_t(0)
    if libc.sysctl(mib, 3, None, ctypes.byref(size), None, 0) != 0 or not size.value:
        return None
    buf = ctypes.create_string_buffer(size.value)
    if libc.sysctl(mib, 3, buf, ctypes.byref(size), None, 0) != 0:
        return None
    raw = buf.raw[:size.value]
    # argc, then the exec path, NUL padding, argv[0..argc), then the environment.
    argc = int.from_bytes(raw[:4], sys.byteorder)
    words = [w for w in raw[4:].split(b"\0") if w]
    env = words[1 + argc:]
    return dict(w.decode(errors="replace").split("=", 1) for w in env if b"=" in w)


def carries(pid: int, mark: str) -> bool:
    env = environ(pid)
    return bool(mark) and env is not None and env.get(MARK) == mark


def _processes() -> list[tuple[int, int, str]]:
    """(pid, pgid, name) for every process of this user."""
    out = subprocess.run(["ps", "-axo", "pid=,pgid=,uid=,comm="], capture_output=True, text=True,
                         timeout=10).stdout
    uid, rows = os.getuid(), []
    for line in out.splitlines():
        parts = line.split(None, 3)
        if len(parts) < 4 or not parts[0].isdigit() or not parts[1].isdigit():
            continue
        if parts[2] != str(uid):
            continue
        # A Wine program's comm is its Windows path: `C:\Program Files\...\Game.exe`.
        name = parts[3].strip().replace("\\", "/").rstrip("/").rsplit("/", 1)[-1] or parts[3]
        rows.append((int(parts[0]), int(parts[1]), name))
    return rows


def left_running(mark: str, *, skip_pgids: frozenset[int] | set[int] = frozenset()) -> list[dict]:
    """The processes carrying `mark` that are still alive, minus the process groups in
    `skip_pgids` — the background processes the Processes tab already shows and can stop."""
    if not mark:
        return []
    me = os.getpid()
    found = []
    for pid, pgid, name in _processes():
        if pid == me or pgid in skip_pgids:
            continue
        if carries(pid, mark):
            found.append({"pid": pid, "name": name})
    return found


def all_marked(*, skip_pgids: frozenset[int] | set[int] = frozenset(),
               skip_pids: frozenset[int] | set[int] = frozenset()) -> list[dict]:
    """Every live process of this user carrying ANY non-empty `GLYPH_RUN` mark (excluding Glyph's
    own process/group and the given skip sets). Used on boot so processes that survived a crash or
    hard shutdown are re-adopted into the Processes tab instead of becoming invisible."""
    me = os.getpid()
    my_pgid = os.getpgrp()
    found = []
    for pid, pgid, name in _processes():
        if pid == me or pid in skip_pids or pgid == my_pgid or pgid in skip_pgids:
            continue
        env = environ(pid)
        mark = env.get(MARK) if env else None
        if mark:
            found.append({"pid": pid, "pgid": pgid, "name": name, "mark": mark})
    return found


def stop(pids: list[int], mark: str, *, grace: float = 3.0) -> dict[str, list[int]]:
    """Stop each pid that still carries `mark`: SIGTERM, then SIGKILL after `grace` seconds.
    `stopped` ended; `gone` had already ended; `kept` no longer carries the mark and was not
    touched; `failed` would not end."""
    result: dict[str, list[int]] = {"stopped": [], "gone": [], "kept": [], "failed": []}
    live = []
    for pid in pids:
        if not _alive(pid):
            result["gone"].append(pid)
        elif not carries(pid, mark):
            result["kept"].append(pid)
        else:
            try:
                os.kill(pid, signal.SIGTERM)
                live.append(pid)
            except ProcessLookupError:
                result["gone"].append(pid)
            except PermissionError:
                result["failed"].append(pid)
    deadline = time.monotonic() + grace
    while live and time.monotonic() < deadline:
        still = []
        for pid in live:
            (still if _alive(pid) else result["stopped"]).append(pid)
        live = still
        if live:
            time.sleep(0.1)
    for pid in live:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        time.sleep(0.2)
        (result["failed"] if _alive(pid) else result["stopped"]).append(pid)
    return result


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    # A zombie still answers kill(0); it has ended all the same.
    try:
        out = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True,
                             timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return True
    return bool(out) and not out.startswith("Z")
