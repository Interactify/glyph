import pytest_asyncio

from glyph.persistence.db import Database


@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    try:
        yield d
    finally:
        await d.close()


async def test_project_crud(db):
    await db.create_project("p1", "Webshop", role="You are a senior backend dev.")
    projs = await db.list_projects()
    assert any(p["id"] == "p1" and p["name"] == "Webshop" for p in projs)

    p = await db.get_project("p1")
    assert p["role"].startswith("You are")

    await db.set_project_role("p1", "new role")
    assert (await db.get_project("p1"))["role"] == "new role"


async def test_session_status_and_pin(db):
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "First")

    s = await db.get_session("s1")
    assert s["status"] == "idle"
    assert s["pinned"] == 0

    await db.set_session_status("s1", "running")
    await db.set_session_pinned("s1", True)
    s = await db.get_session("s1")
    assert s["status"] == "running"
    assert s["pinned"] == 1


async def test_rename_and_delete_session(db):
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "Session 1")
    await db.add_message("m1", "s1", "user", "hi")

    await db.set_session_title("s1", "Renamed topic")
    assert (await db.get_session("s1"))["title"] == "Renamed topic"

    await db.delete_session("s1")
    assert await db.get_session("s1") is None
    assert await db.get_messages("s1") == []


async def test_list_sessions_pinned_first(db):
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "one")
    await db.create_session("s2", "p1", "two")
    await db.set_session_pinned("s2", True)

    sessions = await db.list_sessions("p1")
    assert sessions[0]["id"] == "s2"  # pinned bubbles to the top
    assert {s["id"] for s in sessions} == {"s1", "s2"}
