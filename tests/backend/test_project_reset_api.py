# tests/backend/test_project_reset_api.py
"""The reset endpoint. Its whole job is an ORDER — stop the live work, then delete — and a list of
things it must leave standing."""
import asyncio
import pytest

from glyph.agent.engine import Engine, WorkItem
from glyph.persistence.db import Database
from glyph.tools.base import ToolRegistry
from tests.backend.multirepo_fixture import build_multirepo


def _real_engine(db):
    """A real `Engine`, for the one test that needs `remove()` to genuinely touch the database —
    no fake models that behaviour, since the whole point of that test is proving a real
    `db.delete_queue_item` call does not happen before it should."""
    return Engine(db=db, llm_factory=lambda model=None: None,
                 registry_factory=lambda store=None, disabled=None: ToolRegistry([]),
                 store_factory=lambda pid: None, broadcast=lambda e: None)


class FakeEngine:
    """Only what the endpoint uses. `repo_locks` is unused here; the endpoint never touches git.

    The first id listed for a project is treated as "the running one" — matching the real
    `Engine.project_session_ids`'s documented running-first convention — and `request_stop` on it
    clears that status immediately, simulating a run that responds to the cooperative stop signal
    right away. That's faithful enough for tests that aren't specifically about the running/pending
    distinction; `NonStoppingEngine` and `EventuallyStoppingEngine` below override it for the tests
    that are. `remove_project_pending()` always empties `_by_project` — matching the real
    `Engine.remove_project_pending()`, which dequeues every PENDING item of the project (the one that
    was RUNNING is not in `_pending` at all and is already gone by then, so this fake never needs to
    model it separately)."""

    def __init__(self, by_project=None):
        self._by_project = {k: list(v) for k, v in (by_project or {}).items()}
        self._running_by_project = {pid: (ids[0] if ids else None)
                                    for pid, ids in self._by_project.items()}
        self.stopped: list[str] = []
        self.removed: list[str] = []
        self.bg_cancelled: list[str] = []

    def project_session_ids(self, project_id):
        return list(self._by_project.get(project_id, []))

    def project_running_session_id(self, project_id):
        return self._running_by_project.get(project_id)

    def request_stop(self, session_id):
        self.stopped.append(session_id)
        for pid, running_sid in list(self._running_by_project.items()):
            if running_sid == session_id:
                self._running_by_project[pid] = None

    async def remove_project_pending(self, project_id):
        ids = list(self._by_project.get(project_id, []))
        self.removed.extend(ids)
        self._by_project[project_id] = []
        return ids

    async def cancel_project_background(self, project_id):
        self.bg_cancelled.append(project_id)


class NonStoppingEngine(FakeEngine):
    """Nothing here ever actually stops: `request_stop` doesn't clear the running status, and
    dequeuing takes nothing away — exactly what the real engine does for a session that is currently
    RUNNING, which is not in `_pending` at all. Proves the endpoint polls
    `project_running_session_id` for an actual exit instead of trusting the signal calls as proof."""

    def request_stop(self, session_id):
        self.stopped.append(session_id)

    async def remove_project_pending(self, project_id):
        self.removed.extend(self._by_project.get(project_id, []))
        return []


class EventuallyStoppingEngine(FakeEngine):
    """Reports still-running on the wait-loop's first `project_running_session_id` check and clear
    from the second check on — simulating a run that needs exactly one more poll interval after
    `request_stop` before it actually reaches a loop boundary and exits `_running`."""

    def __init__(self, by_project=None):
        super().__init__(by_project)
        self._reads = 0

    def request_stop(self, session_id):
        self.stopped.append(session_id)          # deliberately does NOT clear immediately

    def project_running_session_id(self, project_id):
        self._reads += 1
        if self._reads >= 2:
            return None
        return self._running_by_project.get(project_id)


class FakePM:
    def __init__(self, running=None, log=None, unstoppable=()):
        self._running = running or []
        self.stopped = log if log is not None else []
        self._unstoppable = set(unstoppable)

    async def list(self):
        return {"running": self._running, "history": []}

    async def stop(self, pid):
        if pid in self._unstoppable:
            return False          # no in-memory handle — exactly a kind="tmux"/"compose" row
        self.stopped.append(pid)
        return True


