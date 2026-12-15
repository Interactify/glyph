import pytest

from glyph.persistence.db import Database


@pytest.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "glyph.db"))
    yield d
    await d.conn.close()


async def test_purge_forgets_everything_learned_about_a_repo(db):
    slug, pid = "acme__site", "github__acme__site"
    await db.add_github_repo(slug, "https://github.com/acme/site", str("/tmp/clone"), "main")
    await db.create_project(pid, "acme/site", root_dir="/tmp/clone")
    await db.set_github_repo_project(slug, pid)
    # the state that made a re-added repo look like it never left
    await db.mark_github_issue_processed(slug, 7)
    await db.mark_repo_watched(slug)
    await db.set_github_reviewed(slug, 123.0)
    await db.set_autopilot(pid, state="paused")
    await db.set_steward(pid, enabled=1, cadence="hourly")

    await db.remove_github_repo(slug)
    await db.purge_repo_state(slug, pid)

    assert not await db.is_github_issue_processed(slug, 7)   # old issues get re-triaged from scratch
    assert not await db.is_repo_watched(slug)                # the watcher re-baselines
    assert await db.get_github_reviewed(slug) in (None, 0, 0.0)
    assert await db.get_project(pid) is None                 # the project itself is gone
    assert (await db.get_steward(pid)).get("enabled") in (0, None, False)
    assert (await db.get_autopilot(pid)).get("state") in ("off", None)


async def test_plain_remove_still_only_unlinks(db):
    """The non-purge path must stay non-destructive — removing to re-clone elsewhere keeps the work."""
    slug, pid = "acme__site", "github__acme__site"
    await db.add_github_repo(slug, "https://github.com/acme/site", "/tmp/clone", "main")
    await db.create_project(pid, "acme/site", root_dir="/tmp/clone")
    await db.mark_github_issue_processed(slug, 7)

    await db.remove_github_repo(slug)

    assert not [r for r in await db.list_github_repos() if r["slug"] == slug]
    assert await db.is_github_issue_processed(slug, 7)       # still remembered
    assert await db.get_project(pid) is not None


async def test_purge_is_safe_on_a_repo_with_no_state(db):
    await db.purge_repo_state("never__seen", "github__never__seen")   # must not raise
