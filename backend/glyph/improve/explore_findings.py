"""Turn an explore run's final message into a structured investigation report.

Pure: no I/O and no model, same reason `review_findings.py` is pure — the parsing rules are the
part worth testing, and a test that needs a running model tests nothing. The shape mirrors
`review_findings.py` closely (sentinel + JSON, fail-safe on an unreadable answer) but reads a single
JSON OBJECT rather than an array: an investigation reaches one verdict about one proposal, not a
list of independent findings."""
from __future__ import annotations

import json

SENTINEL = "EXPLORE_REPORT"
RECOMMENDATIONS = ("proceed", "revise", "drop")

EXPLORE_OUTPUT_CONTRACT = f"""End your answer with the line {SENTINEL} followed by a single JSON
object and nothing else: {{"premise_holds": true | false, "premise_note": "is it actually true, and
why", "touches": ["file/or/area", ...], "success_criteria": "the concrete test or check a fix should
add or run — specific enough that a gate could enforce it", "recommendation": "proceed" | "revise" |
"drop"}}.

premise_holds: false means what the proposal claims is not actually true in this codebase right
now — say why in premise_note, and leave touches/success_criteria empty; sharpening the target of a
premise that doesn't hold would compound the mistake, not correct it.

checked_by: the command you RAN or the file you READ that settled it — "ran `node -e ...` and it
printed a Promise", "read node_modules/ioredis/built/Redis.js:212", "code_search for @ showed the
matches are @param tags". Leave it empty if you only reasoned about it; that is a weaker answer and
saying so plainly is worth more than pretending otherwise. Never write a command here you did not
actually run.

success_criteria is the point of this investigation: not "tests pass" in the abstract, but the
specific test or check that would prove the fix worked, so a later fix has something to aim at and a
gate has something to enforce."""


def _last_object(text: str) -> dict | None:
    """The LAST JSON object in the text, or None if there is none.

    Same two-pass strategy `review_findings._last_array` uses: prefer the first object found AFTER
    the sentinel (the directive shows an example shape and models echo it before answering — the
    conclusion, after the sentinel, wins); if the sentinel is absent or nothing after it parses,
    fall back to the last object found anywhere."""
    decoder = json.JSONDecoder()
    text = text or ""

    pos = text.rfind(SENTINEL)
    if pos >= 0:
        search_text = text[pos:]
        for i, ch in enumerate(search_text):
            if ch != "{":
                continue
            try:
                value, _ = decoder.raw_decode(search_text, i)
            except ValueError:
                continue
            if isinstance(value, dict):
                return value
        # sentinel present but nothing after it parsed — it may just be a word in prose; fall
        # through to the global fallback rather than giving up.

    found = None
    for i, ch in enumerate(text):
        if ch != "{":
            continue
        try:
            value, _ = decoder.raw_decode(text, i)
        except ValueError:
            continue
        if isinstance(value, dict):
            found = value
    return found


def parse_explore_report(text: str) -> dict:
    """Return a report dict: `status` is "reported" or "unparseable". An answer we cannot read — or
    one that never actually answers whether the premise holds — must never be reported as a
    confirmed premise: that would hand a fix run a green light nobody actually gave. Same fail-safe
    rule `review_findings.parse_findings` follows."""
    obj = _last_object(text or "")
    if obj is None or "premise_holds" not in obj:
        return {"status": "unparseable", "premise_holds": None, "premise_note": "",
                "touches": [], "success_criteria": "", "recommendation": "", "checked_by": ""}

    touches_raw = obj.get("touches")
    touches = ([str(t).strip() for t in touches_raw if str(t).strip()]
               if isinstance(touches_raw, list) else [])
    recommendation = str(obj.get("recommendation") or "").strip().lower()
    if recommendation not in RECOMMENDATIONS:
        recommendation = ""    # an unrecognised value is dropped, never invented

    return {
        "status": "reported",
        "premise_holds": bool(obj.get("premise_holds")),
        "premise_note": str(obj.get("premise_note") or "").strip(),
        "touches": touches,
        "success_criteria": str(obj.get("success_criteria") or "").strip(),
        "recommendation": recommendation,
        # HOW the premise was settled. Empty means the run did not say — which reads as "reasoned
        # about it", the weaker answer, and is never filled in on its behalf. Two claims from a real
        # review turned on exactly this: one was a library's behaviour that takes three seconds to
        # settle by RUNNING it and is precisely what reasoning gets wrong; the other was a real
        # count of the wrong thing. A reader cannot weigh either without knowing which was done.
        "checked_by": str(obj.get("checked_by") or "").strip(),
    }


def notification_title(report: dict, proposal_title: str) -> str:
    title = (proposal_title or "a proposal").strip()
    if report.get("status") == "unparseable":
        return f"Investigation inconclusive: {title}"
    if not report.get("premise_holds"):
        return f"Investigation: premise doesn't hold — {title}"
    return f"Investigation complete: {title}"
