import os

import pytest
from glyph.persistence.db import Database


async def test_create_and_list_parts(db):
    await db.create_project("p1", "Media", root_dir="/srv/backend")
    a = await db.create_part("p1", "backend", "/srv/backend", is_default=True)
    b = await db.create_part("p1", "website", "/srv/website")
    names = [p["name"] for p in await db.list_parts("p1")]
    assert names == ["backend", "website"]
    assert a != b


async def test_default_part_is_mirrored_into_project_root_dir(db):
    await db.create_project("p1", "Media", root_dir="")
    a = await db.create_part("p1", "backend", "/srv/backend", is_default=True)
    proj = await db.get_project("p1")
    assert proj["root_dir"] == "/srv/backend"

    b = await db.create_part("p1", "website", "/srv/website")
    await db.set_default_part("p1", b)
    proj = await db.get_project("p1")
    assert proj["root_dir"] == "/srv/website"
    flags = {p["name"]: p["is_default"] for p in await db.list_parts("p1")}
    assert flags == {"backend": 0, "website": 1}


async def test_resolve_part_dir_falls_back_in_three_steps(db):
    # no parts at all -> the project's own root_dir
    await db.create_project("p1", "Solo", root_dir="/srv/solo")
    assert await db.resolve_part_dir("p1", None) == "/srv/solo"

    # parts exist, no part_id -> the default part
    await db.create_part("p1", "backend", "/srv/backend", is_default=True)
    site = await db.create_part("p1", "website", "/srv/website")
    assert await db.resolve_part_dir("p1", None) == "/srv/backend"

    # explicit part_id wins
    assert await db.resolve_part_dir("p1", site) == "/srv/website"

    # an unknown part_id falls back rather than raising
    assert await db.resolve_part_dir("p1", "nope") == "/srv/backend"


async def test_backfill_gives_every_existing_project_one_default_part(db):
    await db.create_project("p1", "Media", root_dir="/srv/backend")
    await db.create_project("p2", "NoRoot", root_dir="")
    await db.backfill_parts()

    parts = await db.list_parts("p1")
    assert len(parts) == 1
    assert parts[0]["name"] == "Media" and parts[0]["root_dir"] == "/srv/backend"
    assert parts[0]["is_default"] == 1
    assert await db.list_parts("p2") == []          # nothing to point at, so no part

    await db.backfill_parts()                        # idempotent
    assert len(await db.list_parts("p1")) == 1


async def test_create_part_normalizes_a_relative_root_dir(db):
    await db.create_project("p1", "Media", root_dir="")
    a = await db.create_part("p1", "backend", "relative/dir")
    part = await db.get_part(a)
    expected = os.path.join(os.path.expanduser("~"), "relative/dir")
    assert part["root_dir"] == expected


async def test_get_part_returns_a_populated_dict(db):
    await db.create_project("p1", "Media", root_dir="/srv/backend")
    a = await db.create_part("p1", "backend", "/srv/backend", is_default=True)
    part = await db.get_part(a)
    assert part["id"] == a
    assert part["name"] == "backend"
    assert part["root_dir"] == "/srv/backend"
    assert part["is_default"] == 1


async def test_patch_part_normalizes_root_dir_and_refreshes_the_mirror_when_default(db):
    await db.create_project("p1", "Media", root_dir="")
    a = await db.create_part("p1", "backend", "/srv/backend", is_default=True)

    await db.patch_part(a, root_dir="relative/dir")

    expected = os.path.join(os.path.expanduser("~"), "relative/dir")
    part = await db.get_part(a)
    assert part["root_dir"] == expected
    proj = await db.get_project("p1")
    assert proj["root_dir"] == expected           # mirror follows the default part's new root


async def test_delete_part_promotes_remaining_part_to_default(db):
    await db.create_project("p1", "Media", root_dir="/srv/backend")
    a = await db.create_part("p1", "backend", "/srv/backend", is_default=True)
    b = await db.create_part("p1", "website", "/srv/website")

    await db.delete_part(a)

    parts = await db.list_parts("p1")
    assert [p["id"] for p in parts] == [b]
    assert parts[0]["is_default"] == 1
    proj = await db.get_project("p1")
    assert proj["root_dir"] == "/srv/website"     # mirror follows the promoted default


async def test_set_default_part_ignores_a_part_id_from_a_different_project(db):
    await db.create_project("p1", "Media", root_dir="/srv/backend")
    await db.create_project("p2", "Other", root_dir="/srv/other")
    await db.create_part("p1", "backend", "/srv/backend", is_default=True)
    await db.create_part("p1", "website", "/srv/website")
    other = await db.create_part("p2", "other-repo", "/srv/other", is_default=True)

    await db.set_default_part("p1", other)         # other belongs to p2, not p1 -> no-op

    flags = {p["name"]: p["is_default"] for p in await db.list_parts("p1")}
    assert flags == {"backend": 1, "website": 0}    # p1's flags untouched
    proj = await db.get_project("p1")
    assert proj["root_dir"] == "/srv/backend"       # p1's mirror untouched, not overwritten by p2's dir


async def test_deleting_the_last_part_does_not_resurrect_it_on_the_next_connect(tmp_path):
    """delete_part left projects.root_dir pointing at the removed part, and backfill_parts ran on
    every connect() and re-created a part for any project with a non-empty root_dir and no parts.
    Delete, restart, and it was back with a new id — in a multi-part project possibly pointing at
    the wrong repository."""
    path = str(tmp_path / "db.sqlite")
    db = await Database.connect(path)
    await db.create_project("p1", "Media", root_dir="")
    a = await db.create_part("p1", "backend", str(tmp_path / "backend"))
    b = await db.create_part("p1", "website", str(tmp_path / "website"))
    await db.delete_part(b)
    await db.delete_part(a)
    assert await db.list_parts("p1") == []
    assert (await db.get_project("p1"))["root_dir"] == ""
    await db.close()

    again = await Database.connect(path)
    assert await again.list_parts("p1") == []          # stayed deleted across a restart
    await again.close()


async def test_the_parts_backfill_runs_once_and_then_stops_forever(tmp_path):
    """A backfill that re-runs on every connect() is a standing rule, not a migration. Gated behind
    a migration-version flag so a legacy project is converted exactly once and a part the user
    deleted stays deleted."""
    path = str(tmp_path / "db.sqlite")
    legacy = tmp_path / "legacy"
    legacy.mkdir()
    db = await Database.connect(path)
    await db.create_project("p1", "Legacy", root_dir=str(legacy))
    # model a genuinely pre-parts database: the project predates the migration flag
    await db.conn.execute("DELETE FROM settings WHERE key = ?", (Database.PARTS_BACKFILL_FLAG,))
    await db.conn.commit()
    await db.close()

    db = await Database.connect(path)
    assert [p["name"] for p in await db.list_parts("p1")] == ["Legacy"]   # converted once
    assert await db.get_setting(Database.PARTS_BACKFILL_FLAG) == "done"
    await db.delete_part((await db.list_parts("p1"))[0]["id"])
    await db.close()

    db = await Database.connect(path)
    assert await db.list_parts("p1") == []                                # and never again
    await db.close()
