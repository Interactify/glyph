"""A task-reentrant async lock, and one per repository.

`asyncio.Lock` is not reentrant: the task that holds it waits forever if it acquires it again. That
is the wrong semantics for a lock whose job is *mutual exclusion between concurrent runs*, because
the engine holds a repository's lock for the WHOLE of a run and code inside a run legitimately re-enters it
(improve's self-repair re-dispatch is the live case). With a plain lock that second acquire hangs the
session in "running" forever — and since the queue worker never returns, the whole queue behind it.

Re-entering from the SAME task is safe by construction: it is the same serial context that already
owns the resource, so nothing else can be interleaved with it. Other tasks are excluded exactly as
before, and only the outermost exit releases.
"""
from __future__ import annotations

import asyncio
import contextlib
import os


class TaskReentrantLock:
    """Mutual exclusion between tasks; free re-entry within one task."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._owner: asyncio.Task | None = None
        self._depth = 0

    async def acquire(self) -> bool:
        task = asyncio.current_task()
        if self._depth and self._owner is task:
            self._depth += 1
            return True
        await self._lock.acquire()
        self._owner = task
        self._depth = 1
        return True

    async def try_acquire(self, wait: float = 0.05) -> bool:
        """Acquire only if the lock is free (or already this task's) — never queue behind a holder.
        For an action a person clicked: waiting for a whole run to end, then acting unseen, is
        worse than saying "busy" now. `wait` only covers the hand-over when it is just released."""
        task = asyncio.current_task()
        if self._depth and self._owner is task:
            self._depth += 1
            return True
        if self._lock.locked():
            return False
        try:
            async with asyncio.timeout(wait):  # not wait_for: on 3.11 it can drop a cancel (gh-86296)
                await self._lock.acquire()
        except TimeoutError:
            return False
        self._owner = task
        self._depth = 1
        return True

    def release(self) -> None:
        if not self._depth or self._owner is not asyncio.current_task():
            raise RuntimeError("release() called by a task that does not hold the lock")
        self._depth -= 1
        if not self._depth:
            self._owner = None
            self._lock.release()

    def locked(self) -> bool:
        return self._lock.locked()

    def held_by(self, task: asyncio.Task | None) -> bool:
        """Whether `task` holds this lock right now."""
        return bool(self._depth) and task is not None and self._owner is task

    async def __aenter__(self) -> "TaskReentrantLock":
        await self.acquire()
        return self

    async def __aexit__(self, *exc) -> None:
        self.release()


def _folds_case(path: str) -> bool:
    """Whether the filesystem `path` lives on folds case (the macOS and Windows defaults): does the
    same path in swapped case name the same file? A read-only probe, as C2's worktrees do for a
    repository's `.git`. A path with no letters, or one that does not exist, says no."""
    swapped = path.swapcase()
    if swapped == path:
        return False
    try:
        return os.path.samefile(path, swapped)
    except OSError:
        return False


def repo_key(root: str) -> str:
    """The key a repository's lock is held under: the real path of the working tree that contains
    `root` — the nearest folder, from `root` upward, with a `.git` entry (a folder for a checkout, a
    file for a linked worktree or a submodule) — or `root`'s own real path when none has one.

    By the working tree rather than by the path as given, because the same repository is named
    several ways: through a symlink, and by a subfolder (a session whose working directory is the
    Godot project one folder down, `game/`, works in the same repository as the part rooted above
    it). Two keys for one repository would be two locks, and two writers in one checkout.

    No git process: this is asked on every route and at the start of every run. An empty root is
    the key "" — never `realpath("")`, which is the process's own folder (the Glyph checkout).

    Case-folded where the filesystem folds case: `realpath` keeps the case it is given, while git
    (which names a worktree's and a conflict card's repository) answers with the disk's — so a
    `root_dir` typed `…/Web/app` and git's `…/web/app` are one checkout there, and must be one key."""
    if not root:
        return ""
    real = os.path.realpath(root)
    probe = real
    while True:
        if os.path.lexists(os.path.join(probe, ".git")):
            return probe.casefold() if _folds_case(probe) else probe
        parent = os.path.dirname(probe)
        if parent == probe:
            return real.casefold() if _folds_case(real) else real
        probe = parent


class RepoLocks:
    """One `TaskReentrantLock` per repository, made on first use.

    Git work is excluded per REPOSITORY, not engine-wide: a run in one project and a route acting on
    another project's repository have nothing to exclude each other from. Two projects that share a
    repository still share its lock, because the key is the repository (`repo_key`)."""

    def __init__(self) -> None:
        self._locks: dict[str, TaskReentrantLock] = {}

    def for_root(self, root: str) -> TaskReentrantLock:
        return self._lock(repo_key(root))

    def _lock(self, key: str) -> TaskReentrantLock:
        lock = self._locks.get(key)
        if lock is None:
            lock = self._locks[key] = TaskReentrantLock()
        return lock

    def keys_for(self, roots) -> list[str]:
        """The distinct repositories `roots` name, in the order their locks are taken."""
        return sorted({repo_key(r) for r in roots if r})

    @contextlib.asynccontextmanager
    async def for_roots(self, roots):
        """Hold the lock of every repository `roots` name, for the length of the block.

        Taken in sorted key order and released in reverse. Every holder of more than one lock takes
        them in that one order, so two runs whose repositories overlap cannot each hold one lock the
        other waits for. A lock already held by this task is re-entered, as it always was."""
        held: list[TaskReentrantLock] = []
        try:
            for key in self.keys_for(roots):
                lock = self._lock(key)
                await lock.acquire()
                held.append(lock)
            yield held
        finally:
            for lock in reversed(held):
                lock.release()
