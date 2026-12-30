import pytest
from glyph.persistence.db import Database


@pytest.fixture
async def srv(tmp_path):
    from glyph import server
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "Media", root_dir="")
    server.app.state.db = db
    try:
        yield server, db, tmp_path
    finally:
        await db.close()


async def test_add_list_and_default(srv):
    server, db, tmp_path = srv
    be = (tmp_path / "backend"); be.mkdir()
    fe = (tmp_path / "website"); fe.mkdir()

    res = await server.add_part("p1", server.PartCreate(name="backend", root_dir=str(be)))
    assert res["ok"]
    await server.add_part("p1", server.PartCreate(name="website", root_dir=str(fe)))

    listed = await server.list_parts("p1")
    assert [p["name"] for p in listed["parts"]] == ["backend", "website"]
    # the first part became the default, and the project root mirrors it
    assert (await db.get_project("p1"))["root_dir"] == str(be)


async def test_relative_root_is_normalised_to_absolute(srv):
    server, db, tmp_path = srv
    res = await server.add_part("p1", server.PartCreate(name="rel", root_dir="~"))
    parts = (await server.list_parts("p1"))["parts"]
    assert parts[0]["root_dir"].startswith("/")


async def test_session_inherits_the_selected_part_root(srv):
    server, db, tmp_path = srv
    be = (tmp_path / "backend"); be.mkdir()
    fe = (tmp_path / "website"); fe.mkdir()
    await server.add_part("p1", server.PartCreate(name="backend", root_dir=str(be)))
    r = await server.add_part("p1", server.PartCreate(name="website", root_dir=str(fe)))
    website_id = r["part"]["id"]

    await db.create_session("s1", "p1", "one")
    await server._inherit_project_root(db, "s1", "p1", part_id=website_id)
    assert (await db.get_session("s1"))["working_dir"] == str(fe)

    # no part named -> the default part, which is the first one added
    await db.create_session("s2", "p1", "two")
    await server._inherit_project_root(db, "s2", "p1")
    assert (await db.get_session("s2"))["working_dir"] == str(be)


async def test_a_project_without_parts_still_inherits_its_own_root(srv):
    server, db, tmp_path = srv
    solo = (tmp_path / "solo"); solo.mkdir()
    await db.create_project("p2", "Solo", root_dir=str(solo))
    await db.create_session("s3", "p2", "three")
    await server._inherit_project_root(db, "s3", "p2")
    assert (await db.get_session("s3"))["working_dir"] == str(solo)


# ---- session creation is part-aware (Finding 1) ----------------------------

async def test_creating_a_session_with_a_part_lands_its_working_dir_and_persists_part_id(srv):
    server, db, tmp_path = srv
    be = (tmp_path / "backend"); be.mkdir()
    fe = (tmp_path / "website"); fe.mkdir()
    await server.add_part("p1", server.PartCreate(name="backend", root_dir=str(be)))
    r = await server.add_part("p1", server.PartCreate(name="website", root_dir=str(fe)))
    website_id = r["part"]["id"]

    res = await server.create_session("p1", server.SessionCreate(title="pick a part",
                                                                  part_id=website_id))
    sess = await db.get_session(res["id"])
    assert sess["working_dir"] == str(fe)
    assert sess["part_id"] == website_id


async def test_creating_a_session_without_a_part_resolves_to_the_default_part(srv):
    server, db, tmp_path = srv
    be = (tmp_path / "backend"); be.mkdir()
    await server.add_part("p1", server.PartCreate(name="backend", root_dir=str(be)))

    res = await server.create_session("p1", server.SessionCreate(title="no part named"))
    sess = await db.get_session(res["id"])
    assert sess["working_dir"] == str(be)
    assert not sess.get("part_id")


# ---- patch_part / delete_part at the HTTP layer (Findings 3, 4, 5) ---------

