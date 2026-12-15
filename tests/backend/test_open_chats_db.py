"""The data under the open-chats sidebar: a hidden No-project project, listed/done chat state and
the migration that sorts existing chats into open or done."""
import sqlite3

from glyph.persistence.db import Database, _SCHEMA


def _ids(rows):
    return [r["id"] for r in rows]


async def test_no_project_exists_hidden_after_connect(tmp_path):
    path = str(tmp_path / "t.db")
    db = await Database.connect(path)
    p = await db.get_project("no-project")
    assert p["name"] == "No project" and p["hidden"] == 1
    await db.close()
    db = await Database.connect(path)
    cur = await db.conn.execute("SELECT COUNT(*) FROM projects WHERE id = 'no-project'")
    assert (await cur.fetchone())[0] == 1
    await db.close()


async def test_list_projects_hides_hidden_unless_asked(db):
    assert "no-project" not in _ids(await db.list_projects())
    assert "no-project" in _ids(await db.list_projects(include_hidden=True))


async def test_open_list_spans_projects_and_carries_project_name(db):
    await db.create_project("p1", "Alpha")
    await db.create_project("p2", "Beta")
    await db.create_session("s1", "p1", "one", started_by="person", listed=True)
    await db.create_session("s2", "p2", "two", started_by="person", listed=True)
    rows = {r["id"]: r for r in await db.list_open_sessions()}
    assert rows["s1"]["project_name"] == "Alpha"
    assert rows["s2"]["project_name"] == "Beta"
    assert rows["s1"]["project_hidden"] == 0


async def test_glyph_session_is_not_open_until_listed(db):
    await db.create_project("p1", "Alpha")
    await db.create_session("s1", "p1", "Fix: x")
    assert "s1" not in _ids(await db.list_open_sessions())
    assert await db.mark_listed("s1") is True
    assert "s1" in _ids(await db.list_open_sessions())
    assert await db.mark_listed("s1") is False


async def test_done_leaves_open_list_and_reopen_returns(db):
    await db.create_project("p1", "Alpha")
    await db.create_session("s1", "p1", "one", started_by="person", listed=True)
    await db.set_session_done("s1", True)
    assert "s1" not in _ids(await db.list_open_sessions())
    assert "s1" in _ids(await db.list_done_sessions())
    assert (await db.get_open_chat("s1"))["done_at"]
    await db.set_session_done("s1", False)
    assert "s1" in _ids(await db.list_open_sessions())
    assert "s1" not in _ids(await db.list_done_sessions())


async def test_mark_listed_does_not_reopen_a_done_chat(db):
    await db.create_project("p1", "Alpha")
    await db.create_session("s1", "p1", "one")
    await db.mark_listed("s1")
    await db.set_session_done("s1", True)
    assert await db.mark_listed("s1") is False
    assert "s1" not in _ids(await db.list_open_sessions())
    assert await db.get_open_chat("missing") is None


def _old_db(path):
    """A database as it was before open/done: the current _SCHEMA (which lacks the new columns)
    plus the older columns the inserts need."""
    c = sqlite3.connect(path)
    c.executescript(_SCHEMA)
    c.execute("ALTER TABLE sessions ADD COLUMN proposal_id TEXT")
    c.execute("INSERT INTO projects (id, name) VALUES ('p1', 'P')")
    rows = [
        ("recent", "hello", "normal", None, "-2 days"),
        ("old", "ancient", "normal", None, "-30 days"),
        ("fix", "Fix: x", "normal", None, "-1 days"),
        ("charter", "anything", "charter", None, "-1 days"),
        ("prop", "anything", "normal", "p", "-1 days"),
    ]
    for sid, title, kind, prop, ago in rows:
        c.execute(
            "INSERT INTO sessions (id, project_id, title, kind, proposal_id, created_at, updated_at) "
            "VALUES (?, 'p1', ?, ?, ?, datetime('now', ?), datetime('now', ?))",
            (sid, title, kind, prop, ago, ago))
    c.commit()
    c.close()


