"""What is running, and how to stop it — the answer to "why can't I shut Glyph down?".

Glyph is already a gateway: one server on SERVER_PORT that the desktop app, the browser, the TUI
and the CLI all connect to as clients. What was missing was the controls around it — you could not
see what was up, and `stop` only knew about one port.

Three things can be running:
  server      the gateway itself (Glyph owns it)
  searxng     the search container Glyph starts on demand (Glyph owns it)
  dev-server  the frontend hot-reload server (Glyph does NOT start this — a developer does)

The dev server is the one that stranded: started from a shell that later died, it was reparented to
init, so it was no longer in the terminal's foreground process group and Ctrl+C could not reach it —
while it still held the inherited terminal and kept printing. Nothing can find such a process by
port alone, which is why `status` matches on the command line and reports the parent too.

Every probe goes through an injected `run`, so this is testable without touching real processes."""
from __future__ import annotations

import os
import shutil
import signal
import subprocess
import time
from dataclasses import dataclass, field

from glyph import config

SERVER = "server"
SEARXNG = "searxng"
DEV_SERVER = "dev-server"

_SEARXNG_CONTAINER = "glyph-searxng"


def _run(argv: list[str]) -> str:
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=5).stdout
    except Exception:
        return ""


@dataclass
class Proc:
    name: str
    running: bool
    pids: list[int] = field(default_factory=list)
    detail: str = ""
    #: True when this process was started by Glyph itself. `stop` takes Glyph's own by default and
    #: leaves anything a human started alone unless asked — killing a process you did not start is
    #: exactly the kind of surprise that makes people stop trusting a tool.
    owned: bool = True
    orphaned: bool = False

    def to_dict(self) -> dict:
        return {"name": self.name, "running": self.running, "pids": list(self.pids),
                "detail": self.detail, "owned": self.owned, "orphaned": self.orphaned}


def _ps_lines(run=_run) -> list[tuple[int, int, str, str]]:
    """(pid, ppid, elapsed, command) for every process. Empty on any failure."""
    out = run(["ps", "-eo", "pid=,ppid=,etime=,command="])
    rows = []
    for line in out.splitlines():
        parts = line.split(None, 3)
        if len(parts) < 4:
            continue
        try:
            rows.append((int(parts[0]), int(parts[1]), parts[2], parts[3]))
        except ValueError:
            continue
    return rows


def _pids_on_port(port: int, run=_run) -> list[int]:
    out = run(["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"])
    return [int(p) for p in out.split() if p.strip().isdigit()]


def server_status(run=_run) -> Proc:
    port = config.SERVER_PORT
    rows = {pid: (ppid, et, cmd) for pid, ppid, et, cmd in _ps_lines(run)}
    pids = [p for p in _pids_on_port(port, run) if "glyph.server" in rows.get(p, (0, "", ""))[2]]
    if not pids:
        return Proc(SERVER, False, detail=f"not running (port {port} is free)")
    ppid, et, _cmd = rows.get(pids[0], (0, "?", ""))
    return Proc(SERVER, True, pids=pids, detail=f"port {port}, up {et}", orphaned=ppid == 1)


def searxng_status(run=_run) -> Proc:
    if not shutil.which("docker"):
        return Proc(SEARXNG, False, detail="docker not installed")
    out = run(["docker", "ps", "--filter", f"name={_SEARXNG_CONTAINER}",
               "--format", "{{.Status}}\t{{.Ports}}"]).strip()
    if not out:
        return Proc(SEARXNG, False, detail="not running")
    status, _, ports = out.splitlines()[0].partition("\t")
    return Proc(SEARXNG, True, detail=f"{status}{(' — ' + ports) if ports else ''}")


def dev_server_status(run=_run) -> Proc:
    """The frontend hot-reload server, found by command line: it may hold no port we know about, and
    once orphaned it is invisible to every port-based check.

    It is TWO processes — `npm run dev` and the `vite` node process it spawns — and only the vite
    one carries a path we can match on; npm's command line is bare. So we find vite under our root
    and then walk UP to its npm parent. That matters twice over: the orphaned one is usually the
    npm parent (that is exactly what happened here), and killing only the child leaves npm behind
    still holding the terminal."""
    root = os.path.realpath(config.GLYPH_ROOT)
    rows = _ps_lines(run)
    by_pid = {pid: (ppid, et, cmd) for pid, ppid, et, cmd in rows}
    found: dict[int, tuple[int, str]] = {}
    for pid, ppid, et, cmd in rows:
        if "vite" not in cmd or root not in cmd:
            continue
        found[pid] = (ppid, et)
        parent = by_pid.get(ppid)
        if parent and ("npm" in parent[2] or "pnpm" in parent[2] or "yarn" in parent[2]):
            found[ppid] = (parent[0], parent[1])
    if not found:
        return Proc(DEV_SERVER, False, detail="not running", owned=False)
    pids = sorted(found)
    orphaned = any(ppid == 1 for ppid, _ in found.values())
    detail = f"up {found[pids[0]][1]}"
    if orphaned:
        detail += " — orphaned (its shell is gone, so Ctrl+C cannot reach it)"
    return Proc(DEV_SERVER, True, pids=pids, detail=detail, owned=False, orphaned=orphaned)


def status(run=_run) -> list[Proc]:
    return [server_status(run), searxng_status(run), dev_server_status(run)]


# ---- stopping ------------------------------------------------------------
def stop_server() -> list[int]:
    """Graceful first, hard if it will not let go — reuses the existing port reclaimer."""
    from glyph.portguard import reclaim_and_wait
    # silent: the caller reports what it stopped, so this layer must not print the same kill again
    return reclaim_and_wait(config.SERVER_PORT, log=lambda _m: None)


def stop_searxng(run=_run) -> bool:
    if not searxng_status(run).running:
        return False
    run(["docker", "stop", _SEARXNG_CONTAINER])
    return True


def stop_pids(pids: list[int], *, timeout: float = 5.0,
              kill=os.kill, alive=None, sleep=time.sleep) -> list[int]:
    """SIGTERM, wait, then SIGKILL the survivors. Returns the pids actually signalled."""
    def _alive(pid: int) -> bool:
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    alive = alive or _alive

    signalled = []
    for pid in pids:
        try:
            kill(pid, signal.SIGTERM)
            signalled.append(pid)
        except OSError:
            pass
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not any(alive(p) for p in signalled):
            return signalled
        sleep(0.2)
    for pid in signalled:
        if alive(pid):
            try:
                kill(pid, signal.SIGKILL)
            except OSError:
                pass
    return signalled


def stop_all(*, include_unowned: bool = False, run=_run) -> dict[str, list[int] | bool]:
    """Stop what Glyph owns. `include_unowned` also takes the dev server, which Glyph never started
    — opt-in on purpose, but it is the thing that strands, so `stop --all` exists for exactly it."""
    result: dict[str, list[int] | bool] = {SERVER: stop_server(), SEARXNG: stop_searxng(run)}
    if include_unowned:
        dev = dev_server_status(run)
        result[DEV_SERVER] = stop_pids(dev.pids) if dev.running else []
    return result
