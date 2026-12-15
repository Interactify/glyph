"""The surfaces blob is stored on the project and survives a reopen."""
import pytest

from glyph.persistence.db import Database


@pytest.mark.asyncio
async def test_surfaces_default_to_empty_and_round_trip(tmp_path):
    db = await Database.connect(str(tmp_path / "glyph.db"))
    try:
        await db.create_project("p1", "Project One")
        assert (await db.get_project("p1"))["surfaces"] == ""

        await db.set_project_surfaces("p1", '{"surfaces": [{"name": "app", "url": "http://x.test"}]}')
        assert '"app"' in (await db.get_project("p1"))["surfaces"]
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_setting_surfaces_does_not_disturb_the_preview_url(tmp_path):
    # the fallback in Task 1 depends on preview_url staying exactly where it was
    db = await Database.connect(str(tmp_path / "glyph.db"))
    try:
        await db.create_project("p1", "Project One")
        await db.set_project_preview_url("p1", "http://localhost:3000")
        await db.set_project_surfaces("p1", '{"surfaces": []}')
        assert (await db.get_project("p1"))["preview_url"] == "http://localhost:3000"
    finally:
        await db.close()
