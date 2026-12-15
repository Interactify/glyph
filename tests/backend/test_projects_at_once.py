"""Parallel C4 — sessions on different projects run at the same time.

Each project gets its own queue worker, git locks are held per repository, and the per-call context
budget counts every run on a server. Within one project, work stays in order, one run at a time.
These tests are the contract for that; the older single-worker tests in test_engine.py still hold
for one project.
"""
import asyncio
import os

import pytest_asyncio

from glyph.agent.engine import Engine, WorkItem
from glyph.agent.llm import AssistantTurn
from glyph.knowledge.store import KnowledgeStore
from glyph.persistence.db import Database
from glyph.server import LLM_SETTINGS
from glyph.tools.base import ToolRegistry
from glyph.tools.browser import BrowserTool
from glyph.tools.shell import ShellTool


@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    try:
        yield d
    finally:
        await d.close()


class _GatedLLM:
    """Every call of a run waits on that run's gate. Which run is asking is read from the task text
    in the messages, because `llm_factory` is never told the session."""

    def __init__(self, gates: dict[str, asyncio.Event]):
        self.gates = gates
        self.asked: set[str] = set()

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None,
                       **_kw):
        text = " ".join(str(m.get("content", "")) for m in messages if isinstance(m, dict))
        for key, gate in self.gates.items():
            if f"task {key}" in text:
                self.asked.add(key)
                await gate.wait()
                break
        return AssistantTurn(content="done", tool_calls=[])


def _engine(db, tmp_path, llm, registry_factory, broadcast=None) -> Engine:
    return Engine(
        db=db,
        llm_factory=lambda model=None: llm,
        registry_factory=registry_factory,
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / f"p_{pid}")),
        broadcast=broadcast or (lambda _d: None),
        llm_settings=LLM_SETTINGS,
        verify_enabled=lambda: False,
        reflect_enabled=lambda: False,
    )


async def _wait_until(pred, what: str, timeout: float = 20.0) -> None:
    async with asyncio.timeout(timeout):
        while not pred():
            await asyncio.sleep(0.01)


# ---- Task 1: run-owned state is per run -------------------------------------------------------

async def test_two_runs_at_once_each_close_only_their_own_browsers(db, tmp_path):
    """`_open_registries` was ONE engine attribute: the second run's `_run` reset it to `[]`,
    dropping the first run's list — so the first run to end closed the OTHER run's browsers and
    leaked its own. Each run now owns its list."""
    closed: list[str] = []

    def registry_factory(store=None, disabled=None, project_id=None):
        class _Browser(BrowserTool):
            async def close(self):          # nothing was launched; record whose it was
                closed.append(project_id)
        return ToolRegistry([ShellTool(), _Browser()])

    gates = {"A": asyncio.Event(), "B": asyncio.Event()}
    llm = _GatedLLM(gates)
    engine = _engine(db, tmp_path, llm, registry_factory)
    items = {}
    for key in ("A", "B"):
        await db.create_project(f"p{key}", key)
        await db.create_session(f"s{key}", f"p{key}", key)
        await db.add_message(f"m{key}", f"s{key}", "user", f"task {key}",
                             seq=await db.next_seq(f"s{key}"))
        items[key] = WorkItem(f"s{key}", f"p{key}", f"task {key}")
        engine._running[f"p{key}"] = items[key]          # as each project's worker would

    run_a = asyncio.create_task(engine._run(items["A"]))
    run_b = asyncio.create_task(engine._run(items["B"]))
    await _wait_until(lambda: llm.asked == {"A", "B"}, "both runs in flight")

    assert engine._is_running("sA") and engine._is_running("sB")

    gates["A"].set()
    async with asyncio.timeout(20):
        await run_a
    assert "pA" in closed, "the run that ended did not close its own browser"
    assert "pB" not in closed, "the run that ended closed the OTHER run's browser"

    gates["B"].set()
    async with asyncio.timeout(20):
        await run_b
    assert "pB" in closed


async def test_the_all_time_token_meter_is_loaded_once_when_two_runs_start_together(db, tmp_path):
    """Both runs found the meter unloaded and both read the stored total; the second to get it
    back overwrote what the first had counted in between."""
    engine = _engine(db, tmp_path, None, lambda store=None, disabled=None: ToolRegistry([]))
    await db.set_setting("global_tokens_in", "100")
    gate = asyncio.Event()
    real = db.get_settings

    async def slow_settings():
        await gate.wait()
        return await real()

    engine.db.get_settings = slow_settings
    first = asyncio.create_task(engine._load_global_tokens())
    second = asyncio.create_task(engine._load_global_tokens())
    await asyncio.sleep(0)
    gate.set()
    await first                        # the first run loads 100 and starts counting
    engine._global_in += 7
    await second
    assert engine._global_in == 107, "the second load overwrote tokens counted since the first"


async def test_the_stale_code_notice_is_said_once_when_two_runs_start_together(db, tmp_path,
                                                                               monkeypatch):
    from glyph.agent import code_version
    engine = _engine(db, tmp_path, None, lambda store=None, disabled=None: ToolRegistry([]))
    engine._code_head_at_start = "a" * 40
    monkeypatch.setattr(code_version, "checkout_head", lambda: "b" * 40)
    await db.create_project("p1", "P")
    said: list = []
    item = WorkItem("s1", "p1", "x")
    await asyncio.gather(engine._warn_if_code_changed(item, said.append),
                         engine._warn_if_code_changed(item, said.append))
    assert len(said) == 1


# ---- Task 2: a lock per repository -------------------------------------------------------------

def _repo(path):
    path.mkdir(parents=True, exist_ok=True)
    (path / ".git").mkdir(exist_ok=True)
    return path


async def test_two_repositories_lock_independently(tmp_path):
    from glyph.agent.locks import RepoLocks
    locks = RepoLocks()
    a, b = _repo(tmp_path / "a"), _repo(tmp_path / "b")
    async with locks.for_root(str(a)):
        assert locks.for_root(str(a)).locked()
        assert not locks.for_root(str(b)).locked()
        got = []

        async def other():
            async with locks.for_root(str(b)):
                got.append("b")
        async with asyncio.timeout(5):
            await asyncio.create_task(other())       # never waits on a
        assert got == ["b"]


