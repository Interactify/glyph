import pytest_asyncio

from glyph.agent.scheduler import Scheduler
from glyph.persistence.db import Database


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

    async def enqueue(self, session_id, project_id, text):
        self.enqueued.append((session_id, project_id, text))


async def test_cron_crud(db):
    await db.create_cron("c1", "p1", "do the backup", interval_seconds=3600, next_run=100.0)
    crons = await db.list_crons("p1")
    assert len(crons) == 1
    assert crons[0]["task_text"] == "do the backup"

    await db.set_cron_enabled("c1", False)
    assert (await db.list_enabled_crons()) == []

    await db.delete_cron("c1")
    assert await db.list_crons("p1") == []


async def test_scheduler_fires_due_crons_only(db):
    # due (next_run in the past) and not-due (in the future)
    await db.create_cron("due", "p1", "run me", interval_seconds=60, next_run=50.0)
    await db.create_cron("later", "p1", "not yet", interval_seconds=60, next_run=10_000.0)

    engine = FakeEngine()
    sched = Scheduler(db, engine)
    await sched.tick(now=100.0)

    # only the due cron fired, enqueuing its task into a fresh session
    assert len(engine.enqueued) == 1
    session_id, project_id, text = engine.enqueued[0]
    assert project_id == "p1"
    assert text == "run me"
    # a session was created for the fire, of its own kind: nobody is in that conversation
    assert (await db.get_session(session_id))["kind"] == "scheduled"

    # next_run advanced past now; firing again at the same time does nothing
    await sched.tick(now=100.0)
    assert len(engine.enqueued) == 1
