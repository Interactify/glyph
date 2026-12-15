"""What a second check's verdicts do to a batch of model findings, and the log that keeps them.

A model's finding reaches the person's list only after a second model has tried to disprove it
(docs/harness.md, "Working on its own: the one work list"). The engine runs the check
(`Engine.check_findings`); this module decides what it means:

- `confirmed` is listable, with the verdict attached to the item (`source.check`).
- `refuted` / `unverified` from a run nobody asked for is HELD: not written to the ledger, but
  logged with its reason, so nothing vanishes silently.
- `refuted` / `unverified` in a `findings` run — the person asked to have these filed — is still
  listable, with the verdict attached. The person decides.
- A check that could not run lists nothing (it fails closed); every finding is logged `not_run`.

Measurements (scanners, the deterministic audit) are never checked: a measurement is its own proof.

Layer-pure: nothing here reaches the engine or the network; the log is one file on disk.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from glyph.knowledge.improve import Proposal

#: The log's file, in the project's Glyph dir.
CHECK_LOG = "finding_checks.jsonl"
#: The log keeps the last this-many rows.
MAX_ROWS = 2000
#: The verdict logged for a finding whose check could not run.
NOT_RUN = "not_run"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def apply_verdicts(proposals: list[Proposal], result, *, person_asked: bool,
                   at: str | None = None) -> tuple[list[Proposal], list[dict]]:
    """Split `proposals` by the check's `result` (a `second_opinion.CheckResult`) into what may be
    listed and what is held. Listable items are copies carrying `source.check = {verdict, cite, by,
    at, why}`; held items are `{id, title, verdict, why}`. Pure: `proposals` is not mutated."""
    when = at or _now()
    if getattr(result, "failed", ""):
        why = f"the second check could not run: {result.failed}"
        return [], [{"id": p.id, "title": p.title, "verdict": NOT_RUN, "why": why}
                    for p in proposals]
    listable: list[Proposal] = []
    held: list[dict] = []
    for p in proposals:
        v = (result.verdicts or {}).get(p.id)
        verdict = v.verdict if v is not None else "unverified"
        why = v.why if v is not None else "no verdict given"
        cite = v.cite if v is not None else ""
        if verdict == "confirmed" or person_asked:
            copy = Proposal.from_dict(p.to_dict())
            copy.source = {**(copy.source or {}),
                           "check": {"verdict": verdict, "cite": cite, "by": result.label,
                                     "at": when, "why": why}}
            listable.append(copy)
        else:
            held.append({"id": p.id, "title": p.title, "verdict": verdict, "why": why})
    return listable, held


#: Why a finding the check let through was still not listed — each said as what it is.
DUPLICATE = "duplicate"     # already on the board (the same id, or a similar title in its area)
FULL = "full"               # the list waiting for the person was full and it did not outrank


def check_rows(proposals: list[Proposal], result, listed: set[str], *,
               dropped: dict[str, str] | None = None, at: str | None = None) -> list[dict]:
    """One log row per finding: `{at, id, title, verdict, by, why, listed}`, plus `dropped` (DUPLICATE
    or FULL) for a finding the check let through that was not written. `listed` holds the ids that
    were actually written to the ledger."""
    when = at or _now()
    dropped = dropped or {}
    rows = []
    for p in proposals:
        if getattr(result, "failed", ""):
            verdict, why = NOT_RUN, f"the second check could not run: {result.failed}"
        else:
            v = (result.verdicts or {}).get(p.id)
            verdict = v.verdict if v is not None else "unverified"
            why = v.why if v is not None else "no verdict given"
        row = {"at": when, "id": p.id, "title": p.title, "verdict": verdict,
               "by": getattr(result, "label", "") or "", "why": why, "listed": p.id in listed}
        if not row["listed"] and p.id in dropped:
            row["dropped"] = dropped[p.id]
        rows.append(row)
    return rows


def list_checked(project_dir: str, proposals: list[Proposal], listable: list[Proposal], result, *,
                 clear=None, novel=None) -> tuple[int, dict[str, str]]:
    """Put the checked findings on the list: clear what the caller replaces (`clear(store) -> the
    remaining ledger`; None keeps the ledger), drop what is already there (`novel(kept, fresh)`), admit
    the rest within the attention cap, and log every verdict with the real reason anything the check
    let through was not listed. Returns (how many were written, id -> DUPLICATE | FULL).

    A check that could not run leaves the ledger exactly as it was — clearing earlier, checked
    findings for nothing would be a loss with no gain — and logs every finding `not_run`."""
    from glyph.improve.attention import AWAITING_CAP, admit
    from glyph.knowledge.improve import ProposalStore
    log = CheckLog(project_dir)
    if getattr(result, "failed", ""):
        log.append(check_rows(proposals, result, set()))
        return 0, {}
    store = ProposalStore(project_dir)
    kept = clear(store) if clear is not None else store.load()
    fresh = novel(kept, listable) if novel is not None else list(listable)
    try:
        from glyph.knowledge.business_picture import PictureStore
        picture = PictureStore(project_dir).load()
    except Exception:                                   # noqa: BLE001 — ranked without it
        picture = None
    outcome = admit(kept, fresh, cap=AWAITING_CAP, picture=picture)
    if outcome.changed:
        store.save(outcome.proposals)
    written = {n.id for n, _d in outcome.written}
    fresh_ids = {p.id for p in fresh}
    dropped: dict[str, str] = {p.id: DUPLICATE for p in listable if p.id not in fresh_ids}
    dropped.update({p.id: DUPLICATE for p in outcome.already})
    dropped.update({p.id: FULL for p in outcome.refused})
    log.append(check_rows(proposals, result, written, dropped=dropped))
    return len(written), dropped


class CheckLog:
    """`finding_checks.jsonl` in the project's Glyph dir: append-only, bounded to MAX_ROWS."""

    def __init__(self, project_dir: str):
        self.path = Path(project_dir) / CHECK_LOG

    def load(self) -> list[dict]:
        if not self.path.is_file():
            return []
        rows = []
        try:
            text = self.path.read_text(encoding="utf-8")
        except OSError:
            return []
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue          # a torn line is skipped, never a reason to lose the rest
            if isinstance(row, dict):
                rows.append(row)
        return rows

    def append(self, rows: list[dict]) -> None:
        if not rows:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as fh:
            for row in rows:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        kept = self.load()
        if len(kept) > MAX_ROWS:
            tmp = self.path.with_suffix(".jsonl.tmp")
            tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n"
                                   for r in kept[-MAX_ROWS:]), encoding="utf-8")
            tmp.replace(self.path)


def check_summary(counts: dict[str, int], label: str, *, person_asked: bool) -> str:
    """The clause a result or a log line adds: what the second check said. "" when it said nothing
    worth adding (everything confirmed)."""
    parts = []
    refuted, unverified = counts.get("refuted", 0), counts.get("unverified", 0)
    if refuted:
        parts.append(f"{refuted} refuted by the second check ({label})"
                     + (" — written with the verdict, for you to decide" if person_asked else ""))
    if unverified:
        parts.append(f"{unverified} could not be confirmed"
                     + (" — written with the verdict" if person_asked else ""))
    return "; ".join(parts)


def count_verdicts(proposals: list[Proposal], result) -> dict[str, int]:
    counts = {"confirmed": 0, "refuted": 0, "unverified": 0}
    if getattr(result, "failed", ""):
        return counts
    for p in proposals:
        v = (result.verdicts or {}).get(p.id)
        key = v.verdict if v is not None and v.verdict in counts else "unverified"
        counts[key] += 1
    return counts