async def test_patch_part_updates_fields_and_can_make_it_default(srv):
    server, db, tmp_path = srv
    be = (tmp_path / "backend"); be.mkdir()
    fe = (tmp_path / "website"); fe.mkdir()
    await server.add_part("p1", server.PartCreate(name="backend", root_dir=str(be)))
    b = await server.add_part("p1", server.PartCreate(name="website", root_dir=str(fe)))
    website_id = b["part"]["id"]

    res = await server.patch_part("p1", website_id, server.PartPatch(name="site"))
    assert res["ok"]
    names = {p["id"]: p["name"] for p in res["parts"]}
    assert names[website_id] == "site"
    # renaming a non-default part doesn't flip which one is default
    assert (await db.get_project("p1"))["root_dir"] == str(be)

    res = await server.patch_part("p1", website_id, server.PartPatch(is_default=True))
    assert res["ok"]
    assert (await db.get_project("p1"))["root_dir"] == str(fe)


async def test_patch_part_normalises_a_relative_root_dir(srv):
    server, db, tmp_path = srv
    be = (tmp_path / "backend"); be.mkdir()
    a = await server.add_part("p1", server.PartCreate(name="backend", root_dir=str(be)))
    part_id = a["part"]["id"]

    res = await server.patch_part("p1", part_id, server.PartPatch(root_dir="~"))
    assert res["ok"]
    updated = next(p for p in res["parts"] if p["id"] == part_id)
    assert updated["root_dir"].startswith("/")


async def test_patch_part_rejects_an_empty_root_instead_of_blanking_confinement(srv):
    server, db, tmp_path = srv
    be = (tmp_path / "backend"); be.mkdir()
    a = await server.add_part("p1", server.PartCreate(name="backend", root_dir=str(be)))
    part_id = a["part"]["id"]

    res = await server.patch_part("p1", part_id, server.PartPatch(root_dir=""))
    assert res["ok"] is False
    # the part's own root AND the project's mirrored root_dir are untouched, not blanked
    assert (await db.get_part(part_id))["root_dir"] == str(be)
    assert (await db.get_project("p1"))["root_dir"] == str(be)


async def test_delete_part_removes_it_from_the_list(srv):
    server, db, tmp_path = srv
    be = (tmp_path / "backend"); be.mkdir()
    fe = (tmp_path / "website"); fe.mkdir()
    a = await server.add_part("p1", server.PartCreate(name="backend", root_dir=str(be)))
    await server.add_part("p1", server.PartCreate(name="website", root_dir=str(fe)))
    backend_id = a["part"]["id"]

    res = await server.delete_part("p1", backend_id)
    assert res["ok"]
    assert [p["name"] for p in res["parts"]] == ["website"]


async def test_patch_and_delete_refuse_a_part_belonging_to_another_project(srv):
    server, db, tmp_path = srv
    be = (tmp_path / "backend"); be.mkdir()
    a = await server.add_part("p1", server.PartCreate(name="backend", root_dir=str(be)))
    part_id = a["part"]["id"]

    solo = (tmp_path / "solo"); solo.mkdir()
    await db.create_project("p2", "Solo", root_dir=str(solo))

    res = await server.patch_part("p2", part_id, server.PartPatch(name="hijacked"))
    assert res["ok"] is False
    assert (await db.get_part(part_id))["name"] == "backend"

    res = await server.delete_part("p2", part_id)
    assert res["ok"] is False
    assert await db.get_part(part_id) is not None


# ---- duplicate part names silently drop a repository from the scan (Finding 4) -------------

async def test_add_part_rejects_a_duplicate_name(srv):
    server, db, tmp_path = srv
    be = (tmp_path / "backend"); be.mkdir()
    other = (tmp_path / "other"); other.mkdir()
    await server.add_part("p1", server.PartCreate(name="backend", root_dir=str(be)))

    res = await server.add_part("p1", server.PartCreate(name="backend", root_dir=str(other)))
    assert res["ok"] is False
    assert "backend" in res["error"]
    # case-only variants collide too, matching the frontend PartsPanel check
    res_case = await server.add_part("p1", server.PartCreate(name="Backend", root_dir=str(other)))
    assert res_case["ok"] is False
    assert "Backend" in res_case["error"]
    # the second directory never got a part — nothing silently replaced or merged
    listed = (await server.list_parts("p1"))["parts"]
    assert len(listed) == 1
    assert listed[0]["root_dir"] == str(be)


async def test_add_part_allows_the_same_name_in_a_different_project(srv):
    server, db, tmp_path = srv
    be = (tmp_path / "backend"); be.mkdir()
    other = (tmp_path / "other"); other.mkdir()
    await db.create_project("p2", "Other", root_dir="")
    await server.add_part("p1", server.PartCreate(name="backend", root_dir=str(be)))

    res = await server.add_part("p2", server.PartCreate(name="backend", root_dir=str(other)))
    assert res["ok"] is True


