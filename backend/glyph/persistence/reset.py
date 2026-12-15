"""Forget everything Glyph LEARNED about one project, keeping the project itself.

`DELETE /api/github/repos/{slug}?purge=true` (`server.remove_github_repo`) has the right ORDER for
this — stop the live work, clear the rows, drop the in-memory feeds, then remove the directory — but
it must NOT be reused. `db.remove_github_repo` drops the repo link, and `Database.purge_repo_state`
ends by calling `Database.delete_project`, whose last statement is `DELETE FROM projects WHERE id = ?`.
The endpoint's closing `shutil.rmtree(project_dir(project_id), ignore_errors=True)` then takes
`docs/` with it. Those are
exactly the things a reset keeps, which is why the sequence is performed here instead of called there.

Kept: the `projects` row, the `github_repos` link, the `project_part` rows and `project_vars`.
Kept: `<project_dir>/docs/` — files the user uploaded when Glyph still had a Documents feature.
Nothing reads them any more, but they are the user's own data, not Glyph's learning.
Never touched: the user's own repositories. `docs/atlas/`, `docs/components/manifest.json`,
`<repo>/.glyph/`, and every `glyph/atlas`, `improve/autopilot`, `improve/fix-*` and `initiative/*`
branch are left exactly as they are. That is NOT a promise that a session's plans survive: a task
tree stored in Glyph's own project directory goes with the rest of this reset, because
`resolve_blueprint_base` (`knowledge/blueprint.py`) resolves an existing slug by wherever its
`blueprints/<slug>/` tree ALREADY lives, not by where the session's working directory points now —
so whether a given session's tree is here depends on where it was first written, not on where the
session points today. Every session's scope answers (`blueprint.py`) go regardless, for every
session. (This paragraph is copied verbatim in intent from `server.reset_project` and
`ResetProjectCard.tsx`; the working-dir rule it used to state has been disproven six times, so do
not re-derive an eighth phrasing here.)
"""
from __future__ import annotations

import os
import shutil


async def reset_project_state(db, project_id: str, project_dir: str) -> dict:
    """Clear the project's learned rows and its data directory. Returns a small summary.

    `project_dir` is passed in rather than computed: the only real definition is
    `server.project_dir`, already mirrored in `improve.dispatch.project_dir`,
    `improve.finalize.project_dir` and `improve.prepare.project_dir`, and the server's own tests
    monkeypatch `server.project_dir` — a fourth copy here would ignore that monkeypatch and delete
    real data under ~/.glyph in a test run.
    """
    await db.clear_project_learning(project_id)
    removed, failed = _clear_project_dir(project_dir)
    # `failed` is the positive half of the same promise: "not in removed" is silence, indistinguishable
    # from an entry the caller never asked to clear. A caller reporting {"ok": True} needs a list of
    # what did NOT go, not merely an absence — this is what lets it refuse to claim success instead.
    return {"removed": removed, "failed": failed}


def _clear_project_dir(project_dir: str) -> tuple[list[str], list[str]]:
    """Empty the project data dir ENTRY BY ENTRY, so `docs/` can be left standing.

    A plain `shutil.rmtree` of the whole directory is what the GitHub purge does in
    `server.remove_github_repo`, and it is precisely what a reset must not do: the files the user
    uploaded to the removed Documents feature live inside it. Every removal is best-effort — a reset
    that half-fails on one unreadable entry must still clear the rest rather than raise into the
    endpoint. Returns (removed, failed).
    """
    try:
        entries = sorted(os.listdir(project_dir))
    except OSError:                       # never created, or gone already — nothing to clear
        return [], []
    removed: list[str] = []
    failed: list[str] = []
    for name in entries:
        if name == "docs":          # the user's own uploads — never Glyph's to delete
            continue
        if name == "memory.off":    # the person's memory switch: a decision, not something learned
            continue
        path = os.path.join(project_dir, name)
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path, ignore_errors=True)
            # ignore_errors swallows a failure silently, so a leftover directory is the only
            # truthful signal that it did NOT go — a bare append here is what let a half-removed
            # entry get reported as removed.
            if os.path.exists(path):
                failed.append(name)
                continue
        else:
            try:
                os.remove(path)
            except OSError:
                failed.append(name)
                continue
        removed.append(name)
    return removed, failed
