"""With the Improve tab gone, nothing may start the Steward or file work onto the board nobody can see.

The board's screen was the only place its items were read. A tool that wrote there, an offer that
told the model to, or a nightly cron that filled it, would do work that reaches no one."""
from __future__ import annotations

import pytest_asyncio
from fastapi.testclient import TestClient

from glyph import config, server
from glyph.agent.scheduler import WORK_RUNS, Scheduler
from glyph.persistence.db import Database

BOARD_TOOLS = {"propose_improvements", "file_findings", "file_ideas"}


def test_steward_daemon_is_not_started_at_boot(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "GLYPH_HOME", str(tmp_path))
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "s.db"))
    if hasattr(server.app.state, "steward_daemon"):
        delattr(server.app.state, "steward_daemon")
    with TestClient(server.app):
        assert not hasattr(server.app.state, "steward_daemon")


def test_chat_run_offers_no_board_tools():
    reg = server.build_registry()
    assert [n for n in BOARD_TOOLS if reg.get(n) is not None] == []


def test_board_cron_kinds_are_gone():
    assert "survey" not in WORK_RUNS and "ideas" not in WORK_RUNS


@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    await d.create_project("p1", "P")
    try:
        yield d
    finally:
        await d.close()


class _Engine:
    def __init__(self):
        self.enqueued = []

    async def enqueue(self, session_id, project_id, text, **kw):
        self.enqueued.append(text)

    async def set_unattended(self, session_id, enabled):
        pass


async def test_a_cron_with_an_unknown_work_kind_does_not_fire_as_a_task(db):
    await db.create_cron("c1", "p1", "every monday", interval_seconds=3600, next_run=10.0,
                         words="every monday", work="survey")
    eng = _Engine()
    await Scheduler(db, eng).tick(now=20.0)
    assert eng.enqueued == []
    # Switched off, not left due: otherwise it is skipped (and logged) on every tick forever.
    assert (await db.get_cron("c1"))["enabled"] in (0, False)


def test_findings_endpoint_is_gone():
    client = TestClient(server.app)
    assert client.post("/api/sessions/x/findings").status_code in (404, 405)


async def test_the_scheduler_loop_posts_no_nightly_board_digest(db, monkeypatch):
    """The digest of the night is news about the Improve board, which no screen opens now."""
    import asyncio
    from glyph.agent import scheduler as sched
    s = Scheduler(db, _Engine())
    called = []

    async def tick(now):
        return None

    async def sweep(now):
        return []

    async def digest(now):
        called.append(now)
        return []

    async def stop(_seconds):
        raise asyncio.CancelledError

    monkeypatch.setattr(s, "tick", tick)
    monkeypatch.setattr(s, "maybe_sweep", sweep)
    monkeypatch.setattr(s, "maybe_digest", digest)
    monkeypatch.setattr(sched.asyncio, "sleep", stop)
    try:
        await s._loop()
    except asyncio.CancelledError:
        pass
    assert called == []


async def test_a_product_check_without_a_url_points_at_dev_env(monkeypatch):
    """Surfaces and the Preview URL field have no screen any more; starting the app does."""
    class _DB:
        async def get_project(self, pid):
            return {"surfaces": "", "preview_url": ""}

    monkeypatch.setattr(server.app.state, "db", _DB(), raising=False)
    surface, why = await server._surface_for("p1")
    assert surface is None
    assert "Dev env" in why and "preview URL" not in why


def test_the_cli_offers_no_ideas_rhythm():
    import pytest
    from glyph import cli
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["cron", "add", "x", "--when", "every day at 9", "--work", "ideas"])
