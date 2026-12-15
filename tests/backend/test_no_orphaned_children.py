"""A command that backgrounds a child must not leave that child running.

Measured 2026-09-19 on this machine: 69 orphaned `node …/vite` processes plus 69 `esbuild`
children, 2.3 GB resident, oldest 4 d 8 h, almost all with PPID 1 — one per Glyph server restart.
`run_shell_captured` spawned the shell into GLYPH'S OWN process group and returned as soon as the
shell exited, so a `… &` child outlived the call. When `portguard.reclaim_port` then SIGTERMed the
previous `glyph.server`, it signalled that one PID and never the group: every child survived and
reparented to init. That is the PPID-1 signature, and it is why the count tracked restarts.

These tests spawn REAL backgrounding commands and then read `ps`. A fake runner cannot catch this
class of bug at all — the defect is in what the operating system is left holding after the call
returns, which is exactly the part a stub replaces.

The same two halves are asserted for the other runners that reaped only on the exception path
(`improve/execute` and `observe/generate`): a command that SUCCEEDS after backgrounding a child
never raised, so their `except` never ran.
"""
import os
import shlex
import subprocess
import sys
import time
import uuid

import pytest

PY = shlex.quote(sys.executable)


def _marked_background_cmd(mark: str, *, seconds: int = 300) -> str:
    """A command that backgrounds a long-lived child carrying `mark` in its command line, and then
    exits successfully — the shape that leaked. The mark is a plain argv extra the child ignores,
    so `ps` can find that exact process and nothing else on a busy machine.

    The child's stdio goes to /dev/null, which is both realistic and necessary: a dev server is
    started exactly this way, and the runners that capture through a PIPE (`improve.execute`,
    `observe.generate`) block in `communicate()` until every holder of the write end closes it —
    a child still holding it would stall the test for the runner's full 300 s timeout instead of
    measuring what survives the call."""
    return f"{PY} -c 'import time; time.sleep({seconds})' {mark} >/dev/null 2>&1 & echo started"


def _alive(mark: str, *, settle: float = 3.0) -> list[str]:
    """Every live process whose command line carries `mark`, once the dust has settled.

    SIGKILL is delivered synchronously but reaping is not: for a moment the killed child can still
    be listed, as a zombie its new parent has not collected yet. So this retries for `settle`
    seconds and returns the first empty reading. The window cannot hide the defect it is looking
    for — the leaked process sleeps for 300 s, a hundred times longer — it only keeps a loaded
    machine from failing the test for a corpse."""
    deadline = time.monotonic() + settle
    while True:
        out = subprocess.run(["ps", "-eo", "pid=,ppid=,pgid=,state=,command="],
                             capture_output=True, text=True).stdout
        hits = [ln.strip() for ln in out.splitlines() if mark in ln and "ps -eo" not in ln]
        if not hits or time.monotonic() >= deadline:
            return hits
        time.sleep(0.05)


def _kill_marked(mark: str) -> None:
    """Last-resort cleanup so a FAILING test never itself leaks the process it is about."""
    for line in _alive(mark, settle=0):
        try:
            os.kill(int(line.split()[0]), 9)
        except (ValueError, OSError):
            pass


@pytest.fixture
def mark():
    m = f"glyph-orphan-probe-{uuid.uuid4().hex}"
    try:
        yield m
    finally:
        _kill_marked(m)


# --- glyph.tools.captured.run_shell_captured -------------------------------------------------

async def test_captured_leaves_no_backgrounded_child_running(mark):
    from glyph.tools.captured import run_shell_captured

    code, out = await run_shell_captured(_marked_background_cmd(mark), cwd="/tmp")

    assert code == 0 and "started" in out
    assert _alive(mark) == []


async def test_captured_runs_the_shell_outside_glyphs_own_process_group():
    """Defect 1: without `start_new_session` the shell and its children join Glyph's group, so
    nothing that kills a previous server by PID can ever reach them."""
    from glyph.tools.captured import run_shell_captured

    code, out = await run_shell_captured("ps -o pgid= -p $$", cwd="/tmp")

    assert code == 0
    assert int(out.strip()) != os.getpgrp()


async def test_captured_still_returns_the_output_a_child_did_not_hold_up(mark):
    """The reap must not cost what the no-`communicate()` spelling bought: the call returns when the
    SHELL exits, with what the shell printed, and does not block on a background child."""
    from glyph.tools.captured import run_shell_captured

    code, out = await run_shell_captured(
        f"echo before; {_marked_background_cmd(mark)}; echo after", cwd="/tmp")

    assert code == 0
    assert "before" in out and "started" in out and "after" in out


async def test_captured_reaps_a_child_that_ignores_sigterm(mark):
    """SIGKILL, not SIGTERM, and the difference is not academic: a dev server that installs its own
    shutdown handler is the common case, and a reap it can decline is a reap that leaks exactly the
    processes this is about. `devenv` asks politely first because it is stopping a server somebody
    will restart; here the call has already returned and there is nothing left to shut down."""
    from glyph.tools.captured import run_shell_captured

    body = "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(300)"
    cmd = f"{PY} -c {shlex.quote(body)} {mark} >/dev/null 2>&1 & echo started"
    code, out = await run_shell_captured(cmd, cwd="/tmp")

    assert code == 0 and "started" in out
    assert _alive(mark) == []


