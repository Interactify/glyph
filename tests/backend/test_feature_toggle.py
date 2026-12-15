import pytest_asyncio
from glyph.persistence.db import Database


@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    try:
        yield d
    finally:
        await d.close()


async def test_default_is_enabled_nothing_disabled(db):
    assert await db.get_disabled("p1") == {"skill": set(), "tool": set()}


async def test_disabling_records_only_deviations(db):
    await db.set_toggle("p1", "tool", "python", enabled=False)
    assert await db.get_disabled("p1") == {"skill": set(), "tool": {"python"}}
    await db.set_toggle("p1", "tool", "python", enabled=True)
    assert await db.get_disabled("p1") == {"skill": set(), "tool": set()}


async def test_toggles_are_per_project(db):
    await db.set_toggle("p1", "skill", "devops", enabled=False)
    assert await db.get_disabled("p1") == {"skill": {"devops"}, "tool": set()}
    assert await db.get_disabled("p2") == {"skill": set(), "tool": set()}
