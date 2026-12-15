import pytest_asyncio
from glyph.persistence.db import Database


@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    try:
        yield d
    finally:
        await d.close()


async def test_list_projects_includes_session_count(db):
    await db.create_project("p1", "P1")
    await db.create_project("p2", "P2")
    await db.create_session("s1", "p1", "a")
    await db.create_session("s2", "p1", "b")
    by_id = {p["id"]: p for p in await db.list_projects()}
    assert by_id["p1"]["session_count"] == 2
    assert by_id["p2"]["session_count"] == 0


async def test_delete_project_cascades_and_leaves_others(db):
    await db.create_project("p1", "P1")
    await db.create_project("p2", "P2")
    await db.create_session("s1", "p1", "a")
    await db.add_message("m1", "s1", "user", "hi")
    await db.set_project_var("p1", "K", "V", False)
    await db.create_session("s2", "p2", "keep")
    # Add process rows for both projects
    await db.add_process("proc1", "p1", "s1", "echo hello", "/tmp", 123, "/tmp/log1")
    await db.add_process("proc2", "p2", "s2", "echo world", "/tmp", 456, "/tmp/log2")

    await db.delete_project("p1")

    ids = {p["id"] for p in await db.list_projects()}
    assert ids == {"p2"}
    assert await db.get_session("s1") is None
    assert await db.get_messages("s1") == []
    assert await db.list_project_vars("p1") == []
    # Process rows for p1 deleted, p2 process survives
    assert await db.get_process("proc1") is None
    assert await db.get_process("proc2") is not None
    # other project intact
    assert await db.get_session("s2") is not None
