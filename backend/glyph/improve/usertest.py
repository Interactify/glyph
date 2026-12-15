"""Test the product like a real user — the interactive half of Glyph's product senses. A
`kind="usertest"` session drives the off-screen browser through the key flows (the ones serving the
goal/charter — signup, contact, checkout, the primary CTA), actually clicking + typing, and reports
what breaks or confuses. Its final message carries the findings as a delimited JSON block; this parses
them into `health` proposals (audit_kind='flow', so a static re-audit never clobbers them).

What a user test reports is a MODEL's account of a walk through the product — an opinion, not a
measurement — so it is labelled `found_by="model"` (`made_by`: a model's walk) and, like every model
finding, reaches the list only through the second check and the attention cap (phase 6, I1).

Pure `extract_findings` + `findings_to_proposals` so they're testable without a session."""
from __future__ import annotations

import hashlib
import json
import re

from glyph.knowledge.improve import Proposal

FINDINGS_START = "===FINDINGS==="
FINDINGS_END = "===END FINDINGS==="

_BETWEEN = re.compile(re.escape(FINDINGS_START) + r"\s*(.*?)\s*" + re.escape(FINDINGS_END), re.DOTALL)
_SEV = {"high", "med", "medium", "low"}


def usertest_instructions() -> str:
    return (
        "\n\nActually DRIVE the site with `browser` — navigate, click, type, submit — don't just "
        "look at it. Opening a page and reading it is NOT a test.\n"
        "COVER THE WHOLE SITE, not a sample:\n"
        "  1. First build the list of pages: read the nav and footer links, and try /sitemap.xml. "
        "Write the list down before you start so you can work through it.\n"
        "  2. Visit EVERY page on that list, including the legal/policy pages, and follow links you "
        "find on the way that you had not listed.\n"
        "  3. On each page, exercise every interactive component you can see — click the buttons and "
        "links, fill in and SUBMIT the forms (use realistic test data), open the menus, toggles, "
        "accordions, tabs, cookie banners and modals. A page where you clicked nothing has not been "
        "tested, and you must say so rather than pass over it.\n"
        "  4. Try what a real user does by accident too: submit an empty form, enter an invalid email, "
        "and open a URL that does not exist.\n"
        "Confirm each flow works end to end — especially the ones serving the goal (the primary "
        "call-to-action, contact / sign-up / checkout). Note anything broken, erroring, dead-ended, "
        "confusing, or blocking.\n"
        "When done, output your findings as your FINAL message, as a JSON array wrapped EXACTLY like this "
        f"(and nothing else after it):\n{FINDINGS_START}\n"
        '[{"title":"short imperative title","detail":"what happened + why it matters to the user",'
        '"severity":"high|med|low","route":"/the-path-where-it-happens"}]\n'
        f"{FINDINGS_END}\nIf everything works well, output an empty array []. While still testing, do NOT "
        "emit the block.")


def extract_findings(text: str) -> list[dict] | None:
    """The findings JSON array between the delimiters. None if this message isn't a findings report
    (still testing); [] if the tester found nothing wrong."""
    m = _BETWEEN.search(text or "")
    if not m:
        return None
    try:
        data = json.loads(m.group(1))
    except (json.JSONDecodeError, TypeError):
        return None
    return data if isinstance(data, list) else None


def findings_to_proposals(findings: list[dict]) -> list[Proposal]:
    out: list[Proposal] = []
    seen: set[str] = set()
    for f in findings or []:
        if not isinstance(f, dict):
            continue
        title = str(f.get("title") or "").strip()[:120]
        if not title:
            continue
        route = str(f.get("route") or "/").strip() or "/"
        pid = hashlib.sha1(f"health|flow|{title}|{route}".encode("utf-8")).hexdigest()[:16]
        if pid in seen:
            continue
        seen.add(pid)
        sev = str(f.get("severity") or "med").lower()
        out.append(Proposal(id=pid, category="health", area=route, title=title,
                            rationale=str(f.get("detail") or ""),
                            planned_change="Fix the flow so it works cleanly for the user.",
                            tier="subjective",
                            source={"audit_kind": "flow", "severity": sev if sev in _SEV else "med",
                                    "url": route, "made_by": "a model's walk of the product"},
                            est_risk="med", status="proposed", found_by="model"))
    return out


