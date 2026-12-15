"""A sub-agent's playbook survives a session reload — and starts working live, too.

`events.DelegationStarted` already carried a `playbook` field (added with the parallel work), and
`engine.py`'s `_playbook_label`/hardcoded `"verify"`/`"second-opinion"` values already reached the
LIVE event at every call site. But nothing forwarded it into `add_delegation`, the `delegation`
table had no column for it, and `get_timeline`'s explicit column list did not select it — so a
rehydrated session could never show a label the live one had just displayed. This file proves the
whole path: the DB layer (storage + migration + timeline), and that the engine's own delegation
call sites hand the same playbook to BOTH the stored row and the live event.
"""
import asyncio
import json
import sqlite3

import pytest_asyncio

from glyph.agent import events as ev
from glyph.agent.engine import Engine
from glyph.agent.llm import AssistantTurn, ToolCall
from glyph.builtin.tools import DelegateTool
from glyph.knowledge.store import KnowledgeStore
from glyph.persistence.db import Database
from glyph.tools.base import ToolRegistry
from glyph.tools.shell import ShellTool

#: The delegation table as it stood before `playbook` — the shape every database on a machine that
#: has been running Glyph actually has on disk (it already has `branch`, added earlier by the
#: parallel work). A fresh database gets the column from `_SCHEMA`, so a test that only ever calls
#: `connect` on a new path proves the default and never the migration.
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
    node_id              TEXT DEFAULT '',
    part                 TEXT DEFAULT '',
    branch               TEXT DEFAULT ''
)
"""


def _eng(db):
    e = Engine.__new__(Engine)
    e.db = db
    return e


async def _session():
    d = await Database.connect(":memory:")
    await d.create_project("p1", "P")
    await d.create_session("s1", "p1", "T")
    return d


# ---- DB layer -----------------------------------------------------------------------------------

async def test_a_delegation_records_its_playbook(tmp_path):
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_session("s1", "p1", "t")
    await db.add_delegation("d1", "s1", None, "look into it", playbook="research")
    rows = await db.list_delegations("s1")
    assert [r["playbook"] for r in rows] == ["research"]


async def test_a_delegation_without_a_playbook_reads_as_empty(tmp_path):
    """A plain, un-modal sub-agent (`delegate(task)` with no `playbook=`) must keep storing
    nothing, not the empty string rendered as a visible label — the frontend check is `m.playbook &&`."""
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_session("s1", "p1", "t")
    await db.add_delegation("d1", "s1", None, "do the thing")
    rows = await db.list_delegations("s1")
    assert rows[0]["playbook"] == ""


async def test_a_database_written_before_the_column_existed_is_migrated(tmp_path):
    """The migration itself, not the schema.

    Every real database on this machine predates the column, so `_SCHEMA` is the one path that
    never runs for them. This test builds the old table by hand — `CREATE TABLE IF NOT EXISTS`
    leaves it alone — and then asks the migration to do its job. Deleting the
    `ALTER TABLE delegation ADD COLUMN playbook` line from `db.py` fails it.
    """
    path = str(tmp_path / "old.sqlite")
    old = sqlite3.connect(path)
    old.executescript(_OLD_DELEGATION)
    old.execute("INSERT INTO delegation (id, session_id, task) VALUES ('d0', 's1', 'older work')")
    old.commit()
    old.close()

    db = await Database.connect(path)
    cur = await db.conn.execute("PRAGMA table_info(delegation)")
    assert "playbook" in {r[1] for r in await cur.fetchall()}, "the column was never added"

    # And it is readable, on the row that predates it and on one written after.
    await db.create_session("s1", "p1", "t")
    await db.add_delegation("d1", "s1", None, "newer work", playbook="review")
    rows = {r["id"]: r["playbook"] for r in await db.list_delegations("s1")}
    assert rows == {"d0": "", "d1": "review"}


async def test_a_database_written_before_the_review_column_existed_is_migrated(tmp_path):
    """The same for `review_json` — a second opinion's outcome and the answer it checked, which a
    reload puts the review back on the report with. Every real database predates it; deleting the
    `ALTER TABLE delegation ADD COLUMN review_json` line from `db.py` fails this."""
    path = str(tmp_path / "old.sqlite")
    old = sqlite3.connect(path)
    old.executescript(_OLD_DELEGATION)
    old.execute("INSERT INTO delegation (id, session_id, task) VALUES ('d0', 's1', 'older work')")
    old.commit()
    old.close()

    db = await Database.connect(path)
    cur = await db.conn.execute("PRAGMA table_info(delegation)")
    assert "review_json" in {r[1] for r in await cur.fetchall()}, "the column was never added"

    # Readable through the timeline — the reload's own read — on the old row and on a new one.
    await db.create_session("s1", "p1", "t")
    await db.add_delegation("d1", "s1", None, "review it", playbook="second-opinion",
                            review_json=json.dumps({"answer": "abc"}))
    await db.set_delegation_result("d1", "done", "fine",
                                   review_json=json.dumps({"answer": "abc", "verdict": "holds"}))
    await db.set_delegation_result("d0", "done", "old")          # no outcome given: none written
    items = {i["id"]: i for i in await db.get_timeline("s1") if i["kind"] == "delegation"}
    assert items["d0"]["review_json"] == ""
    assert json.loads(items["d1"]["review_json"]) == {"answer": "abc", "verdict": "holds"}


async def test_the_timeline_says_which_playbook_a_sub_agent_ran_under(tmp_path):
    """`list_delegations` uses `SELECT *`; the timeline names its columns one by one, and the
    timeline is what a reload rebuilds the conversation from. A field the timeline does not select
    is a field a reload cannot show, no matter what the live event carried."""
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_session("s1", "p1", "t")
    await db.add_delegation("d1", "s1", None, "check the diff", playbook="review")
    await db.add_delegation("d2", "s1", None, "a plain delegation")
    items = {i["id"]: i for i in await db.get_timeline("s1") if i["kind"] == "delegation"}
    assert items["d1"]["playbook"] == "review"
    assert items["d2"]["playbook"] == ""


# ---- engine: _open_judge_row (the verifier / second-opinion row) --------------------------------

async def test_open_judge_row_stamps_verify_on_both_the_row_and_the_event():
    """`_open_judge_row`'s only two callers are the verifier (playbook="verify") and the second
    opinion (playbook="second-opinion") — both hardcode the value at the call site, per
    test_a_sub_agent_is_linked_to_the_plan_task_it_works_on's source check. This proves the value
    they pass in actually reaches the stored row and the live event, unconditionally."""
    d = await _session()
    eng = _eng(d)
    got = []
    await eng._open_judge_row("j1", "s1", "check the work", "Verification", got.append,
                              node_id="n1", playbook="verify")
    assert len(got) == 1 and isinstance(got[0], ev.DelegationStarted)
    assert got[0].playbook == "verify"
    row = await d.get_delegation("j1")
    assert row["playbook"] == "verify"


async def test_a_judges_row_takes_its_position_under_the_runs_lock():
    lock = asyncio.Lock()
    seen: list[bool] = []

    class _DB:
        async def next_seq(self, session_id):
            seen.append(lock.locked())
            return 7

        async def add_delegation(self, *a, **k):
            seen.append(lock.locked())

    eng = Engine.__new__(Engine)
    eng.db = _DB()
    await eng._open_judge_row("verify-1", "s1", "judge it", "Verification", lambda e: None,
                              node_id="a", playbook="verify", lock=lock)
    assert seen == [True, True]
    assert not lock.locked()


# ---- engine: a real delegate-tool run, live event + stored row ----------------------------------

@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    try:
        yield d
    finally:
        await d.close()


class _DelegatingOnce:
    """Main turn delegates one subtask with a playbook; the sub-agent turn just finishes."""

    def __init__(self, playbook: str):
        self.calls = 0
        self.playbook = playbook

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        self.calls += 1
        if self.calls == 1:
            return AssistantTurn(content="", tool_calls=[ToolCall(
                "c1", "delegate", json.dumps({"task": "look into it", "playbook": self.playbook}))])
        return AssistantTurn(content="done", tool_calls=[])


async def test_a_delegated_runs_playbook_reaches_the_live_event_and_the_stored_row(db, tmp_path):
    """The value in `delegate(task, playbook="research")` used to feed `playbook_text`/
    `playbook_tools` (what the sub-agent's OWN prompt sees) but never the client-facing label — a
    task's line in the conversation, and a reload's copy of it, were both dark. This runs the whole
    path: the tool call, through `runner`/`_delegate_run`, to the broadcast event and the DB row."""
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    llm = _DelegatingOnce("research")
    broadcasts = []
    eng = Engine(
        db=db, llm_factory=lambda model=None: llm,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([ShellTool(), DelegateTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=broadcasts.append,
    )
    eng.start()
    await eng.enqueue("s1", "p1", "main task")
    await eng.resume()
    await eng.queue_idle()

    started = next(b for b in broadcasts if b.get("type") == "delegation_started")
    assert started["playbook"] == "research"
    row = await db.get_delegation(started["id"])
    assert row is not None and row["playbook"] == "research"


async def test_a_plain_delegation_stores_and_emits_no_playbook(db, tmp_path):
    """The un-modal case: `delegate(task)` with no playbook must not send `"none"` or any other
    default — an empty string is what the frontend already treats as falsy."""
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")

    class _PlainDelegate:
        def __init__(self):
            self.calls = 0

        async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
            self.calls += 1
            if self.calls == 1:
                return AssistantTurn(content="", tool_calls=[ToolCall(
                    "c1", "delegate", json.dumps({"task": "just do it"}))])
            return AssistantTurn(content="done", tool_calls=[])

    llm = _PlainDelegate()
    broadcasts = []
    eng = Engine(
        db=db, llm_factory=lambda model=None: llm,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([ShellTool(), DelegateTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=broadcasts.append,
    )
    eng.start()
    await eng.enqueue("s1", "p1", "main task")
    await eng.resume()
    await eng.queue_idle()

    started = next(b for b in broadcasts if b.get("type") == "delegation_started")
    assert started["playbook"] == ""
    row = await db.get_delegation(started["id"])
    assert row is not None and row["playbook"] == ""


async def test_a_plan_leaf_records_the_implement_playbook_it_ran_under(db, tmp_path):
    """The plan leaf is the most common delegation (`run_leaf` → `runner_with_id(…, playbook=
    "implement")`), and nothing covered its stored row: removing `playbook=` from that
    `add_delegation` left every test green (final review, M5)."""
    from glyph.builtin.tools import DelegateTool
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode, resolve_blueprint_base
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    s = BlueprintStore(resolve_blueprint_base("", str(tmp_path / "p")))
    s.write_node("s1", TaskNode(id="root", title="root", children=["a"]))
    s.write_node("s1", TaskNode(id="a", title="Byg A", parent="root", acceptance="A findes"))

    class _Done:
        async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
            return AssistantTurn(content="udført", tool_calls=[])

    broadcasts = []
    eng = Engine(db=db, llm_factory=lambda model=None: _Done(),
                 registry_factory=lambda store=None, disabled=None: ToolRegistry([DelegateTool()]),
                 store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
                 broadcast=broadcasts.append, reflect_enabled=lambda: False, verify_enabled=lambda: False)
    eng.start()
    await eng.enqueue("s1", "p1", "Execute the plan.", run_mode="execute_plan")
    await eng.resume()
    await eng.queue_idle()

    did = s.get_node("s1", "a").delegation_id
    assert did
    row = await db.get_delegation(did)
    assert row is not None and row["playbook"] == "implement"
    started = next(b for b in broadcasts if b.get("type") == "delegation_started" and b.get("id") == did)
    assert started["playbook"] == "implement"            # the stored label is the live one


async def test_the_timeline_says_which_call_started_a_sub_agent(tmp_path):
    """The conversation shows a `delegate` call and the sub-agent it started as ONE line; a reload
    can only do that if the timeline hands back the call id. '' for one nothing called."""
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_session("s1", "p1", "t")
    await db.add_delegation("d1", "s1", None, "check the diff", playbook="review", call_id="c7")
    await db.add_delegation("d2", "s1", None, "a plan task")
    items = {i["id"]: i for i in await db.get_timeline("s1") if i["kind"] == "delegation"}
    assert items["d1"]["call_id"] == "c7"
    assert items["d2"]["call_id"] == ""


async def test_a_database_written_before_the_call_id_column_existed_is_migrated(tmp_path):
    path = str(tmp_path / "old.sqlite")
    old = sqlite3.connect(path)
    old.executescript(_OLD_DELEGATION)
    old.execute("INSERT INTO delegation (id, session_id, task) VALUES ('d0', 's1', 'older work')")
    old.commit()
    old.close()

    db = await Database.connect(path)
    cur = await db.conn.execute("PRAGMA table_info(delegation)")
    assert "call_id" in {r[1] for r in await cur.fetchall()}, "the column was never added"
    await db.create_session("s1", "p1", "t")
    items = {i["id"]: i for i in await db.get_timeline("s1") if i["kind"] == "delegation"}
    assert items["d0"]["call_id"] == ""