@pytest.fixture
async def srv(tmp_path, monkeypatch):
    from glyph import server
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    monkeypatch.setattr(server, "project_dir", lambda pid: str(tmp_path / "app" / pid))
    # Real defaults (5s timeout / 0.1s poll) would make a "never stops" test actually take 5 real
    # seconds; the ratio between them is what's under test, not the absolute size, so both are
    # scaled down together.
    monkeypatch.setattr(server, "_RESET_SESSION_STOP_TIMEOUT", 0.2)
    monkeypatch.setattr(server, "_RESET_SESSION_POLL_INTERVAL", 0.02)
    server.app.state.db = db
    server.app.state.engine = FakeEngine()
    server.app.state.process_manager = FakePM()
    server._autopilot_tasks.pop("p1", None)
    try:
        yield server, db, tmp_path
    finally:
        server._autopilot_tasks.pop("p1", None)
        await db.close()


async def test_an_unknown_project_is_refused(srv):
    server, db, tmp_path = srv
    res = await server.reset_project("nope")
    assert res["ok"] is False and "no such project" in res["error"]


async def test_the_scan_still_runs_after_a_reset(srv):
    """The sharpest test of "the parts are kept": emptying them leaves the scan refusing to run."""
    server, db, tmp_path = srv
    parts = build_multirepo(tmp_path / "code")
    await db.create_project("p1", "Media")
    for name, root in parts.items():
        await db.create_part("p1", name, str(root))
    before = await server.run_integration_scan("p1")
    assert before["ok"] and before["counts"]["matched"] > 0

    res = await server.reset_project("p1")
    assert res["ok"] is True
    assert not (tmp_path / "app" / "p1" / "integrations_scan.json").exists()

    after = await server.run_integration_scan("p1")
    assert after["ok"] is True
    assert len(await db.list_parts("p1")) == len(parts)


async def test_the_repo_link_and_the_project_survive(srv):
    server, db, tmp_path = srv
    await db.create_project("p1", "Media", root_dir=str(tmp_path / "code"))
    await db.add_github_repo("acme__api", "https://github.com/acme/api",
                             str(tmp_path / "clone"), "main", project_id="p1")
    res = await server.reset_project("p1")
    assert res["ok"] is True
    assert await db.get_project("p1") is not None
    assert [r["slug"] for r in await db.list_github_repos()] == ["acme__api"]


async def test_the_users_old_uploads_are_kept(srv):
    """`docs/` holds what the user uploaded while Glyph had a Documents feature. A reset clears
    Glyph's learning around it and never the folder itself."""
    server, db, tmp_path = srv
    await db.create_project("p1", "Media")
    pdir = tmp_path / "app" / "p1" / "docs"
    pdir.mkdir(parents=True)
    (pdir / "spec.md").write_text("the user's upload", encoding="utf-8")
    (tmp_path / "app" / "p1" / "MEMORY.md").write_text("- a fact\n", encoding="utf-8")

    res = await server.reset_project("p1")
    assert res["ok"] is True
    assert (pdir / "spec.md").exists()
    assert not (tmp_path / "app" / "p1" / "MEMORY.md").exists()
    assert "documents_dropped" not in res


