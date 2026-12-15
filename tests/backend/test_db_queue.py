import pytest_asyncio
from glyph.persistence.db import Database


@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    try:
        yield d
    finally:
        await d.close()


async def test_queue_item_roundtrips_force_skill(db):
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    await db.add_queue_item("s1", "p1", True, False, "grundig", force_skill="building-a-website")
    rows = await db.list_queue_items()
    assert rows and rows[0]["force_skill"] == "building-a-website"


async def test_queue_item_force_skill_defaults_none(db):
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    await db.add_queue_item("s1", "p1", True, False, "grundig")
    rows = await db.list_queue_items()
    assert rows and rows[0]["force_skill"] is None


async def test_queue_item_roundtrips_attachments(db):
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    await db.add_queue_item("s1", "p1", True, False, "grundig", attachments=["a1", "a2"])
    rows = await db.list_queue_items()
    import json
    assert rows and json.loads(rows[0]["attachments"]) == ["a1", "a2"]


async def test_queue_item_attachments_default_none(db):
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    await db.add_queue_item("s1", "p1", True, False, "grundig")
    rows = await db.list_queue_items()
    assert rows and rows[0]["attachments"] is None
