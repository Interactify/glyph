"""Plan tasks, Task 7: every leaf of a parallel run works in its own COPY of the whole project.

A real `Engine._run` with `run_mode="execute_plan"` over a project folder `p/` that holds two real
git repositories, `p/api` and `p/web`, both registered as parts; the session stands in `p/api` (as a
multi-repository session does). The sub-agents are a scripted model whose `files` writes land where
each was pointed — relative to where the leaf stands, so `b` writes `../web/b.txt` inside its copy.
Two tasks that wait for nothing run side by side, each in a copy with a worktree of BOTH
repositories, and each lands in the repository it changed."""
import asyncio
import time
from pathlib import Path

from glyph import config
from glyph import model_servers as _ms
from glyph.agent.engine import Engine, WorkItem
from glyph.agent.locks import RepoLocks
from glyph.builtin.tools import DelegateTool, FilesTool
from glyph.knowledge.blueprint import BlueprintStore, TaskNode
from glyph.knowledge.store import KnowledgeStore
from glyph.persistence.db import Database
from glyph.tools.base import ToolRegistry
from tests.backend.test_parallel_leaves import _Leaves, _Named, _Shell, _git


def _repo(path):
    path.mkdir(parents=True, exist_ok=True)
    _git("init", "-q", "-b", "master", cwd=path)
    _git("config", "user.email", "t@t", cwd=path)
    _git("config", "user.name", "t", cwd=path)
    _git("config", "commit.gpgsign", "false", cwd=path)
    (path / "README.md").write_text("r\n")
    (path / ".gitignore").write_text(".glyph/\n")
    _git("add", "-A", cwd=path)
    _git("commit", "-qm", "base", cwd=path)
    return path


def _project(tmp_path):
    p = tmp_path / "p"
    return p, _repo(p / "api"), _repo(p / "web")


def _tree(api, after=()):
    """root → a (writes api/a.txt), b (writes ../web/b.txt). Both say they wait for nothing unless
    `after=None` leaves it unstated."""
    bp = BlueprintStore(str(api / ".glyph"))
    bp.write_node("s1", TaskNode(id="root", title="Root", children=["a", "b"]))
    for nid, body in (("a", "DO: WRITE a.txt=A"), ("b", "DO: WRITE ../web/b.txt=B")):
        bp.write_node("s1", TaskNode(id=nid, title=f"Task {nid}", parent="root", body=body,
                                     acceptance="it is written",
                                     after=None if after is None else list(after)))
    return bp


class _Timed(FilesTool):
    """`files`, recording when each write started and ended — and holding each write until two are
    in, or three seconds have passed. Two leaves running side by side overlap; one at a time never."""
    spans: dict[str, tuple[float, float]] = {}
    inside = 0
    both = None

    async def run(self, args):
        cls = type(self)
        if cls.both is None:
            cls.both = asyncio.Event()
        start = time.monotonic()
        cls.inside += 1
        if cls.inside >= 2:
            cls.both.set()
        try:
            out = await super().run(args)
            try:
                async with asyncio.timeout(3):
                    await cls.both.wait()
            except TimeoutError:
                pass
        finally:
            cls.inside -= 1
        cls.spans[str(getattr(args, "path", ""))] = (start, time.monotonic())
        return out


def _reset_timed():
    _Timed.spans, _Timed.inside, _Timed.both = {}, 0, None


async def _plan_run(llm, api, web, events=None, box=None):
    _reset_timed()
    d = await Database.connect(":memory:")
    if box is not None:
        box["db"] = d
    await d.create_project("p1", "P")
    await d.create_part("p1", "api", str(api))
    await d.create_part("p1", "web", str(web))
    await d.create_session("s1", "p1", "S", kind="execution")
    await d.set_session_working_dir("s1", str(api))
    events = events if events is not None else []

    def _factory(store, disabled):
        made = {"delegate": DelegateTool, "files": _Timed, "shell": _Shell}
        return ToolRegistry([made[n]() if n in made else _Named(n)
                             for n in ("delegate", "files", "shell", "python", "code_search",
                                       "preview", "delegation_read")
                             if n not in (disabled or set())])

    kroot = api.parent.parent / "knowledge"            # never inside the project folder
    eng = Engine(db=d, llm_factory=lambda model=None: llm, registry_factory=_factory,
                 store_factory=lambda pid, eid=None: KnowledgeStore(str(kroot / "g"), str(kroot / "p")),
                 broadcast=lambda data: events.append(data), approvals=None,
                 reflect_enabled=lambda: False, verify_enabled=None, max_steps=8,
                 context_limit=8192)
    eng.repo_locks = RepoLocks()
    item = WorkItem("s1", "p1", "Run the plan", think=False, run_mode="execute_plan")

    async def _go():
        tok = _ms.SERVER_LOAD.register_run()
        try:
            # as the queue worker does: every repository the run may touch is held for it
            async with eng.repo_locks.for_roots(await eng._run_roots(item)):
                await eng._run(item)
        finally:
            _ms.SERVER_LOAD.release(tok)
    async with asyncio.timeout(40):
        await asyncio.create_task(_go())
    return d, events


