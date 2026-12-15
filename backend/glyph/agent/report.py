"""A task's completion report — the one shape every plan task ends with (spec 2026-10-02 §1).

The leaf writes four lines after the word REPORT; this module reads them back. Leniently: a model
that bolds the heading, bullets its lines or wraps a value onto the next line still reports. A block
that is missing, or whose outcome is not one of the three, reads `unreported` with the raw message
kept — Glyph never invents an outcome. What the task CHANGED is never taken from the model: code adds
it (`with_facts`), with the checks and the verdict."""
from __future__ import annotations

import re

OUTCOMES = ("done", "partly done", "blocked")
UNREPORTED = "unreported"

REPORT_INSTRUCTION = (
    "End your final message with this block, exactly these four lines after the word REPORT:\n"
    "REPORT\n"
    "outcome: done | partly done | blocked\n"
    "validation: what I ran to check it, and the result\n"
    "blockers: what stopped me, or \"none\"\n"
    "follow-ups: what I found but did not do, or \"none\""
)

#: How much of an unreported message is kept on the node. The full text stays in the delegation row.
RAW_CAP = 8000
#: Per field, so one runaway value cannot bloat every reindex of the tree.
FIELD_CAP = 2000
_REASON_CAP = 2000

_HEAD = re.compile(r"^[\s>*#_`-]*report[\s*_`:]*$", re.IGNORECASE)
_LINE = re.compile(r"^[\s>*_`-]*([A-Za-z][A-Za-z _-]*?)[\s*_`]*:\s*(.*)$")
_KEYS = {"outcome": "outcome", "validation": "validation", "blockers": "blockers",
         "blocker": "blockers", "follow-ups": "follow_ups", "follow-up": "follow_ups",
         "followups": "follow_ups", "follow ups": "follow_ups", "follow_ups": "follow_ups"}
_OUTCOME_WORDS = {"done": "done", "complete": "done", "completed": "done",
                  "partly done": "partly done", "partly-done": "partly done",
                  "partially done": "partly done", "partial": "partly done",
                  "blocked": "blocked"}


def _clean(v: str) -> str:
    return v.strip().strip("*_`").strip()


def _last_head(lines: list[str]) -> int | None:
    """The LAST heading line: a format quoted earlier in the message is not the report."""
    for i in range(len(lines) - 1, -1, -1):
        if _HEAD.match(lines[i]):
            return i
    return None


def parse_report(text: str) -> dict:
    """The report in `text`: {"outcome", "validation", "blockers", "follow_ups"} — or, when there is
    no usable block, {"outcome": "unreported", "raw": <the message, capped>, "raw_chars": n}."""
    lines = (text or "").splitlines()
    start = _last_head(lines)
    fields: dict[str, str] = {}
    if start is not None:
        key = None
        for ln in lines[start + 1:]:
            if ln.strip().startswith("```"):
                continue
            if not ln.strip():
                if fields:
                    break                   # the block ended; what follows is not the report
                continue
            m = _LINE.match(ln)
            name = _KEYS.get(m.group(1).strip().lower()) if m else None
            if name:
                key = name
                fields[key] = _clean(m.group(2))
            elif key:
                fields[key] = (fields[key] + " " + _clean(ln)).strip()
    outcome = _OUTCOME_WORDS.get(_clean(fields.get("outcome", "")).lower().rstrip("."))
    if outcome is None:
        raw = text or ""
        return {"outcome": UNREPORTED, "raw": raw[:RAW_CAP], "raw_chars": len(raw)}
    return {"outcome": outcome,
            "validation": fields.get("validation", "")[:FIELD_CAP],
            "blockers": fields.get("blockers", "")[:FIELD_CAP],
            "follow_ups": fields.get("follow_ups", "")[:FIELD_CAP]}


def body_without_report(text: str) -> str:
    """The message with its report block taken off."""
    lines = (text or "").splitlines()
    start = _last_head(lines)
    return ("\n".join(lines[:start]) if start is not None else (text or "")).rstrip()


def check_word(c: dict) -> str:
    p = c.get("passed")
    mark = "passed" if p is True else "failed" if p is False else "did not run"
    return f"{c.get('name') or c.get('type') or 'check'} {mark}"


