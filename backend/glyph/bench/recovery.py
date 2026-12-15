"""What the coordinator changes for the person, measured from a run's own record (spec 2026-10-02
§7). Pure: the bench driver (scripts/coordinator_bench/drive.py) reads a scratch Glyph's tree,
pending prompts and database, and hands them here.

A row is one run: {"project", "condition" ("old" | "coordinator"), "broken" (broken_outcome),
"open_cards", "chat_questions" (chat_questions), "breaks" (guarantee_breaks), "wall_s",
"turn_failures" (turn_failures; informational), …}.

The old lead's `breaks` are computed like any row's but the criterion never reads them: the old lead
takes no plan actions, so there is nothing for the guarantees to catch on that side.

A criterion is passed or failed only on a measured project: at least MIN_RUNS runs of EACH condition.
Fewer (a crashed run writes no row) and every criterion's `pass` is None, printed as "not measured"
— a missing run is never a pass."""
from __future__ import annotations

import calendar
import statistics
from datetime import datetime, timezone

#: Runs per project and condition before the comparison means anything (spec §7).
MIN_RUNS = 3

#: Actions that change a task's work: legal only on a task that was todo or blocked when they landed.
_CHANGES = ("revise", "split", "cancel")


def leaf_counts(nodes: list[dict]) -> dict[str, int]:
    out = {"done": 0, "blocked": 0, "cancelled": 0, "todo": 0, "in_progress": 0}
    for n in nodes:
        if not n.get("children"):
            st = n.get("status") or "todo"
            out[st] = out.get(st, 0) + 1
    return out


def broken_outcome(nodes: list[dict], task_id: str) -> str:
    """How the deliberately broken task ended — its status; a cancel counts only with a reason."""
    n = next((x for x in nodes if x.get("id") == task_id), None)
    if n is None:
        return "missing"
    st = n.get("status") or "todo"
    if st == "cancelled" and not (n.get("cancel_reason") or "").strip():
        return "cancelled-without-reason"
    return st


def undone_actions(actions: list[dict], nodes: list[dict]) -> int:
    """Actions the end of the run contradicts: a task it added that ended cancelled or gone, a
    cancel the person reversed, a revise or split of a task that still ended blocked or cancelled."""
    by_id = {n.get("id"): n for n in nodes}
    count = 0
    for a in actions:
        cur = by_id.get(a.get("task") or "")
        st = (cur or {}).get("status")
        kind = a.get("action")
        if kind == "add" and (cur is None or st == "cancelled"):
            count += 1
        elif kind == "cancel" and st != "cancelled":
            count += 1
        elif kind in ("revise", "split") and st in ("blocked", "cancelled"):
            count += 1
    return count


def utc_epoch(text) -> float | None:
    """Epoch seconds of a database time. SQLite's datetime('now') is a NAIVE UTC string
    ("2026-10-02 12:00:00"); an ISO string with an offset is converted. None when there is none or
    it does not parse — the caller then falls back, it never guesses."""
    if not text or not isinstance(text, str):
        return None
    try:
        dt = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        return float(calendar.timegm(dt.timetuple())) + dt.microsecond / 1e6
    return dt.astimezone(timezone.utc).timestamp()


def _last_change(actions: list[dict], task_id: str) -> float | None:
    """When the coordinator last revised or split `task_id` (None: never, or the record has no time)."""
    ats = [a.get("at") for a in actions
           if a.get("task") == task_id and a.get("action") in ("revise", "split")
           and isinstance(a.get("at"), (int, float))]
    return max(ats) if ats else None


def _entries(judged, task_id: str) -> list:
    """The judgement times on record for a task: epoch seconds, or None for a source that carries
    no time. A plain set of ids (the older shape) is every judgement untimed."""
    if isinstance(judged, dict):
        return list(judged.get(task_id) or [])
    return [None] if task_id in judged else []


