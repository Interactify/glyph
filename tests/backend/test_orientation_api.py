import pytest

from glyph.persistence.db import Database


@pytest.fixture
async def srv(tmp_path, monkeypatch):
    from glyph import server
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "Media", root_dir="")
    repo = tmp_path / "backend"
    (repo / "routes").mkdir(parents=True)
    (repo / "routes" / "api.php").write_text("<?php Route::get('me');\n", encoding="utf-8")
    server.app.state.db = db
    monkeypatch.setattr(server, "project_dir", lambda pid: str(tmp_path / "app" / pid))
    res = await server.add_part("p1", server.PartCreate(name="backend", root_dir=str(repo)))
    try:
        yield server, db, res["part"]["id"], repo
    finally:
        await db.close()


async def test_a_part_without_an_orientation_reads_as_empty_not_an_error(srv):
    server, db, part_id, repo = srv
    res = await server.get_orientation("p1", part_id)
    assert res["ok"] and res["orientation"] is None


async def test_put_then_get_round_trips(srv):
    server, db, part_id, repo = srv
    body = server.OrientationBody(
        path_prefixes=[{"files": "routes/api*.php", "prefix": "/api"}],
        build_dirs=["out"], own_hosts=["api.example.com"],
        evidence=[{"path": "routes/api.php"}], note="RouteServiceProvider")
    saved = await server.put_orientation("p1", part_id, body)
    assert saved["ok"]

    got = await server.get_orientation("p1", part_id)
    o = got["orientation"]
    assert o["path_prefixes"] == [{"files": "routes/api*.php", "prefix": "/api"}]
    assert o["build_dirs"] == ["out"]
    assert o["source"] == "declared"


async def test_evidence_is_hashed_on_save_so_staleness_can_be_detected_later(srv):
    server, db, part_id, repo = srv
    await server.put_orientation("p1", part_id, server.OrientationBody(
        evidence=[{"path": "routes/api.php"}]))
    got = await server.get_orientation("p1", part_id)
    assert got["orientation"]["evidence"][0]["sha"]          # filled in by the server, not the client
    assert got["stale"] == []


async def test_a_changed_evidence_file_is_reported_stale_but_still_returned(srv):
    server, db, part_id, repo = srv
    await server.put_orientation("p1", part_id, server.OrientationBody(
        evidence=[{"path": "routes/api.php"}], build_dirs=["out"]))
    (repo / "routes" / "api.php").write_text("<?php Route::get('you');\n", encoding="utf-8")

    got = await server.get_orientation("p1", part_id)
    assert got["stale"] == ["routes/api.php"]
    assert got["orientation"]["build_dirs"] == ["out"]       # stale means suspect, not unusable


async def test_an_unknown_part_is_refused(srv):
    server, db, part_id, repo = srv
    res = await server.get_orientation("p1", "nope")
    assert res["ok"] is False


async def test_an_absolute_evidence_path_is_refused_not_silently_dropped(srv):
    # pathlib silently discards the left operand when the right is absolute: `root / "/etc/passwd"`
    # is just `/etc/passwd`. Without a guard, sha_of would happily hash and persist a file that has
    # nothing to do with this repository.
    server, db, part_id, repo = srv
    res = await server.put_orientation("p1", part_id, server.OrientationBody(
        evidence=[{"path": "/etc/passwd"}]))
    assert res["ok"] is False
    assert "escapes" in res["error"]
    # refused whole, not silently dropped down to zero evidence entries
    got = await server.get_orientation("p1", part_id)
    assert got["orientation"] is None


async def test_a_traversal_evidence_path_is_refused(srv):
    server, db, part_id, repo = srv
    res = await server.put_orientation("p1", part_id, server.OrientationBody(
        evidence=[{"path": "../../../../../../etc/passwd"}]))
    assert res["ok"] is False
    assert "escapes" in res["error"]
    got = await server.get_orientation("p1", part_id)
    assert got["orientation"] is None


async def test_a_part_from_a_different_project_is_refused_on_read_and_write(srv):
    # The `part_id` genuinely exists — just not in project "p1". A weaker test (an id that doesn't
    # exist at all) would pass even if the `part["project_id"] != project_id` check were deleted.
    server, db, part_id, repo = srv
    await db.create_project("p2", "Other", root_dir="")
    other_repo = repo.parent / "other"
    other_repo.mkdir()
    other_part_id = await db.create_part("p2", "other", str(other_repo))

    got = await server.get_orientation("p1", other_part_id)
    assert got["ok"] is False

    put = await server.put_orientation("p1", other_part_id, server.OrientationBody())
    assert put["ok"] is False


