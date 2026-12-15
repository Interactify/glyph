"""A run says what it left running, and the person decides (Waine, 26/9: the agent launched Age of
Empires IV through Wine to read its errors; Wine moved the game into a session of its own, it
outlived the run and a Glyph restart for two hours, and Steam refused the next launch as "already
running").

Every process here is a sleeping copy of the test's own python that detaches the way Wine does
(fork, setsid, the parent exits) — never a GUI program — and each is killed in `finally`."""
from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
import sys
import time

import pytest

from glyph import leftovers
from glyph.agent import events as ev
from glyph.agent.engine import Engine
from glyph.persistence.db import Database
from glyph.tools.shell import ShellArgs, ShellTool

PY = sys.executable
#: Forks, detaches into a session of its own, prints the survivor's pid, and sleeps — Wine's shape.
DETACH = (f"{PY} -c \"import os,sys,time\n"
          "if os.fork(): os._exit(0)\n"
          "os.setsid()\n"
          "print(os.getpid(), flush=True)\n"
          "sys.stdout.close(); os.close(1); os.close(2)\n"
          "time.sleep(60)\"")

pytestmark = pytest.mark.skipif(sys.platform not in ("darwin", "linux"), reason="reads /proc or sysctl")


@pytest.fixture(autouse=True)
def _glyph_root_elsewhere(monkeypatch, tmp_path):
    """The commands here run the test's own python, which lives in Glyph's `.venv` — inside Glyph's
    own folder when the suite runs from the main checkout, so the shell's "not Glyph's own source"
    guard refused them there (and let them through from a worktree, whose root is elsewhere). That
    guard is not what these tests are about: point Glyph's root away from the interpreter."""
    import glyph.config as config
    monkeypatch.setattr(config, "GLYPH_ROOT", str(tmp_path / "glyph-root-elsewhere"))


def _spawn(env_extra: dict) -> int:
    out = subprocess.run(DETACH, shell=True, capture_output=True, text=True, timeout=10,
                         env={**os.environ, **env_extra}).stdout.strip()
    pid = int(out)
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not (leftovers.environ(pid) or {}):
        time.sleep(0.05)
    return pid


def _kill(*pids: int) -> None:
    for pid in pids:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def test_a_detached_program_is_found_by_the_runs_mark():
    pid = _spawn({leftovers.MARK: "run-a"})
    other = _spawn({leftovers.MARK: "run-b"})
    try:
        found = {p["pid"]: p["name"] for p in leftovers.left_running("run-a")}
        assert pid in found and other not in found
        assert found[pid].startswith("python")
        assert os.getpgid(pid) == pid              # it really did leave the group it was started in
    finally:
        _kill(pid, other)


def test_the_processes_tab_s_own_groups_are_not_asked_about_twice():
    pid = _spawn({leftovers.MARK: "run-c"})
    try:
        assert pid not in [p["pid"] for p in leftovers.left_running("run-c", skip_pgids={pid})]
    finally:
        _kill(pid)


def test_no_mark_finds_nothing():
    assert leftovers.left_running("") == []


def test_stop_ends_what_carries_the_mark_and_leaves_a_reused_pid_alone():
    mine = _spawn({leftovers.MARK: "run-d"})
    stranger = _spawn({})                           # stands in for a pid the system handed on
    try:
        result = leftovers.stop([mine, stranger], "run-d", grace=2)
        assert result["stopped"] == [mine] and result["kept"] == [stranger]
        assert not leftovers._alive(mine) and leftovers._alive(stranger)
        assert leftovers.stop([mine], "run-d")["gone"] == [mine]
    finally:
        _kill(mine, stranger)


# ---- the shell carries the mark ----------------------------------------------------------------

async def test_every_command_a_run_executes_carries_its_mark(tmp_path):
    sh = ShellTool()
    sh.cwd = str(tmp_path)
    sh.run_mark = "run-e"
    res = await sh.run(ShellArgs(command=f"{PY} -c \"import os; print(os.environ.get('GLYPH_RUN'))\""))
    assert res["stdout"].strip() == "run-e"


async def test_a_background_process_carries_it_too(tmp_path):
    seen = {}

    class _PM:
        async def start(self, command, cwd, project_id, session_id, env=None):
            seen["env"] = env
            return {"id": "p1", "pid": 1, "log_path": "/dev/null"}
    sh = ShellTool()
    sh.cwd = str(tmp_path)
    sh.run_mark = "run-f"
    sh.env = {"PROJECT_VAR": "x"}
    sh.process_manager = _PM()
    await sh.run(ShellArgs(command="echo hi", background=True))
    assert seen["env"] == {"PROJECT_VAR": "x", "GLYPH_RUN": "run-f"}


async def test_without_a_run_the_environment_is_untouched(tmp_path):
    sh = ShellTool()
    sh.cwd = str(tmp_path)
    res = await sh.run(ShellArgs(command=f"{PY} -c \"import os; print(os.environ.get('GLYPH_RUN'))\""))
    assert res["stdout"].strip() == "None"


# ---- the run's end: a card, and the person's answer ------------------------------------------

async def _db():
    d = await Database.connect(":memory:")
    await d.create_project("p1", "P")
    await d.create_session("s1", "p1", "S", kind="execution")
    return d