async def test_one_repository_seen_through_a_symlink_or_a_subfolder_is_one_lock(tmp_path):
    from glyph.agent.locks import RepoLocks
    locks = RepoLocks()
    real = _repo(tmp_path / "real")
    (real / "game").mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)
    assert locks.for_root(str(link)) is locks.for_root(str(real))
    assert locks.for_root(str(real / "game")) is locks.for_root(str(real))
    assert locks.for_root(str(link / "game") + "/") is locks.for_root(str(real))


async def test_an_empty_root_is_never_the_servers_own_folder(tmp_path):
    """`realpath("")` is the process's working directory — the Glyph checkout itself."""
    from glyph.agent.locks import RepoLocks, repo_key
    assert repo_key("") == ""
    assert RepoLocks().keys_for(["", None]) == []


async def test_for_roots_in_opposite_orders_does_not_deadlock(tmp_path):
    from glyph.agent.locks import RepoLocks
    locks = RepoLocks()
    a, b, c = (str(_repo(tmp_path / n)) for n in "abc")
    inside = []

    async def hold(roots, name):
        async with locks.for_roots(roots):
            inside.append(name)
            await asyncio.sleep(0.01)          # both are asking at once, for opposite orders

    async with asyncio.timeout(5):
        await asyncio.gather(*(hold([a, b, c], f"x{i}") if i % 2 else hold([c, b, a], f"y{i}")
                               for i in range(20)))
    assert len(inside) == 20
    assert not any(locks.for_root(r).locked() for r in (a, b, c))


async def test_for_roots_takes_each_repository_once_and_lets_go_of_all(tmp_path):
    from glyph.agent.locks import RepoLocks
    locks = RepoLocks()
    a = _repo(tmp_path / "a")
    (a / "sub").mkdir()
    async with locks.for_roots([str(a), str(a / "sub"), str(a)]) as held:
        assert len(held) == 1 and held[0].locked()
    assert not locks.for_root(str(a)).locked()


async def test_for_roots_cancelled_while_waiting_holds_nothing(tmp_path):
    from glyph.agent.locks import RepoLocks
    locks = RepoLocks()
    a, b = str(_repo(tmp_path / "a")), str(_repo(tmp_path / "b"))
    release = asyncio.Event()

    async def holder():
        async with locks.for_root(b):
            await release.wait()

    h = asyncio.create_task(holder())
    await asyncio.sleep(0)

    async def waiter():
        async with locks.for_roots([a, b]):
            pass

    w = asyncio.create_task(waiter())
    await asyncio.sleep(0.02)
    assert locks.for_root(a).locked()          # it has a, and waits for b
    w.cancel()
    try:
        await w
    except asyncio.CancelledError:
        pass
    assert not locks.for_root(a).locked()      # let go of what it held
    release.set()
    await h


class _Run:
    """A run holding one repository's lock from another task, as the queue worker does for a run's
    whole length."""

    def __init__(self, lock):
        self.lock, self.held, self.release = lock, asyncio.Event(), asyncio.Event()

    async def __aenter__(self):
        async def hold():
            async with self.lock:
                self.held.set()
                await self.release.wait()
        self.task = asyncio.create_task(hold())
        await self.held.wait()
        return self

    async def __aexit__(self, *exc):
        self.release.set()
        await self.task


_SC_ROUTES = [
    ("source_control_commit", "commit_here", dict(message="m", paths=["a.txt"])),
    ("source_control_push", "push_repo", {}),
    ("source_control_publish", "publish_branch", {}),
    ("source_control_set_aside", "set_work_aside", {}),
    ("source_control_put_back", "put_back", dict(token="t")),
    ("source_control_discard", "discard_files", dict(paths=["a.txt"])),
]


import pytest  # noqa: E402


@pytest.mark.parametrize("route,op,extra", _SC_ROUTES)
async def test_a_route_waits_for_a_run_in_its_repository_and_not_for_one_in_another(
        tmp_path, monkeypatch, route, op, extra):
    """A route that writes to a checkout still serialises against a run standing in THAT checkout,
    as it did under the one engine-wide lock — and no longer waits for a run in another project's
    repository, which it used to."""
    from types import SimpleNamespace
    from glyph import server
    from glyph.agent.locks import RepoLocks
    import glyph.improve.sourcecontrol as sc

    db = await Database.connect(str(tmp_path / "db.sqlite"))
    server.app.state.db = db
    locks = RepoLocks()
    server.app.state.engine = SimpleNamespace(repo_locks=locks)
    await db.create_project("p1", "P")
    roots = {}
    for name in ("api", "web"):
        roots[name] = str(_repo(tmp_path / name))
        await db.create_part("p1", name, roots[name])
    touched: list[str] = []

    async def fake(root, *a, run_command, **k):
        touched.append(root)
        return {"ok": True}
    monkeypatch.setattr(sc, op, fake)

    async def press(root):
        return await getattr(server, route)(
            "p1", server.SourceControlAction(root=root, **extra))

    try:
        async with _Run(locks.for_root(roots["api"])):
            async with asyncio.timeout(5):
                await press(roots["web"])                       # another repository: no wait
            assert touched == [roots["web"]]
            blocked = asyncio.create_task(press(roots["api"]))
            await asyncio.sleep(0.05)
            assert touched == [roots["web"]], "the route wrote into a checkout a run is standing in"
        async with asyncio.timeout(5):
            await blocked                                       # the run ended: now it goes
        assert touched == [roots["web"], roots["api"]]
    finally:
        await db.close()


def test_no_route_takes_an_engine_wide_git_lock():
    """Every server route that changes a checkout takes THAT repository's lock (`_repo_lock`). An
    engine-wide lock would make every checkout wait for a run in any project again."""
    import ast
    import inspect
    from glyph import server
    tree = ast.parse(inspect.getsource(server))
    wide = [n.lineno for n in ast.walk(tree)
            if isinstance(n, ast.Attribute) and n.attr == "git_lock"]
    assert wide == [], f"server.py still names an engine-wide git_lock at lines {wide}"
    lock_sites = [n for n in ast.walk(tree) if isinstance(n, ast.AsyncWith)
                  for item in n.items
                  if isinstance(item.context_expr, ast.Call)
                  and getattr(item.context_expr.func, "id", "") == "_repo_lock"]
    assert len(lock_sites) >= 17


