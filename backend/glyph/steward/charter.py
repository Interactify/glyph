"""The charter studio's save side: a `kind="charter"` interview/research session writes the finished
charter wrapped in delimiters as its final message; this extracts it and persists it to the project's
steward row (+ a one-line goal summary). Pure `extract_charter` so it's testable without a session."""
from __future__ import annotations

import re

CHARTER_START = "===CHARTER==="
CHARTER_END = "===END CHARTER==="

_BETWEEN = re.compile(re.escape(CHARTER_START) + r"\s*(.*?)\s*" + re.escape(CHARTER_END), re.DOTALL)


#: The charter is the ROOT of the autonomous loop: whatever it asks for may later be built and shipped
#: without a human writing a word of it. So the content rule has to be stated HERE, not only in the
#: finder and builder prompts downstream — a charter that says "deepen the portfolio case studies with
#: measurable outcomes" pushes every later step toward inventing clients, however well-guarded they are.
CONTENT_RULE = """
CONTENT RULE — this charter will be executed autonomously, so never ask for anything that cannot be
written truthfully without the owner:

* NEVER call for content that speaks for an identifiable real customer — client names or logos,
  testimonials, quotes, reviews, ratings, awards, press mentions, or figures presented as results
  achieved for a named client. An invented one is a false claim about real people, and a real one is
  the client's to publish, not ours.
* Example work IS welcome, as ARCHETYPES: "how we work with an online shop / a car dealer / a
  hairdresser / a software company" — the typical problem, the approach, what we'd measure. It names
  nobody and the page says it describes a typical approach. Propose this where it genuinely fits the
  business, and say explicitly in the charter that such content is archetype-based.
* Do not invent facts about the business itself either — founding year, headcount, revenue, locations,
  certifications. If you don't have it from the code, the site, or the owner, ask or leave it out.
"""


def charter_instructions() -> str:
    """Appended to the interview directive: the content rule the charter must obey, plus how to emit the
    finished charter in a machine-savable block ONLY when it's complete (interview questions in earlier
    turns won't match)."""
    return (f"\n{CONTENT_RULE}"
            f"\nWhen — and ONLY when — the charter is COMPLETE, output it as your final message wrapped "
            f"exactly like this so it can be saved:\n{CHARTER_START}\n<the full charter markdown>\n"
            f"{CHARTER_END}\nWhile you still need answers, ask ONE question at a time and do NOT emit the "
            f"block yet.")


def extract_charter(text: str) -> str:
    """The charter markdown between the delimiters, or '' if this message isn't a finished charter."""
    m = _BETWEEN.search(text or "")
    return m.group(1).strip() if m else ""


def goal_summary(charter: str, limit: int = 240) -> str:
    """A one-line goal for the project field — the charter's first real SENTENCE.

    Not simply its first line: a charter usually opens with a title ("# Acme — Project Charter") and a
    section label ("## Product & Audience"), and showing THAT as the project's goal tells the reader
    nothing. But a heading can equally BE the goal ("# North star: more demo bookings"), so headings
    aren't skipped wholesale — only the ones that read as a label rather than a statement."""
    def _is_label(text: str) -> bool:
        """A heading that names a section instead of saying something."""
        t = text.strip().rstrip(":").lower()
        return t.endswith("charter") or (":" not in text and len(t.split()) <= 4)

    for line in (charter or "").splitlines():
        s = line.strip()
        if not s or set(s) <= set("-=_ *"):                     # blank or a horizontal rule
            continue
        if s.startswith(("-", "*", ">", "|")):                  # a bullet or table row isn't the goal
            continue
        if s.startswith("#"):
            head = s.lstrip("#").strip()
            if not head or _is_label(head):
                continue
            return head[:limit]
        s = s.lstrip("0123456789. ").strip()                    # a numbered first item is still prose
        if len(s) > 2:
            return s[:limit]
    # Nothing but labels — better the title than an empty goal (which reads as "no charter").
    for line in (charter or "").splitlines():
        s = line.strip().lstrip("#").strip()
        if s:
            return s[:limit]
    return ""


def find_charter(messages: list[dict]) -> str:
    """The most recent finished charter in a list of messages, or ''.

    Scans ALL assistant messages newest-first rather than inspecting only the last one. A charter
    session spans several runs and can end on a nudge or a wrap-up turn, so "the final assistant
    message" is not reliably the one carrying the charter — and giving up at the first non-charter
    message discarded work the model had already finished."""
    for m in reversed(messages or []):
        if m.get("role") != "assistant":
            continue
        charter = extract_charter(str(m.get("content") or ""))
        if charter:
            return charter
    return ""


async def maybe_save_charter(db, session_id: str, transcript: list[dict]) -> bool:
    """Persist a finished charter from a charter session. Best-effort; returns whether it saved.

    Looks in the run's transcript first, then falls back to the session's STORED messages. The
    transcript is whatever the last run produced — and it is reassigned when a run ends on a nudge, so
    the turn carrying the charter can be missing from it entirely. The stored messages are the durable
    record of everything the session produced, across every run."""
    session = await db.get_session(session_id)
    if not session or session.get("kind") != "charter":
        return False
    charter = find_charter(transcript)
    if not charter:
        try:
            charter = find_charter(await db.get_messages(session_id))
        except Exception:
            charter = ""
    if not charter:
        return False                    # still interviewing — nothing finished to save yet
    await db.set_steward(session["project_id"], charter=charter)
    await db.set_project_goal(session["project_id"], goal_summary(charter))
    return True