async def test_an_orientation_can_be_forgotten(srv):
    # The targeted undo for a wrong claim. Editing is not enough: a claim that should not be there at
    # all is not fixed by rewriting it, and OrientationStore.delete has had no caller until now.
    server, db, part_id, repo = srv
    await server.put_orientation("p1", part_id, server.OrientationBody(
        path_prefixes=[{"files": "routes/api*.php", "prefix": "/api"}],
        evidence=[{"path": "routes/api.php"}]))
    assert (await server.get_orientation("p1", part_id))["orientation"] is not None

    res = await server.delete_orientation("p1", part_id)
    assert res["ok"] and res["orientation"] is None and res["stale"] == []
    assert (await server.get_orientation("p1", part_id))["orientation"] is None


async def test_forgetting_an_orientation_leaves_the_part_alone(srv):
    server, db, part_id, repo = srv
    await server.put_orientation("p1", part_id, server.OrientationBody(build_dirs=["out"]))
    await server.delete_orientation("p1", part_id)
    parts = await db.list_parts("p1")
    assert [p["root_dir"] for p in parts] == [str(repo)]
    assert (repo / "routes" / "api.php").exists()


async def test_forgetting_one_part_leaves_the_others_orientation_alone(srv):
    server, db, part_id, repo = srv
    other = repo.parent / "frontend"
    other.mkdir()
    added = await server.add_part("p1", server.PartCreate(name="frontend", root_dir=str(other)))
    other_id = added["part"]["id"]
    await server.put_orientation("p1", part_id, server.OrientationBody(build_dirs=["out"]))
    await server.put_orientation("p1", other_id, server.OrientationBody(build_dirs=["dist"]))

    await server.delete_orientation("p1", part_id)

    assert (await server.get_orientation("p1", other_id))["orientation"]["build_dirs"] == ["dist"]


async def test_forgetting_an_unknown_part_is_refused(srv):
    server, db, part_id, repo = srv
    res = await server.delete_orientation("p1", "nope")
    assert res["ok"] is False and res["orientation"] is None


async def test_a_part_left_over_from_a_scan_says_so_instead_of_looking_untouched(srv):
    """Three different situations rendered as the same blank card: never scanned, scanned and found
    nothing to explain, and left over because `MAX_PER_SCAN` was already spent. Only the middle one
    writes a row, so the other two were indistinguishable — which is what the user hit.

    The response carries the third apart from the first. Note this is NOT a background queue and the
    endpoint must not imply one: nothing runs on its own, and the next Scan press is what picks the
    part up."""
    from glyph.improve import diagnose
    from glyph import server as srv_mod
    server, db, part_id, repo = srv

    res = await server.get_orientation("p1", part_id)
    assert res["orientation"] is None and res["deferred"] is False

    diagnose.record_queue(srv_mod.project_dir("p1"), ["backend"])
    res = await server.get_orientation("p1", part_id)
    assert res["orientation"] is None and res["deferred"] is True

    # A later scan that gets to it clears the claim, whether or not a row was written.
    diagnose.record_queue(srv_mod.project_dir("p1"), [])
    assert (await server.get_orientation("p1", part_id))["deferred"] is False


async def test_linking_a_projects_parts_to_their_repositories(srv, monkeypatch):
    """The user adds a project whose parts are folders they already cloned. Each folder knows its
    own remote, so nothing needs typing — and the point of the endpoint is that it REPORTS what it
    did per part, since a part with no GitHub side is an ordinary outcome, not a failure."""
    from glyph import server as srv_mod
    server, db, part_id, repo = srv

    class FakeManager:
        def __init__(self): self.db = db
        async def adopt_local(self, local_path, project_id=None, **kw):
            await db.add_github_repo("acme__backend", "https://github.com/acme/backend",
                                     local_path, "main", "gated_pr", project_id)
            return await db.get_github_repo("acme__backend")

    monkeypatch.setattr(srv_mod, "_repo_manager", lambda: FakeManager())
    res = await server.link_part_repos("p1")
    assert res["ok"] is True
    assert res["linked"] == {"backend": "acme__backend"}
    assert (await db.get_part(part_id))["repo_slug"] == "acme__backend"
