"""Server events in, terminal lines out — the inline session's rendering core (spec §4).

The events are the same JSON the web app receives over `/ws` (frontend/src/lib/events.ts). The
terminal has two layers, as in Claude's CLI:

- SCROLLBACK: what is finished — the user's line, a tool call with its `⎿` result, a committed
  answer, a finished group of sub-agents, a notice, an error. Printed once, never redrawn.
- the LIVE region under it (a transient rich `Live`): what is still happening — the answer as it
  streams, tool calls waiting for their result, one spinner line per running sub-agent, and the
  working line. It is erased and redrawn in place, and disappears when nothing is happening.

The session's HEADER (header.py) is the first thing in the live region: its wordmark steps through
the accent colours until the first line goes to scrollback, which takes the header with it, static.
The STATUS LINE is not in the live region — the prompt shows it under itself (`status_ansi`).
While the agent asks the person something, the live region is PAUSED (`pause`/`resume`): the
question's widget has the screen, with the frozen working line under it.

A sub-agent's own steps are never lines here: they count on its spinner line ("12 kald"), as the
web keeps them out of the conversation and in the sub-agent's thread.

The renderer does no I/O of its own and keeps no global state: it writes to the Console it is given
and reads the time from the clock it is given, so a test drives it with recorded events and a fake
clock. A Console that is not a terminal (a pipe) gets PLAIN mode: the same lines, no colour, no
Live — an answer is printed once when it is complete.

Streaming redraws at most `max_fps` times a second. A token that arrives sooner is kept and drawn by
the next event or `tick()` — the session loop calls `tick()` on a timer, which also turns the
spinners.
"""
from __future__ import annotations

import io
import json
import re
import time
from collections import deque
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Callable, Iterable, Mapping

from rich.console import Console, ConsoleOptions, Group, RenderableType, RenderResult
from rich.live import Live
from rich.segment import Segment
from rich.text import Text

from glyph.cli_session.header import (HeaderInfo, Load, header_lines, render_header, short_count,
                                      slots, status_line, strip_credentials, wordmark_role)
from glyph.cli_session.theme import CliTheme, load_theme

SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇"          # the artboard's frames, one turn in 0.8 s
FRAME_SECONDS = 0.8 / len(SPINNER)
DOT_MS = 400                        # "Thinking" → "Thinking." → "Thinking.." → "Thinking..."
MAX_FPS = 30.0
KEPT_CALLS = 20                     # the tool calls ctrl+o / `/expand <n>` can open

# Every word the renderer prints, in one place — the artboard's wording, in English (the app is
# English-facing; the agent answers in the person's own language, the chrome does not).
WORDS = {
    "thinking": "Thinking",
    "interrupt": "esc to interrupt",
    "queued": "Queued behind the current run…",
    "unqueue": "esc to take it out of the queue",
    "tokens": "tokens",
    "call": "call",
    "calls": "calls",
    "agents": "{n} sub-agents",
    "concurrent": "running in parallel",
    "stopped": "stopped",
    "failed": "failed",
    "landing": "waiting to land",
    "agent": "agent",
    "shortcuts": "? shortcuts",
    "running": "running",
    "done": "done",
    "no_result": "no result",
    "in_agent": "in {agent}",
    "plan": "PLAN",
    # a tool call's result, in full (ctrl+o): the web's action view, word for word
    # (frontend/src/lib/actionView.ts: actionView, shell, python, files, generic)
    "r.output": "Output",
    "r.no_output": "(no output)",
    "r.stderr": "Error output (stderr)",
    "r.why": "Why",
    "r.error": "Error",
    "r.process": "Process",
    "r.result": "Result",
    "r.more": "More",
    "r.content": "Content",
    "r.empty_file": "(empty file)",
    "r.entries": "Entries",
    "r.empty_folder": "(empty folder)",
    "r.changed": "The changed lines, after the edit",
    "r.exit": "exit {code}",
    "r.denied": "Did not run — Glyph refused this command",
    "r.background": "Started in the background — its output is in the Processes tab",
    "r.timed_out": "Timed out — it was stopped before it finished",
    "r.py_timed_out": "Timed out",
    "r.truncated": "Long output was shortened by the shell tool — the start and the end are kept",
    "r.unchanged": "The file already had exactly this content — nothing changed",
    "r.lines": "lines {start}–{end} of {total}",
    "r.longer": "The file is longer than what was read",
    "r.cut": "… (cut at {n} characters, as the app cuts it)",
    # the status line's pills: the session's switches while on, and its composer choices while
    # set (the web's composer pills)
    "approve_all": "approve-all",
    "plan_mode": "plan-mode",
    "think": "think {level}",
    "verify": "verify {state}",
    # ---- /improve: the web's words (ImprovePanel.tsx) ----
    # STATUS_PILL's labels (:48-65), buildingLabel (:67), and the pill's overrides (:957-959)
    "pill.in_progress": "Fixing…",
    "pill.building": "Building…",
    "pill.delivered": "✓ Fixed (branch ready)",
    "pill.plan_done": "✓ Plan done",
    "pill.failed": "✗ Gate rejected",
    "pill.merged": "✓ Merged",
    "pill.pr_open": "↗ PR open",
    "pill.needs_manual": "No tests — manual",
    "pill.needs_you": "⚠ Needs you",
    "pill.review": "👀 Ready for review",
    "pill.improving": "🥊 Improving vs the bar",
    "pill.accepted": "✓ Accepted",
    "pill.rejected": "✗ Rejected",
    "pill.deferred": "Not now",
    # FOUND_BY (:25-30)
    "found.scanner": "measured",
    "found.audit": "audited",
    "found.model": "model's read",
    "found.human": "asked for",
    "risk": "risk",
    "source": "source",
    "why": "Why",
    "change": "Change",
    "evidence": "Evidence",
    "touches": "Would touch",
    "needs_human": "Needs a human:",                                     # :1030
    "gate_rejected": "Gate rejected:",                                   # :1047
    "gate": "Gate:",                                                     # :1048
    "drift": "⚠ Other repositories still read what this removes",        # :1037
    "premise_no": "🔎 The premise doesn't hold:",                         # :1099
    "premise_yes": "🔎 Confirmed:",                                       # :1104
    "success": "How to know it worked:",                                 # :1109
    "explore_unreadable": "🔎 The investigation's answer could not be read, so nothing was "
                          "recorded. Explore again.",                    # :1096
    "review_clean": "👀 Reviewed — nothing to report.",                   # :1079
    "review_unreadable": "👀 The review's answer could not be read, so nothing was recorded. "
                         "Run it again.",                                # :1080
    # an initiative under review (:1003-1041) and the menu's links (:925-931)
    "init_why": "Why:",
    "init_built": "Built:",
    "init_shots": "{k} screenshots — in the app",
    "init_no_shots": "No screenshots yet",
    "init_footer": "View diff to see the change · Accept to merge/PR · Reject to discard the branch",
    "pr_link": "PR",
    # "Your tasks" (ImprovePanel.tsx:793-797, 1166, 1175)
    "tasks_head": "YOUR TASKS — ASKED FOR IN A SESSION ({n})",
    "tasks_truncated": "checked the {examined} most recently active sessions of {total} — older "
                       "sessions were not examined",
    "untitled_session": "(untitled session)",
    "pr_opened": "PR opened",
    # a branch card (Actions.tsx:101, 112-114, 79 aria-label)
    "not_landed": "Sub-agent's work did not land — {reason}. It is on branch {branch}.",
    "lands_on": "Trying again lands it on {onto}.",
    "conflicts_in": "it conflicts with earlier work in {files}",
    "same_files": "the same files",
    "by_hand": "Commands to run by hand — Glyph never runs them:",
}