async def maybe_file_usertest_findings(db, session_id: str, transcript: list[dict], *,
                                       checker=None) -> int:
    """If this was a user-test session and its final message reports findings, file them as `health`
    proposals (additive by id — never clobbers static audit findings) through the second check and
    the attention cap. `checker` is `async (project_id, proposals) -> CheckResult`; without one the
    check fails closed and nothing is filed. Returns how many were filed."""
    session = await db.get_session(session_id)
    if not session or session.get("kind") != "usertest":
        return 0
    # Scan BACK to the last message that actually carries a report. Judging on the last assistant
    # message alone loses the whole run whenever anything follows it — an empty turn, a tool-calling
    # turn — because extract_findings returns None for any message without the delimiters. That is
    # exactly how one real run drove 23 browser calls, reported a 500 on the contact form, and filed
    # nothing. `parse_verdict` learned the same lesson: read back to the conclusion.
    # An empty array IS a report ("nothing wrong"), so the scan stops there too rather than falling
    # through to a superseded mid-run draft.
    for m in reversed(transcript or []):
        if m.get("role") == "assistant":
            findings = extract_findings(str(m.get("content") or ""))
            if findings is None:
                continue            # not a report — keep looking further back
            from glyph.agent.second_opinion import CheckResult
            from glyph.improve.dispatch import project_dir
            from glyph.improve.finding_check import apply_verdicts, list_checked
            from glyph.knowledge.improve import ProposalStore
            pdir = project_dir(session["project_id"])
            known = {p.id for p in ProposalStore(pdir).load()}
            fresh = [p for p in findings_to_proposals(findings) if p.id not in known]
            if not fresh:
                return 0
            if checker is None:
                result = CheckResult({}, "", failed="no second check is available in this context")
            else:
                try:
                    result = await checker(session["project_id"], fresh)
                except Exception as exc:                  # noqa: BLE001 — fail closed, say why
                    result = CheckResult({}, "", failed=str(exc) or type(exc).__name__)
            listable, _held = apply_verdicts(fresh, result, person_asked=False)
            written, _dropped = list_checked(pdir, fresh, listable, result)
            return written
    return 0


# --- coverage gate --------------------------------------------------------------------
# Telling the model to "actually DRIVE the site" was already in the instructions, and a real run
# still navigated 14 times while clicking twice across 12 pages. An instruction is not a mechanism.
# These count what the browser actually did, so the engine can send a looking-only run back.

_DRIVING = {"click", "type", "submit", "select", "press", "drag", "wheel"}


def browser_coverage(events: list[dict]) -> dict:
    """{pages, interactions} from a session's tool events. Pure, so the gate is testable."""
    pages, interactions = set(), 0
    for e in events or []:
        if e.get("tool") != "browser":
            continue
        try:
            args = json.loads(e.get("args_json") or "{}")
        except (json.JSONDecodeError, TypeError):
            continue
        if not isinstance(args, dict):
            continue
        url = args.get("url")
        if url:
            pages.add(str(url))
        if str(args.get("action") or "").lower() in _DRIVING:
            interactions += 1
    return {"pages": len(pages), "interactions": interactions}


def needs_coverage_nudge(cov: dict) -> bool:
    """True when the run mostly LOOKED at pages instead of driving them.

    The bar is deliberately lenient: at least one real interaction per page visited. A run that
    never opened the browser is not nudged — that is some other failure, and a coverage complaint
    would be noise. A single page driven hard passes, so a one-page app is not punished for its
    shape."""
    pages = cov.get("pages", 0)
    if pages < 2:
        return False
    return cov.get("interactions", 0) < pages


COVERAGE_NUDGE = (
    "That was a walk-through, not a user test: you opened more pages than you interacted with. Go "
    "back and DRIVE them with `browser` — click the buttons and links on each page, fill in and submit the forms "
    "with realistic data, open the menus and modals, and try an empty submit and an invalid email. "
    "Then report. If a page genuinely has nothing to interact with, say so explicitly in your "
    "findings rather than skipping it silently."
)