async def test_the_worker_holds_every_repository_of_the_run_for_the_whole_run(db, tmp_path):
    """The session's folder, the project's root and every part's root: each is a repository the
    run may write to, so each is locked for the run — and released after it."""
    work, api, web, other = (str(_repo(tmp_path / n)) for n in ("work", "api", "web", "other"))
    await db.create_project("p1", "P", root_dir=api)
    await db.create_part("p1", "api", api)
    await db.create_part("p1", "web", web)
    await db.create_session("s1", "p1", "one")
    await db.set_session_working_dir("s1", work)
    engine = _engine(db, tmp_path, None, lambda store=None, disabled=None: ToolRegistry([]))
    seen = {}

    async def spy_run(item):
        seen.update({r: engine.repo_locks.for_root(r).locked() for r in (work, api, web, other)})
    engine._run = spy_run
    engine.start()
    await engine.enqueue("s1", "p1", "x")
    await engine.queue_idle(timeout=20)
    await engine.stop()
    assert seen == {work: True, api: True, web: True, other: False}
    assert not any(engine.repo_locks.for_root(r).locked() for r in (work, api, web))


# ---- Task 3: a worker per project --------------------------------------------------------------

class _Runs:
    """A fake `_run` that records who is in flight, and holds each run until it is released."""

    def __init__(self):
        self.inflight: set[str] = set()
        self.peak: list[set[str]] = []
        self.started: list[str] = []
        self.gates: dict[str, asyncio.Event] = {}
        self.crash: set[str] = set()

    def gate(self, sid: str) -> asyncio.Event:
        return self.gates.setdefault(sid, asyncio.Event())

    async def run(self, item):
        self.started.append(item.session_id)
        self.inflight.add(item.session_id)
        self.peak.append(set(self.inflight))
        try:
            await self.gate(item.session_id).wait()
            if item.session_id in self.crash:
                raise RuntimeError(f"{item.session_id} crashed")
        finally:
            self.inflight.discard(item.session_id)


async def _queue_engine(db, tmp_path, bound: int, sessions: dict[str, str], *, folders=True):
    """An engine whose `_run` is `_Runs.run`, with `bound` projects allowed at once. Each project's
    sessions work in that project's own folder (`folders=False`: none — the shared workspace)."""
    engine = _engine(db, tmp_path, None, lambda store=None, disabled=None: ToolRegistry([]))
    engine._project_bound = lambda: bound
    runs = _Runs()
    engine._run = runs.run
    for pid in sorted(set(sessions.values())):
        await db.create_project(pid, pid)
    for sid, pid in sessions.items():
        await db.create_session(sid, pid, sid)
        if folders:
            (tmp_path / "work" / pid).mkdir(parents=True, exist_ok=True)
            await db.set_session_working_dir(sid, str(tmp_path / "work" / pid))
    return engine, runs


async def test_two_projects_run_at_the_same_time(db, tmp_path):
    engine, runs = await _queue_engine(db, tmp_path, 2, {"sP": "pP", "sQ": "pQ"})
    engine.start()
    await engine.enqueue("sP", "pP", "p")
    await engine.enqueue("sQ", "pQ", "q")
    await _wait_until(lambda: runs.inflight == {"sP", "sQ"}, "both in flight")
    assert engine._is_running("sP") and engine._is_running("sQ")
    snap = await engine.queue_snapshot()
    assert [i["session_id"] for i in snap["items"]] == ["sP", "sQ"]
    runs.gate("sP").set(); runs.gate("sQ").set()
    await engine.queue_idle(timeout=20)
    await engine.stop()


async def test_one_projects_items_never_overlap_and_run_in_order(db, tmp_path):
    engine, runs = await _queue_engine(db, tmp_path, 3, {"s1": "pP", "s2": "pP", "s3": "pP",
                                                        "sQ": "pQ"})
    engine.start()
    for sid in ("s1", "s2", "s3"):
        await engine.enqueue(sid, "pP", sid)
    await engine.enqueue("sQ", "pQ", "q")
    runs.gate("sQ").set()
    for sid in ("s1", "s2", "s3"):
        await _wait_until(lambda: sid in runs.inflight, f"{sid} runs")
        await asyncio.sleep(0.02)                      # give a second item of P every chance
        assert not ({"s1", "s2", "s3"} - {sid}) & runs.inflight
        runs.gate(sid).set()
    await engine.queue_idle(timeout=20)
    assert [s for s in runs.started if s != "sQ"] == ["s1", "s2", "s3"]
    assert all(len(p & {"s1", "s2", "s3"}) <= 1 for p in runs.peak)
    await engine.stop()


async def test_with_a_bound_of_one_projects_take_turns_in_queue_order(db, tmp_path):
    engine, runs = await _queue_engine(db, tmp_path, 1, {"sP": "pP", "sQ": "pQ", "sP2": "pP"})
    engine.start()
    await engine.enqueue("sP", "pP", "p")
    await engine.enqueue("sQ", "pQ", "q")
    await engine.enqueue("sP2", "pP", "p2")
    for sid in ("sP", "sQ", "sP2"):
        await _wait_until(lambda: sid in runs.inflight, f"{sid} runs")
        await asyncio.sleep(0.02)
        assert runs.inflight == {sid}, "a second project started past a bound of one"
        runs.gate(sid).set()
    await engine.queue_idle(timeout=20)
    assert runs.started == ["sP", "sQ", "sP2"]
    await engine.stop()


async def test_the_bound_is_the_main_servers_parallel_slots_read_live(db, tmp_path):
    engine = _engine(db, tmp_path, None, lambda store=None, disabled=None: ToolRegistry([]))
    engine._llm_settings = {}
    assert engine._project_bound() == 1                       # an install that never set parallel
    engine._llm_settings = {"model": "m", "base_url": "http://x/v1", "model_servers": [
        {"id": "primary", "name": "P", "base_url": "http://x/v1", "parallel": 3}]}
    assert engine._project_bound() == 3
    engine._llm_settings["model_servers"][0]["parallel"] = 2  # an edit applies to the next start
    assert engine._project_bound() == 2


