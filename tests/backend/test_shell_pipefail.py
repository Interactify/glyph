"""A pipe into `tail` must not turn a failed command into a success (Waine, 26/9: `make … | tail -8`
reported exit 0 for a build that did not compile, and the agent restarted yesterday's binary)."""
from __future__ import annotations

import pytest

from glyph.tools.shell import ShellArgs, ShellTool, _pipes_into_drain


def _sh(tmp_path) -> ShellTool:
    sh = ShellTool()
    sh.cwd = str(tmp_path)
    return sh


@pytest.mark.parametrize("command", [
    "false | tail -5",
    "sh -c 'echo boom >&2; exit 3' 2>&1 | tail -8",
    "false | tee out.log",
    "false | sort | wc -l",
])
async def test_a_failure_before_the_pipe_is_reported(tmp_path, command):
    res = await _sh(tmp_path).run(ShellArgs(command=command))
    assert res["ok"] is False and res["exit_code"] != 0, res
    assert "pipefail" in res["note"]


async def test_the_failing_exit_code_is_the_commands_own(tmp_path):
    res = await _sh(tmp_path).run(ShellArgs(command="sh -c 'exit 3' | tail -1"))
    assert res["exit_code"] == 3


@pytest.mark.parametrize("command", [
    "echo hi | tail -1",
    "yes | head -1",                    # head stops early: SIGPIPE upstream must stay a success
    "printf 'b\\na\\n' | sort | tail -1",
])
async def test_healthy_pipelines_still_succeed(tmp_path, command):
    res = await _sh(tmp_path).run(ShellArgs(command=command))
    assert res["ok"] is True and res["exit_code"] == 0, res
    assert "note" not in res


def test_only_a_pipe_into_a_draining_filter_is_detected():
    assert _pipes_into_drain("swift build 2>&1 | tail -5")
    assert _pipes_into_drain("make all | /usr/bin/tee build.log")
    assert not _pipes_into_drain("yes | head -1")
    assert not _pipes_into_drain("a || tail -1")
    assert not _pipes_into_drain("echo '| tail'")
    assert not _pipes_into_drain("grep x file")
