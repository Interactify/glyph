"""The digest of the night, instead of a notification per shift.

A night's work arrives as ONE short list the person reads in a few minutes: what was done, what
waits (ranked by what it serves), what the second check held back and why, ideas, and questions
only they can answer. One notification per project per local day, after 06:00; none for a quiet
night. Every count comes from the records — an item stored before it carried a date is said as
undated and never counted as tonight's.
"""
import json
from datetime import datetime, timedelta, timezone

import pytest

from glyph.agent.scheduler import DIGEST_CHECK_S, Scheduler
from glyph.improve.attention import AWAITING_CAP
from glyph.improve.digest import DigestState, build_digest, render_digest
from glyph.improve.finding_check import CheckLog
from glyph.knowledge.improve import Proposal, ProposalStore


def _p(pid, status="proposed", *, status_at="", created_at="", source=None, found_by="model",
       category="bugfix", title=None):
    return Proposal(id=pid, category=category, area="", title=title or pid, rationale="r",
                    planned_change="c", tier="verifiable", source=source or {}, est_risk="low",
                    status=status, found_by=found_by, status_at=status_at, created_at=created_at)


SINCE = "2026-09-24T20:00:00+00:00"
UNTIL = "2026-09-25T06:00:00+00:00"
NIGHT = "2026-09-25T01:00:00+00:00"
BEFORE = "2026-09-24T12:00:00+00:00"


# ---- the stamps --------------------------------------------------------------------------------

def test_save_stamps_created_and_status_times(tmp_path):
    store = ProposalStore(str(tmp_path))
    store.save([_p("a")])
    (a,) = store.load()
    assert a.created_at and a.status_at == a.created_at
    first = a.created_at
    # re-saved unchanged: nothing moves
    store.save(store.load())
    assert store.load()[0].status_at == first
    # a status change is stamped; created_at stays
    store.set_status("a", "merged")
    (a,) = store.load()
    assert a.created_at == first and a.status_at >= first
    assert datetime.fromisoformat(a.status_at).tzinfo is not None          # UTC ISO


def test_old_ledger_loads_undated(tmp_path):
    (tmp_path / "improve").mkdir()
    (tmp_path / "improve" / "proposals.json").write_text(json.dumps({"proposals": [
        {"id": "old", "category": "bugfix", "area": "", "title": "t", "rationale": "r",
         "planned_change": "c", "tier": "verifiable", "source": {}, "est_risk": "low",
         "status": "merged"}]}))
    (old,) = ProposalStore(str(tmp_path)).load()
    assert old.created_at == "" and old.status_at == ""


# ---- what the digest counts ------------------------------------------------------------------------

def test_digest_counts_only_the_window_and_says_how_many_are_undated():
    d = build_digest([
        _p("tonight", "merged", status_at=NIGHT),
        _p("yesterday", "merged", status_at=BEFORE),
        _p("undated", "merged"),
        _p("pr", "pr_open", status_at=NIGHT),
        _p("idea", source={"kind": "idea"}, created_at=NIGHT),
    ], [], [], None, since=SINCE, until=UNTIL)
    assert [x["id"] for x in d.done] == ["tonight", "pr"]
    assert d.undated == 1
    assert [x["id"] for x in d.ideas] == ["idea"]
    # The new idea is told once, as an idea — not again as waiting (final review M9).
    assert d.headline == "1 fix merged · 1 PR open · 1 idea"
    assert d.waiting == []
    assert "1 item(s) carry no date and are not counted" in render_digest(d, timezone.utc)


def test_waiting_is_ranked_by_what_it_serves_and_capped():
    props = [_p(f"m{i}") for i in range(AWAITING_CAP + 3)]
    props.append(_p("asked", source={"issue_number": 4}))
    props.append(_p("defect", found_by="scanner", source={"evidence": "x = 1"}))
    d = build_digest(props, [], [], None, since=SINCE, until=UNTIL)
    assert len(d.waiting) == AWAITING_CAP
    assert [w["id"] for w in d.waiting[:2]] == ["asked", "defect"]
    assert d.waiting[1]["serves"] == {"kind": "defect", "ref": "", "quote": "x = 1"}


