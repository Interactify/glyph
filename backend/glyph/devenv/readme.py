"""Verify the repo's own dev instructions; write one only where nothing documents this yet.

The rule this exists to honour: do not invent something new when someone has already thought about
it. If a README explains how to run the project, Glyph checks it against what actually happened and
proposes a correction — it does not write a competing version."""
from __future__ import annotations

import re

_HEADINGS = ("development", "getting started", "running locally", "run locally", "setup",
             "local development", "quick start")
_MARKER = "<!-- glyph:dev-env -->"


def find_dev_section(readme: str) -> str:
    """The existing section that explains how to run this, or "" when there is none."""
    lines = (readme or "").splitlines()
    for i, line in enumerate(lines):
        m = re.match(r"^#{1,6}\s+(.*)$", line.strip())
        if m and m.group(1).strip().lower() in _HEADINGS:
            body = []
            for nxt in lines[i + 1:]:
                if re.match(r"^#{1,6}\s+", nxt.strip()):
                    break
                body.append(nxt)
            return "\n".join([line, *body]).strip()
    return ""


def render_section(services: list[dict], project_name: str) -> str:
    """Only the services that actually came up. A step that timed out is not instructions."""
    ran = [s for s in services if s.get("state") == "ready"]
    lines = [_MARKER, "## Development", "",
             f"To run {project_name} locally, in this order:", ""]
    for i, s in enumerate(ran, 1):
        lines.append(f"{i}. `{s['start']}`" + (f" — ready when {s['reason']}" if s.get("reason") else ""))
    lines.append("")
    return "\n".join(lines)


def readme_action(readme: str, services: list[dict], project_name: str) -> dict:
    if not any(s.get("state") == "ready" for s in services):
        return {"action": "none", "text": "",
                "why": "nothing came up — no service reached the ready state, so there is nothing to document"}
    existing = find_dev_section(readme)
    text = render_section(services, project_name)
    if not existing:
        return {"action": "write", "text": text, "why": "nothing in the README explains how to run this"}
    missing = [s["start"] for s in services
               if s.get("state") == "ready" and s["start"] not in existing]
    if not missing:
        return {"action": "none", "text": "", "why": "the existing instructions match what ran"}
    return {"action": "propose", "text": text,
            "why": f"the README says:\n\n{existing}\n\nbut these did not appear in it: "
                   + ", ".join(f"`{m}`" for m in missing)}