def report_text(report: dict) -> str:
    """The report as lines a model reads — the coordinator, the verifier."""
    if not report:
        return ""
    if report.get("outcome") == UNREPORTED:
        lines = ["outcome: unreported (the task's final message had no usable REPORT block)"]
    else:
        lines = [f"outcome: {report.get('outcome')}",
                 f"validation: {report.get('validation') or '(not said)'}",
                 f"blockers: {report.get('blockers') or '(not said)'}",
                 f"follow-ups: {report.get('follow_ups') or '(not said)'}"]
    if "changes" in report:
        ch = report.get("changes")
        if isinstance(ch, dict):
            parts = [f"{repo}: {', '.join(paths[:12])}"
                     + (f" +{len(paths) - 12} more" if len(paths) > 12 else "")
                     for repo, paths in ch.items()]
            lines.append("changes (read off git): " + ("; ".join(parts) or "none"))
        else:
            lines.append("changes: could not be read")
    checks = report.get("checks") or []
    if checks:
        lines.append("checks: " + "; ".join(check_word(c) for c in checks[:12]))
    if report.get("verdict"):
        reason = " ".join((report.get("reason") or "").split())[:600]
        lines.append(f"verdict: {report['verdict']}" + (f" — {reason}" if reason else ""))
    return "\n".join(lines)


def claim_for_verifier(text: str) -> str:
    """The worker's message with its report FIRST. The verifier reads only the head of the claim
    (2,000 characters) and the block sits at the end of a long message. Unreported: the message
    exactly as written."""
    rep = parse_report(text)
    if rep["outcome"] == UNREPORTED:
        return text or ""
    return f"REPORT\n{report_text(rep)}\n\n{body_without_report(text)}".rstrip()


def with_facts(report: dict, *, changes: dict | None, checks: list[dict] | None, verdict: str,
               reason: str) -> dict:
    """The report with what code knows added: per repository the paths the task changed (None when
    nothing could be read), each check's name and result, and the verdict with its reason."""
    out = dict(report or {"outcome": UNREPORTED, "raw": "", "raw_chars": 0})
    out["changes"] = changes
    out["checks"] = [{"name": str(c.get("name") or c.get("type") or "check"), "passed": c.get("passed")}
                     for c in (checks or []) if isinstance(c, dict)][:50]
    out["verdict"] = verdict
    out["reason"] = (reason or "")[:_REASON_CAP]
    return out


def _one(text: str) -> str:
    return " ".join((text or "").split())


def _none(v: str) -> bool:
    return _one(v).lower().strip(".") in ("", "none", "n/a", "no")


def _cap(line: str, cap: int) -> str:
    return line if len(line) <= cap else line[:cap - 1].rstrip() + "…"


_VERDICT_WORDS = {"approved": "approved", "rejected": "rejected", "rescued": "rescued",
                  "unjudged": "not judged"}


def _verdict_part(report: dict) -> str:
    """The judgement beside the worker's claim: "approved", or "rejected: why"…; "" with none."""
    v = (report.get("verdict") or "").strip()
    if not v:
        return ""
    word = _VERDICT_WORDS.get(v, v)
    reason = _one(report.get("reason") or "")
    return word if v == "approved" or not reason else f"{word}: {reason}"


def one_line(report: dict, cap: int = 160) -> str:
    """The line a task's row shows: the worker's CLAIM, said as its claim ("reported done", as
    `orientation_line` says it), and the verdict on it beside it. The verdict comes second, before
    the worker's own longer lines, so the cap never cuts off a rejection."""
    if not report:
        return ""
    o = report.get("outcome") or UNREPORTED
    verdict = _verdict_part(report)
    if o == UNREPORTED:
        return _cap(" · ".join(["no report — the task's final message had no REPORT block"]
                               + ([verdict] if verdict else [])), cap)
    parts = [f"reported {o}"] + ([verdict] if verdict else [])
    if not _none(report.get("validation", "")):
        parts.append(f"checked: {_one(report['validation'])}")
    if not _none(report.get("blockers", "")):
        parts.append(f"blocked by: {_one(report['blockers'])}")
    if not _none(report.get("follow_ups", "")):
        parts.append(f"follow-ups: {_one(report['follow_ups'])}")
    return _cap(" · ".join(parts), cap)


def orientation_line(report: dict, cap: int = 160) -> str:
    """What a later task is told: the outcome and the follow-ups, short. "" when unreported."""
    if not report or report.get("outcome") in (None, UNREPORTED):
        return ""
    line = f"reported {report['outcome']}"
    if not _none(report.get("follow_ups", "")):
        line += f"; follow-ups: {_one(report['follow_ups'])}"
    return _cap(line, cap)