def test_held_findings_appear_with_their_reason():
    rows = [
        {"at": NIGHT, "id": "a", "title": "Wrong", "verdict": "refuted", "by": "L",
         "why": "the guard exists", "listed": False},
        {"at": NIGHT, "id": "b", "title": "Right", "verdict": "confirmed", "by": "L", "why": "y",
         "listed": True},
        {"at": NIGHT, "id": "c", "title": "Crowded out", "verdict": "confirmed", "by": "L",
         "why": "y", "listed": False, "dropped": "full"},
        {"at": NIGHT, "id": "f", "title": "Said before", "verdict": "confirmed", "by": "L",
         "why": "y", "listed": False, "dropped": "duplicate"},
        {"at": NIGHT, "id": "d", "title": "No judge", "verdict": "not_run", "by": "",
         "why": "the second check could not run: timeout", "listed": False},
        {"at": BEFORE, "id": "e", "title": "Old", "verdict": "refuted", "by": "L", "why": "w",
         "listed": False},
    ]
    d = build_digest([], rows, [], None, since=SINCE, until=UNTIL)
    assert d.checked == {"confirmed": 3, "refuted": 1, "unverified": 0, "not_run": 1}
    held = {h["title"]: h for h in d.held}
    assert set(held) == {"Wrong", "No judge"}                  # held BY THE CHECK, and nothing else
    assert held["Wrong"]["why"] == "the guard exists"
    assert [f["title"] for f in d.full] == ["Crowded out"]      # the list was full: said as that
    assert d.full[0]["why"] == "the list waiting for you was full"
    assert d.duplicates == 1                                    # already on the board: not "held"
    assert "2 held by the second check" in d.headline and "1 set aside — the list was full" in d.headline
    text = render_digest(d, timezone.utc)
    assert "Wrong — refuted: the guard exists" in text
    assert "could not run for 1 finding(s)" in text


# ---- when it is sent -------------------------------------------------------------------------------

class _DB:
    def __init__(self):
        self.notes: list = []

    async def list_projects(self):
        return [{"id": "p1"}]

    async def add_notification(self, id, project_id, kind, title, body="", **kw):
        self.notes.append({"project_id": project_id, "kind": kind, "title": title, "body": body})


def _at(day: int, hour: int, minute: int = 0) -> float:
    return datetime(2026, 9, day, hour, minute, tzinfo=timezone.utc).timestamp()


async def test_one_notification_per_day_and_none_for_a_quiet_night(tmp_path):
    db = _DB()
    sched = Scheduler(db, engine=None, project_dir=lambda pid: str(tmp_path), tz=timezone.utc)
    store = ProposalStore(str(tmp_path))

    # Day 1, 05:00: before the hour, nothing goes out.
    assert await sched.maybe_digest(_at(25, 5)) == []
    # 06:00 — but the scheduler looks at most every DIGEST_CHECK_S; after that, a quiet night
    # (nothing done, waiting, held, no idea or question) posts nothing.
    assert await sched.maybe_digest(_at(25, 5, 1)) == []                     # throttled
    assert await sched.maybe_digest(_at(25, 6, 10)) == []
    assert db.notes == []
    # Work arrives during the day (stamped explicitly: the test must not read the real clock); the
    # day was already decided, so nothing more today.
    store.save([_p("fix", "merged", created_at="2026-09-25T08:00:00+00:00",
                   status_at="2026-09-25T08:30:00+00:00")])
    assert await sched.maybe_digest(_at(25, 9)) == []
    # Day 2, after 06:00: one notification, with what came after yesterday's window.
    assert await sched.maybe_digest(_at(26, 6, 30)) == ["p1"]
    assert len(db.notes) == 1 and db.notes[0]["kind"] == "digest"
    assert "1 fix merged" in db.notes[0]["title"]
    # ...and only one that day.
    assert await sched.maybe_digest(_at(26, 12)) == []
    assert len(db.notes) == 1


async def test_shift_end_no_longer_notifies(tmp_path, monkeypatch):
    from glyph import server
    from glyph.persistence.db import Database
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P")
    monkeypatch.setattr(server.app.state, "db", db, raising=False)
    server._autopilot_logs.pop("p1", None)
    ProposalStore(str(tmp_path)).save([_p("d", "delivered")])
    try:
        await server._post_shift_report("p1", str(tmp_path), {"fixed": 1, "failed": 0})
        assert await db.list_notifications() == []
        lines = [l["text"] for l in server._autopilot_logs.get("p1", [])]
        assert any(l.startswith("📋 Shift done") for l in lines)                 # the feed line stays
        assert any("merge" in l for l in lines)
    finally:
        await db.close()


async def test_seen_moves_the_tab_window_not_the_notification_window(tmp_path, monkeypatch):
    from glyph import server
    monkeypatch.setattr(server, "project_dir", lambda pid: str(tmp_path))
    DigestState(str(tmp_path)).update(last_digest_at="2026-09-25T06:00:00+00:00")
    now = datetime.now(timezone.utc)
    ProposalStore(str(tmp_path)).save([_p("fix", "proposed")])
    ProposalStore(str(tmp_path)).set_status("fix", "merged")

    first = await server.get_digest("p1")
    assert [x["id"] for x in first["done"]] == ["fix"]                      # 24h window: first look
    res = await server.digest_seen("p1")
    assert res["ok"] is True
    state = DigestState(str(tmp_path)).load()
    assert state["last_digest_at"] == "2026-09-25T06:00:00+00:00"         # untouched
    assert datetime.fromisoformat(state["last_seen_at"]) >= now - timedelta(seconds=5)
    again = await server.get_digest("p1")
    assert again["done"] == []                                             # since you last looked
