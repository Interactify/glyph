"""Checking an investigation's report, and writing the one status comment from what survives.

Pure, apart from reading the copy's git objects. The model never writes to GitHub: it hands in a
report (tools/report_investigation.py), and every piece of evidence is checked here against the commit
the run read and the tool results the run itself recorded. A finding whose evidence all falls away is
dropped; a comment with nothing left says so instead of saying "all good" (memory reviews-must-cite).

A screenshot illustrates; it never keeps a finding on its own. Code can prove the run took it, not that
it shows what the claim says — and a model without vision citing a picture is guessing."""
from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass, field

from glyph.agent.citations import squash

MARKER = "<!-- glyph:issue-desk "
_MARKER_RE = re.compile(r"<!-- glyph:issue-desk (?P<attrs>[^>]*?)-->")
NOTHING = "Nothing about this could be confirmed with evidence yet."
MIN_QUOTE = 12        # characters, after whitespace is squashed


@dataclass
class Kept:
    claim: str
    evidence: list[dict]


@dataclass
class Checked:
    kept: list[Kept]
    dropped: int
    screenshots: list[str]
    question: str
    reproduced: bool
    summary: str
    extra: dict = field(default_factory=dict)

    def kept_screenshots(self) -> list[str]:
        """The verified screenshots that sit beside a kept finding — the only ones worth uploading:
        a picture never reaches the comment on its own."""
        return [e["file"] for k in self.kept for e in k.evidence
                if e.get("kind") == "screenshot" and e.get("file")]


def _strings(obj) -> list[str]:
    if isinstance(obj, str):
        return [obj]
    if isinstance(obj, dict):
        return [s for v in obj.values() for s in _strings(v)]
    if isinstance(obj, list):
        return [s for v in obj for s in _strings(v)]
    return []


def _result(event: dict):
    try:
        return json.loads(event.get("result_json") or "null")
    except ValueError:
        return None


def _said(events: list[dict], tool: str) -> str:
    """Everything the run's `tool` results said, squashed into one searchable text."""
    return squash(" ".join(s for e in events if e.get("tool") == tool for s in _strings(_result(e))))


def _shell_said(events: list[dict]) -> str:
    """Stdout and stderr of this run's non-denied `shell` calls, squashed into one searchable text."""
    chunks: list[str] = []
    for e in events:
        if e.get("tool") != "shell":
            continue
        res = _result(e)
        if not isinstance(res, dict) or res.get("denied"):
            continue
        for key in ("stdout", "stderr"):
            val = res.get(key)
            if isinstance(val, str) and val:
                chunks.append(val)
    return squash(" ".join(chunks))


def _lines_at(clone: str, sha: str, path: str) -> int | None:
    if not path or path.startswith("/") or ".." in path.split("/"):
        return None
    got = subprocess.run(["git", "-C", clone, "show", f"{sha}:{path}"], capture_output=True, text=True)
    if got.returncode != 0:
        return None
    return len(got.stdout.splitlines())


def check_report(report: dict, *, events: list[dict], clone: str, sha: str, slug: str,
                 include_shell: bool = False) -> Checked:
    owner, _, name = slug.partition("__")
    commands = _said(events, "repo_check")
    if include_shell:
        shell_out = _shell_said(events)
        if shell_out:
            commands = f"{commands} {shell_out}".strip()
    browser = _said(events, "browser")
    shots_taken = {r.get("path") for e in events if e.get("tool") == "browser"
                   for r in [_result(e)] if isinstance(r, dict) and r.get("path")}
    kept: list[Kept] = []
    screenshots: list[str] = []
    dropped = 0
    for f in report.get("findings") or []:
        good: list[dict] = []
        provable = False
        for e in f.get("evidence") or []:
            kind = e.get("kind")
            if kind == "permalink":
                n = _lines_at(clone, sha, e.get("path") or "")
                start, end = int(e.get("start") or 0), int(e.get("end") or e.get("start") or 0)
                if n is not None and 1 <= start <= end <= n:
                    good.append({**e, "start": start, "end": end,
                                 "url": f"https://github.com/{owner}/{name}/blob/{sha}/{e['path']}#L{start}-L{end}"})
                    provable = True
            elif kind in ("command", "browser_text"):
                quote = squash(e.get("quote") or "")
                # `FAIL` or `ok` is in almost any output and proves nothing about a claim.
                if len(quote) >= MIN_QUOTE and quote in (commands if kind == "command" else browser):
                    good.append(e)
                    provable = True
            elif kind == "screenshot":
                path = e.get("file") or ""
                if path in shots_taken and os.path.isfile(path):
                    good.append(e)
                    if path not in screenshots:
                        screenshots.append(path)
        if provable:
            kept.append(Kept(claim=f.get("claim") or "", evidence=good))
        else:
            dropped += 1
    return Checked(kept=kept, dropped=dropped, screenshots=screenshots,
                   question=(report.get("question") or "").strip(),
                   reproduced=bool(report.get("reproduced")), summary=(report.get("summary") or "").strip())


_BLOCKING = {"problem_remains", "regression"}


