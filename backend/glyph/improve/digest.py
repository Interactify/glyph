"""The digest of the night: one short, ranked list the person reads in a few minutes.

A night's work — fixes merged, ideas filed (an ideas run posts no notification of its own), findings the second check held back, questions only
the person can answer — used to arrive as a stream: a notification at every shift end. The digest
replaces it with ONE notification per project per local day, after DIGEST_HOUR, and none for a
quiet night. The Improve tab shows the same digest since the person last looked.

Every count is computed from records (a line that replaces a transcript must not lie): the
ledger's `status_at`/`created_at` stamps and the second check's log. An item with no stamp — one
stored before they existed — is said as undated and never counted as tonight's.

`build_digest` and `render_digest` are pure; `DigestState` is one small file.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from glyph.improve.attention import AWAITING_CAP, rank_key
from glyph.improve.serves import serves_of

#: The local hour after which the day's digest may go out. A constant, not a setting.
DIGEST_HOUR = 6
#: A first digest looks back this far.
FIRST_WINDOW = timedelta(hours=24)
#: The statuses that are work done. A `delivered` finding whose plan finished (`source.plan_done`)
#: has no branch to merge: it is counted as what it is, a plan finished.
DONE = ("merged", "pr_open", "delivered")
PLAN_FINISHED = "plan_finished"
DONE_WORDS = {"merged": ("fix merged", "fixes merged"),
              "pr_open": ("PR open", "PRs open"),
              "delivered": ("fix ready on a branch", "fixes ready on a branch"),
              PLAN_FINISHED: ("plan finished", "plans finished")}
#: What waits for a person besides a finding to decide on — what the per-shift notification told
#: (steward/report.py `summarize_shift`): a standing state, like `waiting`.
NEEDS_YOU = {"review": ("built and waiting for your review", ("initiative to review", "initiatives to review")),
             "failed": ("rejected by the gate", ("fix rejected by the gate", "fixes rejected by the gate")),
             "needs_manual": ("needs a person to finish it", ("item needs you", "items need you"))}
#: How many seen item ids the digest state keeps.
MAX_SEEN = 2000
STATE_FILE = "digest_state.json"


@dataclass
class Digest:
    since: str
    until: str                                            # UTC ISO; shown in local time
    headline: str                                         # "2 fixes merged · 1 idea · 5 waiting for you"
    done: list = field(default_factory=list)              # merged / pr_open / delivered in the window
    waiting: list = field(default_factory=list)           # proposed, ranked, ≤ AWAITING_CAP, with serves
    checked: dict = field(default_factory=dict)           # confirmed / refuted / unverified / not_run
    held: list = field(default_factory=list)              # the check held it: title + verdict + why
    full: list = field(default_factory=list)              # the check let it through; the list was full
    duplicates: int = 0                                   # the check let it through; already on the board
    needs_you: list = field(default_factory=list)         # built for review / gate-rejected / needs a person
    ideas: list = field(default_factory=list)
    questions: list = field(default_factory=list)         # ProjectFacts.open_questions()
    undated: int = 0                                      # items with no stamp: said, not counted
    tz: str = ""                                          # the zone the times are told in
    since_local: str = ""                                 # `since` in that zone, e.g. "Thu 20:00 CEST"

    def to_dict(self) -> dict:
        return asdict(self)

    @property
    def has_news(self) -> bool:
        """Something done, waiting, held, set aside, needing you, an idea, or a question — else a
        quiet night. (Duplicates are said in the body, never news of their own.)"""
        return bool(self.done or self.waiting or self.held or self.full or self.needs_you
                    or self.ideas or self.questions)


def _parse(stamp: str) -> datetime | None:
    if not stamp:
        return None
    try:
        dt = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _in(stamp: str, since: datetime, until: datetime) -> bool:
    dt = _parse(stamp)
    return dt is not None and since < dt <= until


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def _item(p) -> dict:
    s = serves_of(p)
    out = {"id": p.id, "title": p.title, "category": p.category, "part": p.part,
           "status": p.status, "serves": s.to_dict()}
    rhythm = str((p.source or {}).get("rhythm") or "")
    if rhythm:
        out["rhythm"] = rhythm           # an idea says which rhythm filed it
    return out


def build_digest(proposals: list, check_rows: list[dict], questions: list[dict], picture, *,
                 since: str, until: str, seen: dict | None = None) -> Digest:
    """What happened between `since` and `until` (UTC ISO), and what waits now. Pure. `seen` (item
    id -> when it was shown) marks each waiting or needs-you item `new` or not."""
    lo, hi = _parse(since), _parse(until)
    if lo is None or hi is None:
        raise ValueError("since and until must be ISO times")
    seen = seen or {}
    done, ideas = [], []
    undated = 0
    for p in proposals:
        is_idea = (p.source or {}).get("kind") == "idea" and p.status != "dismissed"
        missing = False                 # counted once, however many of its stamps are missing
        if p.status in DONE:
            if not p.status_at:
                missing = True
            elif _in(p.status_at, lo, hi):
                item = _item(p)
                if p.status == "delivered" and (p.source or {}).get("plan_done"):
                    item["status"] = PLAN_FINISHED
                done.append(item)
        if is_idea:
            if not p.created_at:
                missing = True
            elif _in(p.created_at, lo, hi):
                ideas.append(_item(p))
        undated += missing
    # An idea filed in this window is told once, under its own heading — not again as waiting.
    told = {i["id"] for i in ideas}
    waiting_props = sorted((p for p in proposals if p.status == "proposed" and p.id not in told),
                           key=lambda p: rank_key(p, picture), reverse=True)[:AWAITING_CAP]
    waiting = [{**_item(p), "new": p.id not in seen} for p in waiting_props]
    needs_you = []
    for status, (why, _words) in NEEDS_YOU.items():
        for p in proposals:
            if p.status != status:
                continue
            if status == "review" and p.category != "initiative":
                continue
            reason = why
            if status == "needs_manual" and (p.source or {}).get("manual_reason"):
                reason = f"{why}: {p.source['manual_reason']}"
            needs_you.append({**_item(p), "why": reason, "new": p.id not in seen})
    checked = {"confirmed": 0, "refuted": 0, "unverified": 0, "not_run": 0}
    held, full = [], []
    duplicates = 0
    for r in check_rows:
        if not _in(str(r.get("at") or ""), lo, hi):
            continue
        verdict = str(r.get("verdict") or "")
        if verdict in checked:
            checked[verdict] += 1
        if r.get("listed"):
            continue
        entry = {"id": r.get("id"), "title": r.get("title"), "verdict": verdict,
                 "why": str(r.get("why") or "")}
        dropped = r.get("dropped")
        if dropped == "duplicate":
            duplicates += 1                         # already on the board: not held by anything
        elif dropped == "full":
            full.append({**entry, "why": "the list waiting for you was full"})
        elif verdict == "confirmed":
            # Logged before the reason was recorded: say so, never guess which.
            held.append({**entry, "why": "confirmed, but not listed — no reason was recorded"})
        else:
            held.append(entry)
    parts = []
    for status in (*DONE, PLAN_FINISHED):
        n = sum(1 for d in done if d["status"] == status)
        if n:
            parts.append(_plural(n, *DONE_WORDS[status]))
    if ideas:
        parts.append(_plural(len(ideas), "idea", "ideas"))
    for status, (_why, words) in NEEDS_YOU.items():
        n = sum(1 for x in needs_you if x["status"] == status)
        if n:
            parts.append(_plural(n, *words))
    if waiting:
        parts.append(f"{len(waiting)} waiting for you")
    if held:
        parts.append(f"{len(held)} held by the second check")
    if full:
        parts.append(f"{len(full)} set aside — the list was full")
    if questions:
        parts.append(_plural(len(questions), "question", "questions"))
    headline = " · ".join(parts) if parts else "nothing happened"
    return Digest(since=since, until=until, headline=headline, done=done, waiting=waiting,
                  checked=checked, held=held, full=full, duplicates=duplicates,
                  needs_you=needs_you, ideas=ideas, questions=list(questions), undated=undated)


def digest_zone(tz=None):
    """The zone the digest is told in: `tz`, else the server's own (knowledge.rhythm.local_tz) —
    the same rule a rhythm said in words is scheduled by."""
    if tz is not None:
        return tz
    from zoneinfo import ZoneInfo
    from glyph.knowledge.rhythm import local_tz
    try:
        return ZoneInfo(local_tz())
    except Exception:                                  # noqa: BLE001
        return timezone.utc


def local_time(stamp: str, tz=None) -> str:
    dt = _parse(stamp)
    if dt is None:
        return stamp
    return dt.astimezone(digest_zone(tz)).strftime("%a %H:%M %Z")


def render_digest(d: Digest, tz=None) -> str:
    """The notification's body: plain words, every count from `d`."""
    lines = [f"Since {local_time(d.since, tz)}: {d.headline}"]
    for item in d.done:
        lines.append(f"- {item['status'].replace('_', ' ')}: {item['title']}")
    if d.needs_you:
        lines.append("Needs you:")
        for item in d.needs_you:
            lines.append(f"- {item['title']} — {item['why']}")
    if d.waiting:
        lines.append("Waiting for you, most important first:")
        for item in d.waiting:
            s = item["serves"]
            serves = f" (serves: {s['kind']}" + (f" — '{s['quote']}'" if s.get("quote") else "") + ")" \
                if s.get("kind") and s["kind"] != "none" else ""
            lines.append(f"- {item['title']}{serves}")
    if d.held:
        lines.append("Held back by the second check:")
        for h in d.held:
            lines.append(f"- {h['title']} — {h['verdict']}: {h['why']}")
    if d.full:
        lines.append("Set aside — the list waiting for you was full:")
        for h in d.full:
            lines.append(f"- {h['title']}")
    if d.duplicates:
        lines.append(f"{d.duplicates} finding(s) were already on the board and were not added again.")
    for item in d.ideas:
        lines.append(f"- idea: {item['title']}"
                     + (f" (from '{item['rhythm']}')" if item.get("rhythm") else ""))
    for q in d.questions:
        lines.append(f"- question: {q.get('question', '')}")
    if d.checked.get("not_run"):
        lines.append(f"The second check could not run for {d.checked['not_run']} finding(s); "
                     f"nothing of those was listed.")
    if d.undated:
        lines.append(f"{d.undated} item(s) carry no date and are not counted as this window's.")
    return "\n".join(lines)


