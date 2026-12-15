"""A sub-agent's row says which repository it worked in.

Without it, a delegation on a multi-repository project can only be traced back to the session's
working directory — which is one directory for the whole run, and therefore says nothing about a
sub-agent that worked in a sibling."""
import sqlite3

from glyph.persistence.db import Database

#: The delegation table as it stood before `part` — the shape every database on a machine that has
#: been running Glyph actually has on disk. A fresh database gets the column from `_SCHEMA`, so a
#: test that only ever calls `connect` on a new path proves the default and never the migration.
_OLD_DELEGATION = """
CREATE TABLE delegation (
    id                   TEXT PRIMARY KEY,
    session_id           TEXT NOT NULL,
    employee_id          TEXT,
    parent_delegation_id TEXT,
    task                 TEXT NOT NULL,
    status               TEXT DEFAULT 'running',
    result               TEXT DEFAULT '',
    created_at           TEXT DEFAULT (datetime('now')),
    finished_at          TEXT,
    seq                  INTEGER,
    title                TEXT DEFAULT '',
    node_id              TEXT DEFAULT ''
)
"""


async def test_a_delegation_records_its_repository(tmp_path):
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_session("s1", "p1", "t")
    await db.add_delegation("d1", "s1", None, "do the thing", part="api")
    rows = await db.list_delegations("s1")
    assert [r["part"] for r in rows] == ["api"]


async def test_a_delegation_without_a_repository_reads_as_empty(tmp_path):
    """The single-repository case, and every row written before the column existed."""
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_session("s1", "p1", "t")
    await db.add_delegation("d1", "s1", None, "do the thing")
    rows = await db.list_delegations("s1")
    assert rows[0]["part"] == ""


async def test_a_database_written_before_the_column_existed_is_migrated(tmp_path):
    """The migration itself, not the schema.

    Every real database on this machine predates the column, so `_SCHEMA` is the one path that
    never runs for them. This test builds the old table by hand — `CREATE TABLE IF NOT EXISTS`
    leaves it alone — and then asks the migration to do its job. Deleting the
    `ALTER TABLE delegation ADD COLUMN part` line from `db.py` fails it.
    """
    path = str(tmp_path / "old.sqlite")
    old = sqlite3.connect(path)
    old.executescript(_OLD_DELEGATION)
    old.execute("INSERT INTO delegation (id, session_id, task) VALUES ('d0', 's1', 'older work')")
    old.commit()
    old.close()

    db = await Database.connect(path)
    cur = await db.conn.execute("PRAGMA table_info(delegation)")
    assert "part" in {r[1] for r in await cur.fetchall()}, "the column was never added"

    # And it is readable, on the row that predates it and on one written after.
    await db.create_session("s1", "p1", "t")
    await db.add_delegation("d1", "s1", None, "newer work", part="api")
    rows = {r["id"]: r["part"] for r in await db.list_delegations("s1")}
    assert rows == {"d0": "", "d1": "api"}


async def test_the_timeline_says_which_repository_a_sub_agent_worked_in(tmp_path):
    """`list_delegations` uses `SELECT *`; the timeline names its columns one by one, and the
    timeline is what the session view and the sub-agent thread line are built from. A field the UI
    cannot reach is a field that shipped unreachable."""
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_session("s1", "p1", "t")
    await db.add_delegation("d1", "s1", None, "do the thing", part="api")
    await db.add_delegation("d2", "s1", None, "the single-repository case")
    items = {i["id"]: i for i in await db.get_timeline("s1") if i["kind"] == "delegation"}
    assert items["d1"]["part"] == "api"
    assert items["d2"]["part"] == ""
