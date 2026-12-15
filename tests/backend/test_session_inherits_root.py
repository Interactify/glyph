import pytest
from glyph.persistence.db import Database


@pytest.mark.asyncio
async def test_new_session_inherits_project_root(tmp_path):
    db = await Database.connect(str(tmp_path / "t.sqlite"))
    await db.create_project("p1", "Proj", root_dir=str(tmp_path / "code"))
    await db.create_session("s1", "p1", "First")
    # server inheritance helper (Step 3) applies the project root to a rootless new session
    from glyph.server import _inherit_project_root
    await _inherit_project_root(db, "s1", "p1")
    sess = await db.get_session("s1")
    assert sess["working_dir"] == str(tmp_path / "code")
