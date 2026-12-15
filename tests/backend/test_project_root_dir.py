import pytest
from glyph.persistence.db import Database

@pytest.mark.asyncio
async def test_project_root_dir_roundtrips(tmp_path):
    db = await Database.connect(str(tmp_path / "t.sqlite"))
    await db.create_project("p1", "Proj", root_dir="/abs/proj")
    row = await db.get_project("p1")
    assert row["root_dir"] == "/abs/proj"
    await db.set_project_root_dir("p1", "/abs/other")
    assert (await db.get_project("p1"))["root_dir"] == "/abs/other"
