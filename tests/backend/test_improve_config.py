import pytest
from glyph.persistence.db import Database


@pytest.mark.asyncio
async def test_improve_config_defaults_and_set(tmp_path):
    db = await Database.connect(str(tmp_path / "t.sqlite"))
    cfg = await db.get_improve_config("p1")
    assert cfg["bugfix"] == "propose" and cfg["security"] == "propose"   # defaults
    await db.set_improve_autonomy("p1", "bugfix", "auto")
    cfg2 = await db.get_improve_config("p1")
    assert cfg2["bugfix"] == "auto" and cfg2["dependencies"] == "propose"
