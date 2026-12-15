"""Migrations are an append-only ledger, and rewriting one is a lie no other gate can catch.

A fix that "adds foreign keys" by editing the 2019 migration that created the table passes every
check we have: the suite runs `migrate` against a fresh database, so the constraint IS there, the
tests go green, and the diff is scoped to the reviewed area. Meanwhile every database that already
applied that file — production first among them — has the row in its `migrations` table and will
never run it again. The change lands nowhere real. The gate certified a no-op.

That failure is invisible to a test suite by construction: the suite's database is always fresh, and
the production database is the one thing it cannot see. So it has to be caught on the SHAPE of the
diff instead, which is what this module does — purely, from `git diff --name-status`, with no
knowledge of any particular framework beyond where each one keeps its ledger.

Nothing here judges whether a schema change is a good idea. It judges only whether the change can
reach a database that has already been migrated."""
from __future__ import annotations

from typing import Awaitable, Callable

#: Where the tools in wide use keep their ledger. Laravel `database/migrations/`, Django
#: `<app>/migrations/`, Rails `db/migrate/`, Knex/TypeORM/Prisma `migrations/`, EF Core `Migrations/`
#: — all of them put the files under a directory with one of these two names, which is why matching
#: the DIRECTORY beats trying to recognise a dozen file-naming conventions.
_LEDGER_DIRS = {"migrations", "migrate"}

#: Alembic is the exception: its directory is `versions/`, which is far too common a word to match on
#: its own, so it is recognised by the pair instead.
_ALEMBIC_PAIR = ("alembic", "versions")

#: Files that live inside a ledger directory without being migrations. Editing them is ordinary work.
_NOT_MIGRATIONS = {"__init__.py", ".gitkeep", ".gitignore", "README.md"}

#: EF Core REGENERATES this snapshot every time a migration is added — it is the tool's output, not
#: history, and flagging it would reject the correct fix along with the wrong one.
_REGENERATED = ("ModelSnapshot.cs",)

#: Someone else's migrations, vendored into this tree. Not ours to protect, and not ours to run.
_VENDORED = {"node_modules", "vendor", "venv", ".venv", "site-packages", "bower_components"}

#: git statuses that erase a file as it stands. `A` (added) is the whole point of a correct fix, and
#: `C` (copied) leaves its source untouched — neither belongs here.
_REWRITING = {"M", "D", "R", "T"}


def is_migration(path: str) -> bool:
    """Is `path` a migration file that some database may already have applied?"""
    p = (path or "").strip().replace("\\", "/").strip("/")
    if not p:
        return False
    parts = [seg for seg in p.split("/") if seg and seg != "."]
    if len(parts) < 2:                                   # a bare filename has no ledger directory
        return False
    name, dirs = parts[-1], [seg.lower() for seg in parts[:-1]]
    if any(seg in _VENDORED for seg in dirs):
        return False
    if name in _NOT_MIGRATIONS or name.endswith(_REGENERATED):
        return False
    if any(seg in _LEDGER_DIRS for seg in dirs):
        return True
    return any(pair == _ALEMBIC_PAIR for pair in zip(dirs, dirs[1:]))


def rewritten_migrations(name_status: str) -> list[str]:
    """The already-committed migrations this diff rewrites, from `git diff --name-status` output.

    Tolerant by design: anything that isn't a `STATUS<TAB>PATH` row is ignored, so being handed
    `--stat` text or a stray header produces no findings rather than nonsense ones. For a rename the
    OLD path is the one reported — that is the file being erased."""
    out: list[str] = []
    for line in (name_status or "").splitlines():
        fields = line.split("\t")
        if len(fields) < 2:
            continue
        status = fields[0].strip()[:1].upper()
        if status not in _REWRITING:
            continue
        src = fields[1].strip()
        if src and is_migration(src) and src not in out:
            out.append(src)
    return out


def guard_message(paths: list[str]) -> str:
    """What the fix session is told when it rewrote history — written to be actionable on a retry,
    since reverting the edits and writing a forward migration is a repair it can actually make."""
    listed = "\n".join(f"  - {p}" for p in paths)
    return (
        "This change rewrites migrations that are already part of the repository's history:\n"
        f"{listed}\n\n"
        "A migration that has run is a historical record, not a source file. Every database that "
        "already applied it — production first among them — has it recorded in the migrations table "
        "and will never run the file again. Editing it changes only databases built from scratch, "
        "which means the test suite goes green and the running system is untouched. That is why this "
        "is rejected even though every other check passed.\n\n"
        "Revert those files to their committed state, and express the change as a NEW migration that "
        "alters the existing schema forward, with a `down()` that reverses it.\n\n"
        "Before you write it, check the change against data that already exists. A constraint can be "
        "refused by rows that violate it today, a NOT NULL column needs a backfill, a rename breaks "
        "every reader of the old name until it is deployed. If the new state cannot be reached from "
        "the live data by the migration alone, say so plainly and stop — that is a decision about "
        "someone's production database, and it belongs to a human."
    )


async def rewritten_since(working_dir: str, base_ref: str,
                          run_command: Callable[[list[str], str], Awaitable[str]]) -> list[str]:
    """The migrations this working tree rewrites relative to `base_ref`. Best-effort: a git failure
    yields no findings, so the guard can never turn a broken checkout into a rejected fix."""
    try:
        out = await run_command(["git", "diff", "--name-status", base_ref, "--"], working_dir)
    except Exception:
        return []
    return rewritten_migrations(out or "")