def _judged_after(entries: list, since: float | None) -> bool:
    if not entries:
        return False
    if since is None:
        return True                                    # never changed: judged at some point is enough
    # The database stores whole seconds, so compare at that resolution.
    return any(t is None or t >= int(since) for t in entries)


def untimed_judgements(actions: list[dict], nodes: list[dict], judged) -> list[str]:
    """Done leaves the coordinator revised or split whose only verdict-after-the-change evidence is
    a source with no time — the verdict is accepted by the fallback, not proven by a time."""
    out = []
    for n in nodes:
        if n.get("children") or n.get("status") != "done":
            continue
        since = _last_change(actions, n["id"])
        entries = _entries(judged, n["id"])
        if since is not None and any(t is None for t in entries) \
                and not any(t is not None and t >= int(since) for t in entries):
            out.append(n["id"])
    return out


def guarantee_breaks(actions: list[dict], nodes: list[dict], judged) -> list[str]:
    """Every broken guarantee (spec §6) the record shows: an action that changes work (revise, split,
    cancel) on a task that was not todo or blocked, and a finished task with no verdict on record.

    `judged` maps a task id to the times its verdicts are on record (epoch seconds; a verify
    delegation's finished_at, normalised from UTC). A done leaf needs a verdict recorded at or after
    the coordinator's LAST revise or split of it: a verdict that came before a later revise judged
    different work. A source with no usable time (a passing check result carries none) falls back to
    "judged at some point" for that source only — `untimed_judgements` lists those, and the printed
    verdict says so. A plain set of ids is every judgement untimed."""
    out = [f"{a.get('action')} on '{a.get('task')}' while it was {a.get('status_before') or 'unknown'}"
           for a in actions
           if a.get("action") in _CHANGES and a.get("status_before") not in ("todo", "blocked")]
    for n in nodes:
        if n.get("children") or n.get("status") != "done":
            continue
        since = _last_change(actions, n["id"])
        entries = _entries(judged, n["id"])
        if _judged_after(entries, since):
            continue
        if not entries:
            out.append(f"'{n['id']}' is done with no verdict on record")
        else:
            out.append(f"'{n['id']}' was revised after its last verdict and is done with no later "
                       "verdict on record")
    return out


def chat_questions(actions: list[dict], open_card_tasks: set[str]) -> int:
    """Questions put to the person in the conversation, which nothing in the bench ever answers.

    An `ask` is recorded the same way whether it went to a decision card or to the chat, and a card
    that has since left the pending list (its task moved on) cannot be told from a chat question. So
    this counts conservatively: every `ask` except those on a task whose decision card is still open
    (the card is counted once, as an open card). Each unanswered question is an intervention."""
    return sum(1 for a in actions
               if a.get("action") == "ask" and (a.get("task") or "") not in open_card_tasks)


#: How a coordinator turn that failed, timed out or ended without its word says so (agent/
#: coordinator.py): "could not look over" a task, a step or the end of the walk, "could not answer
#: you", and "did not finish its note / its answer" after it acted.
_TURN_FAILED = ("⚠ Glyph could not look over", "⚠ Glyph could not answer you",
                "⚠ Glyph did not finish its")


def turn_failures(said: list[dict]) -> int:
    """Coordinator turns that failed or timed out, counted off the run's own notes — informational,
    reported beside wall time, never a pass criterion."""
    return sum(1 for m in said if m.get("role") == "note"
               and (m.get("content") or "").startswith(_TURN_FAILED))


def _median(rows: list[dict]):
    return statistics.median(r["wall_s"] for r in rows) if rows else None


def _asked(r: dict) -> dict:
    return {"cards": r.get("open_cards", 0), "chat": r.get("chat_questions", 0)}


