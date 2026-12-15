# tests/backend/test_project_reset.py
"""A reset forgets what Glyph LEARNED about a project. Three things it must never take with it: the
`projects` row, the GitHub repo link, and the `project_part` rows — each one a path the user typed."""
import os

import pytest_asyncio

from glyph.persistence.db import Database


@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    try:
        yield d
    finally:
        await d.close()


async def _seed(db, tmp_path, project_id="p1"):
    repo = tmp_path / "backend"
    repo.mkdir()
    await db.create_project(project_id, "Media", root_dir=str(repo))
    await db.create_part(project_id, "backend", str(repo))
    await db.add_github_repo("acme__api", "https://github.com/acme/api",
                             str(tmp_path / "clone"), "main", project_id=project_id)
    await db.create_session("s1", project_id, "a session")
    await db.add_message("m1", "s1", "user", "hi")
    await db.add_delegation("d1", "s1", None, "look into it")
    await db.add_queue_item("s1", project_id, True, False, "grundig")
    await db.create_cron("c1", project_id, "do a thing", 3600, 0.0)
    await db.add_notification("n1", project_id, "info", "a title")
    await db.add_process("proc1", project_id, "s1", "npm run dev", str(repo), 42, "/tmp/x.log")
    await db.set_toggle(project_id, "tool", "shell", False)
    await db.set_improve_autonomy(project_id, "bugfix", "auto")
    await db.set_autopilot(project_id, state="paused")
    await db.set_steward(project_id, charter="ship it")
    await db.set_gauntlet(project_id, reference_value="Diablo 2")
    await db.set_project_var(project_id, "API_KEY", "secret", True)
    return repo


async def test_the_project_itself_survives_a_reset(db, tmp_path):
    repo = await _seed(db, tmp_path)
    await db.clear_project_learning("p1")
    proj = await db.get_project("p1")
    assert proj is not None and proj["root_dir"] == str(repo)


async def test_the_github_repo_link_survives_a_reset(db, tmp_path):
    # remove_github_repo would drop it; the reset must not go anywhere near that path, or the clone
    # on disk is orphaned with nothing pointing at it.
    await _seed(db, tmp_path)
    await db.clear_project_learning("p1")
    assert [r["slug"] for r in await db.list_github_repos()] == ["acme__api"]


async def test_the_parts_survive_a_reset_because_the_user_typed_them(db, tmp_path):
    # Without parts the scan refuses to run at all ("a scan needs at least two parts with existing
    # directories", server.py:959-961), and backfill_parts is once-ever so nothing brings them back.
    repo = await _seed(db, tmp_path)
    await db.clear_project_learning("p1")
    parts = await db.list_parts("p1")
    assert [p["name"] for p in parts] == ["backend"]
    assert parts[0]["root_dir"] == str(repo)


async def test_the_variables_the_user_typed_survive_a_reset(db, tmp_path):
    # delete_project clears project_vars (db.py:697) and copying that table loop is the natural
    # mistake. The `secret` column holds values the user entered by hand and nothing else on the
    # machine has them, so this is the third kept-row promise and it needs its own guard.
    await _seed(db, tmp_path)
    await db.clear_project_learning("p1")
    assert await db.get_project_env("p1") == {"API_KEY": "secret"}


async def test_the_learned_rows_are_gone(db, tmp_path):
    await _seed(db, tmp_path)
    await db.clear_project_learning("p1")
    assert await db.get_session("s1") is None
    assert await db.get_messages("s1") == []
    assert await db.get_delegation("d1") is None          # delete_session leaves these orphaned
    assert await db.list_crons("p1") == []
    assert await db.get_process("proc1") is None
    assert await db.list_queue_items() == []
    assert (await db.get_disabled("p1"))["tool"] == set()
    assert (await db.get_improve_config("p1"))["bugfix"] == "propose"
    assert (await db.get_autopilot("p1"))["state"] == "off"
    assert (await db.get_steward("p1"))["charter"] == ""
    assert (await db.get_gauntlet("p1"))["reference_value"] == ""


