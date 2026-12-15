"""Playbooks — named text modes the orchestrator can hand a delegated subtask.

A playbook is a short instruction block prepended to a sub-agent's system prompt
so the delegated work follows a consistent, well-shaped approach. The orchestrator
picks one via delegate(tasks=[...], playbook="..."); omitting it runs the sub-agent plain.

These replace the old per-employee personas: instead of standing roles, the
orchestrator selects a *mode* per subtask.
"""
from __future__ import annotations

from glyph.agent.report import REPORT_INSTRUCTION

PLAYBOOKS: dict[str, str] = {
    "implement": (
        "You are in IMPLEMENT mode. Write the necessary code, stick to the project's "
        "existing patterns and style, and keep the change as small as possible. Run "
        "lint/build/tests where it makes sense, and report precisely what you changed "
        "(files + why) and how you verified it.\n\n" + REPORT_INSTRUCTION
    ),
    "research": (
        "You are in RESEARCH mode. Investigate thoroughly — use web search and "
        "cross-check sources — and return a concise, concrete summary with "
        "the key findings and links. Copy URLs VERBATIM from the search results; never "
        "invent links, and always navigate before reading a page. Don't guess; clearly flag "
        "anything that is uncertain."
    ),
    "review": (
        "You are in REVIEW mode. Critically examine the work for bugs, edge cases, and "
        "deviations from the project's patterns. Verify claims against the actual "
        "code/output rather than taking them at face value. Read versions and runtimes from what "
        "actually runs the code — find its Dockerfiles, docker-compose and CI files wherever they "
        "are in the repository — not only from the manifest, and say where the two disagree: that "
        "disagreement is itself a finding. Return a clear list: what is "
        "fine, and what needs fixing (with file:line where possible). You report; you do not "
        "change the project: no edits, no installs or upgrades that rewrite its manifests or lock "
        "files, no git command that moves it. An experiment that needs a change runs in a copy "
        "outside the repository."
    ),
    "design": (
        "You are in DESIGN mode. Focus on UX/UI: layout, flow, accessibility, and "
        "consistency with the existing style. Propose concrete, reasoned choices, and "
        "show them where possible."
    ),
}


def playbook_text(name: str | None) -> str:
    """Return the instruction block for a playbook name, or '' if unknown/None."""
    if not name:
        return ""
    return PLAYBOOKS.get(name.strip().lower(), "")


def playbook_names() -> list[str]:
    return list(PLAYBOOKS.keys())


#: The tools a playbook's sub-agent starts with, on top of the sub-agent core (files, shell,
#: find_tool). Each playbook's own text sends it to these — research to the web, review to the
#: code and the running app — so they are shown from its first turn instead of being asked for.
PLAYBOOK_TOOLS: dict[str, tuple[str, ...]] = {
    "research": ("search", "browser"),
    "review": ("preview", "code_search"),
    "implement": ("code_search", "python"),
    "design": ("preview",),
}


def playbook_tools(name: str | None) -> tuple[str, ...]:
    """The starting tools for a playbook name, or () if unknown/None."""
    if not name:
        return ()
    return PLAYBOOK_TOOLS.get(name.strip().lower(), ())


#: The playbooks whose sub-agent only READS — and is made to: the engine builds its registry from
#: `engine.READ_ONLY_SUB_AGENT_TOOLS` alone, with `files` read-only and the browser unable to save a
#: download into the project. Only these may run beside each other in one turn (loop.py), because
#: nothing they do can collide in the working tree. `review` is deliberately NOT here: a reviewer
#: runs the test suite, which needs the shell — it is report-only instead (REPORT_ONLY_PLAYBOOKS). `implement` and
#: `design` write; a plain sub-agent (no playbook) has the whole sub-agent toolset.
READ_ONLY_PLAYBOOKS: frozenset[str] = frozenset({"research"})


#: The playbooks whose sub-agent WRITES and may do so beside others in one turn — each on its own
#: branch in its own git worktree, landed on the checkout in the order asked (loop.py,
#: engine.runner, worktrees.py). `review` is not here: asked for beside an implement, it expects to
#: see that work, so it keeps the whole turn sequential. Neither is a plain sub-agent.
BRANCHING_PLAYBOOKS: frozenset[str] = frozenset({"implement", "design"})


#: The playbooks whose sub-agent REPORTS and must not change the project, but keeps the shell —
#: a reviewer runs the test suite, builds, audits. `files` refuses its writes; its shell and python
#: are watched against git (agent/checkout_watch.py): a command that changed the checkout is told
#: so at once, and its report names it. "READ-ONLY" in a task's text held nothing (2026-10-11).
REPORT_ONLY_PLAYBOOKS: frozenset[str] = frozenset({"review"})


def is_report_only_playbook(name: str | None) -> bool:
    """Whether a playbook name is one of REPORT_ONLY_PLAYBOOKS (case and spaces ignored)."""
    return bool(name) and name.strip().lower() in REPORT_ONLY_PLAYBOOKS


def is_read_only_playbook(name: str | None) -> bool:
    """Whether a playbook name is one of READ_ONLY_PLAYBOOKS (case and spaces ignored)."""
    return bool(name) and name.strip().lower() in READ_ONLY_PLAYBOOKS
