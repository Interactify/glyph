import pytest_asyncio

from glyph.persistence.db import Database


@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    try:
        yield d
    finally:
        await d.close()


async def test_the_queue_row_remembers_the_level(db):
    await db.create_project("p", "P")
    await db.create_session("s", "p", "T")
    await db.add_queue_item("s", "p", True, False, "grundig", reasoning_effort="high")
    rows = await db.list_queue_items()
    assert rows[0]["reasoning_effort"] == "high"


async def test_a_task_with_no_opinion_stores_empty(db):
    await db.create_project("p", "P")
    await db.create_session("s", "p", "T")
    await db.add_queue_item("s", "p", True, False, "grundig")
    rows = await db.list_queue_items()
    assert rows[0]["reasoning_effort"] == ""


def test_think_false_from_an_old_client_means_off():
    from glyph.server import effort_from_task
    assert effort_from_task(think=False, reasoning_effort="") == "off"
    assert effort_from_task(think=True, reasoning_effort="") == ""
    # an explicit level always wins over the legacy boolean
    assert effort_from_task(think=False, reasoning_effort="high") == "high"
    assert effort_from_task(think=True, reasoning_effort="ultra") == ""