async def test_the_runs_end_emits_a_card_and_persists_it_under_its_id(monkeypatch):
    monkeypatch.setattr(leftovers, "left_running",
                        lambda mark, skip_pgids=frozenset(): [{"pid": 4242, "name": "RelicCardinal.exe"}])
    e = Engine.__new__(Engine)
    e.db = await _db()
    e.process_manager = None
    out: list = []
    await e._report_left_running("run-g", out.append)
    assert len(out) == 1 and out[0].type == "left_running"
    card = out[0]
    await e._persist("s1", [card], start_args={}, streams={"draft": {}, "reasoning": {}})
    row = await e.db.get_message(card.id)
    assert row["role"] == "left_running"
    assert json.loads(row["content"]) == {"run": "run-g", "state": "open",
                                          "processes": [{"pid": 4242, "name": "RelicCardinal.exe"}]}


async def test_nothing_left_running_says_nothing(monkeypatch):
    monkeypatch.setattr(leftovers, "left_running", lambda mark, skip_pgids=frozenset(): [])
    e = Engine.__new__(Engine)
    e.process_manager = None
    out: list = []
    await e._report_left_running("run-h", out.append)
    assert out == []


async def test_report_left_running_adopts_detached_processes_into_process_manager(monkeypatch, tmp_path):
    from glyph.agent.processes import ProcessManager

    monkeypatch.setattr("glyph.config.GLYPH_HOME", str(tmp_path))
    pid = _spawn({leftovers.MARK: "run-adopt-eng"})
    try:
        e = Engine.__new__(Engine)
        e.db = await _db()
        pm = ProcessManager(e.db, lambda m: None)
        pm._poll_interval = 0.05
        e.process_manager = pm
        out: list = []
        await e._report_left_running("run-adopt-eng", out.append, project_id="p1", session_id="s1", cwd=str(tmp_path))
        assert len(out) == 1 and out[0].type == "left_running"
        rows = await e.db.list_processes()
        assert [r["pid"] for r in rows["running"]] == [pid]
        await pm.stop_all()
        assert not leftovers._alive(pid)
    finally:
        _kill(pid)


async def _card(e, processes, run="run-i"):
    card = ev.LeftRunning(id="card1", run=run, processes=processes)
    await e._persist("s1", [card], start_args={}, streams={"draft": {}, "reasoning": {}})


async def test_stop_ends_them_and_the_card_remembers_the_answer():
    pid = _spawn({leftovers.MARK: "run-i"})
    try:
        e = Engine.__new__(Engine)
        e.db = await _db()
        sent: list = []
        e.broadcast = sent.append
        await _card(e, [{"pid": pid, "name": "python"}])
        res = await e.stop_left_running("s1", "card1", "stop")
        assert res["state"] == "stopped" and res["result"]["stopped"] == [pid]
        assert json.loads((await e.db.get_message("card1"))["content"])["state"] == "stopped"
        assert sent[-1]["type"] == "left_running_update" and sent[-1]["state"] == "stopped"
        # answered once: a second click changes nothing
        assert (await e.stop_left_running("s1", "card1", "keep"))["state"] == "stopped"
    finally:
        _kill(pid)


async def test_keep_leaves_them_running():
    pid = _spawn({leftovers.MARK: "run-i"})
    try:
        e = Engine.__new__(Engine)
        e.db = await _db()
        e.broadcast = lambda data: None
        await _card(e, [{"pid": pid, "name": "python"}])
        assert (await e.stop_left_running("s1", "card1", "keep"))["state"] == "kept"
        assert leftovers._alive(pid)
    finally:
        _kill(pid)


async def test_a_card_from_another_session_is_not_answered():
    e = Engine.__new__(Engine)
    e.db = await _db()
    e.broadcast = lambda data: None
    await _card(e, [{"pid": 1, "name": "launchd"}])
    assert (await e.stop_left_running("s2", "card1", "stop"))["ok"] is False


# ---- end to end: a real run, a real shell, a program that detaches ------------------------------

async def test_a_run_that_leaves_a_detached_program_running_asks_about_it(tmp_path):
    from glyph.agent.llm import AssistantTurn, ToolCall
    from glyph.tools.base import ToolRegistry
    from tests.backend.test_parallel_delegates import _SeqLLM
    from tests.backend.test_parallel_final_fixes import _engine

    marker = tmp_path / "pid.txt"
    cmd = DETACH.replace("print(os.getpid(), flush=True)\n",
                         f"open({str(marker)!r}, 'w').write(str(os.getpid()))\n")
    llm = _SeqLLM([AssistantTurn(content="", tool_calls=[ToolCall("c1", "shell",
                                                                  json.dumps({"command": cmd}))])])

    def setup(eng):
        def _factory(store, disabled):
            sh = ShellTool()
            sh.cwd = str(tmp_path)
            return ToolRegistry([sh])
        eng.registry_factory = _factory
    pid = None
    try:
        d, events, _ = await _engine(llm, tmp_path, tools=("shell",), setup=setup)
        pid = int(marker.read_text())
        cards = [m for m in await d.get_messages("s1") if m["role"] == "left_running"]
        assert len(cards) == 1, [m["role"] for m in await d.get_messages("s1")]
        assert [p["pid"] for p in json.loads(cards[0]["content"])["processes"]] == [pid]
    finally:
        if pid is None and marker.exists():
            pid = int(marker.read_text())
        if pid:
            _kill(pid)
