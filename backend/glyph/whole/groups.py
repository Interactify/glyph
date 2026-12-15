"""Every process group a test run starts, written down under GLYPH_HOME until it is reaped.

A group is detached from Glyph by construction (`start_new_session=True`), so a Glyph that is killed,
runs out of memory, or is cancelled twice over leaves it running — holding its port, so the next run
sees "port in use" and the person is asked about a part that is fine. The registry is what lets the
next boot (and the next test run) find and reap what a previous Glyph could not.

A record is reaped only when its owner is gone (or is this process and no longer holds it), the group
still exists, and one of its processes still runs a program the recorded command named — a group id
the system has since handed to someone else is never signalled.
"""
from __future__ import annotations

import json
import os
import shlex
import signal
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from glyph.procgroup import reap_group

#: pgids this process started and has not yet reaped.
_LIVE: set[int] = set()


def _dir() -> Path:
    from glyph import config
    return Path(config.GLYPH_HOME) / "whole" / "groups"


def register(pgid: int | None, command: str, cwd: str) -> None:
    if not pgid:
        return
    _LIVE.add(pgid)
    try:
        d = _dir()
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{pgid}.json").write_text(json.dumps({
            "pgid": pgid, "command": command, "cwd": cwd, "owner": os.getpid(),
            "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}), encoding="utf-8")
    except OSError:
        pass


def unregister(pgid: int | None) -> None:
    if not pgid:
        return
    _LIVE.discard(pgid)
    try:
        (_dir() / f"{pgid}.json").unlink()
    except OSError:
        pass


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except (PermissionError, OSError):
        return True


def _programs(command: str) -> set[str]:
    """The program names a command line runs — what a member of its group must still be running."""
    try:
        words = shlex.split(command or "")
    except ValueError:
        words = (command or "").split()
    out = set()
    for w in words:
        if w.startswith("-") or "=" in w or w in ("&&", "||", ";", "|"):
            continue
        base = os.path.basename(w)
        if len(base) >= 3:
            out.add(base)
    return out


def _members(pgid: int) -> list[str] | None:
    """The command lines in group `pgid`, or None when `ps` could not be asked."""
    try:
        out = subprocess.run(["ps", "-A", "-o", "pgid=,command="], capture_output=True, text=True,
                             timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    rows = []
    for line in out.splitlines():
        head, _, cmd = line.strip().partition(" ")
        if head.isdigit() and int(head) == pgid:
            rows.append(cmd.strip())
    return rows


def reap_stale() -> list[int]:
    """Reap every recorded group whose owner no longer holds it. The pgids reaped."""
    reaped: list[int] = []
    try:
        records = sorted(_dir().glob("*.json"))
    except OSError:
        return reaped
    for f in records:
        try:
            rec = json.loads(f.read_text(encoding="utf-8"))
            pgid, owner = int(rec["pgid"]), int(rec.get("owner") or 0)
        except (OSError, ValueError, KeyError, TypeError):
            try:
                f.unlink()
            except OSError:
                pass
            continue
        if owner == os.getpid() and pgid in _LIVE:
            continue                              # a run of ours still holds it
        if owner != os.getpid() and owner and _alive(owner):
            continue                              # another Glyph on this home, still running
        members = _members(pgid)
        if members is None:
            continue                              # could not look: never signal blind
        wanted = _programs(str(rec.get("command") or ""))
        if members and any(any(p in m for p in wanted) for m in members):
            if reap_group(pgid, signal.SIGKILL):
                reaped.append(pgid)
        try:
            f.unlink()
        except OSError:
            pass
        _LIVE.discard(pgid)
    return reaped
