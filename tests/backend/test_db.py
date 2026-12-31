import pytest

from glyph.persistence.db import Database


async def test_queue_item_crud_and_ordering():
    d = await Database.connect(":memory:")
    await d.add_queue_item("a", "p1", True, False, "grundig")
    await d.add_queue_item("b", "p1", False, True, "hurtig")
    rows = await d.list_queue_items()
    assert [r["session_id"] for r in rows] == ["a", "b"]
    assert rows[0]["position"] < rows[1]["position"]
    assert rows[1]["deep_research"] == 1 and rows[1]["depth"] == "hurtig"
    await d.set_queue_positions([("b", 0), ("a", 1)])
    assert [r["session_id"] for r in await d.list_queue_items()] == ["b", "a"]
    await d.delete_queue_item("b")
    assert [r["session_id"] for r in await d.list_queue_items()] == ["a"]


async def test_delete_session_clears_its_queue_item():
    d = await Database.connect(":memory:")
    await d.create_project("p1", "P")
    await d.create_session("s1", "p1", "T")
    await d.add_queue_item("s1", "p1", True, False, "grundig")
    await d.delete_session("s1")
    assert await d.list_queue_items() == []


async def test_a_fresh_database_has_none_of_the_removed_tables():
    """Documents (`doc_chunk`) and the chef/org layer (`employee`, `session_team`) are gone. A fresh
    database never creates their tables, so every statement that still named one would raise "no
    such table" — the three deletes below are the ones that used to."""
    d = await Database.connect(":memory:")
    cur = await d.conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    tables = {r["name"] for r in await cur.fetchall()}
    assert not ({"doc_chunk", "employee", "session_team"} & tables)
    await d.create_project("p1", "P")
    await d.create_session("s1", "p1", "T")
    await d.create_session("s2", "p1", "T")
    await d.delete_session("s1")
    await d.clear_project_learning("p1")
    await d.delete_project("p1")
    assert await d.get_project("p1") is None


async def test_reset_running_sessions():
    d = await Database.connect(":memory:")
    await d.create_project("p1", "P")
    await d.create_session("s1", "p1", "T")
    await d.set_session_status("s1", "running")
    await d.reset_running_sessions()
    assert (await d.get_session("s1"))["status"] == "error"


async def test_queue_item_carries_employee():
    d = await Database.connect(":memory:")
    await d.add_queue_item("s1", "p1", True, False, "grundig", employee_id="e1")
    row = (await d.list_queue_items())[0]
    assert row["employee_id"] == "e1"


async def test_queue_item_carries_verify_flag():
    d = await Database.connect(":memory:")
    await d.add_queue_item("s1", "p1", True, False, "grundig")                 # default on
    await d.add_queue_item("s2", "p1", True, False, "grundig", verify=False)   # per-task off
    rows = {r["session_id"]: r for r in await d.list_queue_items()}
    assert rows["s1"]["verify"] == 1
    assert rows["s2"]["verify"] == 0


async def test_notification_crud_and_unread():
    d = await Database.connect(":memory:")
    await d.add_notification("n1", "p1", "escalation", "Beslutning", "Vælg A eller B", "s1", "a1")
    await d.add_notification("n2", "p1", "error", "Kørsel fejlede", "boom", "s2", None)
    items = await d.list_notifications()
    assert {i["title"] for i in items} == {"Beslutning", "Kørsel fejlede"}
    assert await d.unread_count() == 2
    await d.mark_notification_read("n1")
    assert await d.unread_count() == 1
    await d.mark_all_notifications_read()
    assert await d.unread_count() == 0
    await d.delete_notification("n2")
    assert [i["id"] for i in await d.list_notifications()] == ["n1"]


async def test_process_crud_and_history_trim():
    d = await Database.connect(":memory:")
    await d.add_process("p1", "proj", "sess", "npm run dev", "/app", 1234, "/logs/p1.log")
    rows = await d.list_processes()
    assert any(r["id"] == "p1" and r["status"] == "running" and r["pid"] == 1234
               for r in rows["running"])
    await d.set_process_status("p1", "exited", exit_code=0)
    after = await d.list_processes()
    assert not after["running"]
    h = after["history"][0]
    assert h["id"] == "p1" and h["status"] == "exited" and h["exit_code"] == 0 and h["ended_at"]
    # history trims to the most recent 50
    for i in range(55):
        await d.add_process(f"h{i}", "proj", "s", "echo", "/", i, "")
        await d.set_process_status(f"h{i}", "exited", exit_code=0)
    assert len((await d.list_processes())["history"]) <= 50


