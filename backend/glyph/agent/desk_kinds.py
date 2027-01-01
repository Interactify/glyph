"""What the issue desk's run kinds get on top of their registry (engine._run calls these after the
browser's base_dir is set). Registered HERE, per kind, and nowhere else — the same reasoning as
agent/investigate.py: `build_registry` has no deny set for an ordinary chat, so a tool added there
could never be kept out of chat.

Every desk kind takes issue text written by people with write access and runs unattended, so: no
pinned MCP tool (a GitHub server would post and merge around the desk's own gates), `repo_check` for
the repository's own checks beside the shell (engine.INVESTIGATE_BLOCKED), and a browser confined to
the origins the desk gave the run."""
from __future__ import annotations

import os

from glyph.tools.repo_check import RepoCheckTool

FIX_KIND = "fix"
TEST_KIND = "test_pr"
SETUP_KIND = "setup"


async def _deny(_path: str, _action: str) -> bool:
    return False


def fix_may_not_write(rel: str) -> str | None:
    """`.git/` — a hook, `core.fsmonitor` or a rewritten origin would make Glyph's own git run the
    Worker's commands or send its token elsewhere; a check definition — it decides what `repo_check`
    and the app start run, which would make the Worker the one choosing the command."""
    from glyph.github.desk_policy import categories
    parts = rel.replace("\\", "/").split("/")
    if ".git" in parts:
        return "That is Glyph's git data for this copy, not part of the repository — a fix never changes it."
    if "check-definition" in categories([rel]):
        return ("This file decides what the repository's checks run, so a fix may not change it. Say in "
                "your report what should change and why; a person decides.")
    return None


def _common(registry, work_dir: str, origins: set[str]) -> None:
    for name in [n for n in list(getattr(registry, "_tools", {})) if "__" in n]:
        registry._tools.pop(name, None)
    registry.register(RepoCheckTool(root=work_dir))
    browser = registry.get("browser")
    if browser is not None:
        browser.allowed_origins = set(origins or ())
        browser.read_only = True
    # A desk run works in its own copy and sees beta through the browser. It never logs into a
    # server: 30/11 a Tester ssh'd to beta and ran mysql as root to look for a login.
    shell = registry.get("shell")
    if shell is not None:
        shell.no_remote = True


#: Every kind the issue desk starts unattended.
DESK_KINDS = ("investigate", FIX_KIND, TEST_KIND, "hunt", SETUP_KIND)


def own_copy_only(registry, session, work_dir: str, person_roots: list[str]) -> None:
    """A desk run sees its own copy and the app the desk gave it — nothing of the person's. Called by the
    engine AFTER every other wiring, since the engine re-points `part_roots` at the project's folders.

    30/11, a Tester of #1: its shell read the person's checkout of the same repository (on beta, without
    the fix) and reported "none of the fix is in the tree"; then `preview` opened the project's app
    address — the website, another part entirely — and judged a screenshot of it."""
    if (session or {}).get("kind") not in DESK_KINDS:
        return
    for name in ("preview", "whole_system"):        # the project's own app, not the one the desk started
        registry._tools.pop(name, None)
    files = registry.get("files")
    if files is not None:
        files.part_roots = []
        files.read_roots = []
    search = registry.get("code_search")
    if search is not None:
        search.part_roots = []
    shell = registry.get("shell")
    if shell is not None:
        own = os.path.realpath(work_dir) if work_dir else ""
        shell.closed_roots = [r for r in person_roots
                              if r and os.path.realpath(r) != own
                              and not own.startswith(os.path.realpath(r) + os.sep)]
        from glyph.github.desk_recipe import env_at
        shell.env = {**(shell.env or {}), **env_at(work_dir)}      # the repository's own programs first
    report = registry.get("report_setup")
    if report is not None:
        report.person_roots = list(person_roots)


def wire_setup(registry, session, work_dir: str) -> None:
    """The run that finds out how the repository is set up (github/desk_setup.py): a shell in its own
    copy that refuses what would change the machine, and its files read-only — what the setup needs is
    made by the recipe's commands, or a fresh copy would not have it."""
    if (session or {}).get("kind") != SETUP_KIND:
        return
    from glyph.github.desk_recipe import refused, tools_env
    from glyph.tools.report_setup import ReportSetupTool
    _common(registry, work_dir, set())
    registry._tools.pop("repo_check", None)          # nothing is set up yet: it uses the shell
    registry.register(ReportSetupTool(root=work_dir))
    shell = registry.get("shell")
    if shell is not None:
        shell.env = {**(shell.env or {}), **tools_env(), "PIP_REQUIRE_VIRTUALENV": "1"}
        shell.refuse = lambda command, folder: refused(command, work_dir, folder)


def wire_fix(registry, session, work_dir: str, origins: set[str]) -> None:
    """A fix run writes files in its own copy — and only there. Sibling parts are not 'inside', and a
    write outside is refused outright: the unattended gate would otherwise answer the approver."""
    if (session or {}).get("kind") != FIX_KIND:
        return
    from glyph.tools.report_fix import ReportFixTool
    _common(registry, work_dir, origins)
    registry.register(ReportFixTool())
    files = registry.get("files")
    if files is not None:
        files.base_dir = work_dir
        files.part_roots = []
        files.approver = _deny
        files.confined_to = work_dir
        files.refuse_path = fix_may_not_write


def wire_test(registry, session, work_dir: str, origins: set[str], accounts: list | None = None) -> None:
    """The Tester: report-only (its `files` are made read-only by the engine), the browser confined to
    the app it tests — local, or beta — and signed in as Glyph's own account when it is given one."""
    if (session or {}).get("kind") != TEST_KIND:
        return
    from glyph.tools.report_test import ReportTestTool
    _common(registry, work_dir, origins)
    registry.register(ReportTestTool())
    browser = registry.get("browser")
    if browser is not None and accounts:
        browser.accounts = list(accounts)
        browser.auto_account = accounts[0].name          # the run starts signed in


def wire_accounts(registry, session) -> None:
    """The attended session that creates Glyph's beta accounts: an ordinary chat (shell and approval
    gate as always — the person watches) plus `report_accounts`."""
    if (session or {}).get("kind") != "beta_accounts":
        return
    from glyph.tools.report_accounts import ReportAccountsTool
    registry.register(ReportAccountsTool())


def wire_hunt(registry, session, work_dir: str, origins: set[str], accounts: list | None = None) -> None:
    """Glyph's own bug hunt on beta: report-only, the browser confined to beta and signed in as
    Glyph's ORDINARY user only — any other account given is dropped here, in code."""
    if (session or {}).get("kind") != "hunt":
        return
    from glyph.tools.report_hunt import ReportHuntTool
    _common(registry, work_dir, origins)
    registry.register(ReportHuntTool())
    browser = registry.get("browser")
    if browser is not None:
        browser.accounts = [a for a in (accounts or []) if getattr(a, "name", "") == "glyph-user"]
        browser.auto_account = "glyph-user" if browser.accounts else None
