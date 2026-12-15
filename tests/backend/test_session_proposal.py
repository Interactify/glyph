import pytest

from glyph.persistence.db import Database


@pytest.mark.asyncio
async def test_session_proposal_link(tmp_path):
    db = await Database.connect(str(tmp_path / "t.sqlite"))
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "fix", proposal_id="prop-9")
    assert await db.get_session_proposal("s1") == "prop-9"
    await db.create_session("s2", "p1", "normal")
    assert await db.get_session_proposal("s2") is None