def tester_verdict(report: dict, *, events: list[dict], clone: str, sha: str, slug: str) -> tuple[str, Checked]:
    """'pass', 'fail' or 'inconclusive' — a verdict counts only with evidence that survives the same
    checks as an investigation's (plus this run's non-denied shell output, since Testers verify fixes
    with curl, builds and test runners). A Tester that shows nothing must not merge, nor burn a round.

    The findings' `kind` decides, not the flag: only a remaining problem or a regression fails a fix. A
    Tester told to look for weaknesses finds new ones every round (1/1: two fixes grew to 374 and 682
    lines and were given up with the issue itself solved); the rest is kept in `extra["notes"]`."""
    checked = check_report({"findings": report.get("findings") or [], "reproduced": True,
                            "summary": report.get("summary") or ""},
                           events=events, clone=clone, sha=sha, slug=slug, include_shell=True)
    if not checked.kept:
        return "inconclusive", checked
    kinds = {f.get("claim"): f.get("kind") or "" for f in report.get("findings") or [] if isinstance(f, dict)}
    blocking = [k for k in checked.kept if kinds.get(k.claim) in _BLOCKING]
    if blocking:
        checked.kept = blocking                # what the Worker is sent
        return "fail", checked
    if set(kinds.values()) & _BLOCKING:        # said, but not shown
        return "inconclusive", checked
    if not report.get("passed") and "" in {kinds.get(k.claim, "") for k in checked.kept}:
        return "fail", checked
    checked.extra["notes"] = [k.claim for k in checked.kept if kinds.get(k.claim) == "note"]
    return "pass", checked


#: Marker attributes the fix stages add (steps 3–5): the fix round, the PR, who gave a go, the
#: sensitive categories the go covers, Glyph's commit, Tester tries, and whether Glyph reverted.
_INT_ATTRS = ("fix", "pr", "tries", "reverted")
_STR_ATTRS = ("go", "cats", "sha", "doing")


def _marker(*, instance: str, round: int, state: str, claimed: float | None = None,
            attrs: dict | None = None) -> str:
    extra = f" claimed={claimed!r}" if claimed is not None else ""
    for k, v in (attrs or {}).items():
        v = str(v if v is not None else "").replace(" ", "").replace("-->", "")
        if v not in ("", "0"):
            extra += f" {k}={v}"
    return f"{MARKER}instance={instance} round={round} state={state}{extra} -->"


def parse_marker(body: str) -> dict | None:
    m = _MARKER_RE.search(body or "")
    if not m:
        return None
    attrs = dict(kv.split("=", 1) for kv in m.group("attrs").split() if "=" in kv)
    try:
        out = {"instance": attrs.get("instance", ""), "round": int(attrs.get("round", "0")),
               "state": attrs.get("state", ""),
               "claimed": float(attrs["claimed"]) if "claimed" in attrs else None}
        out.update({k: int(attrs.get(k, "0")) for k in _INT_ATTRS})
        out.update({k: attrs.get(k, "") for k in _STR_ATTRS})
        return out
    except ValueError:
        return None


_CLAIM_TEXT = {
    "investigate": "Looking into this. Nothing is changed; the answer follows here.",
    "fix": "Working on a fix for this. What changed and how it was tested follows here.",
    "test": "Testing the fix for this.",
}


def render_claim(*, instance: str, round: int, claimed_at: float, doing: str = "investigate",
                 attrs: dict | None = None) -> str:
    """A claim: marker state `investigating` means "a Glyph is busy on this" for every stage, so the
    claim rules (fresh, stale, taken over) are one set; `doing` says which stage."""
    a = dict(attrs or {})
    if doing != "investigate":
        a["doing"] = doing
    return (_marker(instance=instance, round=round, state="investigating", claimed=claimed_at, attrs=a)
            + "\n" + _CLAIM_TEXT.get(doing, _CLAIM_TEXT["investigate"]))


def render_status(*, instance: str, round: int, state: str, heading: str, lines: list[str],
                  attrs: dict | None = None) -> str:
    """The one status comment for a fix stage: the marker, a bold heading, then paragraphs."""
    out = [_marker(instance=instance, round=round, state=state, attrs=attrs), f"**{heading}**"]
    out += [ln for ln in lines if ln]
    return "\n\n".join(out)


def _evidence_line(e: dict) -> str:
    kind = e.get("kind")
    if kind == "permalink":
        return f"- [`{e['path']}` lines {e['start']}–{e['end']}]({e['url']})"
    if kind == "command":
        return "- Output of the repository's checks:\n\n  ```\n  " + (e.get("quote") or "").strip() + "\n  ```"
    if kind == "browser_text":
        return f"- The app showed: “{(e.get('quote') or '').strip()}”"
    return ""


def render_comment(checked: Checked, *, instance: str, round: int,
                   image_urls: dict[str, str], stopped: str = "") -> str:
    """The answer on the issue: only what concerns the issue (30/11). Who looked, with which model,
    what was left out, why a run stopped, what the environment lacked and how to ask for a change are
    Glyph's business — the Issue desk tab shows them, the issue does not."""
    if stopped:
        state = "stopped"
    elif checked.kept:
        state = "answered"
    elif checked.question:
        state = "question"
    else:
        state = "answered"
    out = [_marker(instance=instance, round=round, state=state)]
    if stopped:
        out.append("No answer yet: looking into this stopped before it was done.")
    if checked.summary and checked.kept:
        out.append(checked.summary)
    if checked.kept:
        out.append("Reproduced: **yes**." if checked.reproduced else "Reproduced: **no**.")
        out.append("### Findings")
        for k in checked.kept:
            lines = [f"**{k.claim}**"] + [ln for ln in (_evidence_line(e) for e in k.evidence) if ln]
            for e in k.evidence:
                url = image_urls.get(e.get("file") or "") if e.get("kind") == "screenshot" else None
                if url:
                    lines.append(f"\n![screenshot]({url})")
            out.append("\n".join(lines))
    elif not stopped:
        out.append(NOTHING)
    if checked.question:
        out.append(f"**Question:** {checked.question}")
    return "\n\n".join(out)