async def test_the_live_work_stops_before_anything_is_deleted(srv, monkeypatch):
    """An autopilot loop, a running process, a live session or its background reflection task can all
    re-create (or keep writing into) the very rows and directory being deleted — `server.remove_github_repo`
    does this stop-then-delete dance for the GitHub purge and its docstring says why. This endpoint adds
    two more live things the GitHub purge never had to stop: the project's queued/running engine sessions,
    and the background reflection task `_schedule_reflection` leaves writing MEMORY.md and skills/ after
    the run that spawned it is already gone from the queue (`Engine.cancel_project_background`)."""
    server, db, tmp_path = srv
    await db.create_project("p1", "Media")
    events: list[str] = []

    async def sleeper():
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            events.append("autopilot")
            raise

    task = asyncio.create_task(sleeper())
    await asyncio.sleep(0)                       # let it actually start before we cancel it
    server._autopilot_tasks["p1"] = task
    server._autopilot_logs["p1"] = [{"line": "old"}]

    class OrderedPM(FakePM):
        async def stop(self, pid):
            events.append("process")
            return await FakePM.stop(self, pid)

    class OrderedEngine(FakeEngine):
        async def remove_project_pending(self, project_id):
            events.append("sessions")
            return await FakeEngine.remove_project_pending(self, project_id)

        async def cancel_project_background(self, project_id):
            events.append("bg_cancel")
            return await FakeEngine.cancel_project_background(self, project_id)

    server.app.state.process_manager = OrderedPM([{"id": "proc1", "project_id": "p1"},
                                                  {"id": "proc2", "project_id": "p2"}])
    server.app.state.engine = OrderedEngine({"p1": ["s0", "s1"]})

    async def fake_reset(db_, pid, pdir):
        events.append("reset")
        return {"removed": []}

    monkeypatch.setattr("glyph.persistence.reset.reset_project_state", fake_reset)

    res = await server.reset_project("p1")

    assert res["ok"] is True
    # autopilot first, then the OS process, then the queue dequeued in one step (both sessions had
    # already been signalled), then the background reflection task cancelled, and only then does
    # anything get deleted.
    assert events == ["autopilot", "process", "sessions", "bg_cancel", "reset"]
    assert task.cancelled()
    assert server.app.state.process_manager.stopped == ["proc1"]      # not another project's
    assert server.app.state.engine.stopped == ["s0", "s1"]
    assert server.app.state.engine.removed == ["s0", "s1"]
    assert server.app.state.engine.bg_cancelled == ["p1"]
    assert "p1" not in server._autopilot_tasks
    assert "p1" not in server._autopilot_logs


async def test_a_session_that_never_actually_stops_blocks_the_reset(srv, monkeypatch):
    """`request_stop` only flips a cooperative flag the run checks at its own loop boundaries, and
    `Engine.remove()` is a documented no-op for the item that is currently running — so neither one is
    proof the run has stopped. A run stuck outside any `should_stop` check (blocked in a tool call,
    say) must not have its directory deleted out from under it, and reaching `reset_project_state`
    at all here would be exactly that."""
    server, db, tmp_path = srv
    await db.create_project("p1", "Media")
    server.app.state.engine = NonStoppingEngine({"p1": ["s0"]})

    called = False

    async def fake_reset(db_, pid, pdir):
        nonlocal called
        called = True
        return {"removed": [], "failed": []}

    monkeypatch.setattr("glyph.persistence.reset.reset_project_state", fake_reset)

    res = await server.reset_project("p1")

    assert res["ok"] is False
    assert "s0" in res["error"]
    assert called is False                                     # nothing was deleted
    assert server.app.state.engine.bg_cancelled == []           # never re-armed the background task


async def test_a_session_that_stops_a_beat_late_is_waited_for(srv, monkeypatch):
    """The mirror image of the test above: the run DOES actually stop, just not on the very next
    check. The endpoint must not give up the instant `request_stop`/`remove` return — it has to keep
    polling until the session is genuinely gone, and only then proceed."""
    server, db, tmp_path = srv
    await db.create_project("p1", "Media")
    server.app.state.engine = EventuallyStoppingEngine({"p1": ["s0"]})

    async def fake_reset(db_, pid, pdir):
        return {"removed": [], "failed": []}

    monkeypatch.setattr("glyph.persistence.reset.reset_project_state", fake_reset)

    res = await server.reset_project("p1")

    assert res["ok"] is True
    assert server.app.state.engine.bg_cancelled == ["p1"]       # reached, because the wait succeeded


async def test_a_refused_reset_leaves_a_queued_sessions_work_intact(srv, monkeypatch):
    """The reviewer's scenario: `s0` is running and stuck outside any `should_stop` check, `s1` is
    merely queued alongside it. `Engine.remove()` for a pending item really does call
    `db.delete_queue_item` — permanently, nothing rehydrates it on restart. A refusal must not have
    already destroyed `s1`'s queued work by the time it's returned: the endpoint has to confirm the
    running session actually stopped BEFORE it dequeues anything, not after. Uses a real `Engine`
    (not a fake) because the thing actually at risk is a real database row."""
    server, db, tmp_path = srv
    await db.create_project("p1", "Media")
    await db.add_queue_item("s1", "p1", False, False, "shallow")
    assert [r["session_id"] for r in await db.list_queue_items()] == ["s1"]      # sanity: it's there

    engine = _real_engine(db)
    engine._running = {"p1": WorkItem("s0", "p1", "stuck outside any should_stop check")}
    engine._pending = [WorkItem("s1", "p1", "merely queued, nothing to do with why this refuses")]
    server.app.state.engine = engine

    called = False

    async def fake_reset(db_, pid, pdir):
        nonlocal called
        called = True
        return {"removed": [], "failed": []}

    monkeypatch.setattr("glyph.persistence.reset.reset_project_state", fake_reset)

    res = await server.reset_project("p1")

    assert res["ok"] is False
    assert "s0" in res["error"]
    assert called is False
    # the point of the test: s1's queue_item row survived the refusal, and it was never dequeued
    assert [r["session_id"] for r in await db.list_queue_items()] == ["s1"]
    assert [w.session_id for w in engine._pending] == ["s1"]


