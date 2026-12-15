"""What a kind='investigate' run gets on top of its read-only registry (engine._run calls this).

Registered HERE, per kind, and nowhere else: `build_registry` has no deny set for an ordinary chat, so
a tool added there could never be kept out of chat (the same reasoning as save_orientation). The
browser is confined to the origins of the app the desk started from its copy; with no app, an empty
set — it opens nothing, and the directive says why."""
from __future__ import annotations

from glyph.tools.repo_check import RepoCheckTool
from glyph.tools.report_investigation import ReportInvestigationTool

INVESTIGATE_KIND = "investigate"


def wire_investigate(registry, session, work_dir: str, origins: set[str], accounts: list | None = None) -> None:
    if (session or {}).get("kind") != INVESTIGATE_KIND:
        return
    # A pinned MCP tool (`server__tool`) is one find_tool away in any run; this run takes issue text,
    # so none of them — a GitHub or filesystem server would undo every other limit here.
    for name in [n for n in list(getattr(registry, "_tools", {})) if "__" in n]:
        registry._tools.pop(name, None)
    registry.register(RepoCheckTool(root=work_dir))
    registry.register(ReportInvestigationTool())
    browser = registry.get("browser")
    if browser is not None:
        browser.allowed_origins = set(origins or ())
        browser.read_only = True
        if accounts:                       # Glyph's own beta user (IssueDesk._investigation_app)
            browser.accounts = list(accounts)
            browser.auto_account = accounts[0].name      # the run starts signed in
    shell = registry.get("shell")
    if shell is not None:
        shell.no_remote = True
