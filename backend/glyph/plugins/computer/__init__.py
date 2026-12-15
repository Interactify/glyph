"""Computer use, as one plugin package (glyph/plugins/packages.py): Glyph sees and operates a native
app on the person's own Mac through Cua Driver (MIT), in the background, and only the apps the
person approves for the conversation.

The package holds the declaration, its evidence (`evidence.py`), the driver's location and the
real-driver fence (`driver.py`). The driver is reached through a connection of this package's own,
never through the host's MCP manager, and the generic MCP gateway refuses it
(docs/superpowers/plans/2026-09-25-computer-use.md, decision D1).
"""
from __future__ import annotations

from glyph.plugins.contract import Plugin, RunFacts


def _browser_note(f: RunFacts) -> list[tuple[str, str]]:
    """Once the person has let Glyph open their browser, every later message is about that browser
    without naming it (22/10: "go to dev.oldboys.pw" went to the headless `browser` tool and curl,
    turn after turn). Said every run, from the conversation's own record — not remembered by the
    model."""
    b = f.browser_in_use
    if not b:
        return []
    return [("computer_browser",
             f"In this conversation the person had you work in their own browser, {b}, through the "
             f"`computer` tool. Web pages here are opened and used in {b}: "
             f"computer(action='open', app='{b}', url='<address>'), then look, click and type. Do "
             f"not use the `browser` tool, curl or other fetches for them instead — unless the "
             f"person asks for that.")]

PLUGIN = Plugin(
    name="computer",
    purpose="See and operate a native app on the person's own Mac through Cua Driver, in the "
            "background — only apps the person approves for this conversation.",
    avoid_when="Nothing in the message or the project points at a native Mac app; the schema "
               "would ride in every turn.",
    needs=(
        # `computer_ready` is driver.installed(), which covers macOS 14+ too.
        ("Cua Driver is not installed (Settings → Computer use)", lambda f: f.computer_ready),
        ("the computer tool is switched off for this project", lambda f: "computer" not in f.disabled_tools),
        ("not available in this run (a sub-agent, an unattended run, or a session kind that may not act)",
         lambda f: "computer" in f.registered),
        ("neither the message nor the project points at a native Mac app",
         lambda f: f.asks_computer or f.native_mac_app or bool(f.browser_in_use)),
    ),
    tools=lambda reg, f: ["computer"],
    contributors=_browser_note,
    slot="after_workdir",
    on_request=("computer",),
    top_level_only=True,
)
