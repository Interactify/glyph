"""The `investigate` run kind: it reads, browses the app it was started on, runs the repository's own
test/lint/typecheck, and hands in a report — and nothing else. Enforced in code, not in the task text
(memory review-is-report-only: "READ-ONLY" in a directive held nothing)."""
from __future__ import annotations

import json

import pytest

from glyph.agent.engine import _run_kind_blocked_tools, pushes_when_asking
from glyph.agent.investigate import wire_investigate
from glyph.tools.base import ToolRegistry
from glyph.tools.browser import BrowserTool
from glyph.tools.repo_check import RepoCheckArgs, RepoCheckTool, allowed_check
from glyph.tools.report_investigation import ReportArgs, ReportInvestigationTool


def test_investigate_blocks_writers_and_keeps_readers():
    blocked = _run_kind_blocked_tools({"kind": "investigate"})
    assert {"github", "preview", "task_write", "remember", "delegate", "computer"} <= blocked
    assert not ({"browser", "files", "code_search", "shell", "python"} & blocked)   # full access, 30/11


def test_the_hunt_on_a_shared_beta_still_has_no_shell():
    assert {"shell", "python"} <= _run_kind_blocked_tools({"kind": "hunt"})


def test_investigate_is_report_only():
    assert pushes_when_asking(plan_mode=False, plan_task=False, kind="investigate") is False


def _pkg(tmp_path, scripts):
    (tmp_path / "package.json").write_text(json.dumps({"scripts": scripts}))
    return tmp_path


def test_repo_check_offers_only_test_lint_typecheck(tmp_path):
    root = _pkg(tmp_path, {"test": "vitest", "lint": "eslint .", "build": "vite build",
                           "deploy": "./deploy.sh", "typecheck": "tsc --noEmit"})
    names = {c["name"] for c in RepoCheckTool(root=str(root)).available()}
    assert names == {"npm test", "npm lint", "npm typecheck"}


def test_repo_check_never_runs_a_docker_exec():
    assert allowed_check({"name": "artisan test", "cmd": "docker compose exec app php artisan test"}) is False
    assert allowed_check({"name": "artisan test", "cmd": "docker-compose exec app php artisan test"}) is False
    assert allowed_check({"name": "artisan test", "cmd": "php artisan test"}) is True
    assert allowed_check({"name": "npm build", "cmd": "npm run build"}) is False


async def test_repo_check_refuses_an_unknown_name(tmp_path):
    root = _pkg(tmp_path, {"test": "vitest"})
    res = await RepoCheckTool(root=str(root)).run(RepoCheckArgs(name="npm run deploy"))
    assert res["ok"] is False and "npm test" in res["error"]


async def test_repo_check_runs_the_chosen_command_in_the_copy(tmp_path):
    root = _pkg(tmp_path, {"test": "node -e \"console.log('hello from the suite')\""})
    res = await RepoCheckTool(root=str(root)).run(RepoCheckArgs(name="npm test"))
    assert res["ok"] is True and res["exit_code"] == 0 and "hello from the suite" in res["output"]


async def test_report_tool_rejects_a_finding_without_evidence_and_accepts_a_good_one():
    tool = ReportInvestigationTool()
    with pytest.raises(Exception):
        ReportArgs(summary="s", reproduced=True, findings=[{"claim": "x"}])
    good = ReportArgs(summary="It crashes on save.", reproduced=True, findings=[
        {"claim": "Saving throws", "evidence": [{"kind": "command", "quote": "TypeError: x"}]}])
    out = await tool.run(good)
    assert out["ok"] is True and out["report"]["summary"] == "It crashes on save."


def test_the_tools_exist_only_in_an_investigate_run(tmp_path):
    def registry():
        return ToolRegistry([BrowserTool()])

    reg = registry()
    wire_investigate(reg, {"kind": "investigate"}, str(tmp_path), {"http://127.0.0.1:5173"})
    assert reg.get("repo_check") is not None and reg.get("report_investigation") is not None
    assert reg.get("browser").allowed_origins == {"http://127.0.0.1:5173"}
    assert reg.get("browser").read_only is True

    plain = registry()
    wire_investigate(plain, {"kind": ""}, str(tmp_path), set())
    assert plain.get("repo_check") is None and plain.get("report_investigation") is None
    assert plain.get("browser").allowed_origins is None


def test_no_app_means_a_browser_that_opens_nothing(tmp_path):
    reg = ToolRegistry([BrowserTool()])
    wire_investigate(reg, {"kind": "investigate"}, str(tmp_path), set())
    assert reg.get("browser").allowed_origins == set()


def test_subproject_checks_are_offered(tmp_path):
    """I8: a monorepo's frontend/ checks are named 'npm test (frontend)'."""
    assert allowed_check({"name": "npm test (frontend)", "cmd": "cd frontend && npm test"}) is True
    assert allowed_check({"name": "npm build (frontend)", "cmd": "cd frontend && npm run build"}) is False


def test_pinned_mcp_tools_are_removed(tmp_path):
    """I6: a pinned MCP adapter (`server__tool`) is one find_tool away in any run — not in this one."""
    from glyph.tools.base import Tool

    class Pinned(Tool):
        name = "github__create_issue"
        description = "x"
        args_model = RepoCheckArgs

        async def run(self, args):
            return {}
    reg = ToolRegistry([BrowserTool(), Pinned()])
    wire_investigate(reg, {"kind": "investigate"}, str(tmp_path), set())
    assert reg.get("github__create_issue") is None


async def test_the_report_tool_returns_the_report_it_accepted():
    good = ReportArgs(summary="s", reproduced=True, findings=[
        {"claim": "c", "evidence": [{"kind": "command", "quote": "TypeError: x"}]}])
    out = await ReportInvestigationTool().run(good)
    assert out["ok"] is True and out["report"]["findings"][0]["claim"] == "c"
