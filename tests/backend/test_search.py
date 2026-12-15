import pytest_asyncio

from glyph.persistence.db import Database


@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    await d.create_project("p1", "P")
    await d.create_session("s1", "p1", "Deploy talk")
    await d.create_session("s2", "p1", "Other")
    try:
        yield d
    finally:
        await d.close()


async def test_search_messages_finds_matches(db):
    await db.add_message("m1", "s1", "user", "how do I deploy with rsync to the server?")
    await db.add_message("m2", "s2", "assistant", "the weather is nice")

    hits = await db.search_messages("rsync")
    assert len(hits) == 1
    assert hits[0]["session_id"] == "s1"
    assert hits[0]["title"] == "Deploy talk"
    assert hits[0]["project_id"] == "p1"
    assert "rsync" in hits[0]["snippet"]


async def test_search_empty_query_returns_nothing(db):
    await db.add_message("m1", "s1", "user", "something")
    assert await db.search_messages("") == []