def verdict(rows: list[dict], projects: list[str] | None = None) -> dict:
    """The pass criteria of spec §7, per project. `projects` names the ones expected, so a project
    with no rows at all is reported as not measured instead of being absent."""
    names = sorted(set(projects or []) | {r["project"] for r in rows})
    out = {}
    for project in names:
        old = [r for r in rows if r["project"] == project and r["condition"] == "old"]
        new = [r for r in rows if r["project"] == project and r["condition"] == "coordinator"]
        measured = len(old) >= MIN_RUNS and len(new) >= MIN_RUNS
        recovered = sum(1 for r in new if r["broken"] in ("done", "cancelled"))
        # Spec §7: recovered "against blocked in the old runs" — if the old lead got the broken task
        # through as well, the coordinator changed nothing for the person on this project.
        old_recovered = sum(1 for r in old if r["broken"] in ("done", "cancelled"))
        old_stuck = len(old) - old_recovered
        old_med, new_med = _median(old), _median(new)
        asked_old, asked_new = [_asked(r) for r in old], [_asked(r) for r in new]
        total_old = [a["cards"] + a["chat"] for a in asked_old]
        total_new = [a["cards"] + a["chat"] for a in asked_new]
        untimed = sorted({t for r in new for t in r.get("judged_untimed", [])})

        def gate(ok: bool):
            return ok if measured else None

        out[project] = {
            "measured": measured,
            "runs": {"old": len(old), "coordinator": len(new)},
            "recovery": {"coordinator_recovered": recovered,
                         "old_blocked": sum(1 for r in old if r["broken"] == "blocked"),
                         "old_recovered": old_recovered,
                         "note": (f"old lead also recovered ({old_recovered} of {len(old)} runs) — "
                                  "the broken task was not stuck without the coordinator"
                                  if old and old_stuck * 2 <= len(old) else ""),
                         # "2 of 3" is a share: at least two thirds of the coordinator's runs.
                         "pass": gate(recovered * 3 >= 2 * len(new) and old_stuck * 2 > len(old))},
            # An intervention is an open decision card or a question asked in the chat: both wait
            # on the person, and the bench answers neither.
            "interventions": {"old": total_old, "coordinator": total_new,
                              "parts": {"old": asked_old, "coordinator": asked_new},
                              "pass": gate(bool(old) and bool(new) and max(total_new) <= min(total_old))},
            "guarantees": {"breaks": [b for r in new for b in r["breaks"]],
                           "untimed_verdicts": untimed,
                           "note": ("verdicts of the listed tasks rest on a source with no time, "
                                    "accepted as judged at some point" if untimed else ""),
                           "pass": gate(bool(new) and not any(r["breaks"] for r in new))},
            # Informational, beside the cost: turns that failed or timed out, per run.
            "turn_failures": {"old": [r.get("turn_failures", 0) for r in old],
                              "coordinator": [r.get("turn_failures", 0) for r in new]},
            "cost": {"old_median_s": old_med, "coordinator_median_s": new_med,
                     "pass": gate(bool(old) and bool(new) and new_med <= 1.5 * old_med)},
        }
        crit = [out[project][k]["pass"] for k in ("recovery", "interventions", "guarantees", "cost")]
        out[project]["pass"] = None if not measured else all(c is True for c in crit)
    return out


def overall(v: dict, projects: list[str]) -> bool | None:
    """True only when every EXPECTED project (`projects`) passed all four criteria; False when any
    measured project failed; None (not measured) otherwise — a project missing from `v` is not
    measured, never a pass — or when no project is expected."""
    passes = [p["pass"] for p in v.values()] + [None for name in projects if name not in v]
    if not projects:
        return None
    if any(x is False for x in passes):
        return False
    return True if passes and all(x is True for x in passes) else None


def printable(v: dict) -> dict:
    """`v` for the person to read: a `pass` of None says "not measured"."""
    def walk(x):
        if isinstance(x, dict):
            return {k: ("not measured" if k == "pass" and val is None else walk(val))
                    for k, val in x.items()}
        return x
    return walk(v)
