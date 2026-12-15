"""Turn a review run's final message into structured findings.

Pure: no I/O and no model, because the parsing rules are the part worth testing and a test that
needs a running model tests nothing. Two existing patterns shape this — `improve/review.py`
already extracts a JSON array from a model's answer, and `agent/verification.py::parse_verdict`
sets the fail-safe rule this file follows: an answer we cannot read is never reported as good
news. Hence three outcomes, not two: clean, findings, and unparseable."""
from __future__ import annotations

import json

SEVERITIES = ("critical", "important", "minor")
_RANK = {s: i for i, s in enumerate(SEVERITIES)}      # 0 = worst

REVIEW_OUTPUT_CONTRACT = """End your answer with the line FINDINGS followed by a JSON array and
nothing else. Each element: {"severity": "critical" | "important" | "minor", "file": "path/to/file",
"line": <number>, "what": "what is wrong", "why": "what it costs if it stays"}.

Report ONLY problems you would raise with a colleague. If the change is sound, write [] — that is a
real and useful answer, and it is the RIGHT one whenever you have nothing substantial. Do not pad
the list to look thorough: an invented minor remark teaches the reader to ignore the whole list.

severity: critical = it is broken, loses data, or is unsafe. important = it works but will cause a
real problem. minor = worth knowing, costs nothing to leave."""


def _is_findings_shaped(value: list) -> bool:
    """True if value is empty or every element is a dict (a findings array shape)."""
    if not value:
        return True
    return all(isinstance(item, dict) for item in value)


def _last_array(text: str) -> list | None:
    """The LAST JSON array in the text, or None if there is none.

    Prefers sentinel: if the text contains "FINDINGS", search only after the LAST occurrence
    and take the FIRST findings-shaped array there.

    Fallback: if no "FINDINGS" sentinel exists or if the post-sentinel region has no
    findings-shaped array, keep last-array-wins but only for findings-shaped arrays (empty or
    all dicts). This drops trailing prose like [1,2] while preserving the echoed-example
    behaviour where a later real answer wins over an earlier example.

    Same reason parse_verdict reads the last verdict line: the directive shows an example and
    models echo it back before answering. The conclusion wins."""
    decoder = json.JSONDecoder()
    text = text or ""

    # Prefer sentinel: search after the last "FINDINGS" for the first findings-shaped array
    findings_pos = text.rfind("FINDINGS")
    if findings_pos >= 0:
        search_text = text[findings_pos:]
        for i, ch in enumerate(search_text):
            if ch != "[":
                continue
            try:
                value, _ = decoder.raw_decode(search_text, i)
            except ValueError:
                continue
            if isinstance(value, list) and _is_findings_shaped(value):
                return value
        # If the sentinel exists but post-sentinel has no findings-shaped array,
        # the sentinel may be a word in prose rather than the real marker.
        # Fall through to the global fallback instead of giving up.

    # Fallback: last findings-shaped array wins (scans entire text)
    found = None
    for i, ch in enumerate(text):
        if ch != "[":
            continue
        try:
            value, _ = decoder.raw_decode(text, i)
        except ValueError:
            continue
        if isinstance(value, list) and _is_findings_shaped(value):
            found = value
    return found


def parse_findings(text: str) -> tuple[str, list[dict]]:
    """Return (status, findings) where status is "clean", "findings" or "unparseable"."""
    array = _last_array(text or "")
    if array is None:
        return "unparseable", []
    out: list[dict] = []
    for item in array:
        if not isinstance(item, dict):
            continue
        what = str(item.get("what") or "").strip()
        path = str(item.get("file") or "").strip()
        if not what or not path:
            # No description is not a finding; no file is not an actionable one. Both are the
            # padding a model produces when asked to find problems in sound work.
            continue
        severity = str(item.get("severity") or "").strip().lower()
        if severity not in _RANK:
            severity = "minor"            # an unrecognised severity is demoted, never promoted
        try:
            line = int(item.get("line") or 0)
        except (TypeError, ValueError):
            line = 0
        out.append({"severity": severity, "file": path, "line": line, "what": what,
                    "why": str(item.get("why") or "").strip()})
    if not out:
        return "clean", []
    out.sort(key=lambda f: _RANK[f["severity"]])
    return "findings", out


def worst_severity(findings: list[dict]) -> str:
    ranks = [_RANK[f["severity"]] for f in (findings or []) if f.get("severity") in _RANK]
    return SEVERITIES[min(ranks)] if ranks else ""


def _where(finding: dict) -> str:
    """Findings always carry a file (parse_findings drops the ones that do not); line may be 0."""
    path = finding["file"]
    return f"{path}:{finding['line']}" if finding.get("line") else path


def format_findings(findings: list[dict]) -> str:
    """The findings as feedback text — worst first, one block each. Fed to a fix run verbatim."""
    blocks = []
    for f in findings or []:
        block = f"- [{f['severity']}] {_where(f)} — {f['what']}"
        if f.get("why"):
            block += f"\n  Why it matters: {f['why']}"
        blocks.append(block)
    return "\n".join(blocks)


def notification_title(status: str, findings: list[dict], proposal_title: str,
                       truncated: bool = False) -> str:
    """`truncated` says the reviewer was handed only the first part of a large diff. It has to reach
    the title: a defect can sit in the part that was cut, so "Review clean" alone would be a false
    all-clear — the outcome this whole feature exists to avoid."""
    title = (proposal_title or "a fix").strip()
    partial = " (PARTIAL — the diff was too large to read in full)" if truncated else ""
    if status == "unparseable":
        return f"Review inconclusive{partial}: {title}"
    if not findings:
        return f"Review clean{partial}: {title}"
    count = len(findings)
    return (f"Review found {count} issue{'s' if count != 1 else ''} "
            f"({worst_severity(findings)}){partial}: {title}")