PLAN_BAR = 24                       # the listing's fill bar, in cells
# A task's status as the listing draws it: (glyph, colour role). Anything else is todo.
PLAN_MARKS = {"done": ("■", "ok"), "in_progress": ("■", "accent"), "blocked": ("!", "warn")}
PLAN_TODO = ("□", "dim")
# A proposal's status on `/improve`: (glyph, colour role). The colour is its pill's in the web
# (ImprovePanel.tsx STATUS_PILL, :48-65: accent, success, danger, warning = warn, faint = dim); a
# status with no pill there (proposed, planned) reads dim / accent.
IMPROVE_MARKS = {
    "proposed": ("○", "dim"), "in_progress": ("◐", "accent"), "delivered": ("✓", "ok"),
    "failed": ("✗", "error"), "merged": ("✓", "ok"), "pr_open": ("↗", "accent"),
    "needs_manual": ("⚠", "warn"), "review": ("◉", "accent"), "improving": ("↻", "accent"),
    "accepted": ("✓", "ok"), "rejected": ("✗", "error"), "deferred": ("–", "dim"),
    "planned": ("→", "accent"),
}
IMPROVE_OTHER = ("○", "dim")
_CHECKLIST_TOOLS = {"checklist", "plan"}   # shown as the checklist card, never as a tool line
_MIN_TASK = 12                      # a sub-agent line keeps this much of its task before its branch
_HEX_ID = re.compile(r"^[0-9a-f]{16,}$", re.I)
_CD_PREFIX = re.compile(r"^cd\s+\S+\s*&&\s*")


def plan_lines(rows: list[tuple[dict, int, str]], done: int, total: int,
               theme: CliTheme, *, holds: bool = True) -> list[Text]:
    """`/plan`'s listing, as the web's plan rail shows it: the eyebrow `PLAN · d/n`, a fill bar,
    then one line per task — its number (what `/plan reset <n>` takes), indented by depth, its
    status mark and its title. `rows` are `plan.rows` (depth first, each with the status shown);
    `done`/`total` are `plan.progress` — the web's count. Nothing here blinks: it is scrollback."""
    # A plan the web says is not settled (plan.plan_holds) never reads as a finished green bar.
    fill = theme.style("ok" if holds else "warn")
    eyebrow = Text(WORDS["plan"] + " · ", style=theme.style("dim"))
    eyebrow.append(f"{done}/{total}", style=fill)
    filled = min(PLAN_BAR, round(done * PLAN_BAR / total)) if total else 0
    bar = Text("█" * filled, style=fill)
    bar.append("░" * (PLAN_BAR - filled), style=theme.style("border"))
    lines = [eyebrow, bar]
    width = len(str(len(rows)))
    for i, (node, depth, status) in enumerate(rows, 1):
        glyph, role = PLAN_MARKS.get(status, PLAN_TODO)
        line = Text(no_wrap=True, overflow="ellipsis")
        line.append(str(i).rjust(width) + "  ", style=theme.style("dim"))
        line.append("  " * depth)
        line.append(glyph + " ", style=theme.style(role))
        line.append(_one_line(str(node.get("title") or node.get("id") or "")))
        lines.append(line)
    return lines


def session_task_lines(rows: list[dict], meta: Any, theme: CliTheme, *,
                       width: int) -> list[Text]:
    """"Your tasks — asked for in a session" (ImprovePanel.tsx:788-806): the eyebrow with the count,
    the truncation note when the server examined only some sessions, then one numbered line per
    task — `1  ◆ <title> · <branch> · <part>`, and `· PR opened` once its PR exists."""
    dim = theme.style("dim")
    lines = [Text(WORDS["tasks_head"].format(n=len(rows)), style=dim)]
    if getattr(meta, "truncated", False):
        lines.append(Text(WORDS["tasks_truncated"].format(examined=meta.examined,
                                                          total=meta.total), style=dim))
    for i, t in enumerate(rows, 1):
        line = Text(no_wrap=True, overflow="ellipsis")
        line.append(str(i).rjust(width) + "  ", style=dim)
        line.append("◆ ", style=theme.style("accent"))
        line.append(_one_line(str(t.get("title") or "")) or WORDS["untitled_session"])
        tail = " · ".join(str(x) for x in (t.get("branch"), t.get("part")) if x)
        if tail:
            line.append(f" · {tail}", style=dim)
        pr = t.get("pr") if isinstance(t.get("pr"), dict) else {}
        if pr.get("exists"):
            line.append(f" · {WORDS['pr_opened']}", style=theme.style("ok"))
        lines.append(line)
    return lines


def swept_line(markers: list[dict], theme: CliTheme, *, say: Mapping[str, str]) -> Text:
    """The web's Swept row as one dim line: `Swept  bugfix (render) @ abc1234 · security @ 9f8e7d6
    — /improve clear <category> [part]` (ImprovePanel.tsx:718-730)."""
    piles = [f"{m.get('category')}{' (' + str(m['part']) + ')' if m.get('part') else ''} @ "
             f"{str(m.get('commit') or '')[:7]}" for m in markers]
    return Text(say["swept_row"].format(piles=" · ".join(piles)), style=theme.style("dim"))


def conflict_lines(card: dict, theme: CliTheme) -> list[Text]:
    """A branch card as the web draws it (Actions.tsx:88-131): the title, the task, why its work
    did not land and where it is, where a retry lands it, then the commands that settle it by hand
    — whole, one per line, never run by Glyph; `#` lines say what the next ones do."""
    from glyph.cli_session.prompts import conflict_title

    dim = theme.style("dim")
    out = [Text(conflict_title(card), style=theme.style("warn"))]
    if card.get("task"):
        out.append(Text(_one_line(str(card["task"])), style=dim))
    files = ", ".join(str(f) for f in card.get("files") or []) or WORDS["same_files"]
    reason = str(card.get("reason") or "") or WORDS["conflicts_in"].format(files=files)
    out.append(Text(strip_credentials(WORDS["not_landed"].format(reason=reason,
                                                                 branch=card.get("branch") or ""))))
    if card.get("onto"):
        out.append(Text(WORDS["lands_on"].format(onto=card["onto"])))
    commands = [str(c) for c in card.get("commands") or []]
    if commands:
        out.append(Text(WORDS["by_hand"], style=dim))
        for c in commands:
            out.append(Text(strip_credentials(c), style=dim if c.startswith("#")
                            else theme.style("tool"), no_wrap=False))
    return out


def session_task_detail(t: dict, theme: CliTheme) -> list[Text]:
    """One session task opened: its title, where the work is, and its PR's address."""
    dim = theme.style("dim")
    out = [Text(_one_line(str(t.get("title") or "")) or WORDS["untitled_session"],
                style=theme.style("text", bold=True))]
    where = " · ".join(str(x) for x in (t.get("branch"), t.get("part")) if x)
    if where:
        out.append(Text(where, style=dim))
    pr = t.get("pr") if isinstance(t.get("pr"), dict) else {}
    if pr.get("exists") and pr.get("url"):
        out.append(Text(f"{WORDS['pr_link']}  {pr['url']}", style=dim))
    return out


def improve_lines(groups: list[tuple[str, int, list[dict]]], footer: str,
                  theme: CliTheme, *, first: int = 1, width: int | None = None) -> list[Text]:
    """`/improve`'s listing, grouped as the web's board is: a heading per category (`BUGFIX (3)`,
    the web's `{cat} ({n})` in its uppercase eyebrow, ImprovePanel.tsx:826), then one line per
    proposal — its number (what `/improve <n>` takes), status glyph, category, title, repository.
    `footer` says what was left out. Nothing here blinks: it is scrollback."""
    total = sum(len(items) for _, _, items in groups)
    width = width or len(str(total + first - 1))
    lines: list[Text] = []
    n = first - 1
    for cat, count, items in groups:
        if not items:
            continue
        lines.append(Text(f"{cat.upper()} ({count})", style=theme.style("dim")))
        for p in items:
            n += 1
            glyph, role = IMPROVE_MARKS.get(str(p.get("status")), IMPROVE_OTHER)
            line = Text(no_wrap=True, overflow="ellipsis")
            line.append(str(n).rjust(width) + "  ", style=theme.style("dim"))
            line.append(glyph + " ", style=theme.style(role))
            line.append(str(p.get("category") or ""), style=theme.style(role))
            line.append(" · ", style=theme.style("dim"))
            line.append(_one_line(str(p.get("title") or p.get("id") or "")))
            if p.get("part"):
                line.append(f" · {p['part']}", style=theme.style("dim"))
            lines.append(line)
    if footer:
        lines.append(Text(footer, style=theme.style("dim")))
    return lines