async def test_a_crash_in_one_project_leaves_the_other_running(db, tmp_path):
    engine, runs = await _queue_engine(db, tmp_path, 2, {"sP": "pP", "sP2": "pP", "sQ": "pQ"})
    runs.crash.add("sP")
    engine.start()
    await engine.enqueue("sP", "pP", "p")
    await engine.enqueue("sP2", "pP", "p2")
    await engine.enqueue("sQ", "pQ", "q")
    await _wait_until(lambda: runs.inflight == {"sP", "sQ"}, "both in flight")
    runs.gate("sP").set()                                     # P's run raises
    await _wait_until(lambda: "sP2" in runs.inflight, "P's worker carries on")
    assert "sQ" in runs.inflight, "Q's run was disturbed by P's crash"
    assert (await db.get_session("sP"))["status"] == "error"
    runs.gate("sP2").set(); runs.gate("sQ").set()
    await engine.queue_idle(timeout=20)
    await engine.stop()


async def test_a_project_worker_that_dies_is_revived_and_the_others_are_untouched(db, tmp_path):
    engine, runs = await _queue_engine(db, tmp_path, 2, {"sP": "pP", "sQ": "pQ"})
    engine.start()
    await engine.enqueue("sQ", "pQ", "q")
    await _wait_until(lambda: "sQ" in runs.inflight, "Q runs")
    q_worker = engine._workers["pQ"]

    async def boom():
        raise RuntimeError("worker died")
    dead = asyncio.create_task(boom())
    try:
        await dead
    except RuntimeError:
        pass
    engine._workers["pP"] = dead
    engine._on_worker_done(dead)
    assert engine._workers["pP"] is not dead and not engine._workers["pP"].done()   # revived
    assert engine._workers["pQ"] is q_worker and not q_worker.done()
    await engine.enqueue("sP", "pP", "p")                    # the revived worker takes P's work
    await _wait_until(lambda: "sP" in runs.inflight, "P runs")
    runs.gate("sP").set(); runs.gate("sQ").set()
    await engine.queue_idle(timeout=20)
    await engine.stop()
    assert not engine._workers, "stop() left workers behind"


async def test_a_worker_leaves_when_its_project_has_nothing_left(db, tmp_path):
    """On demand: a project touched once does not keep a task alive for ever. It leaves under the
    same lock an enqueue appends under, so no item is stranded between its last look and its exit."""
    engine, runs = await _queue_engine(db, tmp_path, 2, {"sP": "pP", "sP2": "pP"})
    engine.start()
    await engine.enqueue("sP", "pP", "p")
    runs.gate("sP").set()
    await engine.queue_idle(timeout=20)
    await _wait_until(lambda: "pP" not in engine._workers, "the worker left")
    await engine.enqueue("sP2", "pP", "p2")                  # a new one starts for new work
    runs.gate("sP2").set()
    await engine.queue_idle(timeout=20)
    assert runs.started == ["sP", "sP2"]
    await engine.stop()


async def test_pause_stops_every_project_from_starting_new_work(db, tmp_path):
    engine, runs = await _queue_engine(db, tmp_path, 2, {"sP": "pP", "sQ": "pQ"})
    engine.start()
    await engine.pause()
    await engine.enqueue("sP", "pP", "p")
    await engine.enqueue("sQ", "pQ", "q")
    await asyncio.sleep(0.1)
    assert runs.started == []
    runs.gate("sP").set(); runs.gate("sQ").set()
    await engine.resume()
    await engine.queue_idle(timeout=20)
    assert sorted(runs.started) == ["sP", "sQ"]
    await engine.stop()


async def test_queue_idle_waits_for_every_project_and_names_both_when_it_gives_up(db, tmp_path):
    engine, runs = await _queue_engine(db, tmp_path, 2, {"sP": "pP", "sQ": "pQ"})
    engine.start()
    await engine.enqueue("sP", "pP", "p")
    await engine.enqueue("sQ", "pQ", "q")
    await _wait_until(lambda: runs.inflight == {"sP", "sQ"}, "both in flight")
    try:
        await engine.queue_idle(timeout=0.2)
    except TimeoutError as exc:
        assert "sP" in str(exc) and "sQ" in str(exc)
    else:
        raise AssertionError("two runs still going were reported as idle")
    runs.gate("sP").set()
    await _wait_until(lambda: runs.inflight == {"sQ"}, "P done")
    try:
        await engine.queue_idle(timeout=0.2)
    except TimeoutError as exc:
        assert "sQ" in str(exc) and "sP" not in str(exc)
    else:
        raise AssertionError("idle while Q still runs")
    runs.gate("sQ").set()
    await engine.queue_idle(timeout=20)
    await engine.stop()


# ---- Task 4: the server's load counts every run on it -------------------------------------------

_WINDOW = 850_000


def _servers(monkeypatch):
    """Two servers in the live settings, 8 slots each."""
    from glyph import model_servers as ms
    settings = {"model": "m", "base_url": "http://a/v1", "model_servers": [
        {"id": "vllm", "name": "vLLM", "base_url": "http://a/v1", "parallel": 8},
        {"id": "other", "name": "Other", "base_url": "http://b/v1", "parallel": 8}]}
    monkeypatch.setattr(ms, "_settings_source", lambda: settings)
    a, b = ms.servers_from_settings(settings)
    return ms, a, b


def _in_run(ms, server, body):
    """Run `body()` as a run registered on `server` would: in its own context, token released after."""
    import contextvars

    def go():
        token = ms.SERVER_LOAD.register_run(server)
        try:
            return body(token)
        finally:
            ms.SERVER_LOAD.release(token)
    return contextvars.copy_context().run(go)