async def test_captured_reaps_a_child_one_shell_deeper(mark):
    """The whole reason this is a GROUP and not `proc.kill()`: the command already runs under a
    shell, so the thing doing the work is a grandchild — and a check written as
    `cd global-front && npm run dev &` puts another shell between them again."""
    from glyph.tools.captured import run_shell_captured

    inner = f"{PY} -c 'import time; time.sleep(300)' {mark} >/dev/null 2>&1 &"
    code, _ = await run_shell_captured(f"sh -c {shlex.quote(inner)}; echo started", cwd="/tmp")

    assert code == 0
    assert _alive(mark) == []


async def test_captured_reaps_when_the_run_is_cancelled(mark):
    """Walking away is precisely when nobody is left to notice what kept running — a stopped run, or
    a timeout imposed by a caller. `asyncio.CancelledError` is not an `Exception`, so an `except
    Exception` would miss it; only the `finally` covers this, which is the same hole the two
    exception-path-only runners had in a different disguise."""
    import asyncio
    from glyph.tools.captured import run_shell_captured

    cmd = f"{_marked_background_cmd(mark)}; sleep 300"
    task = asyncio.create_task(run_shell_captured(cmd, cwd="/tmp"))
    for _ in range(100):                     # cancel only once the child is really up
        if _alive(mark, settle=0):
            break
        await asyncio.sleep(0.05)
    assert _alive(mark, settle=0), "the child never started; the test would prove nothing"

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert _alive(mark) == []


# --- glyph.improve.execute._run_command_checks -----------------------------------------------

async def test_improve_checks_leave_no_backgrounded_child_running(mark, tmp_path):
    from glyph.improve.execute import _run_command_checks

    res = await _run_command_checks(
        str(tmp_path), [{"name": "probe", "cmd": _marked_background_cmd(mark)}])

    assert res["passed"] is True and res["ran"] == 1
    assert _alive(mark) == []


# --- glyph.observe.generate._shell -----------------------------------------------------------

async def test_observe_shell_leaves_no_backgrounded_child_running(mark, tmp_path):
    from glyph.observe.generate import _shell

    code, out = await _shell(_marked_background_cmd(mark), str(tmp_path))

    assert code == 0 and "started" in out
    assert _alive(mark) == []


# --- the shared mechanism itself -------------------------------------------------------------

async def test_reap_group_refuses_glyphs_own_process_group():
    """The rule that keeps the reap safe: never signal a group we did not create. Anything spawned
    WITHOUT `start_new_session` shares Glyph's group, and `killpg` on it would take the server down
    with the command — so a pgid equal to our own is declined rather than reaped."""
    from glyph.procgroup import reap_group

    assert reap_group(os.getpgrp()) is False      # declined
    assert reap_group(None) is False              # nothing to reap


async def test_reap_group_cannot_reach_a_process_that_leads_no_group(mark):
    """Handed the pid of a process that is NOT a group leader — one spawned without
    `start_new_session`, which therefore sits in Glyph's own group — the reap must hit nothing. A
    pgid only ever exists for a leader, so this is `ESRCH`, and the process is left alone."""
    import asyncio

    from glyph.procgroup import reap_group

    shared = await asyncio.create_subprocess_shell(
        f"{PY} -c 'import time; time.sleep(30)' {mark}")   # no start_new_session: OUR group
    try:
        assert reap_group(shared.pid) is False
        assert _alive(mark, settle=0.3) != []             # still running, untouched
    finally:
        shared.kill()
        await shared.wait()


async def test_group_pgid_answers_after_the_leader_has_been_reaped():
    """The race that made the first version of this fix miss almost every time under load.

    asyncio's child watcher can reap the group leader before the next line of the spawning
    coroutine runs — measured at 1,894 of 2,000 concurrent spawns on this machine. Anything that
    asks the OS for the pgid (`os.getpgid`) gets `ProcessLookupError` and has nothing to reap, so
    the grandchildren survive. `start_new_session=True` makes the pgid equal to the pid BY
    CONSTRUCTION, so it must be taken from `proc.pid` and never read back."""
    import asyncio

    from glyph.procgroup import group_pgid

    proc = await asyncio.create_subprocess_shell("exit 0", start_new_session=True)
    await proc.wait()                      # leader gone; os.getpgid(proc.pid) now raises
    assert group_pgid(proc) == proc.pid


async def test_concurrent_calls_each_reap_their_own_children():
    """The leak the first fix did NOT close: 40 concurrent `run_shell_captured` calls left 38
    orphans, because each one's leader was reaped before its pgid could be read. A real run is
    concurrent — the verifier runs checks while the agent runs its own shell — so this, not the
    single-call case, is the shape that filled the machine."""
    import asyncio

    from glyph.tools.captured import run_shell_captured

    marks = [f"glyph-orphan-probe-{uuid.uuid4().hex}" for _ in range(40)]
    try:
        await asyncio.gather(*(run_shell_captured(_marked_background_cmd(m, seconds=30), cwd="/tmp")
                               for m in marks))
        leaked = [m for m in marks if _alive(m)]
        assert leaked == []
    finally:
        for m in marks:
            _kill_marked(m)


# --- glyph.plugins.godot.tool.GodotTool._launch -----------------------------------------------------

async def test_godot_launch_leaves_no_backgrounded_child_running(mark, tmp_path):
    """The fourth instance of the same defect, found while fixing the first three: `_launch` also
    killed the group only from its `asyncio.TimeoutError` branch, so a Godot run that finished
    normally left whatever it had spawned behind."""
    from glyph.plugins.godot.tool import GodotTool

    code, out, err, timed_out = await GodotTool()._launch(
        ["/bin/sh", "-c", _marked_background_cmd(mark)], timeout=60)

    assert code == 0 and timed_out is False and "started" in out
    assert _alive(mark) == []
