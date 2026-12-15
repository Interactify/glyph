import pytest_asyncio
from glyph.persistence.db import Database


@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    try:
        yield d
    finally:
        await d.close()


async def test_add_get_list_roundtrip(db):
    await db.add_github_repo("octo__hello", "https://github.com/octo/hello",
                             "/ws/repos/octo__hello", "main")
    row = await db.get_github_repo("octo__hello")
    assert row is not None
    assert row["url"] == "https://github.com/octo/hello"
    assert row["local_path"] == "/ws/repos/octo__hello"
    assert row["default_branch"] == "main"
    assert row["push_policy"] == "gated_pr"          # default
    assert [r["slug"] for r in await db.list_github_repos()] == ["octo__hello"]


async def test_set_policy_and_synced_and_remove(db):
    await db.add_github_repo("a__b", "https://github.com/a/b", "/ws/repos/a__b", "master")
    await db.set_github_repo_policy("a__b", "direct")
    await db.set_github_repo_synced("a__b", "2026-07-06T10:00:00")
    row = await db.get_github_repo("a__b")
    assert row["push_policy"] == "direct"
    assert row["last_synced_at"] == "2026-07-06T10:00:00"
    await db.remove_github_repo("a__b")
    assert await db.get_github_repo("a__b") is None
    assert await db.list_github_repos() == []


async def test_autonomy_level_default_and_set(db):
    await db.add_github_repo("o__r", "https://github.com/o/r", "/p", "main")
    assert (await db.get_github_repo("o__r"))["autonomy_level"] == "propose"  # default
    await db.set_github_repo_autonomy("o__r", "auto")
    assert (await db.get_github_repo("o__r"))["autonomy_level"] == "auto"


async def test_backfill_maps_legacy_push_policy(db):
    # legacy rows have autonomy_level NULL; backfill maps from push_policy
    await db.conn.execute("INSERT INTO github_repos (slug,url,local_path,default_branch,push_policy,autonomy_level) "
                          "VALUES ('g__p','u','/p','main','gated_pr',NULL)")
    await db.conn.execute("INSERT INTO github_repos (slug,url,local_path,default_branch,push_policy,autonomy_level) "
                          "VALUES ('d__p','u','/p','main','direct',NULL)")
    await db.conn.commit()
    await db.backfill_autonomy_levels()
    assert (await db.get_github_repo("g__p"))["autonomy_level"] == "propose"
    assert (await db.get_github_repo("d__p"))["autonomy_level"] == "auto"


async def test_github_issue_processed_dedup(db):
    assert await db.is_github_issue_processed("o__r", 4) is False
    await db.mark_github_issue_processed("o__r", 4)
    assert await db.is_github_issue_processed("o__r", 4) is True
    assert await db.is_github_issue_processed("o__r", 5) is False  # per-issue


async def test_repo_watched_watermark(db):
    assert await db.is_repo_watched("o__r") is False
    await db.mark_repo_watched("o__r")
    assert await db.is_repo_watched("o__r") is True


async def test_github_reviewed_tracking(db):
    assert await db.get_github_reviewed("o__r") is None
    await db.set_github_reviewed("o__r", 123.0)
    assert await db.get_github_reviewed("o__r") == 123.0