async def test_another_runs_orchestrator_and_branches_count_on_one_server(monkeypatch):
    import contextvars
    ms, a, _ = _servers(monkeypatch)
    run_b = contextvars.copy_context()

    def b_launches_two():
        token = ms.SERVER_LOAD.register_run(a)
        branches = [ms.SERVER_LOAD.branch(a) for _ in range(2)]
        for br in branches:
            br.__enter__()
        return token, branches
    b_token, b_branches = run_b.run(b_launches_two)
    try:
        assert _in_run(ms, a, lambda t: ms.SERVER_LOAD.others(a)) == 3, "the other run's 1 + 2"
        assert _in_run(ms, a, lambda t: ms.spare_slots(a)) == 4, "8 - 3 - our own orchestrator"
    finally:
        for br in b_branches:
            run_b.run(br.__exit__, None, None, None)
        ms.SERVER_LOAD.release(b_token)


async def test_a_run_on_another_server_does_not_count(monkeypatch):
    ms, a, b = _servers(monkeypatch)
    token = ms.SERVER_LOAD.register_run(b)
    try:
        assert _in_run(ms, a, lambda t: ms.SERVER_LOAD.others(a)) == 0
    finally:
        ms.SERVER_LOAD.release(token)


async def test_a_run_beside_others_keeps_its_whole_window(monkeypatch):
    ms, a, _ = _servers(monkeypatch)
    assert _in_run(ms, a, lambda t: ms.concurrent_budget(a, 3, _WINDOW)) == (3, _WINDOW)
    assert _in_run(ms, a, lambda t: ms.concurrent_budget(a, 1, _WINDOW)) == (1, _WINDOW)


async def test_a_released_token_stops_counting(monkeypatch):
    ms, a, _ = _servers(monkeypatch)
    token = ms.SERVER_LOAD.register_run(a)
    ms.SERVER_LOAD.release(token)
    ms.SERVER_LOAD.release(token)                   # twice is harmless
    assert _in_run(ms, a, lambda t: ms.SERVER_LOAD.others(a)) == 0


async def test_a_run_that_crashes_is_released(db, tmp_path, monkeypatch):
    """The engine registers every run it works on and releases it in a `finally`: a crashed run must
    not keep shrinking everyone else's share for the life of the server."""
    from glyph import model_servers as ms
    engine, runs = await _queue_engine(db, tmp_path, 1, {"sP": "pP"})
    seen = []

    async def crashing(item):
        seen.append(len(ms.SERVER_LOAD._runs))
        raise RuntimeError("boom")
    engine._run = crashing
    before = len(ms.SERVER_LOAD._runs)
    engine.start()
    await engine.enqueue("sP", "pP", "p")
    await engine.queue_idle(timeout=20)
    await engine.stop()
    assert seen == [before + 1], "the run was not registered while it ran"
    assert len(ms.SERVER_LOAD._runs) == before, "a crashed run is still counted"


async def test_a_runs_concurrent_sub_agents_are_counted_on_its_server_while_they_run():
    """The mechanism is only as good as its use: the engine's delegate runner must count each
    sub-agent on its server while it runs, and the run must say where its orchestrator talks."""
    from glyph import model_servers as ms
    from tests.backend.test_parallel_delegates import _RoutingLLM, _delegate, _engine_run
    seen: list[int] = []

    class _Watching(_RoutingLLM):
        async def complete(self, messages, tools, **kw):
            turn = await super().complete(messages, tools, **kw)
            run = ms.SERVER_LOAD._runs.get(ms._current_run.get())
            if run is not None:
                seen.append(sum(run.branches.values()))
            return turn

    llm = _Watching([_delegate("c1", "look into a"), _delegate("c2", "look into b")],
                    parallel=3, barrier=2)
    token = ms.SERVER_LOAD.register_run()            # as the project's worker does
    try:
        await _engine_run(llm, context_limit=100_000)
        assert max(seen) == 2, "the two sub-agents running at once were not both counted"
        assert ms.SERVER_LOAD._runs[token].branches == {}, "a finished sub-agent is still counted"
        assert ms.SERVER_LOAD._runs[token].server == ms._server_key(llm.server)
    finally:
        ms.SERVER_LOAD.release(token)


# ---- Task 5: who needs you, per session ---------------------------------------------------------

def _prompt(kind: str, pid: str, sid: str) -> dict:
    return {"type": kind, "id": pid, "session_id": sid}


def test_every_prompt_kind_raised_and_resolved_tells_the_registry_whose_count_changed():
    from glyph.agent.approval import ApprovalManager
    from glyph.agent.engine import _PROMPT_EVENT_TYPES
    assert _PROMPT_EVENT_TYPES == {"clarify_requested", "approval_requested", "password_requested",
                                   "blocked_task", "verify_escalation", "branch_conflict",
                                   "app_access_requested"}   # computer use's app card
    for kind in sorted(_PROMPT_EVENT_TYPES):
        changed: list[str] = []
        am = ApprovalManager()
        am.on_change = changed.append
        am.note_prompt(_prompt(kind, "x1", "s1"))
        assert changed == ["s1"] and len(am.pending("s1")) == 1, kind
        am.resolve("x1", None)
        assert changed == ["s1", "s1"] and am.pending("s1") == [], kind


async def test_a_prompt_answered_while_awaited_or_answered_for_an_unattended_run_says_so_too():
    from glyph.agent.approval import ApprovalManager
    changed: list[str] = []
    am = ApprovalManager(unattended=lambda sid: sid == "robot")
    am.on_change = changed.append
    am.note_prompt(_prompt("approval_requested", "a1", "s1"))
    waiting = asyncio.create_task(am.request("a1"))
    await asyncio.sleep(0)
    am.resolve("a1", True)
    assert await waiting is True
    assert changed.count("s1") == 2 and am.pending("s1") == []
    am.note_prompt(_prompt("approval_requested", "a2", "robot"))
    assert await am.request("a2") is True                      # answered for nobody, at once
    assert changed[-2:] == ["robot", "robot"] and am.pending("robot") == []


