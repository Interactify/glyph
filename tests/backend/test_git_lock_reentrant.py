"""The engine's git lock is held for the WHOLE of a run (engine._worker), and code that runs inside a
run legitimately re-enters it — improve's self-repair re-dispatch is the live example: finalize_fix →
dispatch_fix_run → `async with engine.repo_locks.for_root(root)`. A plain asyncio.Lock is not reentrant, so that second
acquire waits on the task itself: the session hangs in "running" forever and, because the worker never
returns, the whole queue freezes behind it. These tests pin the reentrancy AND the mutual exclusion it
must not give up."""
import asyncio
import json

import pytest

from glyph.agent.locks import RepoLocks, TaskReentrantLock
from glyph.improve.dispatch import dispatch_fix_run
from glyph.knowledge.improve import Proposal, ProposalStore


async def test_same_task_may_reacquire():
    lock = TaskReentrantLock()
    async with lock:
        async with lock:                       # would deadlock on a plain asyncio.Lock
            assert lock.locked()
    assert not lock.locked()


async def test_another_task_is_still_excluded():
    lock = TaskReentrantLock()
    order = []

    async def other():
        async with lock:
            order.append("other")

    async with lock:
        t = asyncio.create_task(other())
        await asyncio.sleep(0)                 # give it a chance to (not) get in
        order.append("holder")
    await t
    assert order == ["holder", "other"]        # mutual exclusion survives reentrancy


async def test_inner_release_does_not_hand_the_lock_over():
    """Nesting must only release on the OUTERMOST exit — otherwise a nested block would silently drop
    the outer holder's exclusion halfway through its own critical section."""
    lock = TaskReentrantLock()
    got = []

    async def other():
        async with lock:
            got.append("other")

    async with lock:
        async with lock:
            pass                               # inner exit: still ours
        t = asyncio.create_task(other())
        await asyncio.sleep(0)
        assert got == []                       # the inner exit did NOT free it
    await t
    assert got == ["other"]


async def test_releasing_from_a_task_that_does_not_hold_it_is_an_error():
    lock = TaskReentrantLock()
    with pytest.raises(RuntimeError):
        lock.release()


async def test_engine_wires_a_reentrant_git_lock():
    from glyph.agent.engine import Engine
    eng = Engine(db=None, llm_factory=lambda *a, **k: None, registry_factory=lambda *a, **k: None,
                 store_factory=lambda *a, **k: None, broadcast=lambda msg: None)
    assert isinstance(eng.repo_locks, RepoLocks)
    assert isinstance(eng.repo_locks.for_root("/somewhere"), TaskReentrantLock)


# --- the live regression: self-repair re-dispatch from inside a run -------------------------------

class _Engine:
    def __init__(self):
        self.repo_locks = RepoLocks()
        self.enqueued = []

    async def enqueue(self, session_id, project_id, text, **kw):
        self.enqueued.append(session_id)


class _DB:
    def __init__(self, root):
        self._root = root
        self.sessions = {}

    async def list_parts(self, project_id):

        return []          # these doubles model a single-repository project


    async def get_project(self, pid):
        return {"id": pid, "root_dir": self._root}

    async def list_sessions(self, pid):
        return []

    async def create_session(self, sid, pid, title, **kw):
        self.sessions[sid] = title

    async def set_session_working_dir(self, sid, wd):
        pass


def _git(branch="main"):
    state = {"branch": branch}

    async def rc(argv, cwd):
        a = argv[1:]
        if a[:1] == ["checkout"]:
            state["branch"] = a[1]
            return ""
        if a[:2] == ["rev-parse", "--abbrev-ref"]:
            return state["branch"] + "\n"
        if a[:2] == ["rev-parse", "--verify"]:
            return ""
        return ""
    return rc


async def test_redispatch_while_the_run_holds_the_lock_does_not_hang(tmp_path, monkeypatch):
    """Exactly the shape that froze session b7a818b7: the worker holds git_lock for the whole run, the
    gate rejects the fix, and finalize re-dispatches — which acquires git_lock again."""
    root = tmp_path / "repo"; root.mkdir()
    (root / "package.json").write_text(json.dumps({"scripts": {"build": "next build"}}))
    pdir = tmp_path / "app"; pdir.mkdir()
    ProposalStore(str(pdir)).save([Proposal(
        id="p1", category="bugfix", area="a.py", title="[F401] x", rationale="r",
        planned_change="c", tier="verifiable",
        source={"tool": "ruff", "rule_id": "F401", "file": "a.py", "line": 1, "severity": "low"},
        est_risk="low", status="proposed")])
    import glyph.improve.dispatch as d
    monkeypatch.setattr(d, "project_dir", lambda pid: str(pdir))

    engine = _Engine()
    # asyncio.timeout(), NOT wait_for(): wait_for runs the coroutine in a NEW task, which would make
    # the re-acquire look like a different task and quietly stop testing reentrancy at all. The real
    # path is one unbroken chain of awaits inside the worker task, so the guard must stay in-task too.
    async with engine.repo_locks.for_root(str(root)):   # the queue worker, for the run
        async with asyncio.timeout(5):
            res = await dispatch_fix_run(_DB(str(root)), engine, "p1", "p1", run_command=_git())
    assert res["ok"] is True
    assert engine.enqueued                     # the retry actually got queued