async def _snapshot(db):
    cur = await db.conn.execute(
        "SELECT id, started_by, listed_at, done_at, updated_at FROM sessions ORDER BY id")
    return [dict(r) for r in await cur.fetchall()]


async def test_migration_backfills_existing_sessions(tmp_path):
    path = str(tmp_path / "old.db")
    _old_db(path)
    db = await Database.connect(path)
    rows = {r["id"]: r for r in await _snapshot(db)}
    assert rows["recent"]["started_by"] == "person"
    assert rows["recent"]["listed_at"] and rows["recent"]["done_at"] is None
    assert rows["old"]["started_by"] == "person"
    assert rows["old"]["done_at"] == rows["old"]["updated_at"]
    for sid in ("fix", "charter", "prop"):
        assert rows[sid]["started_by"] == "glyph"
        assert rows[sid]["listed_at"] is None and rows[sid]["done_at"] is None
    first = await _snapshot(db)
    await db.close()
    db = await Database.connect(path)
    assert await _snapshot(db) == first
    await db.close()


async def _flag(db):
    return await db.get_setting(Database.OPEN_CHATS_BACKFILL_FLAG)


async def test_migration_runs_once_and_sets_its_flag(tmp_path):
    path = str(tmp_path / "old.db")
    _old_db(path)
    db = await Database.connect(path)
    assert await _flag(db) == "done"
    # The person changes things after the migration: they must survive every later boot.
    await db.set_session_done("recent", True)
    await db.set_session_done("old", False)
    after = await _snapshot(db)
    await db.close()
    db = await Database.connect(path)
    assert await _snapshot(db) == after
    await db.close()


def _crashed_after_alter(path):
    """What a crash between the ALTERs and the backfill's commit left: the new columns, all at their
    defaults, and no flag."""
    _old_db(path)
    c = sqlite3.connect(path)
    for ddl in ("ALTER TABLE projects ADD COLUMN hidden INTEGER DEFAULT 0",
                "ALTER TABLE sessions ADD COLUMN started_by TEXT DEFAULT 'glyph'",
                "ALTER TABLE sessions ADD COLUMN listed_at TEXT",
                "ALTER TABLE sessions ADD COLUMN done_at TEXT"):
        c.execute(ddl)
    c.commit()
    c.close()


async def test_migration_interrupted_after_the_alter_runs_on_next_connect(tmp_path):
    path = str(tmp_path / "crashed.db")
    _crashed_after_alter(path)
    db = await Database.connect(path)
    rows = {r["id"]: r for r in await _snapshot(db)}
    assert rows["recent"]["started_by"] == "person" and rows["recent"]["listed_at"]
    assert rows["old"]["done_at"] == rows["old"]["updated_at"]
    assert rows["fix"]["started_by"] == "glyph"
    assert await _flag(db) == "done"
    await db.close()


async def test_a_db_migrated_by_the_previous_code_is_not_backfilled_again(tmp_path):
    """The code before the flag ran the backfill on the ALTER alone, so a database it migrated has
    the columns and no flag. The person's later choices there must stand."""
    path = str(tmp_path / "prev.db")
    _crashed_after_alter(path)
    c = sqlite3.connect(path)
    # What the previous backfill wrote, then what the person did afterwards: put the recent chat
    # away and took the old one up again.
    c.execute("UPDATE sessions SET started_by = 'person' WHERE id IN ('recent', 'old')")
    c.execute("UPDATE sessions SET listed_at = created_at WHERE started_by = 'person'")
    c.execute("UPDATE sessions SET done_at = datetime('now') WHERE id = 'recent'")
    c.commit()
    c.close()
    db = await Database.connect(path)
    rows = {r["id"]: r for r in await _snapshot(db)}
    assert rows["recent"]["done_at"] is not None
    assert rows["old"]["done_at"] is None
    assert await _flag(db) == "done"
    await db.close()