async def test_a_change_in_who_needs_you_is_broadcast_with_the_count(db, tmp_path, monkeypatch):
    from glyph import server
    sent: list[dict] = []
    monkeypatch.setattr(server.hub, "broadcast", sent.append)
    monkeypatch.setattr(server.app.state, "db", db, raising=False)
    monkeypatch.setattr(server, "_NEEDS_YOU_SENT", {})       # what an earlier test left is not ours
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "one")

    def needs_you():
        return [(e["session_id"], e["count"]) for e in sent if e.get("type") == "session_needs_you"]

    for kind, pid in (("clarify_requested", "c1"), ("approval_requested", "a1"),
                      ("password_requested", "w1"), ("verify_escalation", "v1"),
                      ("branch_conflict", "b1"), ("blocked_task", "t1")):
        server.approvals.note_prompt(_prompt(kind, pid, "s1"))
        await _wait_until(lambda: needs_you() and needs_you()[-1] == ("s1", 1), f"{kind} counted")
        server.approvals.resolve(pid, None)
        await _wait_until(lambda: needs_you()[-1] == ("s1", 0), f"{kind} resolved")
    # Said once per change, never repeated for a count that did not move.
    await asyncio.gather(*list(server._NEEDS_YOU_TASKS))
    assert needs_you() == [("s1", 1), ("s1", 0)] * 6
    # With its project, so a screen showing ANOTHER project can still count it (final fix I4).
    assert {e.get("project_id") for e in sent if e.get("type") == "session_needs_you"} == {"p1"}


async def test_the_sessions_list_and_the_overview_agree_with_the_pending_endpoint(db, tmp_path,
                                                                                 monkeypatch):
    from glyph import server
    monkeypatch.setattr(server.hub, "broadcast", lambda d: None)
    monkeypatch.setattr(server.app.state, "db", db, raising=False)
    engine = _engine(db, tmp_path, None, lambda store=None, disabled=None: ToolRegistry([]))
    monkeypatch.setattr(server.app.state, "engine", engine, raising=False)
    await db.create_project("p1", "P")
    await db.create_project("p2", "Q")
    await db.create_session("s1", "p1", "one")
    await db.create_session("s2", "p1", "two")
    await db.create_session("s3", "p2", "three")
    server.approvals.note_prompt(_prompt("clarify_requested", "k1", "s1"))
    server.approvals.note_prompt(_prompt("approval_requested", "k2", "s1"))
    server.approvals.note_prompt(_prompt("password_requested", "k3", "s3"))
    try:
        pending = {sid: len((await server.get_pending(sid))["pending"]) for sid in ("s1", "s2", "s3")}
        assert pending == {"s1": 2, "s2": 0, "s3": 1}
        listed = {s["id"]: s["needs_you"] for s in await server.list_sessions("p1")}
        listed.update({s["id"]: s["needs_you"] for s in await server.list_sessions("p2")})
        assert listed == pending
        ov = {p["id"]: p for p in (await server.overview())["projects"]}
        assert ov["p1"]["needs_you"] == [{"session_id": "s1", "title": "one", "count": 2}]
        assert ov["p2"]["needs_you"] == [{"session_id": "s3", "title": "three", "count": 1}]
    finally:
        for k in ("k1", "k2", "k3"):
            server.approvals.resolve(k, None)
        await asyncio.gather(*list(server._NEEDS_YOU_TASKS))    # its recounts end with the test


async def test_the_overview_says_who_needs_you_once_per_project_not_again_on_each_running_entry(
        db, monkeypatch):
    """Keep the API honest: each running entry used to carry a `needs_you` count nothing read (the
    board reads the project's own `needs_you` list, which covers a running session too). One
    answer, in one place."""
    from glyph import server
    monkeypatch.setattr(server.hub, "broadcast", lambda d: None)
    monkeypatch.setattr(server.app.state, "db", db, raising=False)

    class _Engine:
        async def queue_snapshot(self):
            return {"paused": False, "items": [
                {"status": "running", "project_id": "p1", "session_id": "s1", "title": "one"}]}
    monkeypatch.setattr(server.app.state, "engine", _Engine(), raising=False)
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "one")
    server.approvals.note_prompt(_prompt("clarify_requested", "k9", "s1"))
    try:
        p1 = next(p for p in (await server.overview())["projects"] if p["id"] == "p1")
        assert p1["running"] == [{"session_id": "s1", "title": "one", "employee_id": None,
                                  "area_id": None}]
        assert p1["needs_you"] == [{"session_id": "s1", "title": "one", "count": 1}]
    finally:
        server.approvals.resolve("k9", None)
        await asyncio.gather(*list(server._NEEDS_YOU_TASKS))


# ---- Final fix round (C4 final review I1–I5) ---------------------------------------------------

async def test_after_resume_both_projects_start_without_waiting_for_a_run_to_end(db, tmp_path):
    """I1: taking an item woke no one, so a worker that had just been told "not yet" (the other
    project's item was first) slept on while a slot was free — until some unrelated run ended."""
    engine, runs = await _queue_engine(db, tmp_path, 2, {"sP": "pP", "sQ": "pQ"})
    engine.start()
    await engine.pause()
    await engine.enqueue("sP", "pP", "p")
    await engine.enqueue("sQ", "pQ", "q")
    await engine.resume()
    await _wait_until(lambda: runs.inflight == {"sP", "sQ"}, "both in flight", timeout=5)
    runs.gate("sP").set(); runs.gate("sQ").set()
    await engine.queue_idle(timeout=20)
    await engine.stop()


async def test_raising_parallel_live_lets_a_waiting_project_start(db, tmp_path):
    """I1/M5: the bound is read live, but only when something wakes the workers — a settings edit
    must, or the raised bound waits for an unrelated run to end."""
    engine, runs = await _queue_engine(db, tmp_path, 1, {"sP": "pP", "sQ": "pQ"})
    bound = {"n": 1}
    engine._project_bound = lambda: bound["n"]
    engine.start()
    await engine.enqueue("sP", "pP", "p")
    await engine.enqueue("sQ", "pQ", "q")
    await _wait_until(lambda: runs.inflight == {"sP"}, "P runs")
    bound["n"] = 2
    await engine.wake()                                    # what the settings route calls
    await _wait_until(lambda: runs.inflight == {"sP", "sQ"}, "Q starts", timeout=5)
    runs.gate("sP").set(); runs.gate("sQ").set()
    await engine.queue_idle(timeout=20)
    await engine.stop()