async def test_patch_part_rejects_a_rename_that_collides(srv):
    server, db, tmp_path = srv
    be = (tmp_path / "backend"); be.mkdir()
    fe = (tmp_path / "website"); fe.mkdir()
    await server.add_part("p1", server.PartCreate(name="backend", root_dir=str(be)))
    b = await server.add_part("p1", server.PartCreate(name="website", root_dir=str(fe)))
    website_id = b["part"]["id"]

    res = await server.patch_part("p1", website_id, server.PartPatch(name="backend"))
    assert res["ok"] is False
    assert "backend" in res["error"]
    res_case = await server.patch_part("p1", website_id, server.PartPatch(name="BACKEND"))
    assert res_case["ok"] is False
    assert "BACKEND" in res_case["error"]
    assert (await db.get_part(website_id))["name"] == "website"


async def test_patch_part_allows_renaming_to_its_own_current_name(srv):
    server, db, tmp_path = srv
    be = (tmp_path / "backend"); be.mkdir()
    a = await server.add_part("p1", server.PartCreate(name="backend", root_dir=str(be)))
    part_id = a["part"]["id"]

    res = await server.patch_part("p1", part_id, server.PartPatch(name="Backend"))
    assert res["ok"] is True
    assert (await db.get_part(part_id))["name"] == "Backend"


# ---- a part is an existing checkout, never one Glyph conjures --------------

async def test_add_part_rejects_a_path_that_does_not_exist_instead_of_creating_it(srv):
    """_normalize_working_dir calls os.makedirs, so a mistyped path used to return ok:True and
    conjure an empty directory. The scan's os.path.isdir guard — written to require "two parts with
    existing directories" — could then never reject it: the mistyped repo passed the guard,
    contributed nothing, appeared in no gap report, and vanished from the map in silence."""
    server, db, tmp_path = srv
    missing = tmp_path / "backedn"        # the typo the user actually makes
    res = await server.add_part("p1", server.PartCreate(name="backend", root_dir=str(missing)))
    assert res["ok"] is False
    assert str(missing) in res["error"]
    assert not missing.exists()           # and nothing was created on disk
    assert (await server.list_parts("p1"))["parts"] == []


async def test_add_part_rejects_a_path_that_is_a_file(srv):
    server, db, tmp_path = srv
    f = tmp_path / "notes.md"
    f.write_text("x", encoding="utf-8")
    res = await server.add_part("p1", server.PartCreate(name="backend", root_dir=str(f)))
    assert res["ok"] is False
    assert (await server.list_parts("p1"))["parts"] == []


async def test_patch_part_rejects_a_root_that_does_not_exist_and_keeps_the_old_one(srv):
    server, db, tmp_path = srv
    be = (tmp_path / "backend"); be.mkdir()
    a = await server.add_part("p1", server.PartCreate(name="backend", root_dir=str(be)))
    part_id = a["part"]["id"]

    missing = tmp_path / "elsewhere"
    res = await server.patch_part("p1", part_id, server.PartPatch(root_dir=str(missing)))
    assert res["ok"] is False
    assert not missing.exists()
    assert (await db.get_part(part_id))["root_dir"] == str(be)
    assert (await db.get_project("p1"))["root_dir"] == str(be)


async def test_creating_a_session_ignores_a_part_from_another_project(srv):
    """resolve_part_dir already refuses a foreign part when picking the working dir, so recording
    the id would leave the session claiming a repository it does not work in — a stale selection in
    the client is enough to cause it."""
    server, db, tmp_path = srv
    be = (tmp_path / "backend"); be.mkdir()
    other = (tmp_path / "other"); other.mkdir()
    await server.add_part("p1", server.PartCreate(name="backend", root_dir=str(be)))
    await db.create_project("p2", "Other", root_dir="")
    foreign = await db.create_part("p2", "other", str(other))

    res = await server.create_session("p1", server.SessionCreate(title="t", part_id=foreign))
    sess = await db.get_session(res["id"])
    assert not sess.get("part_id")
    assert sess["working_dir"] == str(be)      # fell back to p1's default part
