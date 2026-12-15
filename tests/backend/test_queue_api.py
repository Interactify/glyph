import pytest_asyncio

from glyph.persistence.db import Database


@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    await d.create_project("p1", "Alpha")
    await d.create_project("p2", "Beta")
    try:
        yield d
    finally:
        await d.close()


async def test_list_active_sessions(db):
    await db.create_session("s1", "p1", "running one")
    await db.create_session("s2", "p1", "queued one")
    await db.create_session("s3", "p2", "idle one")
    await db.set_session_status("s1", "running")
    await db.set_session_status("s2", "queued")
    # s3 stays idle

    active = await db.list_active_sessions()
    ids = [a["id"] for a in active]
    assert "s3" not in ids
    assert set(ids) == {"s1", "s2"}
    # running sorts before queued
    assert active[0]["id"] == "s1"
    assert active[0]["project"] == "Alpha"


# ---- pause a plan at its next task boundary ----------------------------------------------------

async def test_arming_and_disarming_a_sessions_pause():
    """Per SESSION, not the queue: the queue's pause gates the worker between items, which is no use
    once a plan run has started — one `_run` walks the whole tree — and pausing the queue would also
    stop anything else you wanted to start meanwhile."""
    from glyph.agent.engine import Engine
    eng = Engine.__new__(Engine)
    eng._pause_after_task = set()
    eng.broadcast = lambda *a, **k: None
    eng._broadcast_queue_state = _noop

    assert eng.is_pause_armed("s1") is False
    await eng.arm_pause_after_task("s1")
    assert eng.is_pause_armed("s1") is True
    assert eng.is_pause_armed("s2") is False          # only the session asked for
    await eng.disarm_pause_after_task("s1")
    assert eng.is_pause_armed("s1") is False


async def test_is_pause_armed_survives_an_engine_built_without_init():
    """Many fixtures build an Engine with `Engine.__new__`. A predicate consulted on every plan
    iteration must not be the thing that breaks them."""
    from glyph.agent.engine import Engine
    assert Engine.__new__(Engine).is_pause_armed("s1") is False


async def _noop():
    return None


async def test_a_pause_request_does_not_outlive_its_run():
    """Armed while a run is going, and that run then ends for some other reason — blocked, an error,
    a stop. Left standing, the request would stop the NEXT run before its first task, having done
    nothing. `_end_of_run` is what the run's teardown calls, whatever ended it."""
    from glyph.agent.engine import Engine
    eng = Engine.__new__(Engine)
    eng._pause_after_task = {"s1", "s2"}
    eng._open_registries = []

    await eng._end_of_run("s1")

    assert eng.is_pause_armed("s1") is False
    assert eng.is_pause_armed("s2") is True             # another session's request is untouched


async def test_end_of_run_survives_an_engine_built_without_init():
    from glyph.agent.engine import Engine
    await Engine.__new__(Engine)._end_of_run("s1")      # must not raise


async def test_the_armed_set_reaches_the_wire():
    """The whole frontend feature reads one key off the queue snapshot. Renaming it left BOTH suites
    green — 4216 backend, 770 frontend — because every test set the store's field directly instead
    of reading what the server actually sends."""
    from glyph.agent.engine import Engine
    eng = Engine.__new__(Engine)
    eng._pause_after_task = {"s2", "s1"}
    eng._paused = False
    eng._pending = []
    eng._running = {}
    snap = await eng.queue_snapshot()
    assert snap["pause_after_task"] == ["s1", "s2"]     # sorted, so the wire order is stable
