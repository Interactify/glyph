"""One way to make a spawned command reapable, and one way to reap it.

Every runner here spawns through a SHELL, so the thing that does the work is a grandchild:
`proc.kill()` signals the shell and leaves the runner it started alive. The fix is a process
GROUP — `start_new_session=True` at spawn, `os.killpg` on the way out — and it was already written
twice (`tools/shell.py`, `agent/processes.py`) and half-written twice more before this module
existed. The halves were the bug: `improve/execute` and `observe/generate` reaped only from an
`except` block, so a command that SUCCEEDED after backgrounding a child never reached the reap.

The measurement that produced this module, 2026-09-19: 69 orphaned `node …/vite` processes plus 69
`esbuild` children, 2.3 GB resident, oldest 4 d 8 h, almost all PPID 1 — one per Glyph server
restart, because `tools/captured.run_shell_captured` passed no `start_new_session` at all. Its
children therefore ran in GLYPH'S OWN group, and `portguard.reclaim_port` SIGTERMs the previous
server by PID, never by group. Each restart cut them loose to init.
"""
from __future__ import annotations

import os
import shutil
import signal

#: Where bash is looked for before PATH. The system's own first: a PATH bash can be one that no
#: longer runs — on this machine an Intel Homebrew /usr/local/bin/bash died with "bad CPU type"
#: when macOS 27 dropped Rosetta.
_BASH_PATHS: tuple[str, ...] = ("/bin/bash", "/usr/bin/bash")
#: command_shell's answer, found once per process.
_SHELL: dict[str, str | None] = {}


def command_shell() -> str | None:
    """The shell a command string runs in: bash, or None when there is none (the caller's
    `create_subprocess_shell` then uses /bin/sh, as it always did). Pass it as `executable=`.

    Models write bash — `diff <(a) <(b)`, `[[ … ]]`, arrays — and so do people. /bin/sh is not bash:
    on macOS it is bash 3.2 in POSIX mode, which refuses process substitution, and on Linux it is
    dash, which has none of the three. Found live (session 4009c88d, 2026-10-11): six
    "syntax error near unexpected token `('" in one review. Every runner of a command string goes
    through here, so a command the model proved in the shell runs the same way as a check."""
    if "bash" not in _SHELL:
        found = next((p for p in _BASH_PATHS if os.access(p, os.X_OK)), None) or shutil.which("bash")
        _SHELL["bash"] = found
    return _SHELL["bash"]


def group_pgid(proc) -> int | None:
    """The process group to reap for `proc`, which the caller MUST have spawned with
    `start_new_session=True`. That makes the process its own session and group leader, so the pgid
    IS `proc.pid` — by construction, not by observation.

    Never read it back with `os.getpgid(proc.pid)`. That call is a race the first version of this
    fix lost almost every time: asyncio's child watcher can reap the leader before the next line of
    the spawning coroutine runs, and then the lookup raises `ProcessLookupError` and there is
    nothing left to reap. Measured on this machine at 2,000 concurrent spawns: 1,894 lookups
    failed, 106 succeeded. Forty concurrent `run_shell_captured` calls leaked 38 orphans that way —
    the single-call case passed every time, which is exactly how the hole stayed hidden. `proc.pid`
    is still there after the leader is gone, and the group it names outlives it while any child
    remains. Nor can that pid have been recycled underneath us: POSIX will not hand out a pid that
    is still a live group's id, and the group stays alive exactly as long as the children we are
    trying to reach do.

    Handing this a process spawned WITHOUT `start_new_session` is a caller error, not a hazard:
    that process leads no group, so no group carries its pid and `reap_group` hits `ESRCH` and does
    nothing. Glyph's own group is refused outright there as well."""
    pid = getattr(proc, "pid", None)
    if not pid or pid <= 0 or pid == os.getpgrp():
        return None
    return pid


def reap_group(pgid: int | None, sig: int = signal.SIGKILL) -> bool:
    """Kill everything left in `pgid`. True if the signal was delivered.

    Safe to call on EVERY exit path — success, failure, timeout — and it must be, because the leak
    shape is a command that backgrounds a child and then exits 0 well inside its timeout. After the
    wait the leader is gone, so a clean run raises `ProcessLookupError` here: that is the normal
    case and it returns False, not an error.

    Never signals a group we did not create: `None` and our own pgid are declined. Glyph's server
    shares its group with anything spawned without `start_new_session`, so this guard is what stops
    a cleanup from taking the server down with the command."""
    if pgid is None or pgid == os.getpgrp():
        return False
    try:
        os.killpg(pgid, sig)
        return True
    except (ProcessLookupError, PermissionError, OSError):
        return False


def group_members(pgid: int | None, limit: int = 10) -> list[str]:
    """"<pid> <command line>" for each process still in `pgid`, up to `limit` ([] when it is empty
    or cannot be read). Asked before a reap so the caller can say WHAT it stopped: a command that
    leaves workers running is told they were killed, instead of reading its own "started (pid …)"
    as the truth (session cf3b2853, 2026-11-14)."""
    if pgid is None or pgid == os.getpgrp():
        return []
    try:
        os.killpg(pgid, 0)                 # cheap: is anyone left at all? The normal answer is no.
    except (ProcessLookupError, PermissionError, OSError):
        return []
    pgrep = shutil.which("pgrep")
    if not pgrep:
        return ["(processes whose names could not be read)"]
    import subprocess
    try:
        out = subprocess.run([pgrep, "-lf", "-g", str(pgid)], capture_output=True, text=True,
                             timeout=2).stdout
    except (OSError, subprocess.SubprocessError):
        return ["(processes whose names could not be read)"]
    rows = [line.strip()[:160] for line in out.splitlines() if line.strip()]
    return rows[:limit] + ([f"… and {len(rows) - limit} more"] if len(rows) > limit else [])
