import pytest_asyncio

from glyph.persistence.db import Database


@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "test.db"))
    try:
        yield d
    finally:
        await d.close()


async def test_session_and_messages_roundtrip(db):
    await db.create_session("s1", "p1", "First session")
    await db.add_message("m1", "s1", "user", "hello")
    await db.add_message("m2", "s1", "assistant", "hi there")

    msgs = await db.get_messages("s1")
    assert [m["role"] for m in msgs] == ["user", "assistant"]
    assert msgs[0]["content"] == "hello"


async def test_tool_event_recorded(db):
    await db.create_session("s1", "p1", "First session")
    await db.add_tool_event(
        "e1", "s1", "shell", '{"command": "ls"}', '{"ok": true}', True
    )
    events = await db.get_tool_events("s1")
    assert len(events) == 1
    assert bool(events[0]["ok"]) is True
    assert events[0]["tool"] == "shell"
