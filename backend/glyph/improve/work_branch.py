"""The project's working line — which branch autopilot works on.

By default a shift works on whatever branch each repository is on and, in ship mode, merges every
passed fix into that repository's default branch one PR at a time. That leaves the user no place to
test the accumulated work before it reaches production. Nominating a line — `beta` — changes only
where the work lands: each fix is still cut on its own `improve/fix-*` branch, still gated locally,
still opened as its own reviewable PR. The PR simply targets the line, and the fix is cut FROM the
line so the gate runs against the code the fix will actually live in.

The line is one name across a project that may be several repositories, so this module answers the
two questions the UI has to ask per repository: is the branch there, and how far has it run ahead of
the default branch. The second matters more than it looks — a release line nobody merges back is the
failure this feature invites, and it is invisible unless something counts it.

Creating the line is never implicit. A release branch is a decision about how a repository ships,
and inventing one in a repository that has no such concept is not Glyph's call to make.
"""
from __future__ import annotations

from typing import Awaitable, Callable

_RC = Callable[[list[str], str], Awaitable[str]]


async def _git(run_command: _RC, argv: list[str], root: str) -> str:
    try:
        return (await run_command(["git", *argv], root) or "").strip()
    except Exception:
        return ""


async def default_branch(run_command: _RC, root: str) -> str:
    """The repository's default branch, from origin's HEAD. Falls back to the local HEAD's branch."""
    ref = await _git(run_command, ["symbolic-ref", "refs/remotes/origin/HEAD"], root)
    if ref:
        return ref.rsplit("/", 1)[-1]
    return await _git(run_command, ["rev-parse", "--abbrev-ref", "HEAD"], root)


async def branch_exists(run_command: _RC, root: str, branch: str) -> bool:
    return bool(await _git(run_command, ["rev-parse", "--verify", "--quiet", branch], root))


async def line_on_remote(run_command: _RC, root: str, line: str) -> bool:
    """Is the line on origin?

    The remote-tracking ref answers this for free, so it is asked first — but its absence proves
    nothing here. Glyph pushes over an HTTPS URL rather than the named remote, on purpose, so that a
    user's own SSH `origin` is left alone (github/manager.py `_push_target`), and git writes a
    tracking ref only when you push to a REMOTE. Reading the ref alone therefore called four
    repositories "not on GitHub" while their branches sat there with matching shas, behind a button
    that could not change the answer. So when the ref is missing, ask the remote — one network call,
    only in the case where the cheap answer would have been wrong.
    """
    if await branch_exists(run_command, root, f"origin/{line}"):
        return True
    return bool(await _git(run_command, ["ls-remote", "--heads", "origin", line], root))


async def work_branch_status(parts: list[tuple[str, str]], line: str, *, run_command: _RC) -> list[dict]:
    """`[{part, root, exists, on_remote, ahead, default_branch}]` — one row per repository.

    `ahead` is how many commits the line carries that the default branch does not: the size of what
    is waiting to be tested and merged. Zero on a repository that has no line yet, because there is
    nothing to count, not because it is up to date.

    `on_remote` matters as much as `exists`. A line that lives only in the clone is useless — the
    PR targets a base GitHub has never heard of, and `gh` answers "Base ref must be a branch",
    which says nothing about what to do."""
    if not line:
        return []
    rows = []
    for name, root in parts:
        if not root:
            continue
        base = await default_branch(run_command, root)
        exists = await branch_exists(run_command, root, line)
        on_remote = await line_on_remote(run_command, root, line)
        # Count what the REMOTE line carries. The local refs drift: the checkout returns to whatever
        # branch each fix recorded as its origin, so a local `beta` can sit at the sha it was created
        # with while the real one has collected merged PRs — and the counter would read 0 with work
        # waiting, which is exactly the blindness it exists to prevent. Ship's `sync` fetches after
        # every merge, so the tracking refs are current without a network call of our own; the local
        # pair is the fallback for a repository that has no remote line yet.
        ahead = 0
        if exists and base:
            pair = f"{base}..{line}"
            if on_remote and await branch_exists(run_command, root, f"origin/{base}"):
                pair = f"origin/{base}..origin/{line}"
            raw = await _git(run_command, ["rev-list", "--count", pair], root)
            ahead = int(raw) if raw.isdigit() else 0
        rows.append({"part": name, "root": root, "exists": exists, "on_remote": on_remote,
                     "ahead": ahead, "default_branch": base})
    return rows


async def create_work_branch(root: str, line: str, *, run_command: _RC) -> dict:
    """Create the line in ONE repository, off its default branch. Idempotent: an existing branch is
    left exactly as it is (it may already carry work) and reported as `created: False`."""
    if not line:
        return {"ok": False, "created": False, "error": "no branch name given"}
    if await branch_exists(run_command, root, line):
        return {"ok": True, "created": False}
    base = await default_branch(run_command, root)
    if not base:
        return {"ok": False, "created": False,
                "error": "could not work out this repository's default branch to create it from"}
    await run_command(["git", "branch", line, f"origin/{base}"], root)
    if not await branch_exists(run_command, root, line):
        # Falling back to the local base covers a clone with no origin/<base> ref yet.
        await run_command(["git", "branch", line, base], root)
    if not await branch_exists(run_command, root, line):
        return {"ok": False, "created": False, "error": f"could not create '{line}'"}
    return {"ok": True, "created": True}
