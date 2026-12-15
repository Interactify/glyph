"""Factory for the per-run GitHub push/PR approval gate. Pure: no engine state,
so it can be unit-tested with a stub approvals + emit."""
from __future__ import annotations

import os
import uuid

import glyph.agent.events as ev


#: Writes that END something on GitHub — heavier than a comment or a push. In a run nobody is watching
#: they keep the person's existing yes (the repository's ship switch) and get no new implicit one.
CLOSING_ACTIONS = frozenset({"merge_pr", "close_issue"})


async def ship_switch_on(db, repo: dict | None) -> bool:
    """The yes the person already gave autopilot to merge on its own: the project's delivery is
    'ship' AND this repository is at 'auto' (glyph.improve.ship.may_ship) — both, as for autopilot."""
    from glyph.improve.ship import may_ship
    if not repo or not may_ship(repo)[0] or not repo.get("project_id"):
        return False
    try:
        row = await db.get_autopilot(repo["project_id"])
    except (AttributeError, TypeError):
        return False
    return (row or {}).get("delivery") == "ship"


def make_github_approver(*, db, approvals, emit, is_auto_approved, unattended=None,
                         is_unattended=None):
    """`unattended(gate, what) -> bool | None` answers for a run nobody is watching, or None when
    a human is there to ask. Optional so existing callers (and tests) keep the old behaviour.
    `is_unattended() -> bool` says whether nobody is watching, so a CLOSING write can be held to
    the ship switch before the 'auto' dial or approve-all answer for it."""
    async def github_approver(slug: str, action: str, detail: str) -> bool:
        repo = await db.get_github_repo(slug)
        if action in CLOSING_ACTIONS and is_unattended is not None and is_unattended():
            if await ship_switch_on(db, repo):
                return True
            if unattended is not None:
                return bool(unattended("github_closing", f"{action} on {slug} ({detail})"))
            return False
        # autonomy_level is the per-repo dial for ALL outward actions (push/PR + issue writes).
        level = (repo or {}).get("autonomy_level") or "propose"
        if level == "auto":
            return True
        if is_auto_approved():
            return True
        if unattended is not None:
            answer = unattended("github", f"{action} on {slug} ({detail})")
            if answer is not None:
                return bool(answer)
        if approvals is None:
            return False
        aid = uuid.uuid4().hex
        emit(ev.ApprovalRequested(id=aid, command=f"GitHub {action}: {slug} ({detail})"))
        return bool(await approvals.request(aid))
    return github_approver


def push_refusal(around: dict) -> str:
    """What a push that would merge around an open PR is told — the tool's push and the shell's."""
    return (f"refused: this push would put PR #{around['number']}'s head ('{around['head']}') on "
            f"'{around['base']}' while the PR is still open — that merges around the PR. Merge the "
            f"PR with the github tool's merge_pr (number={around['number']}) instead.")


def make_push_guard(manager_getter):
    """`async (cwd, refspec) -> refusal | None` for a shell `git push`: the same around-the-PR check
    the github tool's push runs (RepoManager.pr_merged_around), for the registered repository that
    CONTAINS `cwd`. A directory in no registered repository, or a manager that cannot be had, lets
    the push through — the check is about GitHub PRs Glyph can see, and ordinary pushes keep working.
    `refspec` None is the current branch; `--all` checks every local branch."""
    async def guard(cwd: str, spec: str | None) -> str | None:
        try:
            mgr = manager_getter()
        except Exception:                                    # noqa: BLE001 — no GitHub, no check
            return None
        if mgr is None:
            return None
        here = os.path.realpath(cwd or ".")
        best, best_len = None, -1
        for row in await mgr.db.list_github_repos():
            lp = str(row.get("local_path") or "")
            if not lp:
                continue
            root = os.path.realpath(lp)
            try:
                if os.path.commonpath([here, root]) != root:
                    continue
            except ValueError:
                continue
            if len(root) > best_len:
                best, best_len = row, len(root)
        if best is None:
            return None
        specs: list[str | None] = [spec]
        if spec == "--all":
            git = getattr(mgr, "_git", None)
            if git is None:
                return None
            rc, out, _e = await git(best["local_path"], "for-each-ref", "--format=%(refname:short)",
                                    "refs/heads")
            specs = [b.strip() for b in (out or "").splitlines() if b.strip()] if rc == 0 else []
        for s in specs:
            around = await mgr.pr_merged_around(best["slug"], s)
            if around:
                return push_refusal(around)
        return None
    return guard