async def test_the_dequeue_leaves_nothing_for_the_worker_to_promote(srv, monkeypatch):
    """With two or more PENDING sessions and nothing of the project running, the endpoint used to
    open a window inside its own confirmed-stopped guarantee.

    `_await_session_stopped` returns without a single `await` when nothing is running, so control
    reached the dequeue loop synchronously — but the loop itself awaited, once per session, inside
    `Engine.remove`'s `db.delete_queue_item`. `Engine._worker` re-checks its `wait_for` predicate on
    every acquisition of `_cond`, so a worker that finished another project's run during that await
    could pop the SECOND pending item, hand it to `_run` — which begins by discarding the stop flag
    the endpoint had just set (`self._stop_sessions.discard(item.session_id)`) — and leave
    `remove()` a no-op, `cancel_project_background` with nothing to find, and `reset_project_state`
    emptying the directory under a live run that re-arms the reflection writer at its tail. The
    response was `ok: True`.

    The fake below is that worker, standing at exactly the await point it would wake at. The fix is
    not to detect the promotion afterwards: by then rows are already deleted, and refusing there
    would re-break the guarantee `test_a_refused_reset_leaves_a_queued_sessions_work_intact` covers.
    `Engine.remove_project_pending` takes every one of the project's items out of `_pending` in a
    single `_cond` acquisition with no await in between, so there is nothing left to promote."""
    server, db, tmp_path = srv
    await db.create_project("p1", "Media")
    await db.add_queue_item("s1", "p1", False, False, "shallow")
    await db.add_queue_item("s2", "p1", False, False, "shallow")

    engine = _real_engine(db)
    engine._pending = [WorkItem("s1", "p1", "queued"), WorkItem("s2", "p1", "queued behind it")]
    server.app.state.engine = engine
    for sid in ("s1", "s2"):
        engine.request_stop(sid)          # pre-set, so a discard by `_run` is visible below

    promoted: list[str] = []
    real_delete = db.delete_queue_item

    async def worker_wakes_here(session_id):
        async with engine._cond:
            if engine._pending:
                item = engine._pending.pop(0)
                engine._running[item.project_id] = item
                engine._stop_sessions.discard(item.session_id)   # `_run`'s very first act
                promoted.append(item.session_id)
        await real_delete(session_id)

    monkeypatch.setattr(db, "delete_queue_item", worker_wakes_here)

    res = await server.reset_project("p1")

    assert promoted == []                                  # nothing was left for the worker to take
    assert not engine._running
    assert {"s1", "s2"} <= engine._stop_sessions           # no stop signal was discarded
    assert res["ok"] is True
    assert engine._pending == []
    assert await db.list_queue_items() == []


async def test_a_process_stop_cannot_signal_blocks_the_reset(srv, monkeypatch):
    """`ProcessManager.stop` returns False, sending no signal, when it has no in-memory handle — that
    is always the case for the `kind="tmux"`/`kind="compose"` rows a dev environment creates
    (`devenv/runner.py`, `Database.OUTLIVING_KINDS`). Deleting that row's project anyway is exactly
    the failure `OUTLIVING_KINDS`' own docstring warns about: a live environment that reads "stopped"
    and can never be stopped again."""
    server, db, tmp_path = srv
    await db.create_project("p1", "Media")
    server.app.state.process_manager = FakePM(
        [{"id": "tmux1", "project_id": "p1"}, {"id": "local1", "project_id": "p1"}],
        unstoppable=("tmux1",))

    called = False

    async def fake_reset(db_, pid, pdir):
        nonlocal called
        called = True
        return {"removed": [], "failed": []}

    monkeypatch.setattr("glyph.persistence.reset.reset_project_state", fake_reset)

    res = await server.reset_project("p1")

    assert res["ok"] is False
    assert "tmux1" in res["error"]
    assert called is False
    # the stoppable one is still attempted, best-effort, even though the whole reset then refuses
    assert "local1" in server.app.state.process_manager.stopped