def _branches(repo):
    return [b for b in _git("branch", "--list", "glyph/sub/*", "--format=%(refname:short)",
                            cwd=repo).splitlines() if b.strip()]


def _overlap(spans):
    (s1, e1), (s2, e2) = spans.values()
    return max(s1, s2) < min(e1, e2)


def _notices(events):
    return [e.get("message", "") for e in events if e.get("type") == "notice"]


async def test_two_tasks_in_two_repositories_run_side_by_side_and_each_lands_in_its_own(tmp_path):
    p, api, web = _project(tmp_path)
    bp = _tree(api)
    llm = _Leaves(parallel=2)
    d, events = await _plan_run(llm, api, web)

    assert bp.get_node("s1", "a").status == "done", bp.get_node("s1", "a")
    assert bp.get_node("s1", "b").status == "done", bp.get_node("s1", "b")
    assert (api / "a.txt").read_text() == "A\n"
    assert (web / "b.txt").read_text() == "B\n"
    assert _git("log", "-1", "--format=%s", cwd=api) == "Task a"
    assert _git("log", "-1", "--format=%s", cwd=web) == "Task b"
    assert "a.txt" in _git("show", "--name-only", "--format=", "HEAD", cwd=api)
    assert "b.txt" in _git("show", "--name-only", "--format=", "HEAD", cwd=web)
    assert _git("status", "--porcelain", cwd=api) == "" and _git("status", "--porcelain", cwd=web) == ""
    assert len(_Timed.spans) == 2 and _overlap(_Timed.spans), _Timed.spans
    copies = Path(config.GLYPH_HOME) / "copies"
    assert not copies.exists() or list(copies.iterdir()) == []
    assert _branches(api) == [] and _branches(web) == []
    rows = {r["node_id"]: r for r in await d.list_delegations("s1")}
    assert rows["a"]["status"] == "done" and "Landed on" in rows["a"]["result"]
    assert rows["b"]["status"] == "done" and "Landed on" in rows["b"]["result"]
    assert not [n for n in _notices(events) if "one at a time" in n], _notices(events)


async def test_a_file_outside_every_repository_runs_one_at_a_time_and_says_why(tmp_path):
    p, api, web = _project(tmp_path)
    (p / "notes.txt").write_text("mine\n")
    bp = _tree(api)
    llm = _Leaves(parallel=2)
    _, events = await _plan_run(llm, api, web)

    assert bp.get_node("s1", "a").status == "done" and bp.get_node("s1", "b").status == "done"
    assert len(_Timed.spans) == 2 and not _overlap(_Timed.spans), _Timed.spans
    said = [n for n in _notices(events) if "notes.txt" in n]
    assert len(said) == 1, _notices(events)
    assert "one at a time" in said[0]
    assert all(e.get("branch") is None for e in events if e.get("type") == "delegation_started")
    # in place, uncommitted, as a run one at a time always was
    assert "a.txt" in _git("status", "--porcelain", cwd=api)
    assert "b.txt" in _git("status", "--porcelain", cwd=web)


async def test_every_after_unstated_runs_one_at_a_time_in_place_with_no_commit(tmp_path):
    p, api, web = _project(tmp_path)
    heads = (_git("rev-parse", "HEAD", cwd=api), _git("rev-parse", "HEAD", cwd=web))
    bp = _tree(api, after=None)
    llm = _Leaves(parallel=2)
    _, events = await _plan_run(llm, api, web)

    assert bp.get_node("s1", "a").status == "done" and bp.get_node("s1", "b").status == "done"
    assert len(_Timed.spans) == 2 and not _overlap(_Timed.spans), _Timed.spans
    assert (_git("rev-parse", "HEAD", cwd=api), _git("rev-parse", "HEAD", cwd=web)) == heads
    assert "a.txt" in _git("status", "--porcelain", cwd=api)
    assert "b.txt" in _git("status", "--porcelain", cwd=web)
    assert not (Path(config.GLYPH_HOME) / "copies").exists()
    assert not [n for n in _notices(events) if "copy" in n], _notices(events)