async def test_saving_settings_wakes_the_queue(monkeypatch):
    """The settings route is what changes `parallel`; it has to tell the engine."""
    from glyph import server
    woke = []

    class _E:
        async def wake(self):
            woke.append(1)
    monkeypatch.setattr(server.app.state, "engine", _E(), raising=False)
    await server._settings_changed()
    assert woke == [1]


async def test_one_session_queued_under_two_projects_never_runs_twice_at_once(db, tmp_path):
    """I3: one session can be queued under two projects (its repository's AND the default one).
    One worker per project made that two concurrent runs of one session."""
    engine, runs = await _queue_engine(db, tmp_path, 2, {"sM": "pX", "sO": "default"})
    await db.create_project("default", "default")
    engine.start()
    await engine.enqueue("sM", "pX", "first")
    await engine.enqueue("sM", "default", "second")
    await engine.enqueue("sO", "default", "other")
    await _wait_until(lambda: "sM" in runs.inflight, "sM runs")
    await asyncio.sleep(0.1)
    assert runs.started == ["sM"], "the same session started a second run beside its first"
    # Not even taken: a second item of a running session taken off the queue would read as running
    # twice (and, waiting on a lock, hold a slot) though only one run can be going.
    assert [r.session_id for r in engine._running.values()].count("sM") == 1
    runs.gate("sM").set(); runs.gate("sO").set()
    await engine.queue_idle(timeout=20)
    assert runs.started.count("sM") == 2
    assert all(sum(1 for s in p if s == "sM") <= 1 for p in runs.peak)
    await engine.stop()


async def test_folderless_runs_of_two_projects_share_the_workspace_lock(db, tmp_path, monkeypatch):
    """I2: a session with no folder works in the shared workspace. Two projects' such runs at once
    wrote the same folder with no lock between them; the workspace is locked like a repository."""
    from glyph import config
    ws = tmp_path / "workspace"
    ws.mkdir()
    monkeypatch.setattr(config, "DEFAULT_WORKSPACE", str(ws))
    engine, runs = await _queue_engine(db, tmp_path, 2, {"sA": "pA", "sB": "pB"}, folders=False)
    held = {}
    real = runs.run

    async def run(item):
        held[item.session_id] = engine.repo_locks.for_root(str(ws)).held_by(asyncio.current_task())
        await real(item)
    engine._run = run
    engine.start()
    await engine.enqueue("sA", "pA", "a")
    await engine.enqueue("sB", "pB", "b")
    await _wait_until(lambda: runs.inflight == {"sA"}, "A runs")
    await asyncio.sleep(0.1)
    assert runs.inflight == {"sA"}, "two folderless runs worked in the shared workspace at once"
    assert held == {"sA": True}
    runs.gate("sA").set(); runs.gate("sB").set()
    await engine.queue_idle(timeout=20)
    assert held == {"sA": True, "sB": True}
    await engine.stop()


async def test_work_queued_before_a_restart_runs_after_it(db, tmp_path):
    """I5: `start()` runs before `load_persisted_queue()` at boot, and workers start on demand — so
    loading the queue is what must give that work its workers, or it sits "queued" for ever."""
    engine, runs = await _queue_engine(db, tmp_path, 2, {"sP": "pP", "sQ": "pQ"})
    for sid, pid in (("sP", "pP"), ("sQ", "pQ")):
        await db.add_message(f"m{sid}", sid, "user", f"task {sid}", seq=await db.next_seq(sid))
        await db.add_queue_item(sid, pid, True, False, "grundig")
    runs.gate("sP").set(); runs.gate("sQ").set()
    engine.start()
    await engine.load_persisted_queue()
    await engine.queue_idle(timeout=20)
    assert sorted(runs.started) == ["sP", "sQ"]
    await engine.stop()


async def test_one_repository_spelled_in_another_case_is_one_lock_where_the_disk_folds_case(tmp_path):
    """Minor M1: `realpath` keeps the case it is given, git answers with the disk's. On macOS a
    `root_dir` typed `…/Web/app` and the git-reported `…/web/app` are one checkout — and were two
    locks, so a card's Retry could land into a checkout a run was writing in."""
    from glyph.agent.locks import RepoLocks
    real = _repo(tmp_path / "CaseRepo")
    if not os.path.exists(str(real).lower()):
        pytest.skip("this filesystem is case-sensitive: two spellings are two folders there")
    locks = RepoLocks()
    assert locks.for_root(str(real).lower()) is locks.for_root(str(real))
    assert locks.for_root(str(real / "sub").upper()) is locks.for_root(str(real))
    loose = tmp_path / "Loose"                          # a folder with no .git above it
    loose.mkdir()
    assert locks.for_root(str(loose).lower()) is locks.for_root(str(loose))


async def test_a_case_sensitive_filesystem_keeps_two_spellings_apart(tmp_path, monkeypatch):
    from glyph.agent import locks as L
    monkeypatch.setattr(L, "_folds_case", lambda path: False)
    a = _repo(tmp_path / "Rep")
    assert L.repo_key(str(a)) == os.path.realpath(str(a))


#: Every `_repo_lock` site in server.py: (function, what it locks, the git-writing call inside the
#: lock, the argument of that call that names the checkout it writes to). Final review M4: a count of
#: sites passed a route that locked one repository and wrote in another; this pins, per site, that
#: the lock and the write name the SAME checkout. A new site fails the test until it is added here.
_LOCK_SITES = [
    ("_autopilot_deps/_ship_one", "(repo or {}).get('local_path') or proposal_root", "ship_fix", "repo"),
    ("_autopilot_deps/_deliver_one", "proposal_root", "deliver_to_branch", "proposal_root"),
    ("_start_autopilot_shift", "_root", "_autopilot_recover_tree", "_root"),
    ("_start_autopilot_shift", "_repo.get('local_path') or _root", "_repo_manager().sync", "_repo['slug']"),
    ("autopilot_commit_uncommitted", "root", "commit_uncommitted", "root"),
    ("source_control_commit", "root", "sc.commit_here", "root"),
    ("source_control_push", "root", "sc.push_repo", "root"),
    ("source_control_publish", "root", "sc.publish_branch", "root"),
    ("source_control_set_aside", "root", "sc.set_work_aside", "root"),
    ("source_control_put_back", "root", "sc.put_back", "root"),
    ("source_control_discard", "root", "sc.discard_files", "root"),
    # the GitHub route writes in the registered clone that CONTAINS `root` (_github_repo_for_project
    # matches by containment), which RepoLocks keys to the same checkout
    ("source_control_merge", "root", "merge_locally", "root"),
    ("autopilot_merge", "root", "merge_autopilot_branch", "root"),
    ("autopilot_open_pr", "repo.get('local_path') or root", "_repo_manager().push_and_open_pr", "repo['slug']"),
    ("merge_proposal", "root", "merge_fix", "root"),
    # writes in `repo`'s clone; the route refuses unless `root` IS that clone (guard below)
    ("open_proposal_pr", "root", "open_fix_pr", "repo"),
    ("_capture_initiative_shots", "root", "_run_command", "root"),
    ("accept_initiative", "root", "merge_fix", "root"),
    ("reject_initiative", "root", "delete_branch", "root"),
]


