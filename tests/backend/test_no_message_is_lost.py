"""What the person says while Glyph works is kept until it is answered or queued.

IPTV, 2026-10-13: a bug report typed at 20:38 went into a running plan's mailbox. At 20:44 the run
ended in an error, and `_finish_run` dropped the mailbox. The message is in the conversation and was
never answered. The mailbox now lives in the database: a message leaves it only when a turn has
answered it, when it has become a queued request, or when the person pressed Stop. A process that
dies leaves the rows for the next start to queue."""
import asyncio

from glyph.agent.engine import Engine
from glyph.agent.interject import Interjection, pending_question
from glyph.persistence.db import Database


async def _eng(tmp_path):
    d = await Database.connect(str(tmp_path / "db.sqlite"))
    await d.create_project("p1", "P")
    await d.create_session("s1", "p1", "T")
    e = Engine.__new__(Engine)
    e.db = d
    e._interject = {}
    e._plan_sessions = set()
    e._stop_sessions = set()
    e._bg_tasks = set()
    e.enqueued = []

    async def fake_enqueue(session_id, project_id, text, **kw):
        e.enqueued.append((session_id, project_id, text, kw))
        return True
    e.enqueue = fake_enqueue
    return e, d


async def _settle_tasks(e):
    for _ in range(3):
        if e._bg_tasks:
            await asyncio.gather(*list(e._bg_tasks), return_exceptions=True)
        await asyncio.sleep(0)


async def test_a_message_said_to_a_running_plan_is_kept_in_the_database(tmp_path):
    e, d = await _eng(tmp_path)
    e._plan_sessions.add("s1")
    assert await e.user_said("s1", "p1", "Er der fejl i filteret?") is True
    rows = await d.list_interjections()
    assert [(r["session_id"], r["text"]) for r in rows] == [("s1", "Er der fejl i filteret?")]


async def test_taking_a_message_does_not_delete_it_but_settling_does(tmp_path):
    """Taken is not answered: the answer may still fail, or the run may die before it is given."""
    e, d = await _eng(tmp_path)
    e._plan_sessions.add("s1")
    await e.user_said("s1", "p1", "Hvordan går det?")
    box = e._interject["s1"]
    assert pending_question(box) == "Hvordan går det?"
    await _settle_tasks(e)
    assert len(await d.list_interjections()) == 1
    box.settle()                                  # the turn answered it
    await _settle_tasks(e)
    assert await d.list_interjections() == []


async def test_a_crashed_run_queues_what_it_never_answered(tmp_path):
    e, d = await _eng(tmp_path)
    e._plan_sessions.add("s1")
    await e.user_said("s1", "p1", "1. filteret forsvinder 2. listen bliver ved")
    pending_question(e._interject["s1"])          # a turn took it, then the run fell over
    await e.settle_interjections("s1", stopped=False, failed=True)
    assert [(s, p, t) for s, p, t, _ in e.enqueued] == [
        ("s1", "p1", "1. filteret forsvinder 2. listen bliver ved")]
    assert e.enqueued[0][3].get("recorded") is True
    await _settle_tasks(e)
    assert await d.list_interjections() == []
    assert "s1" not in e._plan_sessions and "s1" not in e._interject


async def test_what_no_turn_took_is_queued_even_when_the_run_went_well(tmp_path):
    e, d = await _eng(tmp_path)
    e._plan_sessions.add("s1")
    await e.user_said("s1", "p1", "Og husk dark mode.")
    await e.settle_interjections("s1", stopped=False, failed=False)
    assert [t for _s, _p, t, _ in e.enqueued] == ["Og husk dark mode."]


async def test_an_answered_message_is_not_queued_again(tmp_path):
    e, d = await _eng(tmp_path)
    e._plan_sessions.add("s1")
    await e.user_said("s1", "p1", "Hvordan går det?")
    box = e._interject["s1"]
    pending_question(box)
    box.settle()
    await e.settle_interjections("s1", stopped=False, failed=True)
    assert e.enqueued == []


async def test_a_stopped_run_queues_nothing(tmp_path):
    e, d = await _eng(tmp_path)
    e._plan_sessions.add("s1")
    await e.user_said("s1", "p1", "Er kameraet færdigt?")
    await e.settle_interjections("s1", stopped=True, failed=False)
    assert e.enqueued == []
    await _settle_tasks(e)
    assert await d.list_interjections() == []


async def test_startup_queues_what_a_lost_process_never_answered(tmp_path):
    e, d = await _eng(tmp_path)
    await d.add_interjection("i1", "s1", "Jeg tror der er et par fejl")
    await e.recover_interjections()
    assert [(s, p, t) for s, p, t, _ in e.enqueued] == [("s1", "p1", "Jeg tror der er et par fejl")]
    assert e.enqueued[0][3].get("recorded") is True
    assert await d.list_interjections() == []


async def test_put_back_keeps_the_message_waiting():
    box = Interjection()
    box.put("Hvordan går det?", id="i1")
    said = box.take()
    box.put_back(said[0])
    assert box and pending_question(box) == "Hvordan går det?"


async def test_putting_wakes_a_waiter():
    box = Interjection()

    async def later():
        await asyncio.sleep(0.01)
        box.put("Hej")
    asyncio.get_running_loop().create_task(later())
    assert await box.wait(timeout=1.0) is True
    assert await Interjection().wait(timeout=0.01) is False


def test_the_server_queues_them_at_start(monkeypatch, tmp_path):
    """Through the real startup: a row a dead process left becomes a queued request."""
    import sqlite3

    from fastapi.testclient import TestClient

    from glyph import config, server
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "s.db"))
    with TestClient(server.app):
        pass                                           # the schema exists now
    with sqlite3.connect(tmp_path / "s.db") as con:
        con.execute("INSERT INTO projects (id, name) VALUES ('p9', 'P')")
        con.execute("INSERT INTO sessions (id, project_id, title) VALUES ('s9', 'p9', 'T')")
        con.execute("INSERT INTO interjection (id, session_id, text) VALUES ('i9', 's9', 'Hej?')")
    with TestClient(server.app):
        pass
    with sqlite3.connect(tmp_path / "s.db") as con:
        assert con.execute("SELECT COUNT(*) FROM interjection").fetchone()[0] == 0
        # Queued — and, the queue running, perhaps already taken: either way no longer idle.
        queued = con.execute("SELECT session_id FROM queue_item").fetchall()
        status = con.execute("SELECT status FROM sessions WHERE id = 's9'").fetchone()[0]
        assert queued == [("s9",)] or status != "idle", status