async def test_a_conflict_in_one_repository_lands_nothing_in_any_and_names_where(tmp_path):
    """Both tasks change web/README.md; whichever lands second conflicts THERE, so its own new file
    in api does not land either, and its row names the repository and every branch it kept."""
    p, api, web = _project(tmp_path)
    bp = BlueprintStore(str(api / ".glyph"))
    bp.write_node("s1", TaskNode(id="root", title="Root", children=["a", "b"]))
    for nid, own, text in (("a", "a.txt", "one"), ("b", "b.txt", "two")):
        bp.write_node("s1", TaskNode(id=nid, title=f"Task {nid}", parent="root",
                                     body=f"DO: WRITE {own}={nid.upper()}\nDO: WRITE ../web/README.md={text}",
                                     acceptance="it is written", after=[]))
    llm = _Leaves(parallel=2)
    d, events = await _plan_run(llm, api, web)

    first, second = ("a", "b") if bp.get_node("s1", "a").status == "done" else ("b", "a")
    assert bp.get_node("s1", first).status == "done"
    assert bp.get_node("s1", second).status == "blocked"
    assert (api / f"{first}.txt").exists()
    assert not (api / f"{second}.txt").exists()               # all or nothing: api got none of it
    assert (web / "README.md").read_text() == {"a": "one\n", "b": "two\n"}[first]
    row = next(r for r in await d.list_delegations("s1") if r["node_id"] == second)
    branch = f"glyph/sub/{row['id']}"
    assert "Did not land — in web: it conflicts" in row["result"], row["result"]
    assert f"the work is on branch {branch} in api, web" in row["result"], row["result"]
    assert _branches(api) == [branch] and _branches(web) == [branch]
    assert _git("status", "--porcelain", cwd=api) == "" and _git("status", "--porcelain", cwd=web) == ""
    copies = Path(config.GLYPH_HOME) / "copies"
    assert not copies.exists() or list(copies.iterdir()) == []


async def test_a_stop_during_a_part_way_landing_says_what_landed_not_that_it_finished(tmp_path,
                                                                                     monkeypatch):
    """`land_all` passes a Stop on as a cancel carrying what its fast-forwards did (`.landing`).
    The row says that — never the blanket "the landing finished"."""
    from glyph.agent import worktrees as wtmod
    p, api, web = _project(tmp_path)
    _tree(api)

    async def stopped_part_way(copy, lock, data_dir, meta=None, on_landed=None):
        err = asyncio.CancelledError()
        err.landing = wtmod.Blocked("busy", [], copy.trees[0].branch, in_repo="web",
                                    landed_before="api")
        raise err
    monkeypatch.setattr(wtmod, "land_all", stopped_part_way)
    box: dict = {}
    try:
        await _plan_run(_Leaves(parallel=2), api, web, box=box)
    except asyncio.CancelledError:
        pass
    every = await box["db"].list_delegations("s1")
    rows = [r for r in every if r["status"] == "stopped"]
    assert rows, [(r["status"], r["result"]) for r in every]
    text = rows[0]["result"]
    assert "Stopped while its work was landing." in text, text
    assert "(already landed: api)" in text and "in web:" in text, text
    assert wtmod.STOPPED_WHILE_LANDING not in text, text
    assert all(r["status"] != "running" for r in every), [(r["status"], r["result"]) for r in every]
    copies = Path(config.GLYPH_HOME) / "copies"
    assert not copies.exists() or list(copies.iterdir()) == []


async def test_a_server_that_takes_one_call_never_hears_why_copies_cannot_be_made(tmp_path):
    p, api, web = _project(tmp_path)
    (p / "notes.txt").write_text("mine\n")
    _tree(api)
    _, events = await _plan_run(_Leaves(parallel=1), api, web)
    assert not [n for n in _notices(events) if "copy" in n or "notes.txt" in n], _notices(events)