async def test_the_github_issue_watermarks_survive_a_reset_deliberately(db, tmp_path):
    """The three slug-scoped watermarks fall outside both axes this reset enumerates ("has a
    project_id", "hangs off a session"), so they were kept by accident, not by decision.
    `purge_repo_state` — whose ORDER this reset copies — clears exactly these three on top of the
    four `clear_project_learning` clears, and names them in its own docstring.

    The decision is now made and written down: they stay. `purge_repo_state` deletes the repo LINK
    and the project, so re-adding the repo is a fresh, explicit choice by the user; a reset keeps the
    link, and `GithubPoller` keeps ticking against the same live tracker with no user action in
    between. Clearing `github_processed` alone re-triages the entire open backlog three items per
    tick, commenting and opening PRs a second time on an `auto` repo. Clearing all three the way
    `purge_repo_state` does is saved from that only by the re-baseline in `GithubPoller.tick` — which
    builds its baseline from `mgr.list_issues`/`list_prs` and falls back to an EMPTY list when either
    call fails, marking the repo watched regardless. One failed API call at that one tick and the
    reset becomes exactly the duplicate-comment storm it was trying to avoid, and the payoff for
    running that risk is near zero: after the re-baseline Glyph would not revisit those issues
    anyway.

    Asserted here so the day someone adds the three DELETEs, the test says why they were left out."""
    await _seed(db, tmp_path)
    await db.mark_github_issue_processed("acme__api", 42)
    await db.mark_repo_watched("acme__api")
    await db.set_github_reviewed("acme__api", 1234.0)

    await db.clear_project_learning("p1")

    assert await db.is_github_issue_processed("acme__api", 42) is True
    assert await db.is_repo_watched("acme__api") is True
    assert await db.get_github_reviewed("acme__api") == 1234.0
    # and the reasoning has to be findable from the function that makes the choice
    doc = Database.clear_project_learning.__doc__ or ""
    assert "github_processed" in doc and "github_watched" in doc and "github_reviewed" in doc


async def test_another_project_is_untouched(db, tmp_path):
    await _seed(db, tmp_path)
    await db.create_project("p2", "Other")
    await db.create_session("s2", "p2", "keep me")
    await db.create_cron("c2", "p2", "keep firing", 60, 0.0)
    await db.clear_project_learning("p1")
    assert await db.get_session("s2") is not None
    assert [c["id"] for c in await db.list_crons("p2")] == ["c2"]


def _seed_dir(pdir):
    """The shape `ls ~/.glyph/projects/*` really has."""
    (pdir / "improve").mkdir(parents=True)
    (pdir / "skills" / "deploy").mkdir(parents=True)
    (pdir / "MEMORY.md").write_text("- a learned fact\n", encoding="utf-8")
    (pdir / "orientation.json").write_text('{"version": 1, "orientations": []}', encoding="utf-8")
    (pdir / "integrations_scan.json").write_text("{}", encoding="utf-8")
    (pdir / "improve" / "proposals.json").write_text("[]", encoding="utf-8")
    (pdir / "skills" / "deploy" / "SKILL.md").write_text("# deploy\n", encoding="utf-8")
    (pdir / "docs").mkdir()
    (pdir / "docs" / "spec.md").write_text("the user's own upload", encoding="utf-8")


async def test_reset_removes_glyphs_learning_from_the_project_dir(db, tmp_path):
    from glyph.persistence.reset import reset_project_state
    await _seed(db, tmp_path)
    pdir = tmp_path / "app" / "p1"
    _seed_dir(pdir)

    out = await reset_project_state(db, "p1", str(pdir))

    assert not (pdir / "MEMORY.md").exists()
    assert not (pdir / "orientation.json").exists()
    assert not (pdir / "integrations_scan.json").exists()
    assert not (pdir / "improve").exists()
    assert not (pdir / "skills").exists()
    assert set(out) == {"removed", "failed"}