class DigestState:
    """`digest_state.json` in the project's Glyph dir: `{last_digest_at, last_digest_day,
    last_seen_at}`. `last_digest_at` ends the last notification window; `last_digest_day` is the
    local day it was decided (one per day, sent or quiet); `last_seen_at` is when the person last
    opened the Improve tab."""

    def __init__(self, project_dir: str):
        self.path = Path(project_dir) / STATE_FILE

    def load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def update(self, **fields) -> dict:
        data = {**self.load(), **fields}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        tmp.replace(self.path)
        return data


def window_start(stamp: str, until: datetime) -> str:
    """`stamp` when it is a readable time, else FIRST_WINDOW before `until`."""
    return stamp if _parse(stamp) is not None else (until - FIRST_WINDOW).isoformat(timespec="seconds")


def digest_for(project_dir: str, *, since: str, until: str, tz=None, seen: dict | None = None) -> Digest:
    """The digest of one project's records between `since` and `until`, told in `tz` (default: the
    server's zone), with each waiting item marked new or not against `seen`."""
    from glyph.improve.finding_check import CheckLog
    from glyph.knowledge.business_picture import PictureStore
    from glyph.knowledge.improve import ProposalStore
    from glyph.knowledge.project_facts import ProjectFacts
    try:
        picture = PictureStore(project_dir).load()
    except Exception:                                  # noqa: BLE001 — ranked without it
        picture = None
    d = build_digest(ProposalStore(project_dir).load(), CheckLog(project_dir).load(),
                     ProjectFacts(project_dir).open_questions(), picture,
                     since=since, until=until, seen=seen)
    zone = digest_zone(tz)
    d.tz = str(getattr(zone, "key", None) or zone)
    d.since_local = local_time(since, zone)
    return d


def mark_seen(state: dict, ids: list[str], at: str) -> dict:
    """The state with `ids` recorded as seen at `at` (the digest's end time), bounded to MAX_SEEN."""
    seen = dict(state.get("seen") or {})
    for i in ids:
        if i:
            seen.pop(str(i), None)
            seen[str(i)] = at
    while len(seen) > MAX_SEEN:
        seen.pop(next(iter(seen)))
    return seen


def due(now: datetime, state: dict) -> bool:
    """Whether today's (local) digest is due: after DIGEST_HOUR, and not yet decided today."""
    return now.hour >= DIGEST_HOUR and state.get("last_digest_day") != now.date().isoformat()
