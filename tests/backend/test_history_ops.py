import pytest_asyncio

from glyph.persistence.db import Database


@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    await d.create_project("p1", "P")
    await d.create_session("s1", "p1", "S")
    for i, role in enumerate(["user", "assistant", "user", "assistant"]):
        await d.add_message(f"m{i}", "s1", role, f"msg {i}")
    try:
        yield d
    finally:
        await d.close()


async def test_truncate_from_message(db):
    await db.truncate_session_from("s1", "m2")  # delete m2 + m3
    ids = [m["id"] for m in await db.get_messages("s1")]
    assert ids == ["m0", "m1"]


async def test_branch_copies_until_message(db):
    await db.branch_session("s1", "m1", "s2", "S (branch)")  # copy m0, m1
    new = await db.get_session("s2")
    assert new is not None
    assert new["project_id"] == "p1"
    copied = await db.get_messages("s2")
    assert [m["content"] for m in copied] == ["msg 0", "msg 1"]
    # original untouched
    assert len(await db.get_messages("s1")) == 4
