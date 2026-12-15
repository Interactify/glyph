"""Did a fix touch a repository it was not about?

Scoping a fix run to its proposal's part (see `engine._proposal_part`) tells the agent where it
belongs and stops `files` and the shell approver from treating a sibling as in-bounds. It is the
right first move and it is not a guarantee: a shell can name any absolute path, and no amount of
parsing shell text reliably says what a command will write. That is the same reason an allowlist of
"safe" commands goes stale — you cannot decide effects by reading the instruction.

So this is the other half, and it is the half that actually holds: measure the siblings before the
run and again after, and refuse to deliver a fix that changed one. Prevention where prevention is
possible, detection where it is not, and never a claim of safety that rests on the model behaving.

What happened without it: a fix for `acme-api`'s `@nivo/legends` advisory branched, ran npm
and committed three times inside `acme.example` — deleting 549 lines from a lock file in a
repository nobody had asked it to touch. Two earlier fixes had already been merged into that
repository's `main` the same way. The gate looked only at the session's working directory, saw
exactly what it expected, and passed.

The fingerprint is deliberately coarse — HEAD plus the porcelain status. It answers "is this
repository as we left it?", which is the whole question, and costs two git calls per sibling.
"""
from __future__ import annotations

from typing import Awaitable, Callable

_RC = Callable[[list[str], str], Awaitable[str]]


async def snapshot(roots: dict[str, str], *, run_command: _RC) -> dict[str, str]:
    """`{part_name: fingerprint}` for each repository, so a later call can tell what moved.

    A root that cannot be read gets `""` — unknown, never "unchanged". `changed_since` treats a
    missing or unreadable side as "cannot tell" and reports nothing, because a fix must not be
    rejected on the strength of a git call that failed."""
    out: dict[str, str] = {}
    for name, root in (roots or {}).items():
        out[name] = await fingerprint(root, run_command=run_command)
    return out


async def fingerprint(root: str, *, run_command: _RC) -> str:
    """What commit this repository is on, plus whatever is uncommitted in it."""
    if not root:
        return ""
    try:
        head = (await run_command(["git", "rev-parse", "HEAD"], root)).strip()
        status = (await run_command(["git", "status", "--porcelain", "-uall"], root)).strip()
    except Exception:
        return ""
    if not head:
        return ""
    return f"{head}\n{status}"


async def changed_since(before: dict[str, str], roots: dict[str, str], *,
                        run_command: _RC, skip: str = "") -> list[str]:
    """The part names whose repository is no longer as `before` recorded it.

    `skip` is the part the fix was FOR — that one is meant to have changed. An entry that was
    unreadable before or is unreadable now is left out: "cannot tell" must not read as "changed",
    or a transient git failure would reject good work."""
    moved: list[str] = []
    for name, root in (roots or {}).items():
        if name == skip:
            continue
        was = (before or {}).get(name) or ""
        if not was:
            continue                      # never measured → nothing to compare against
        now = await fingerprint(root, run_command=run_command)
        if now and now != was:
            moved.append(name)
    return moved
