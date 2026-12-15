"""Commands run in bash, not /bin/sh.

Found live (session 4009c88d, 2026-10-11): six times in one review the models wrote
`diff <(…) <(…)` and got "syntax error near unexpected token `('" — process substitution is bash,
and every runner here went through `create_subprocess_shell`, which is /bin/sh. On macOS that is
bash 3.2 in POSIX mode (no process substitution); on Linux it is dash (no arrays, no `[[`, no
`<(…)` either). Models write bash. So does a person typing into a terminal.

A check runs through `run_shell_captured`, and a check is a command the model first tried in the
shell: if the two ran different shells, a command proven in one could fail as a check in the other.
"""
import asyncio
import os
import shutil

import pytest

BASH_ONLY = "diff <(printf 'a\\n') <(printf 'a\\n') && [[ 1 == 1 ]] && echo same"

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="no bash on this machine")


async def test_the_shell_tool_runs_bash():
    from glyph.tools.shell import ShellArgs, ShellTool
    res = await ShellTool().run(ShellArgs(command=BASH_ONLY))
    assert res["ok"], res
    assert res["stdout"].strip() == "same"


async def test_a_check_runs_in_the_same_shell():
    from glyph.tools.captured import run_shell_captured
    code, out = await run_shell_captured(BASH_ONLY)
    assert code == 0, out
    assert out.strip() == "same"


async def test_a_background_process_runs_bash(tmp_path, monkeypatch):
    from glyph.agent.processes import ProcessManager
    from glyph.persistence.db import Database
    monkeypatch.setattr("glyph.config.GLYPH_HOME", str(tmp_path))
    d = await Database.connect(":memory:")
    pm = ProcessManager(d, lambda e: None)
    rec = await pm.start(BASH_ONLY, str(tmp_path), "proj", "sess")
    for _ in range(100):
        if not (await d.list_processes())["running"]:
            break
        await asyncio.sleep(0.05)
    with open(rec["log_path"]) as f:
        assert f.read().strip() == "same"
    await d.close()


def test_without_bash_it_falls_back_to_sh(monkeypatch):
    from glyph import procgroup
    monkeypatch.setattr(procgroup, "_BASH_PATHS", ())
    monkeypatch.setattr(procgroup.shutil, "which", lambda name: None)
    procgroup._SHELL.clear()
    try:
        assert procgroup.command_shell() is None      # None = the platform's /bin/sh
    finally:
        procgroup._SHELL.clear()


def test_bash_is_found_once():
    from glyph import procgroup
    procgroup._SHELL.clear()
    first = procgroup.command_shell()
    assert first and os.path.basename(first) == "bash"
    assert procgroup.command_shell() is first