async def test_a_repository_that_changes_under_the_run_ends_copies_naming_it(tmp_path):
    """Width 2, three tasks. While `a` runs, a file appears in web: before `c` starts, copies end
    with one Notice naming web and what was seen there — not whose it is — and `c` runs in place."""
    p, api, web = _project(tmp_path)
    bp = BlueprintStore(str(api / ".glyph"))
    bp.write_node("s1", TaskNode(id="root", title="Root", children=["a", "b", "c"]))
    for nid, body in (("a", "DO: WRITE a.txt=A"), ("b", "DO: WRITE ../web/b.txt=B"),
                      ("c", "DO: WRITE c.txt=C")):
        bp.write_node("s1", TaskNode(id=nid, title=f"Task {nid}", parent="root", body=body,
                                     acceptance="it is written", after=[]))

    async def on_wait(path):
        if path == "a.txt":
            (web / "scratch.txt").write_text("someone's\n")

    _, events = await _plan_run(_Leaves(parallel=2, on_wait=on_wait), api, web)
    ended = [n for n in _notices(events) if "remaining tasks run one at a time" in n]
    assert ended == ["web has uncommitted changes (scratch.txt) — the remaining tasks run one at "
                     "a time."], _notices(events)
    branch = {e.get("node_id"): e.get("branch") for e in events
              if e.get("type") == "delegation_started"}
    assert branch["c"] is None and branch["a"] and branch["b"]
    assert all(bp.get_node("s1", i).status == "done" for i in "abc")


async def test_armed_phase_stops_hold_the_next_phase_back_in_a_parallel_run(tmp_path):
    """Two phases, one task each, neither waiting for anything — room for two. With phase stops
    armed (the full-project default), phase 02's task never starts beside phase 01's: the run
    stops after 01 with a report of it, and 02 is untouched."""
    from glyph.knowledge.requirements import Ledger, LedgerStore
    p, api, web = _project(tmp_path)
    bp = BlueprintStore(str(api / ".glyph"))
    for pid, nid, body in (("01", "a", "DO: WRITE a.txt=A"), ("02", "b", "DO: WRITE ../web/b.txt=B")):
        bp.write_node("s1", TaskNode(id=pid, title=f"Phase {pid}", children=[nid]))
        bp.write_node("s1", TaskNode(id=nid, title=f"Task {nid}", parent=pid, body=body,
                                     acceptance="it is written", after=[]))
    LedgerStore(str(tmp_path / "knowledge" / "p")).save("s1", Ledger(phase_stops=True))
    _, events = await _plan_run(_Leaves(parallel=2), api, web)

    assert bp.get_node("s1", "a").status == "done" and bp.get_node("s1", "b").status == "todo"
    assert list(_Timed.spans) == ["a.txt"], _Timed.spans
    said = [e.get("content", "") for e in events if e.get("type") == "assistant_message_complete"]
    assert any("Phase finished: Phase 01" in t and "Next: Phase 02" in t for t in said), said


async def test_a_run_in_copies_says_once_where_each_task_lands(tmp_path):
    """Copies commit into the person's repositories, where a run one at a time never did. The run
    says so once, naming each repository and the branch it is on — read off git, not assumed."""
    p, api, web = _project(tmp_path)
    _git("checkout", "-q", "-b", "develop", cwd=web)
    _tree(api)
    _, events = await _plan_run(_Leaves(parallel=2), api, web)
    said = [n for n in _notices(events) if "each in its own copy" in n]
    assert said == ["Tasks run side by side, each in its own copy of the project; each finished "
                    "task lands as a commit on master in api; on develop in web."], _notices(events)


async def test_a_run_in_copies_of_one_branch_names_it_once(tmp_path):
    p, api, web = _project(tmp_path)
    _tree(api)
    _, events = await _plan_run(_Leaves(parallel=2), api, web)
    said = [n for n in _notices(events) if "each in its own copy" in n]
    assert said == ["Tasks run side by side, each in its own copy of the project; each finished "
                    "task lands as a commit on master in api, web."], _notices(events)


async def test_a_stop_while_a_landing_is_being_recorded_still_records_it(tmp_path, monkeypatch):
    """The record of a landing is written while the landing lock is held. A Stop that cut it
    short (inside its first await) reached the landing's handler, which records it again when it
    was not recorded — but the flag said "recorded" before anything was, so the landed work had no
    record at all."""
    import asyncio as _asyncio
    from glyph.agent import dev_env
    from glyph.agent import engine as engine_mod
    p, api, web = _project(tmp_path)
    _tree(api)
    real_paths, made = dev_env.landed_paths, []
    cut = {"n": 0}

    async def landed_paths(*a, **k):
        if cut["n"] == 0:
            cut["n"] += 1
            raise _asyncio.CancelledError()            # the Stop, inside the record's first await
        return await real_paths(*a, **k)

    orig = engine_mod.LandingRecord

    def recording(**kw):
        rec = orig(**kw)
        made.append(rec)
        return rec
    monkeypatch.setattr(dev_env, "landed_paths", landed_paths)
    monkeypatch.setattr(engine_mod, "LandingRecord", recording)
    try:
        await _plan_run(_Leaves(parallel=2), api, web)
    except _asyncio.CancelledError:
        pass
    assert cut["n"] == 1
    assert made, "the landed work has no record"
