"""The scheduler fires a rhythm at its next LOCAL time, a missed rhythm once (never a burst), and an
interval cron exactly as before. The API parses words server-side, previews them, and fires now.
"""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
import pytest_asyncio
from fastapi.testclient import TestClient

from glyph.agent.scheduler import WORK_RUNS, Scheduler
from glyph.knowledge.rhythm import next_fire, parse_rhythm
from glyph.persistence.db import Database

CPH = "Europe/Copenhagen"


@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    await d.create_project("p1", "P")
    try:
        yield d
    finally:
        await d.close()


class FakeEngine:
    def __init__(self):
        self.enqueued = []
        self.unattended = set()

    async def enqueue(self, session_id, project_id, text, **kw):
        self.enqueued.append((session_id, project_id, text))

    async def set_unattended(self, session_id, enabled):
        if enabled:
            self.unattended.add(session_id)


def _ts(*a) -> float:
    return datetime(*a, tzinfo=ZoneInfo(CPH)).timestamp()


async def _rhythm_cron(db, cid, words, next_run, work="task", task_text="look for ideas"):
    r = parse_rhythm(words, tz=CPH)
    await db.create_cron(cid, "p1", task_text, interval_seconds=0, next_run=next_run, words=words,
                         schedule_json=r.to_json(), work=work, source="said in s1 on 2026-09-25")
    return r


async def test_interval_crons_unchanged(db):
    await db.create_cron("c1", "p1", "backup", interval_seconds=600, next_run=50.0)
    row = (await db.list_crons("p1"))[0]
    assert (row["words"], row["schedule_json"], row["work"], row["source"]) == ("", "", "task", "")
    eng = FakeEngine()
    await Scheduler(db, eng).tick(now=100.0)
    assert [t for _s, _p, t in eng.enqueued] == ["backup"]
    assert (await db.list_crons("p1"))[0]["next_run"] == 700.0
    assert eng.unattended == set()                     # a plain cron is not marked unattended


async def test_a_rhythm_is_rescheduled_at_its_next_local_time(db):
    fired = _ts(2026, 10, 24, 8, 0)
    r = await _rhythm_cron(db, "r1", "every Monday morning", next_run=fired - 1)
    eng = FakeEngine()
    await Scheduler(db, eng).tick(now=fired)
    assert len(eng.enqueued) == 1
    nxt = (await db.list_crons("p1"))[0]["next_run"]
    assert nxt == next_fire(r, fired) == _ts(2026, 10, 26, 8, 0)


async def test_a_missed_rhythm_fires_once_not_a_burst(db):
    # Down for three weeks: three Mondays were missed.
    r = await _rhythm_cron(db, "r1", "every Monday morning", next_run=_ts(2026, 9, 7, 8, 0))
    now = _ts(2026, 9, 25, 12, 0)
    eng = FakeEngine()
    sched = Scheduler(db, eng)
    for _ in range(3):
        await sched.tick(now=now)
    assert len(eng.enqueued) == 1
    assert (await db.list_crons("p1"))[0]["next_run"] == next_fire(r, now) == _ts(2026, 9, 28, 8, 0)


async def test_the_task_work_is_todays_behaviour(db):
    assert WORK_RUNS["task"].kind == "scheduled" and WORK_RUNS["task"].unattended is False
    await _rhythm_cron(db, "r1", "every day at 9", next_run=10.0, task_text="check the logs")
    eng = FakeEngine()
    await Scheduler(db, eng).tick(now=20.0)
    sid, _p, text = eng.enqueued[0]
    assert text == "check the logs"
    assert (await db.get_session(sid))["kind"] == "scheduled"


async def test_fire_now_keeps_the_next_run(db):
    await _rhythm_cron(db, "r1", "every Monday morning", next_run=5_000_000_000.0)
    eng = FakeEngine()
    cron = (await db.list_crons("p1"))[0]
    await Scheduler(db, eng).fire(cron, now=100.0, reschedule=False)
    assert len(eng.enqueued) == 1
    row = (await db.list_crons("p1"))[0]
    assert row["next_run"] == 5_000_000_000.0 and row["last_run"] == 100.0


# ---- the API ---------------------------------------------------------------------------------------

def _client(monkeypatch):
    from glyph import server
    monkeypatch.setattr(server, "local_tz", lambda: CPH, raising=False)
    return server


def test_parse_preview(monkeypatch):
    server = _client(monkeypatch)
    with TestClient(server.app) as client:
        ok = client.post("/api/crons/parse", json={"words": "every Monday"}).json()
        assert ok["ok"] is True
        assert ok["describe"].startswith("Mondays at 08:00 (Europe/Copenhagen)")
        assert ok["assumed"] == ["time of day: 08:00"]
        assert len(ok["next_runs"]) == 3 and all(" 08:00 " in n for n in ok["next_runs"])
        bad = client.post("/api/crons/parse", json={"words": "sometimes"}).json()
        assert bad == {"ok": False, "missing": "how often", "words": "sometimes"}


def test_create_from_words_and_refuse_what_names_no_frequency(monkeypatch):
    server = _client(monkeypatch)
    with TestClient(server.app) as client:
        r = client.post("/api/crons", json={"project_id": "default", "task_text": "tidy the inbox",
                                            "words": "hver fredag kl. 16"})
        assert r.status_code == 200
        row = client.get("/api/crons", params={"project_id": "default"}).json()[0]
        assert row["words"] == "hver fredag kl. 16" and row["work"] == "task"
        assert row["describe"].startswith("Fridays at 16:00")
        assert row["next_run"] > 0
        bad = client.post("/api/crons", json={"project_id": "default", "task_text": "x", "words": "sometimes"})
        assert bad.status_code == 400 and bad.json()["missing"] == "how often"
        unknown = client.post("/api/crons", json={"project_id": "default", "task_text": "x",
                                                  "words": "every day", "work": "nonsense"})
        assert unknown.status_code == 400


def test_the_old_interval_create_still_works(monkeypatch):
    server = _client(monkeypatch)
    with TestClient(server.app) as client:
        created = client.post("/api/crons", json={"project_id": "default", "task_text": "nightly",
                                                  "interval_seconds": 3600}).json()
        row = client.get("/api/crons").json()[0]
        assert row["id"] == created["id"] and row["interval_seconds"] == 3600 and row["words"] == ""


def test_run_now_fires_once(monkeypatch):
    server = _client(monkeypatch)
    fired = []

    async def fake_enqueue(session_id, project_id, text, **kw):
        fired.append((session_id, project_id, text))
    with TestClient(server.app) as client:
        monkeypatch.setattr(server.engine, "enqueue", fake_enqueue)
        cid = client.post("/api/crons", json={"project_id": "default", "task_text": "tidy",
                                              "words": "every Monday morning"}).json()["id"]
        before = client.get("/api/crons").json()[0]["next_run"]
        r = client.post(f"/api/crons/{cid}/run").json()
        assert r["ok"] is True and r["session_id"]
        assert [t for _s, _p, t in fired] == ["tidy"]
        assert client.get("/api/crons").json()[0]["next_run"] == before
        assert client.post("/api/crons/nope/run").status_code == 404