def _pill(p: dict) -> str:
    """The card's status pill, as the web words it (ImprovePanel.tsx:953-960); a status with no
    pill (proposed, planned) is named by its own word."""
    status = str(p.get("status") or "")
    source = p.get("source") if isinstance(p.get("source"), dict) else {}
    if status == "in_progress":
        return WORDS["pill.building" if p.get("category") == "initiative" else "pill.in_progress"]
    if status == "delivered" and source.get("plan_done") is True:
        return WORDS["pill.plan_done"]
    if status == "needs_manual" and source.get("manual_reason"):
        return WORDS["pill.needs_you"]
    return WORDS.get(f"pill.{status}", status)


def diff_lines(text: str, theme: CliTheme, *, limit: int, empty: str, more: str) -> list[Text]:
    """A diff as the app colours it: `+` lines ok, `-` lines error, hunks (`@@`) accent, the file
    headers (`diff --git`, `---`, `+++`, `index`) dim. At most `limit` lines; past it one dim line
    counts the rest (`more`, with `{k}`), never cut silently. `empty` when there is no diff."""
    rows = (text or "").rstrip("\n").split("\n") if (text or "").strip() else []
    if not rows:
        return [Text(empty, style=theme.style("dim"))]
    out = []
    for row in rows[:limit]:
        if row.startswith(("diff --git", "--- ", "+++ ", "index ", "---\t", "+++\t")) \
                or row in ("---", "+++"):
            role = "dim"
        elif row.startswith("@@"):
            role = "accent"
        elif row.startswith("+"):
            role = "ok"
        elif row.startswith("-"):
            role = "error"
        else:
            role = None
        out.append(Text(row, style=theme.style(role) if role else "", no_wrap=True,
                        overflow="ellipsis"))
    if len(rows) > limit:
        out.append(Text(more.format(k=len(rows) - limit), style=theme.style("dim")))
    return out


def proposal_lines(p: dict, theme: CliTheme, *, github: bool = False) -> list[Text]:
    """One proposal in full — what its board row carries: the title, the status and where it is,
    the card's meta line (ImprovePanel.tsx:943-951), the description (rationale, planned change),
    the evidence (its source citation and every site it was seen at) and the files it touches,
    then what the card shows under it: why it needs a human, the gate's result, the drift warning,
    the investigation and the review (:1027-1114)."""
    dim, text = theme.style("dim"), theme.style("text")
    source = p.get("source") if isinstance(p.get("source"), dict) else {}
    status = str(p.get("status") or "")
    glyph, role = IMPROVE_MARKS.get(status, IMPROVE_OTHER)
    out = [Text(_one_line(str(p.get("title") or p.get("id") or "")),
                style=theme.style("text", bold=True))]
    pill = _pill(p)
    # most of the web's pills carry their own glyph (✓ ✗ ↗ ⚠ 👀 🥊): those are not given a second
    head = Text(pill if pill[:1] and not pill[:1].isalnum() else f"{glyph} {pill}",
                style=theme.style(role))
    for bit in (p.get("category"), p.get("part")):
        if bit:
            head.append(f" · {bit}", style=dim)
    out.append(head)
    meta = [str(p.get("area") or ""), f"{WORDS['risk']} {p.get('est_risk') or '?'}"]
    found = WORDS.get(f"found.{p.get('found_by')}")
    if found:
        meta.append(found)
    if p.get("category") == "research" and isinstance(source.get("url"), str) and source["url"]:
        meta.append(f"{WORDS['source']} {source['url']}")
    out.append(Text(" · ".join(m for m in meta if m), style=dim))

    def labelled(label: str, body: str) -> None:
        if not str(body or "").strip():
            return
        line = Text(f"{label}  ", style=dim)
        line.append(str(body).strip(), style=text)
        out.append(line)

    initiative_review = p.get("category") == "initiative" and status in ("review", "improving")
    if not initiative_review:           # an initiative under review says why in its own block
        labelled(WORDS["why"], p.get("rationale") or "")
    labelled(WORDS["change"], p.get("planned_change") or "")
    evidence: list[str] = []
    if source.get("file"):
        cite = str(source["file"]) + (f":{source['line']}" if source.get("line") else "")
        evidence.append(cite + (f"  {source['rule_id']}" if source.get("rule_id") else ""))
    if source.get("url") and p.get("category") != "research":
        evidence.append(str(source["url"]))
    for site in p.get("sites") or []:
        if not isinstance(site, dict) or not site.get("file"):
            continue
        cite = str(site["file"]) + (f":{site['line']}" if site.get("line") else "")
        if site.get("part") and site.get("part") != p.get("part"):
            cite += f" ({site['part']})"
        evidence.append(cite + (f"  {_one_line(str(site['text']))}" if site.get("text") else ""))
    if evidence:
        out.append(Text(WORDS["evidence"], style=dim))
        out.extend(Text("  " + e, style=text) for e in evidence)
    explore = source.get("explore") if isinstance(source.get("explore"), dict) else {}
    touches = [str(t) for t in explore.get("touches") or [] if t]
    labelled(WORDS["touches"], ", ".join(touches))
    manual = source.get("manual_reason")
    if status == "needs_manual" and isinstance(manual, str) and manual:
        line = Text(WORDS["needs_human"] + " ", style=theme.style("warn"))
        line.append(strip_credentials(manual), style=text)
        out.append(line)
    gate = source.get("last_gate") if isinstance(source.get("last_gate"), dict) else None
    if gate and status in ("failed", "needs_manual"):                   # gateOffered (:880)
        checks = gate.get("checks") if isinstance(gate.get("checks"), dict) else {}
        rejected = status == "failed" or not all(checks.values())      # gateRejected (:881)
        line = Text(WORDS["gate_rejected" if rejected else "gate"] + " ",
                    style=theme.style("error" if rejected else "dim"))
        line.append(strip_credentials(str(gate.get("reason") or "")), style=text)
        out.append(line)
        if checks:
            row = Text("  ")
            for name, ok in checks.items():
                row.append(("✓ " if ok else "✗ ") + str(name) + "  ",
                           style=theme.style("ok" if ok else "error"))
            out.append(row)
    if gate and gate.get("contract_drift"):
        out.append(Text(WORDS["drift"], style=theme.style("warn")))
        out.extend(Text("  " + ln, style=dim)
                   for ln in str(gate["contract_drift"]).splitlines()[:8])
    if explore.get("status") == "unparseable":
        out.append(Text(WORDS["explore_unreadable"], style=dim))
    elif explore.get("status") == "reported" and explore.get("premise_holds") is not None:
        holds = explore["premise_holds"] is True
        line = Text(WORDS["premise_yes" if holds else "premise_no"] + " ",
                    style=theme.style("ok" if holds else "warn"))
        line.append(str(explore.get("premise_note") or ""), style=text)
        out.append(line)
        if holds:
            labelled(WORDS["success"], str(explore.get("success_criteria") or ""))
    if initiative_review:               # the web's initiative block (ImprovePanel.tsx:1003-1041)
        labelled(WORDS["init_why"], p.get("rationale") or "")
        labelled(WORDS["init_built"], source.get("summary") if isinstance(
            source.get("summary"), str) else "")
        shots = [s for s in source.get("review_shots") or [] if isinstance(s, str)] \
            if isinstance(source.get("review_shots"), list) else []
        out.append(Text(WORDS["init_shots"].format(k=len(shots)) if shots
                        else WORDS["init_no_shots"], style=dim))
        out.append(Text(WORDS["init_footer"], style=dim))
    # The menu's links, printed rather than offered (:925-931)
    if status == "pr_open" and isinstance(source.get("pr_url"), str) and source["pr_url"]:
        out.append(Text(f"{WORDS['pr_link']}  {source['pr_url']}", style=dim))
    number = source.get("issue_number")
    if github and p.get("category") != "initiative" and isinstance(number, (int, float)) \
            and not isinstance(number, bool):
        out.append(Text(f"Issue #{int(number)}  {source.get('issue_url') or ''}".rstrip(),
                        style=dim))
    review = source.get("review") if isinstance(source.get("review"), dict) else {}
    if review.get("status") == "clean":
        out.append(Text(WORDS["review_clean"], style=dim))
    elif review.get("status") == "unparseable":
        out.append(Text(WORDS["review_unreadable"], style=dim))
    elif review.get("status") == "findings":
        for f in review.get("findings") or []:
            if not isinstance(f, dict):
                continue
            sev = str(f.get("severity") or "")
            line = Text(f"[{sev}] ", style=theme.style(
                "error" if sev == "critical" else "warn" if sev == "important" else "dim"))
            where = str(f.get("file") or "") + (f":{f['line']}" if f.get("line") else "")
            line.append(f"{where} — {f.get('what') or ''}", style=text)
            out.append(line)
    return out


