"""The `fix` run kind: the Worker edits files inside its own copy and nowhere else, runs only the
repository's own checks, and ends with `report_fix`. No shell, no git, no GitHub — code commits,
proves and merges (docs/superpowers/specs/2026-11-28-issue-desk-fix-deploy-hunt-design.md §4)."""
from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from glyph.agent.desk_kinds import wire_fix
from glyph.agent.engine import _run_kind_blocked_tools, pushes_when_asking
from glyph.builtin.tools import FilesTool
from glyph.tools.base import Tool, ToolRegistry
from glyph.tools.browser import BrowserTool
from glyph.tools.repo_check import RepoCheckArgs
from glyph.tools.report_fix import ReportFixArgs, ReportFixTool


def test_fix_has_the_shell_but_never_github():
    """30/11: the desk has full access to fix bugs; code still posts, commits and merges."""
    blocked = _run_kind_blocked_tools({"kind": "fix"})
    assert {"github", "delegate", "preview", "remember", "whole_system", "computer"} <= blocked
    assert not ({"files", "browser", "shell", "python"} & blocked)


def test_fix_never_stops_to_ask():
    assert pushes_when_asking(plan_mode=False, plan_task=False, kind="fix") is False


async def test_wire_fix_confines_files(tmp_path):
    files = FilesTool()
    files.base_dir = str(tmp_path)
    files.part_roots = ["/somewhere/else"]
    reg = ToolRegistry([files, BrowserTool()])
    wire_fix(reg, {"kind": "fix"}, str(tmp_path), {"http://127.0.0.1:5173"})
    assert reg.get("files").part_roots == []
    assert await reg.get("files").refuse_write(Path("/etc/glyph-test-x"))
    # The engine assigns its own approver and part roots AFTER this wiring (its approval-gate pass);
    # neither may undo the confinement.
    async def yes(_p, _a):
        return True
    reg.get("files").approver = yes
    reg.get("files").part_roots = ["/etc"]
    assert await reg.get("files").refuse_write(Path("/etc/glyph-test-x"))
    assert await reg.get("files").refuse_write(tmp_path / "a.txt") is None
    assert reg.get("browser").allowed_origins == {"http://127.0.0.1:5173"}
    assert reg.get("browser").read_only is True


def test_wire_fix_drops_mcp_and_adds_tools(tmp_path):
    class Pinned(Tool):
        name = "srv__tool"
        description = "x"
        args_model = RepoCheckArgs

        async def run(self, args):
            return {}
    reg = ToolRegistry([FilesTool(), Pinned()])
    wire_fix(reg, {"kind": "fix"}, str(tmp_path), set())
    assert reg.get("srv__tool") is None
    assert reg.get("repo_check") is not None and reg.get("report_fix") is not None


def test_wire_fix_ignores_other_kinds(tmp_path):
    files = FilesTool()
    files.part_roots = ["/x"]
    reg = ToolRegistry([files])
    wire_fix(reg, {"kind": "chat"}, str(tmp_path), set())
    assert reg.get("report_fix") is None and reg.get("files").part_roots == ["/x"]


async def test_report_fix_shape():
    ok = ReportFixArgs(summary="s", outcome="no_change", reason="works as designed")
    assert (await ReportFixTool().run(ok))["report"]["outcome"] == "no_change"
    with pytest.raises(ValidationError):
        ReportFixArgs(summary="s", outcome="maybe")


async def test_fix_cannot_write_git_or_check_definitions(tmp_path):
    """C4/I3: `.git/` would let the Worker run commands through Glyph's own git and redirect its token;
    a check definition would change what `repo_check` and the app start run."""
    files = FilesTool()
    reg = ToolRegistry([files])
    wire_fix(reg, {"kind": "fix"}, str(tmp_path), set())
    f = reg.get("files")
    for bad in (".git/config", ".git/hooks/pre-commit", "package.json", "sub/phpunit.xml", "tsconfig.json"):
        assert await f.refuse_write(tmp_path / bad), bad
    assert await f.refuse_write(tmp_path / "src" / "a.js") is None