async def test_reset_keeps_the_users_old_uploads(db, tmp_path):
    # `docs/` holds what the user uploaded while Glyph had a Documents feature. Nothing reads it any
    # more, but it is the user's data, never Glyph's learning, so a reset leaves it standing.
    from glyph.persistence.reset import reset_project_state
    await _seed(db, tmp_path)
    pdir = tmp_path / "app" / "p1"
    _seed_dir(pdir)

    out = await reset_project_state(db, "p1", str(pdir))

    assert (pdir / "docs" / "spec.md").read_text(encoding="utf-8") == "the user's own upload"
    assert "docs" not in out["removed"] and "docs" not in out["failed"]


async def test_a_project_dir_that_was_never_created_is_not_an_error(db, tmp_path):
    from glyph.persistence.reset import reset_project_state
    await _seed(db, tmp_path)
    out = await reset_project_state(db, "p1", str(tmp_path / "app" / "never"))
    assert out["removed"] == []
    assert await db.get_project("p1") is not None


async def test_a_directory_reset_cannot_remove_is_not_reported_as_removed(db, tmp_path):
    # A file the containing directory has no write permission on can't be unlinked, so rmtree's
    # ignore_errors=True swallows the failure and the directory is left behind, still non-empty.
    from glyph.persistence.reset import reset_project_state
    await _seed(db, tmp_path)
    pdir = tmp_path / "app" / "p1"
    _seed_dir(pdir)
    locked = pdir / "improve"
    os.chmod(locked, 0o500)   # no write on "improve" itself: proposals.json inside can't be unlinked
    try:
        out = await reset_project_state(db, "p1", str(pdir))
    finally:
        os.chmod(locked, 0o700)   # restore before tmp_path's own teardown removes the tree

    assert "improve" not in out["removed"]
    assert locked.exists()
    assert (locked / "proposals.json").exists()
    # the rest of the directory must still be cleared despite the one entry that refused to go
    assert not (pdir / "MEMORY.md").exists()
    assert not (pdir / "skills").exists()


async def test_a_failed_removal_is_named_in_a_failed_list(db, tmp_path):
    # "not in removed" alone doesn't tell a caller anything failed at all — a bare summary of what
    # went cannot be distinguished from a reset that was asked to do less. The endpoint that reports
    # {"ok": True} to the user needs a positive list of what did NOT go, not just an absence.
    from glyph.persistence.reset import reset_project_state
    await _seed(db, tmp_path)
    pdir = tmp_path / "app" / "p1"
    _seed_dir(pdir)
    locked = pdir / "improve"
    os.chmod(locked, 0o500)
    try:
        out = await reset_project_state(db, "p1", str(pdir))
    finally:
        os.chmod(locked, 0o700)

    assert out["failed"] == ["improve"]


def test_the_reset_module_does_not_restate_the_disproven_working_dir_rule():
    """The seventh instance of a sentence this project has already declared wrong, and the last one
    left — sitting in the module that does the deleting, contradicting `server.reset_project` and
    `ResetProjectCard.tsx`, both of which were corrected. `resolve_blueprint_base`
    (`knowledge/blueprint.py`) resolves an EXISTING slug by wherever its `blueprints/<slug>/` tree
    already lives, never by where the session's working directory points now, so `<repo>/.glyph/`
    being untouched does NOT mean a session's plans survive a reset. The wording is copied from the
    two places that already got it right rather than phrased an eighth way."""
    from glyph.persistence import reset as reset_mod
    doc = reset_mod.__doc__ or ""
    assert "so this does not reset those plans" not in doc
    assert "where a working-dir session's task tree and brief live" not in doc
    assert "resolve_blueprint_base" in doc
    assert "first written" in doc
