import pytest_asyncio
from fastapi.testclient import TestClient

from glyph import config, server
from glyph.persistence.db import Database


@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    try:
        yield d
    finally:
        await d.close()


async def test_a_new_project_has_no_opinion(db):
    await db.create_project("p1", "Proj")
    assert (await db.get_project("p1"))["reasoning_effort"] == ""


async def test_setting_and_reading_the_project_level(db):
    await db.create_project("p1", "Proj")
    await db.set_project_reasoning_effort("p1", "high")
    assert (await db.get_project("p1"))["reasoning_effort"] == "high"


def test_patch_endpoint_stores_a_level_and_refuses_an_alias(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "s.db"))
    with TestClient(server.app) as c:
        pid = c.post("/api/projects", json={"name": "P"}).json()["id"]

        def effort_of(pid):
            projects = c.get("/api/projects").json()
            return next(p for p in projects if p["id"] == pid)["reasoning_effort"]

        c.patch(f"/api/projects/{pid}", json={"reasoning_effort": "medium"})
        assert effort_of(pid) == "medium"
        c.patch(f"/api/projects/{pid}", json={"reasoning_effort": "ultra"})
        assert effort_of(pid) == ""