async def test_an_autopilot_shift_still_starting_blocks_the_reset(srv, monkeypatch):
    """`_start_autopilot_shift` reserves `_autopilot_tasks[project_id] = None` SYNCHRONOUSLY, before
    its own first `await`, and only assigns the real task several awaits later. A reset landing in
    that window must treat `None` as "a shift is starting", not as "nothing to cancel" — popping the
    reservation would let the in-flight start finish afterward and hand a live autopilot task to the
    project this reset just wiped."""
    server, db, tmp_path = srv
    await db.create_project("p1", "Media")
    server._autopilot_tasks["p1"] = None

    called = False

    async def fake_reset(db_, pid, pdir):
        nonlocal called
        called = True
        return {"removed": [], "failed": []}

    monkeypatch.setattr("glyph.persistence.reset.reset_project_state", fake_reset)

    res = await server.reset_project("p1")

    assert res["ok"] is False
    assert called is False
    assert "p1" in server._autopilot_tasks              # the reservation itself must survive intact
    assert server._autopilot_tasks["p1"] is None


async def test_a_partial_disk_failure_is_not_reported_as_success(srv, monkeypatch):
    """`_clear_project_dir` (Task 2) deliberately keeps clearing the rest of the directory after one
    entry refuses to go, so the endpoint gets a `failed` list rather than an exception. Reporting
    {"ok": True} anyway would assert what the evidence does not support — the one thing this whole
    feature exists to avoid."""
    server, db, tmp_path = srv
    await db.create_project("p1", "Media")

    async def fake_reset(db_, pid, pdir):
        return {"removed": ["MEMORY.md"], "failed": ["improve"]}

    monkeypatch.setattr("glyph.persistence.reset.reset_project_state", fake_reset)

    res = await server.reset_project("p1")

    assert res["ok"] is False
    assert "improve" in res["error"]
    assert res["failed"] == ["improve"]
    assert res["removed"] == ["MEMORY.md"]                 # still reported — under-reporting is fine


def test_the_fakes_only_claim_methods_the_real_classes_have():
    """Nothing else binds `FakeEngine`/`FakePM` to `Engine`/`ProcessManager`'s real API — renaming
    `cancel_project_background`, say, would leave every test above green while the endpoint
    `AttributeError`s mid-reset, after processes are already stopped and before the files are
    cleared. This is the tripwire."""
    from glyph.agent.engine import Engine
    from glyph.agent.processes import ProcessManager
    for name in ("project_session_ids", "project_running_session_id", "request_stop",
                "remove_project_pending", "cancel_project_background"):
        assert hasattr(Engine, name), f"Engine has no {name} — FakeEngine is testing a fiction"
    for name in ("list", "stop"):
        assert hasattr(ProcessManager, name), f"ProcessManager has no {name} — FakePM is testing a fiction"


def test_reset_docstring_does_not_restate_the_disproven_working_dir_rule():
    """This exact claim has been wrong five times over: a working directory does NOT decide where a
    session's task tree lives. `resolve_blueprint_base` (`knowledge/blueprint.py`) resolves an
    EXISTING slug by wherever its `blueprints/<slug>/` tree already lives, never by where the
    session's working directory points now — so a session that started without one, wrote its tree
    into Glyph's own project folder, and only later got a working directory still keeps reading and
    writing that tree from Glyph's own folder, the very thing this reset empties. The docstring must
    say only what is certain, the way `ResetProjectCard.tsx`'s copy already does, not restate the
    disproven rule for a sixth time."""
    from glyph import server
    doc = server.reset_project.__doc__ or ""
    assert "session WITH a working dir keeps its task tree" not in doc
    assert "A session without one keeps its tree in Glyph's own directory" not in doc
    assert "resolve_blueprint_base" in doc
