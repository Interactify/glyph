import pytest_asyncio
import pytest
from glyph.persistence.db import Database


@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    try:
        yield d
    finally:
        await d.close()


async def test_a_process_records_what_kind_of_thing_it_is(db):
    await db.add_process("a", "p1", None, "npm test", "/tmp", 111, None)
    await db.add_process("b", "p1", None, "npm run dev", "/tmp", None, None, kind="tmux")
    rows = {r["id"]: r for r in (await db.list_processes())["running"]}
    assert rows["a"]["kind"] == "local"          # the default keeps existing callers unchanged
    assert rows["b"]["kind"] == "tmux"


async def test_shutdown_leaves_the_dev_environment_running(db):
    """The dev environment surviving a restart is the point of using tmux; local processes must still
    be killed, which is the guarantee added after four orphaned node processes held ~95% CPU unseen."""
    from glyph.agent.processes import ProcessManager
    mgr = ProcessManager(db, lambda msg: None)
    stopped = []
    mgr._procs = {"local-1": {"kind": "local"}, "tmux-1": {"kind": "tmux"}}

    async def fake_stop(pid):
        stopped.append(pid)
        mgr._procs.pop(pid, None)
        return True
    mgr.stop = fake_stop
    await mgr.stop_all()
    assert stopped == ["local-1"]


async def test_a_process_records_which_service_of_the_plan_it_is(db):
    """Command text is not an identity: an adopted row, or one written before the command was
    re-rendered, can never be matched back to its service — and a row nothing can match is a row
    nothing can stop."""
    await db.add_process("a", "p1", None, "npm run dev", "/tmp", None, None,
                         kind="tmux", service="dev")
    await db.add_process("b", "p1", None, "npm test", "/tmp", 111, None)
    rows = {r["id"]: r for r in (await db.list_processes())["running"]}
    assert rows["a"]["service"] == "dev"
    assert rows["b"]["service"] == ""      # the default keeps existing callers unchanged


async def test_the_startup_orphan_sweep_spares_the_rows_that_outlive_us(db):
    """A tmux session and its detached compose containers keep running while Glyph is down — that is
    the entire point of using them. Sweeping them and re-adopting a coarse replacement loses the
    service identity `environment_status` and `stop_environment` match on, so a live environment
    reads "stopped" and can never be stopped. Reconciling them is `adopt_sessions`' job."""
    await db.add_process("local", "p1", None, "npm test", "/tmp", 111, None)
    await db.add_process("tmux", "p1", None, "npm run dev", "/tmp", None, None,
                         kind="tmux", service="dev")
    await db.add_process("comp", "p1", None, "docker compose up -d web", "/tmp", None, None,
                         kind="compose", service="web")
    await db.mark_orphan_processes_exited()
    rows = (await db.list_processes())["running"]
    assert sorted(r["id"] for r in rows) == ["comp", "tmux"]