def test_every_repo_lock_site_locks_the_checkout_it_writes_to():
    import ast
    import inspect
    from glyph import server
    found = []

    class V(ast.NodeVisitor):
        def __init__(self):
            self.stack = []

        def visit_FunctionDef(self, n):
            self.stack.append(n.name)
            self.generic_visit(n)
            self.stack.pop()
        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_AsyncWith(self, n):
            for item in n.items:
                c = item.context_expr
                if isinstance(c, ast.Call) and getattr(c.func, "id", "") == "_repo_lock":
                    calls = [x for b in n.body for x in ast.walk(b) if isinstance(x, ast.Call)]
                    found.append(("/".join(self.stack), ast.unparse(c.args[0]), calls))
            self.generic_visit(n)

    V().visit(ast.parse(inspect.getsource(server)))
    assert sorted((f, e) for f, e, _ in found) == sorted((f, e) for f, e, _, _ in _LOCK_SITES), (
        "a _repo_lock site was added, removed or changed — pin it in _LOCK_SITES")
    for func, expr, op, arg in _LOCK_SITES:
        calls = next(c for f, e, c in found if (f, e) == (func, expr))
        ops = [c for c in calls if ast.unparse(c.func) == op]
        assert ops, f"{func}: no {op}(…) inside its lock"
        args = [ast.unparse(a) for c in ops for a in [*c.args, *(k.value for k in c.keywords)]]
        assert arg in args, f"{func}: {op} does not write where it locks ({arg} not in {args})"
        base = arg.split("[")[0]
        if func == "open_proposal_pr":
            assert "if root != repo.get(\"local_path\"):" in inspect.getsource(server.open_proposal_pr)
            continue
        assert base in expr, f"{func}: locks {expr!r} but writes through {arg!r}"


@pytest.mark.parametrize("route", ["merge_proposal", "open_proposal_pr", "accept_initiative",
                                   "reject_initiative"])
async def test_a_proposal_route_waits_for_a_run_in_its_part_and_not_for_one_in_another(
        tmp_path, monkeypatch, route):
    """Final review M4: the proposal-scoped routes act in the proposal's OWN part. Each waits for a
    run standing in that part's repository, and not for one in the project's other repository."""
    from types import SimpleNamespace
    from glyph import server
    from glyph.agent.locks import RepoLocks
    from glyph.knowledge.improve import Proposal, ProposalStore
    import glyph.improve.merge as merge_mod
    import glyph.improve.pr as pr_mod

    pdir = tmp_path / "app" / "p1"
    pdir.mkdir(parents=True)
    api, web = str(_repo(tmp_path / "api")), str(_repo(tmp_path / "web"))
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P")
    await db.create_part("p1", "api", api)
    await db.create_part("p1", "web", web)
    server.app.state.db = db
    locks = RepoLocks()
    server.app.state.engine = SimpleNamespace(repo_locks=locks)
    monkeypatch.setattr(server, "project_dir", lambda pid: str(pdir))
    monkeypatch.setattr(server, "_record_outcome", lambda *a, **k: None)

    async def _nothing(*a, **k):
        return None
    monkeypatch.setattr(server, "_close_work_issue", _nothing)
    initiative = route in ("accept_initiative", "reject_initiative")
    ProposalStore(str(pdir)).save([Proposal(
        id="1", category="initiative" if initiative else "bugfix", area="", title="t",
        rationale="r", planned_change="c", tier="verifiable", est_risk="low", part="web",
        status="review" if initiative else "delivered",
        source={"initiative_branch": "initiative/1", "fix_branch": "improve/fix-1",
                "orig_branch": "main"})])
    touched: list[str] = []

    async def op(root, *a, **k):
        touched.append(root)
        return {"ok": True, "merged": True, "reason": "merged"}
    monkeypatch.setattr(merge_mod, "merge_fix", op)
    monkeypatch.setattr(merge_mod, "delete_branch", op)

    async def open_pr(rm, repo, *a, **k):
        touched.append(repo["local_path"])
        return {"ok": True, "pr_url": "u"}
    monkeypatch.setattr(pr_mod, "open_fix_pr", open_pr)

    async def gh_repo(pid, root=""):
        if route == "open_proposal_pr":
            return {"slug": "acme/web", "local_path": root, "default_branch": "main"}
        return None
    monkeypatch.setattr(server, "_github_repo_for_project", gh_repo)
    monkeypatch.setattr(server, "_work_branch", _nothing)

    async def press():
        return await getattr(server, route)("p1", "1")

    try:
        async with _Run(locks.for_root(api)):                  # a run in the OTHER part
            async with asyncio.timeout(5):
                await press()
        assert touched == [web]
        touched.clear()
        ProposalStore(str(pdir)).set_status("1", "review" if initiative else "delivered")
        async with _Run(locks.for_root(web)):                  # a run in ITS part
            blocked = asyncio.create_task(press())
            await asyncio.sleep(0.05)
            assert touched == [], f"{route} wrote into a part a run is standing in"
        async with asyncio.timeout(5):
            await blocked
        assert touched == [web]
    finally:
        await db.close()