# ---- small text helpers -------------------------------------------------------
def _one_line(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


def _first_line(s: str) -> str:
    return next((ln.strip() for ln in (s or "").splitlines() if ln.strip()), "")


def _calls(n: int) -> str:
    return f"{n} {WORDS['call'] if n == 1 else WORDS['calls']}"


def _indent(s: str, by: str = "  ") -> str:
    return "\n".join(by + ln for ln in s.splitlines())


def _clip(s: str, n: int) -> str:
    if n <= 1:
        return "…" if s else ""
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def elapsed(seconds: float) -> str:
    s = max(0, int(seconds))
    h, rest = divmod(s, 3600)
    m, sec = divmod(rest, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


def display_tool(tool: str) -> str:
    """An MCP tool arrives as `<server>__<method>`; the server id is noise to a person."""
    return tool.rsplit("__", 1)[-1] if "__" in (tool or "") else (tool or "step")


def _short_path(p: str) -> str:
    parts = [seg for seg in p.split("/") if seg and not _HEX_ID.match(seg)]
    return "/".join(parts[-2:])


def tool_args(tool: str, args_raw: str | None) -> str:
    """A tool call's arguments as ONE short line: what it was about, the way a person reads it
    (mirrors the web's actionLabel — the command, `read <path>`, the query …)."""
    try:
        args = json.loads(args_raw) if args_raw else {}
    except ValueError:
        return _one_line(args_raw or "")
    if not isinstance(args, dict):
        return _one_line(json.dumps(args, ensure_ascii=False))

    def s(key: str) -> str:
        v = args.get(key)
        return v if isinstance(v, str) else ""

    what = ""
    if tool == "shell":
        cmd = s("command").strip()
        while _CD_PREFIX.match(cmd):           # every command in a project starts by going there
            cmd = _CD_PREFIX.sub("", cmd, count=1)
        what = cmd
    elif tool in ("files", "read", "edit", "write"):
        action = s("action") or ("" if tool == "files" else tool)
        what = " ".join(x for x in (action, _short_path(s("path")) if s("path") else "") if x)
    elif tool == "browser":
        target = re.sub(r"^https?://", "", s("url")) or s("key") or s("text")
        what = " ".join(x for x in (s("action"), target) if x)
    elif tool == "python":
        what = next((ln for ln in s("code").splitlines()
                     if ln.strip() and not ln.strip().startswith("#")), "")
    elif tool in ("search", "code_search"):
        what = s("query") or s("q") or s("pattern")
    elif tool == "delegate":
        # recorded as `tasks: [one]`; rows written before 9/10 carry `task`
        tasks = args.get("tasks")
        what = _first_line(s("task") or (str(tasks[0]) if isinstance(tasks, list) and tasks else ""))
    elif tool == "mcp_call":
        what = " · ".join(x for x in (s("server"), s("tool")) if x)
    if not what:
        what = ", ".join(f"{k}={v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)}"
                         for k, v in args.items() if v not in (None, "", [], {}))
    return _one_line(what)


def _looks_like_tool_call(text: str) -> bool:
    """A model that writes its call as text streams the JSON first — that is not narration."""
    t = text.strip()
    if not (t.startswith("{") or t.startswith("```")):
        return False
    return bool(re.search(r'"(name|tool|arguments|parameters)"\s*:', t))


# ---- markdown ---------------------------------------------------------------------
@lru_cache(maxsize=1)
def _markdown_class():
    """rich's Markdown with every heading at the margin (rich centres an h1). Imported on first
    use: markdown + pygments are two thirds of this module's import time, and the header must
    paint before either is needed."""
    from rich.markdown import Heading, Markdown

    class _LeftHeading(Heading):
        LEVEL_ALIGN = {tag: "left" for tag in Heading.LEVEL_ALIGN}

    class _Markdown(Markdown):
        elements = {**Markdown.elements, "heading_open": _LeftHeading}

    return _Markdown


class _Tail:
    """The last `max_lines` lines of a renderable: a long answer streams in view at the bottom
    instead of being cut off at the top of the live region."""

    def __init__(self, renderable: RenderableType, max_lines: int) -> None:
        self.renderable = renderable
        self.max_lines = max(1, max_lines)

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        lines = console.render_lines(self.renderable, options, pad=False)
        while lines and not "".join(seg.text for seg in lines[-1]).strip():
            lines.pop()
        for line in lines[-self.max_lines:]:
            yield from line
            yield Segment.line()


# ---- state ------------------------------------------------------------------------
@dataclass
class _Tool:
    tool: str
    args: str
    progress: str = ""


@dataclass
class ToolCall:
    """A tool call as it came, kept whole for ctrl+o: nothing in it is clipped. `status` is
    running | done | failed | no result (the run ended without its result)."""
    call_id: str
    tool: str
    args: str
    delegation_id: str | None = None
    agent: str = ""                 # the sub-agent's playbook, when it is one of its calls
    summary: str = ""
    status: str = "running"
    ms: int | None = None
    result: dict | None = None      # what the tool answered, whole (ctrl+o lays it out)


#: A block longer than this is cut on screen, as the web cuts it (actionView.ts SHOWN_CHARS).
SHOWN_CHARS = 20000
_FILE_TOOLS = ("files", "read", "edit", "write")


def _s(v: Any) -> str:
    return v if isinstance(v, str) else ""


def _has(v: Any) -> bool:
    return v is not None and v != ""


def _pretty(v: Any) -> str:
    if isinstance(v, str):
        return v
    try:
        return json.dumps(v, indent=2, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(v)


def _rest(r: Mapping, skip: Iterable[str]) -> dict:
    skip = set(skip)
    return {k: v for k, v in r.items() if k not in skip and _has(v)}


def result_view(tool: str, r: Mapping | None) -> tuple[list[tuple[str, str]], list[tuple[str, str, str]]]:
    """What a call's `result` says, laid out as the web's action view lays it out
    (actionView.ts): notes as (text, colour role), then blocks as (label, text, colour role). The
    arguments are shown above it already; this is only what came back."""
    notes: list[tuple[str, str]] = []
    blocks: list[tuple[str, str, str]] = []
    if not isinstance(r, Mapping) or not r:
        return notes, blocks
    W = WORDS
    if tool == "shell":                                              # actionView.ts shell()
        if r.get("denied"):
            notes.append((W["r.denied"], "warn"))
        if r.get("background"):
            notes.append((W["r.background"], "muted"))
            proc = "\n".join(f"{k}: {v if isinstance(v, str) else json.dumps(v)}"
                             for k, v in _rest(r, ("ok", "background", "hint")).items())
            if proc:
                blocks.append((W["r.process"], proc, ""))
        if r.get("timed_out"):
            notes.append((W["r.timed_out"], "error"))
        if r.get("exit_code") is not None and not r.get("denied"):
            notes.append((W["r.exit"].format(code=r["exit_code"]),
                          "muted" if r["exit_code"] == 0 else "error"))
        if r.get("truncated"):
            notes.append((W["r.truncated"], "warn"))
        out, err = _s(r.get("stdout")), _s(r.get("stderr"))
        if out:
            blocks.append((W["r.output"], out, ""))
        if err:
            blocks.append((W["r.why"] if r.get("denied") else W["r.stderr"], err,
                           "warn" if r.get("denied") else ""))
        if not out and not err and not r.get("background") and not r.get("error") \
                and not r.get("denied") and r.get("exit_code") is not None:
            blocks.append((W["r.output"], W["r.no_output"], ""))
    elif tool == "python":                                           # python()
        code = r.get("exit_code", r.get("returncode"))
        if code is not None:
            notes.append((W["r.exit"].format(code=code), "muted" if code == 0 else "error"))
        if r.get("timed_out"):
            notes.append((W["r.py_timed_out"], "error"))
        if _s(r.get("stdout")):
            blocks.append((W["r.output"], r["stdout"], ""))
        if _s(r.get("stderr")):
            blocks.append((W["r.stderr"], r["stderr"], ""))
    elif tool in _FILE_TOOLS:                                        # files()
        if r.get("unchanged"):
            notes.append((W["r.unchanged"], "muted"))
        if _s(r.get("changed")):
            blocks.append((W["r.changed"], r["changed"], ""))
        if isinstance(r.get("content"), str):
            if r.get("total_lines") is not None:
                notes.append((W["r.lines"].format(start=r.get("start_line") or 1,
                                                  end=r.get("end_line") or r["total_lines"],
                                                  total=r["total_lines"]), "muted"))
            if r.get("truncated"):
                notes.append((W["r.longer"], "warn"))
            blocks.append((W["r.content"], r["content"] or W["r.empty_file"], ""))
        if isinstance(r.get("entries"), list):
            blocks.append((W["r.entries"],
                           "\n".join(str(e) for e in r["entries"]) or W["r.empty_folder"], ""))
    else:                                                            # generic()
        for key in ("content", "text", "output", "body", "report", "result"):
            if _s(r.get(key)):
                blocks.append((W["r.result"], r[key], ""))
                more = _rest(r, ("ok", key, "error", "hint", "note", "warning", "screenshot_b64"))
                if more:
                    blocks.append((W["r.more"], _pretty(more), ""))
                break
        else:
            more = _rest(r, ("ok", "error", "hint", "note", "warning", "screenshot_b64"))
            if more:
                blocks.append((W["r.result"], _pretty(more), ""))
    if _s(r.get("error")) and not any(label == W["r.error"] for label, _, _ in blocks):
        blocks.append((W["r.error"], r["error"], "error"))
    if _s(r.get("warning")):
        notes.append((r["warning"], "warn"))
    for key in ("hint", "note"):
        if _s(r.get(key)):
            notes.append((r[key], "muted"))
    return notes, blocks


def duration(ms: int) -> str:
    """As the web's action row says it (ToolAction.fmtMs): `340ms`, `1.2s`."""
    return f"{ms}ms" if ms < 1000 else f"{ms / 1000:.1f}s"


def pretty_args(args: str) -> str:
    """The arguments as indented JSON when they are JSON, else as they came."""
    try:
        return json.dumps(json.loads(args), indent=2, ensure_ascii=False)
    except ValueError:
        return args


@dataclass
class _Agent:
    playbook: str
    task: str
    started: float
    branch: str = ""          # a writer of a concurrent turn works on its own branch (feat/parallel)
    calls: int = 0
    status: str = ""          # "" while it runs; then done | error | stopped
    landing: bool = False     # finished, waiting its turn to land (parallel C3): not running, not done
    result: str = ""
    ended: float | None = None


class Renderer:
    def __init__(self, console: Console, *, theme: CliTheme | None = None,
                 clock: Callable[[], float] = time.monotonic, session_id: str | None = None,
                 max_fps: float = MAX_FPS) -> None:
        self.console = console
        self.theme = theme or load_theme()
        self.clock = clock
        self.session_id = session_id
        self.plain = not console.is_terminal or console.is_dumb_terminal
        self._min_interval = 1.0 / max_fps
        self._rich_theme = self.theme.rich_theme
        self._syntax = None                    # the code-block theme, built with the first answer
        self._draft = ""                       # the main answer as it streams
        self._tools: dict[str, _Tool] = {}     # main tool calls waiting for their result
        self._agents: dict[str, _Agent] = {}   # the current group of sub-agents
        # Second opinions this run opened (playbook "second-opinion"): their one note — the review
        # and its citation warning — is printed, though it is stamped with the sub-agent's id. Kept
        # apart from `_agents` because the note comes after the row has settled and left the group.
        self._reviews: set[str] = set()
        self._calls: deque[ToolCall] = deque(maxlen=KEPT_CALLS)   # oldest first, for ctrl+o
        self._working_since: float | None = None
        self._queued_since: float | None = None    # sent, waiting in the server's queue
        self._run_tokens = 0                   # what this run's model calls processed
        self._header: HeaderInfo | None = None     # the header, while it is the live element
        self._header_since = 0.0
        self._header_role = ""                 # the wordmark colour last drawn
        self._info: HeaderInfo | None = None   # the latest header data (the status line's slots)
        # each server's (running, queued) model calls as the server reports them; None = an older
        # server that does not, and the meters count this session's own sub-agents instead
        self._load: Load | None = None
        self._ctx: tuple[int, int] | None = None   # the session's context: (used, window)
        self._plan: tuple[int, int] | None = None  # the plan's tasks: (done, total)
        self._plan_holds = True                # False: the web would say the plan does not hold
        self._busy: tuple[str, float] | None = None   # a command's spinner line: (text, since)
        self._switches: tuple[bool, bool] = (False, False)   # (approve-all, plan-mode), as the
        #                                      session's record says — set by the loop, never kept
        self._choices: dict = {}               # the session's composer choices (/think, /verify)
        self._live: Live | None = None
        self._paused = False                   # a question has the screen: no Live region
        self._last_refresh = float("-inf")
        self._last_kind: str | None = None

    # ---- public -----------------------------------------------------------------
    @property
    def working(self) -> bool:
        return self._working_since is not None

    @property
    def queued(self) -> bool:
        return self._queued_since is not None

    def set_busy(self, text: str | None) -> None:
        """A command waits on something slow (`/model`'s lists, `/servers test`): one spinner line
        says what, until it is set to None."""
        self._busy = (text, self.clock()) if text else None
        self._refresh(force=True)

    def set_load(self, load: "Load | None") -> None:
        """Each server's in-flight calls, as the server reported them last (None: it does not):
        what the header's and the status line's meters fill from now on."""
        self._load = dict(load) if load is not None else None
        if self._header is not None:
            self._refresh(force=True)

    def running_agents(self) -> int:
        """Sub-agents of this session still running — what the slot meters fill."""
        return self._running()

    def set_queued(self, on: bool) -> None:
        """A message the server accepted but has not started (it waits behind the run in
        progress): the working line says so until the run starts."""
        if on and self._queued_since is None:
            self._queued_since = self.clock()
        elif not on:
            self._queued_since = None
        self._refresh(force=True)

    def user(self, text: str) -> None:
        """Echo what the person sent: `› …`."""
        line = Text()
        line.append("›", self._c("accent"))
        line.append(" " + text)
        self._commit([line], "user")

    def failure(self, text: str) -> None:
        """A run's failure: `✗ …` — the line the live run_error draws, and a resumed `error` row."""
        line = Text("✗ ", style=self._c("error"))
        line.append(strip_credentials(text or ""), style=self._c("error"))
        self._commit([line], "error")

    def handle(self, event: dict) -> None:
        sid = event.get("session_id")
        if sid and sid != self.session_id:     # not ours — nor anyone's while we have none
            return
        t = event.get("type")
        if event.get("delegation_id"):
            self._sub_agent_event(t, event)
            return
        fn = getattr(self, f"_on_{t}", None)
        if fn is not None:
            fn(event)

    def tick(self) -> None:
        """Turn the spinners, step the wordmark's colour and draw any streamed text the throttle
        held back."""
        if self._header_only() and wordmark_role(self.clock() - self._header_since) == \
                self._header_role:
            return          # a header alone changes only when its colour steps: no redraw
        self._refresh()

    # ---- the header -----------------------------------------------------------------
    def show_header(self, info: HeaderInfo) -> None:
        """Make the header the live element: its wordmark cycles colour in steps until the first
        line goes to scrollback, which takes the header with it, static. Call it before the server
        has answered (an empty `HeaderInfo` paints `…`) and `update_header` when it has."""
        self._header = self._info = info
        self._header_since = self.clock()
        self._refresh(force=True)

    def update_header(self, info: HeaderInfo) -> None:
        self._info = info
        if self._header is not None:
            self._header = info
            self._refresh(force=True)

    def commit_header(self) -> None:
        """Put the header in scrollback now (static) — e.g. before the prompt takes the screen."""
        if self._header is None:
            return
        info, self._header = self._header, None
        if self.plain:
            lines: list[RenderableType] = [Text(ln) for ln in header_lines(
                info, self._running(), self._load)]
        else:
            lines = [render_header(info, self.theme, self.console, running=self._running(),
                                   load=self._load)]
        self._commit(lines, "header")

    # ---- what the session loop changes ------------------------------------------------
    def set_theme(self, theme: CliTheme) -> None:
        """Draw with `theme` from now on (`/theme`, or the server's `ui_theme` once it answers).
        What is already in scrollback keeps the colours it was printed in."""
        self.theme = theme
        self._rich_theme = theme.rich_theme
        self._syntax = None
        self._refresh(force=True)

    def switch_session(self, session_id: str | None) -> None:
        """Follow another session (`/new`, `/resume`): its events from now on, and none of the
        previous session's context, plan, or kept tool calls."""
        self.session_id = session_id
        self._calls.clear()
        self._ctx = None
        self._plan = None
        self._plan_holds = True
        self._switches = (False, False)
        self._choices = {}

    def say(self, lines: list[RenderableType], kind: str = "info") -> None:
        """Lines of the session's own (a command's answer), to scrollback like any other block."""
        self._commit(list(lines), kind)

    # ---- the kept tool calls (ctrl+o, /expand) ------------------------------------------
    def recent_calls(self) -> list[ToolCall]:
        """The last KEPT_CALLS tool calls of this session's runs and their sub-agents', the most
        recent (by when it started) first."""
        return list(reversed(self._calls))

    def call_labels(self) -> list[str]:
        """Each kept call as its one-line label (`shell(npm test)`), the most recent first."""
        return [f"{display_tool(c.tool)}({tool_args(c.tool, c.args)})"
                for c in self.recent_calls()]

    def expand(self, n: int = 1) -> bool:
        """Print the n-th most recent tool call in full, above the live region when there is one.
        False when there is no such call."""
        calls = self.recent_calls()
        if not 1 <= n <= len(calls):
            return False
        self._commit(self._expanded(calls[n - 1]), "expanded")
        return True

    def _expanded(self, call: ToolCall) -> list[RenderableType]:
        """The call's line as scrollback shows it, then all of what it was asked (indented JSON)
        and all of what it answered (markdown), then how it ended and how long it took."""
        from rich.padding import Padding

        dot = {"running": "accent", "done": "ok", WORDS["failed"]: "error"}.get(call.status, "dim")
        head = self._tool_line(_Tool(call.tool, call.args), dot)
        head.no_wrap = False                   # the one-line label, but never cut off here
        lines: list[RenderableType] = [head]
        if call.args.strip():
            lines.append(Text(_indent(pretty_args(call.args)), style=self._c("muted")))
        if call.summary.strip():
            # markdown on a terminal; a pipe gets the text as it came, with nothing padded
            lines.append(Text(_indent(call.summary.strip())) if self.plain else
                         Padding(self._markdown(call.summary), (0, 0, 0, 2)))
        notes, blocks = result_view(call.tool, call.result)
        for text, role in notes:
            lines.append(Text("  " + text, style=self._c(role)))
        for label, text, role in blocks:
            if len(text) > SHOWN_CHARS:
                text = text[:SHOWN_CHARS] + "\n" + WORDS["r.cut"].format(n=SHOWN_CHARS)
            lines.append(Text("  " + label, style=self._c("dim")))
            lines.append(Text(_indent(text.rstrip("\n") or " ", "    "),
                              style=self._c(role) if role else None))
        foot = [call.status] + ([duration(call.ms)] if call.ms is not None else [])
        if call.delegation_id:
            foot.append(WORDS["in_agent"].format(agent=call.agent or WORDS["agent"]))
        foot_line = Text("  ")
        foot_line.append(foot[0], style=self._c("error" if dot == "error" else "dim"))
        foot_line.append("".join(" · " + part for part in foot[1:]), style=self._c("dim"))
        lines.append(foot_line)
        return lines

    def _keep_start(self, e: dict, agent: str) -> None:
        if (e.get("tool") or "") in _CHECKLIST_TOOLS:
            return
        self._calls.append(ToolCall(call_id=str(e.get("id") or ""), tool=e.get("tool") or "",
                                    args=e.get("args_raw") or "",
                                    delegation_id=e.get("delegation_id") or None, agent=agent))

    def _keep_result(self, e: dict) -> None:
        if (e.get("tool") or "") in _CHECKLIST_TOOLS:
            return
        key = (str(e.get("id") or ""), e.get("delegation_id") or None)
        call = next((c for c in reversed(self._calls) if (c.call_id, c.delegation_id) == key),
                    None)
        if call is None:                       # its start went by before we were looking
            call = ToolCall(call_id=key[0], tool=e.get("tool") or "", args="",
                            delegation_id=key[1])
            self._calls.append(call)
        call.summary = e.get("summary") or ""
        call.result = e.get("result") if isinstance(e.get("result"), dict) else None
        call.status = WORDS["done"] if e.get("ok") else WORDS["failed"]
        ms = e.get("ms")
        call.ms = int(ms) if isinstance(ms, (int, float)) else None

    # ---- the status line ------------------------------------------------------------
    def set_plan(self, done: int, total: int, *, holds: bool = True) -> None:
        """The plan's progress (`header.plan_progress` over `GET /api/sessions/<id>/blueprint`,
        which the session loop fetches on `blueprint_updated`); total 0 = no plan. `holds` False
        (a milestone that does not hold or is unjudged, a missing deliverable) draws it in warn."""
        self._plan = (done, total) if total else None
        self._plan_holds = holds

    def set_switches(self, approve_all: bool, plan_mode: bool) -> None:
        """The session's two switches, as its record says now (the loop re-reads them with the
        record: on a switch of session, a list of sessions, and a switch's own answer)."""
        self._switches = (bool(approve_all), bool(plan_mode))

    def set_choices(self, fields: dict) -> None:
        """The session's composer choices (`/think`, `/verify`), as the tasks POST names them:
        each shown while it is set, like the web's pills."""
        self._choices = dict(fields)

    def _marks(self) -> list[tuple[str, str]]:
        marks = []
        if self._switches[0]:
            marks.append((WORDS["approve_all"], "warn"))    # python/shell run without asking
        if self._switches[1]:
            marks.append((WORDS["plan_mode"], "accent"))
        if self._choices.get("reasoning_effort"):
            marks.append((WORDS["think"].format(level=self._choices["reasoning_effort"]), "accent"))
        if "verify" in self._choices:
            marks.append((WORDS["verify"].format(state="on" if self._choices["verify"] else "off"),
                          "accent"))
        return marks

    def status_line(self) -> Text:
        """`? shortcuts · approve-all · ctx 184k/850k · slots ▮▮▯▯ · plan 3/8 · tokyo night`, for
        under the prompt. Slots are those of the server sub-agents run on: the calls it serves
        now when the server reports its load, else the sub-agents this session has running."""
        info = self._info
        filled = (slots(info, info.agent_server, self._running(), self._load), info.agent_parallel) \
            if info and info.agent_parallel else None
        return status_line(self.theme, ctx=self._ctx, slots=filled, plan=self._plan, words=WORDS,
                           marks=self._marks(), plan_role="ok" if self._plan_holds else "warn")

    def status_ansi(self) -> str:
        """The status line as one line of terminal text — what prompt_toolkit's bottom toolbar
        takes (wrap it in `ANSI(...)`); plain text when the console is not a terminal."""
        line = self.status_line()
        if self.plain:
            return line.plain
        buf = Console(file=io.StringIO(), width=self.console.width, force_terminal=True,
                      color_system=self.console.color_system or "standard")
        buf.print(line, end="", no_wrap=True, overflow="ellipsis")
        return buf.file.getvalue()

    def _ansi(self, lines: list[RenderableType]) -> str:
        if not lines:
            return ""
        buf = Console(file=io.StringIO(), width=self.console.width, force_terminal=True,
                      color_system=self.console.color_system or "standard",
                      theme=self._rich_theme)
        buf.print(Group(*lines), no_wrap=True, overflow="ellipsis")
        return buf.file.getvalue()

    def pause(self) -> tuple[str, str]:
        """A question takes the screen: the live region goes, and stays away (the timer's ticks
        draw nothing) until `resume`. Returns what it showed, frozen, as terminal text — the calls
        still waiting and the sub-agents (for above the question) and the working line (for under
        it, as on the artboard)."""
        self._paused = True
        if self.plain:
            return "", ""
        now = self.clock()
        above = self._pending_tool_lines() + (self._agent_group(now) if self._agents else [])
        below = self._working_lines(now)
        self._stop_live()
        return self._ansi(above), self._ansi(below)

    def resume(self) -> None:
        """The question is answered: the live region comes back, drawn as things are now."""
        self._paused = False
        self._refresh(force=True)

    def close(self) -> None:
        """Commit what is left and take the live region away."""
        self._paused = False
        self.commit_header()
        self._settle()
        self._refresh(force=True)
        self._stop_live()

    def _stop_live(self) -> None:
        if self._live is not None:
            with self.console.use_theme(self._rich_theme):
                self._live.update(Text(""), refresh=False)
                self._live.stop()
            self._live = None

    # ---- events -----------------------------------------------------------------
    def _sub_agent_event(self, t: str | None, e: dict) -> None:
        # A sub-agent's work is one line: its steps count there, its voice stays in its thread.
        agent = self._agents.get(e["delegation_id"])
        if t == "tool_call_start":
            self._keep_start(e, agent.playbook if agent is not None else "")
            if agent is not None:
                agent.calls += 1
                self._refresh()
        elif t == "tool_call_result":
            self._keep_result(e)
        elif t == "token_usage":
            self._on_token_usage(e)         # its model calls are this turn's work too
        elif t == "notice" and e["delegation_id"] in self._reviews:
            # The second opinion's report is a note for the person, not a step of its own; any other
            # sub-agent's notice stays in its thread.
            self._on_notice(e)
        # its context_usage is ITS window, never the session's

    def _on_run_started(self, e: dict) -> None:
        self._queued_since = None
        if self._working_since is None:
            self._working_since = self.clock()
            self._run_tokens = 0
        self._refresh(force=True)

    def _on_token_usage(self, e: dict) -> None:
        if self._working_since is None:
            return
        self._run_tokens += int(e.get("prompt") or 0) + int(e.get("completion") or 0)
        self._refresh()

    def _on_context_usage(self, e: dict) -> None:
        # ContextUsage carries no delegation_id, so a sub-agent's window arrives untagged. While
        # one runs the main run is waiting on it: an untagged window then is the sub-agent's. One
        # waiting to land is still unsettled — its verdict may yet run — so it counts here.
        if any(not a.status for a in self._agents.values()):
            return
        self._ctx = (int(e.get("used") or 0), int(e.get("limit") or 0))

    def _on_assistant_token(self, e: dict) -> None:
        self._draft += e.get("delta") or ""
        self._refresh()

    def _on_assistant_message_complete(self, e: dict) -> None:
        self._draft = ""
        content = e.get("content") or ""
        if e.get("internal") or not content.strip():   # a control signal is never shown raw
            self._refresh(force=True)
            return
        self._commit([self._markdown(content)], "message")

    def _on_tool_call_start(self, e: dict) -> None:
        tool = e.get("tool") or ""
        thought = self._draft.strip()
        self._draft = ""
        if tool not in _CHECKLIST_TOOLS:
            self._tools[e.get("id") or ""] = _Tool(tool, e.get("args_raw") or "")
            self._keep_start(e, "")
        if thought and not _looks_like_tool_call(thought):
            self._commit([self._markdown(thought)], "message")
        else:
            self._refresh(force=True)

    def _on_tool_call_progress(self, e: dict) -> None:
        pending = self._tools.get(e.get("id") or "")
        if pending is not None:
            pending.progress = e.get("text") or ""
            self._refresh()

    def _on_tool_call_result(self, e: dict) -> None:
        tool = e.get("tool") or ""
        pending = self._tools.pop(e.get("id") or "", None)
        if tool in _CHECKLIST_TOOLS:
            self._refresh(force=True)
            return
        self._keep_result(e)
        pending = pending or _Tool(tool, "")
        ok = bool(e.get("ok"))
        lines = [self._tool_line(pending, "ok" if ok else "error")]
        summary = _first_line(e.get("summary") or "")
        if summary:
            lines.append(self._result_line(summary, None if ok else "error"))
        self._commit(lines, "tool")

    def _on_delegation_started(self, e: dict) -> None:
        if e.get("playbook") == "second-opinion" and e.get("id"):
            self._reviews.add(e["id"])
        agent = _Agent(
            playbook=e.get("playbook") or e.get("role") or e.get("employee") or WORDS["agent"],
            task=_one_line(e.get("task") or ""), started=self.clock(),
            branch=str(e.get("branch") or ""))
        self._agents[e.get("id") or ""] = agent
        if self.plain:
            self._commit([self._agent_line(agent, self.clock())], "agents")
        else:
            self._refresh(force=True)

    def _on_delegation_landing(self, e: dict) -> None:
        # Finished, not landed (parallel C3): its spinner stops — it is not working any more — and
        # it stays unsettled until `delegation_complete` says whether it landed.
        agent = self._agents.get(e.get("id") or "")
        if agent is None or agent.status:
            return
        agent.landing = True
        agent.result = e.get("result") or agent.result
        if self.plain:
            self._commit([self._agent_line(agent, self.clock())], "agents")
        else:
            self._refresh(force=True)

    def _on_delegation_complete(self, e: dict) -> None:
        agent = self._agents.get(e.get("id") or "")
        if agent is None:
            return
        agent.status = e.get("status") or ("done" if e.get("ok", True) else "error")
        agent.result = e.get("result") or agent.result   # what it reported when it came to land
        agent.landing = False
        agent.ended = self.clock()
        if self.plain:
            self._agents.pop(e.get("id") or "", None)
            self._commit([self._agent_line(agent, agent.ended)], "agents")
            return
        if all(a.status for a in self._agents.values()):
            group = self._agent_group(self.clock())
            self._agents.clear()
            self._commit(group, "agents")
        else:
            self._refresh(force=True)

    def _on_notice(self, e: dict) -> None:
        msg = strip_credentials(e.get("message") or "").strip()
        if msg:
            self._commit([Text(msg, style=self._c("dim"))], "notice")

    def _on_run_finished(self, e: dict) -> None:
        self._settle()
        self._close_agents()
        self._working_since = None
        self._refresh(force=True)

    def _on_run_error(self, e: dict) -> None:
        self._settle()
        self._close_agents()
        self._working_since = None
        self.failure(e.get("message") or "")

    # behaviour_spoke and every event not handled above print nothing.

    def _settle(self) -> None:
        """A run is over: what streamed without a closing message, and a call whose result never
        came, go to scrollback as they are."""
        draft, self._draft = self._draft.strip(), ""
        if draft and not _looks_like_tool_call(draft):
            self._commit([self._markdown(draft)], "message")
        for call in self._calls:          # over without a result: it never said how it ended
            if call.status == "running":
                call.status = WORDS["no_result"]
        if self._tools:
            unfinished = [self._tool_line(t, "dim") for t in self._tools.values()]
            self._tools.clear()
            self._commit(unfinished, "tool")

    def _close_agents(self) -> None:
        """The main run is over, so its sub-agents are too: one that never reported its end (no
        `delegation_complete` — a stop, a crash) is closed as stopped here, or it would spin on in
        the next turn's live region."""
        if not self._agents:
            return
        now = self.clock()
        for a in self._agents.values():
            if not a.status:
                a.status, a.ended = "stopped", now
        if self.plain:
            lines = [self._agent_line(a, now) for a in self._agents.values()]
        else:
            lines = self._agent_group(now)
        self._agents.clear()
        self._commit(lines, "agents")

    # ---- lines --------------------------------------------------------------------
    def _c(self, role: str):
        return self.theme.style(role)

    def _markdown(self, text: str) -> RenderableType:
        if self.plain:
            return Text(text.strip())
        if self._syntax is None:
            self._syntax = self.theme.syntax_theme
        return _markdown_class()(text, code_theme=self._syntax, hyperlinks=False)

    def _tool_line(self, t: _Tool, dot: str) -> Text:
        name = display_tool(t.tool)
        mark = "✗" if self.plain and dot == "error" else "●"
        budget = self.console.width - len(name) - 4
        line = Text(no_wrap=True, overflow="ellipsis")
        line.append(mark, self._c(dot))
        line.append(" ")
        line.append(name, self._c("tool"))
        line.append("(", self._c("dim"))
        line.append(_clip(tool_args(t.tool, t.args), budget))
        line.append(")", self._c("dim"))
        return line

    def _result_line(self, text: str, role: str | None) -> Text:
        line = Text("  ⎿  ", style=self._c("dim"), no_wrap=True, overflow="ellipsis")
        line.append(_clip(text, self.console.width - 5), self._c(role or "dim"))
        return line

    def _agent_line(self, a: _Agent, now: float) -> Text:
        """`  ⠋  research   <task>   12 kald · 0:41` while it runs; `✓`/`✗`/`■` and what it
        concluded once it has finished. Plain mode prints a `◆` line when one starts."""
        if not a.status and a.landing:
            glyph, role, meta = "▪", "tool", WORDS["landing"]   # the web's LANDING_GLYPH (status.ts)
        elif not a.status:
            glyph, role = ("◆" if self.plain else self._frame(now)), "agent"
            meta = "" if self.plain else f"{_calls(a.calls)} · {elapsed(now - a.started)}"
        else:
            glyph, role = {"done": ("✓", "ok"), "stopped": ("■", "warn")}.get(a.status, ("✗", "error"))
            what = _clip(_first_line(a.result), 40) or {
                "stopped": WORDS["stopped"], "error": WORDS["failed"],
            }.get(a.status, _calls(a.calls))
            meta = f"{what} · {elapsed((a.ended or now) - a.started)}"
        playbook = f"  {a.playbook[:10].ljust(10)} "
        budget = self.console.width - 3 - len(playbook) - (len(meta) + 3 if meta else 0)
        line = Text(no_wrap=True, overflow="ellipsis")
        line.append("  ")
        line.append(glyph, self._c(role))
        line.append(playbook)
        # the sub-agent's branch, dim after its task, when there is room for both
        branch = f"  {a.branch}" if a.branch else ""
        if branch and budget - len(branch) < _MIN_TASK:
            branch = ""
        line.append(_clip(a.task, budget - len(branch)))
        if branch:
            line.append(branch, self._c("dim"))
        if meta:
            line.append("   ")
            line.append(meta, self._c("dim"))
        return line

    def _agent_group(self, now: float) -> list[Text]:
        agents = list(self._agents.values())
        lines: list[Text] = []
        if len(agents) >= 2:
            running = sum(1 for a in agents if not a.status and not a.landing)
            head = WORDS["agents"].format(n=len(agents))
            if running >= 2:
                head += " " + WORDS["concurrent"]
            lines.append(Text(f"◆ {head}", style=self._c("agent")))
        lines.extend(self._agent_line(a, now) for a in agents)
        return lines

    def _header_only(self) -> bool:
        return (self._header is not None and not self._tools and not self._agents
                and self._working_since is None and self._queued_since is None
                and self._busy is None and not self._draft.strip())

    def _running(self) -> int:
        """Sub-agents of this session still running (one waiting to land is not: it holds no slot)."""
        return sum(1 for a in self._agents.values() if not a.status and not a.landing)

    def _frame(self, now: float) -> str:
        return SPINNER[int(now / FRAME_SECONDS) % len(SPINNER)]

    def _working_line(self, now: float) -> Text:
        since = now if self._working_since is None else self._working_since
        dots = "." * ((int(round((now - since) * 1000)) // DOT_MS) % 4)
        line = Text(no_wrap=True, overflow="ellipsis")
        line.append(self._frame(now), self._c("accent"))
        line.append(" ")
        line.append(WORDS["thinking"] + dots.ljust(3), self._c("accent"))
        tokens = f" · {short_count(self._run_tokens)} {WORDS['tokens']}" if self._run_tokens else ""
        line.append(f" ({elapsed(now - since)}{tokens} · {WORDS['interrupt']})", self._c("dim"))
        return line

    def _working_lines(self, now: float) -> list[Text]:
        if self._working_since is not None:
            return [self._working_line(now)]
        if self._queued_since is not None:
            line = Text(no_wrap=True, overflow="ellipsis")
            line.append(self._frame(now), self._c("dim"))
            line.append(" ")
            line.append(WORDS["queued"], self._c("muted"))
            line.append(f" ({elapsed(now - self._queued_since)} · {WORDS['unqueue']})",
                        self._c("dim"))
            return [line]
        if self._busy is not None:
            text, since = self._busy
            line = Text(no_wrap=True, overflow="ellipsis")
            line.append(self._frame(now), self._c("accent"))
            line.append(" ")
            line.append(text, self._c("muted"))
            line.append(f" ({elapsed(now - since)})", self._c("dim"))
            return [line]
        return []

    # ---- the live region --------------------------------------------------------------
    def _pending_tool_lines(self) -> list[RenderableType]:
        tools: list[RenderableType] = []
        for t in self._tools.values():
            tools.append(self._tool_line(t, "dim"))
            if t.progress:
                tools.append(self._result_line(_first_line(t.progress), None))
        return tools

    def _live_renderable(self, now: float) -> RenderableType | None:
        tools = self._pending_tool_lines()
        agents = self._agent_group(now) if self._agents else []
        working = self._working_lines(now)
        sections: list[tuple[str, list[RenderableType]]] = [
            (kind, part) for kind, part in (("tool", tools), ("agents", agents), ("working", working))
            if part]
        if self._header is not None:
            self._header_role = wordmark_role(now - self._header_since)
            sections.insert(0, ("header", [render_header(
                self._header, self.theme, self.console, role=self._header_role,
                running=self._running(), load=self._load)]))
        if self._draft.strip():
            others = len(tools) + len(agents) + len(working) + len(sections) + 2
            if self._header is not None:          # the box: project + model rows + 2 borders
                others += 1 + max(1, len(self._header.rows)) + 2
            tail = _Tail(self._markdown(self._draft), self.console.height - others - 1)
            sections.insert(1 if self._header is not None else 0, ("message", [tail]))
        if not sections:
            return None
        items: list[RenderableType] = []
        for i, (kind, part) in enumerate(sections):
            # the live region is spaced like scrollback: it reads as the block that comes next
            if i or self._needs_gap(kind):
                items.append(Text(""))
            items.extend(part)
        return Group(*items)

    def _refresh(self, force: bool = False) -> None:
        if self.plain or self._paused:
            return
        now = self.clock()
        if not force and now - self._last_refresh < self._min_interval:
            return
        self._last_refresh = now
        renderable = self._live_renderable(now)
        with self.console.use_theme(self._rich_theme):
            if renderable is None:
                if self._live is not None:
                    self._live.update(Text(""), refresh=False)
                    self._live.stop()
                    self._live = None
                return
            if self._live is None:
                self._live = Live(renderable, console=self.console, auto_refresh=False,
                                  transient=True, redirect_stdout=False, redirect_stderr=False,
                                  vertical_overflow="crop")
                self._live.start(refresh=True)
            else:
                self._live.update(renderable, refresh=True)

    # ---- scrollback -------------------------------------------------------------------
    def _needs_gap(self, kind: str) -> bool:
        last = self._last_kind
        return last is not None and (kind != last or kind in ("message", "user", "expanded",
                                                               "plan", "improve"))

    def _commit(self, lines: list[RenderableType], kind: str) -> None:
        """Print finished lines above the live region, once. A blank line separates blocks of a
        different kind; consecutive tool calls (or notices, or sub-agent groups) stay together."""
        if kind != "header":
            self.commit_header()        # the first line to scrollback takes the header with it
        items = list(lines)
        if self._needs_gap(kind):
            items.insert(0, Text(""))
        self._last_kind = kind
        with self.console.use_theme(self._rich_theme):
            if self._live is not None:
                # The live region must not show what is being committed, not even for one frame.
                # A print redraws the live region from its LAST refresh (rich keeps the rendered
                # renderable, not the one `update(refresh=False)` set), so redraw it first.
                self._live.update(self._live_renderable(self.clock()) or Text(""), refresh=True)
            self.console.print(Group(*items), soft_wrap=self.plain)
        self._refresh(force=True)
