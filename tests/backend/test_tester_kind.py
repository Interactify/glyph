"""The Tester's run kind, `test_pr`: it reads, uses the app (local or beta) in a confined browser —
signed in as Glyph's own account when it has one — runs the repository's checks, and hands in
`report_test`. It never edits: enforced in code (a verifier once fixed the work and approved its own fix)."""
from __future__ import annotations

from glyph.agent.desk_kinds import wire_test
from glyph.agent.engine import _run_kind_blocked_tools, pushes_when_asking
from glyph.knowledge.surfaces import Account
from glyph.tools.base import ToolRegistry
from glyph.tools.browser import BrowserTool
import pytest

from glyph.tools.report_test import ReportTestArgs, ReportTestTool


def test_test_pr_is_read_only_and_report_only():
    blocked = _run_kind_blocked_tools({"kind": "test_pr"})
    assert {"github", "preview", "remember"} <= blocked
    assert not ({"browser", "files", "shell", "python"} & blocked)
    assert pushes_when_asking(plan_mode=False, plan_task=False, kind="test_pr") is False


def test_wire_test_sets_accounts_and_origins(tmp_path):
    reg = ToolRegistry([BrowserTool()])
    acc = Account(name="glyph-user", username="u", password="p", sign_in_url="https://beta.x/login")
    wire_test(reg, {"kind": "test_pr"}, str(tmp_path), {"https://beta.x"}, accounts=[acc])
    b = reg.get("browser")
    assert b.allowed_origins == {"https://beta.x"} and b.read_only is True
    assert [a.name for a in b.accounts] == ["glyph-user"]
    assert reg.get("report_test") is not None and reg.get("repo_check") is not None


def test_wire_test_ignores_other_kinds(tmp_path):
    reg = ToolRegistry([BrowserTool()])
    wire_test(reg, {"kind": "fix"}, str(tmp_path), set())
    assert reg.get("report_test") is None


async def test_report_test_shape():
    args = ReportTestArgs(passed=True, summary="works", findings=[
        {"claim": "Saving works", "kind": "works", "evidence": [{"kind": "browser_text", "quote": "Saved successfully"}]}])
    report = (await ReportTestTool().run(args))["report"]
    assert report["passed"] is True and report["findings"][0]["kind"] == "works"
    with pytest.raises(ValueError):                # what a finding means for the fix is never left out
        ReportTestArgs(passed=False, summary="s", findings=[
            {"claim": "c", "evidence": [{"kind": "browser_text", "quote": "q"}]}])
