

async def test_a_run_that_died_with_the_server_stops_claiming_to_be_running(tmp_path):
    """A session is marked `running` while its run works. If the server dies mid-run — a restart, a
    crash — nothing ever clears it: the queue is empty, no worker holds it, and the row says
    `running` forever. The UI shows it as active work.

    Observed: a session sat "running" for two and a half hours across a server restart with zero
    tool calls, and was read as a hung run. It was not hung; it was dead and still saying otherwise.

    `mark_orphan_processes_exited` already does this for processes at startup, with the comment
    "any 'running' rows are from a prior, now-dead run". Sessions needed the same."""
    from glyph.persistence.db import Database

    db = await Database.connect(str(tmp_path / "t.db"))
    await db.create_project("p1", "P")
    for sid, status in (("s_run", "running"), ("s_done", "done"), ("s_idle", "idle")):
        await db.create_session(sid, "p1", sid)
        await db.set_session_status(sid, status)

    n = await db.mark_orphan_sessions_stopped()
    assert n == 1, "only the running one is touched"

    got = {s["id"]: s["status"] for s in await db.list_sessions("p1")}
    assert got["s_run"] != "running", "a run that died with the server is not running"
    assert got["s_done"] == "done" and got["s_idle"] == "idle", "finished work is left alone"

    # Idempotent: a second startup changes nothing.
    assert await db.mark_orphan_sessions_stopped() == 0
    await db.close()