async def test_mark_orphan_processes_exited():
    d = await Database.connect(":memory:")
    await d.add_process("p1", "proj", "s", "server", "/", 1, "")  # 'running' left from a prior run
    assert await d.mark_orphan_processes_exited() == 1
    rows = await d.list_processes()
    assert not rows["running"] and rows["history"][0]["status"] == "exited"


async def test_delete_process_removes_a_row():
    d = await Database.connect(":memory:")
    await d.add_process("p1", "proj", "s", "echo", "/", 1, "")
    await d.set_process_status("p1", "exited", exit_code=0)
    await d.delete_process("p1")
    assert (await d.list_processes())["history"] == []


async def test_notification_source_roundtrip():
    d = await Database.connect(":memory:")
    await d.add_notification("n1", "p1", "escalation", "T", "B", "s1", "a1",
                             source="Researcher · SEO-placering")
    rows = await d.list_notifications()
    assert rows[0]["source"] == "Researcher · SEO-placering"
    # source defaults to empty when omitted (backward compatible)
    await d.add_notification("n2", "p1", "error", "T2")
    n2 = next(r for r in await d.list_notifications() if r["id"] == "n2")
    assert (n2["source"] or "") == ""


async def test_session_kind_defaults_and_persists():
    d = await Database.connect(":memory:")
    await d.create_project("p1", "P")
    await d.create_session("s1", "p1", "Normal")
    await d.create_session("s2", "p1", "Scoping", kind="scoping")
    assert (await d.get_session("s1"))["kind"] == "normal"
    assert (await d.get_session("s2"))["kind"] == "scoping"


async def test_session_working_dir_defaults_empty_and_persists():
    d = await Database.connect(":memory:")
    await d.create_project("p1", "P")
    await d.create_session("s1", "p1", "T")
    assert (await d.get_session("s1"))["working_dir"] == ""
    await d.set_session_working_dir("s1", "/Users/me/code/app")
    assert (await d.get_session("s1"))["working_dir"] == "/Users/me/code/app"


async def test_delegation_crud_and_listing():
    d = await Database.connect(":memory:")
    await d.create_project("p1", "P")
    await d.create_session("exec1", "p1", "Exec", kind="execution")
    await d.add_delegation("dlg1", "exec1", "emp-coder", "byg hero", parent_delegation_id=None)
    await d.add_delegation("dlg2", "exec1", "emp-rev", "tjek build", parent_delegation_id="dlg1")
    rows = await d.list_delegations("exec1")
    assert [r["id"] for r in rows] == ["dlg1", "dlg2"]
    assert rows[0]["status"] == "running" and rows[0]["result"] == ""
    assert rows[1]["parent_delegation_id"] == "dlg1"
    await d.set_delegation_result("dlg1", "done", "hero bygget")
    g = await d.get_delegation("dlg1")
    assert g["status"] == "done" and g["result"] == "hero bygget"


async def test_tool_event_delegation_id_persists_and_reads_back():
    d = await Database.connect(":memory:")
    await d.create_project("p1", "P")
    await d.create_session("exec1", "p1", "Exec", kind="execution")
    await d.add_tool_event("t1", "exec1", "shell", "{}", "{}", True, delegation_id="dlg1")
    await d.add_tool_event("t2", "exec1", "files", "{}", "{}", True)  # no delegation
    rows = await d.list_tool_events_for_delegation("dlg1")
    assert [r["id"] for r in rows] == ["t1"]


@pytest.mark.parametrize("delete_target", ["session", "project"])
async def test_deleting_a_session_or_project_removes_its_delegations(delete_target):
    d = await Database.connect(":memory:")
    await d.create_project("p1", "P1")
    await d.create_project("p2", "P2")
    await d.create_session("s1", "p1", "delete")
    await d.create_session("s2", "p2", "keep")
    await d.add_delegation("d1", "s1", None, "delete me")
    await d.add_delegation("d2", "s2", None, "keep me")

    if delete_target == "session":
        await d.delete_session("s1")
    else:
        await d.delete_project("p1")

    assert await d.list_delegations("s1") == []
    assert await d.get_delegation("d1") is None
    assert [row["id"] for row in await d.list_delegations("s2")] == ["d2"]
