"""Dispatch a repo-scoped agent run to work on a GitHub issue.

Used by the issue-action REST endpoints (a person clicks Triage/Comment/Fix). The autonomous
poller that also dispatched here (action="watch") is gone; the issue desk (github/desk.py) runs its
own read-only investigations. Outward actions in the resulting run are gated by
the repo's ``autonomy_level`` — the engine wires that gate onto every run.
"""
from __future__ import annotations

import uuid

from glyph import config

_ICONS = {"triage": "🔎", "comment": "💬", "fix": "🔧", "watch": "👀"}


def issue_directive(slug: str, number: int, action: str, local_path: str | None) -> str:
    where = f" in the repo at your working directory ({local_path})" if local_path else ""
    base = (f"GitHub issue #{number} in {slug}{where}. Use the `github` tool: read_issue to read "
            f"issue #{number} (with its comments) first.")
    if action == "triage":
        return base + (" Assess it and post a triage comment (summary, likely cause, suggested "
                       "labels/priority, and ask for a repro if missing) via comment_issue. "
                       "Do NOT change code.")
    if action == "comment":
        return base + " Post a helpful, specific comment via comment_issue. Do NOT change code."
    if action == "fix":
        return base + (f" Implement a fix on a task branch, verify it (run the tests/build), open a "
                       f"PR that references #{number} via open_pr, then comment_issue linking the PR.")
    # watch (autonomous): let the agent choose; outward actions follow the repo's autonomy level.
    return base + (" Handle it appropriately: always post a triage comment; if it is a clear, "
                   "self-contained bug you can fix, also implement the fix and open a PR referencing "
                   f"#{number}. Outward actions follow this repo's autonomy level.")


def pr_directive(slug: str, number: int, action: str, local_path: str | None) -> str:
    where = f" in the repo at your working directory ({local_path})" if local_path else ""
    base = (f"GitHub pull request #{number} in {slug}{where}. Use the `github` tool: read_pr to "
            f"read PR #{number} (title, body, comments, and the diff) first.")
    if action == "comment":
        return base + " Post a helpful, specific comment via comment_pr."
    # review
    return base + (" Review the diff carefully and submit a review via review_pr with event "
                   "approve | request_changes | comment and a concise body explaining your verdict "
                   f"(concrete, line-level where useful). Reference #{number}.")


def review_directive(slug: str, local_path: str | None) -> str:
    where = f" at your working directory ({local_path})" if local_path else ""
    return (f"Proactively review the codebase for {slug}{where}. Work DIRECTLY — do NOT draft a "
            "multi-step plan; just start reading and reviewing. First list_issues to see what's "
            "already filed. Then read the code (files/code_search) and look for real bugs, "
            "correctness risks, security issues, and clear improvements. The moment you CONFIRM a "
            "SIGNIFICANT, specific finding, open its GitHub issue right away via create_issue (clear "
            "title, the problem, where it is, a suggested fix) — one issue per finding, as you go, "
            "not batched at the end. Skip trivial nits and duplicates of existing issues. When you've "
            "reviewed the main areas, give a short summary of the issues you opened.")


async def ensure_repo_project(db, repo: dict) -> str:
    """Give a repo its own project (named after the repo) so it shows up in the project list and its
    Improve/Atlas tabs point at the clone. Idempotent — safe to call on repo-add AND on every run. Always
    (re)points root_dir at the clone (create_project is INSERT-OR-IGNORE, so a pre-existing project row
    from an earlier add wouldn't otherwise get its root_dir set)."""
    slug = repo["slug"]
    project_id = repo.get("project_id") or f"github__{slug}"
    # A repo that is one PART of a multi-repo project is not a project of its own. This function
    # assumes one repo per project and always (re)points root_dir at the clone — attached to a
    # shared project that makes it a rewriter, where whichever part was touched last becomes the
    # whole project's root. Observed on a four-repo solution: the Atlas built over the marketing
    # site while the default part was the API. Such a project already knows its root — it mirrors
    # its default part — so there is nothing to create and nothing to repoint.
    if await db.list_parts(project_id):
        return project_id
    await db.create_project(project_id, slug.replace("__", "/"), root_dir=repo.get("local_path") or "")
    if repo.get("local_path"):
        await db.set_project_root_dir(project_id, repo["local_path"])   # so Improve/Atlas find the clone
    if not repo.get("project_id"):
        await db.set_github_repo_project(slug, project_id)              # so future runs reuse it
    return project_id


async def _start_github_run(db, engine, repo: dict, title: str, directive: str,
                            issue: int | None = None, action: str | None = None) -> str:
    project_id = await ensure_repo_project(db, repo)
    session_id = uuid.uuid4().hex
    await db.create_session(session_id, project_id, title, kind="github")
    if issue is not None:  # link the run to its issue so the board can show its state
        await db.set_session_github(session_id, issue=issue, action=action)
    if repo.get("local_path"):
        await db.set_session_working_dir(session_id, repo["local_path"])
    # 'auto' means fully autonomous: bypass approval for outward GitHub actions AND risky shell/files
    # (mark the session auto-approved). 'propose'/'manual' keep asking.
    if repo.get("autonomy_level") == "auto":
        await engine.set_auto_approve(session_id, True)
    await engine.enqueue(session_id, project_id, directive)
    return session_id


async def dispatch_issue_run(db, engine, slug: str, number: int, action: str) -> str | None:
    """Create a kind=github session in the repo's project pointed at the clone, enqueue the
    issue directive, and return the session id (or None if the repo isn't registered)."""
    repo = await db.get_github_repo(slug)
    if not repo:
        return None
    title = f"{_ICONS.get(action, '#')} #{number} {action} · {slug}"
    return await _start_github_run(db, engine, repo, title,
                                   issue_directive(slug, number, action, repo.get("local_path")),
                                   issue=number, action=action)


async def dispatch_pr_run(db, engine, slug: str, number: int, action: str) -> str | None:
    """Dispatch a run to review/comment a pull request."""
    repo = await db.get_github_repo(slug)
    if not repo:
        return None
    title = f"🔬 PR #{number} {action} · {slug}"
    return await _start_github_run(db, engine, repo, title,
                                   pr_directive(slug, number, action, repo.get("local_path")))


async def dispatch_review_run(db, engine, slug: str) -> str | None:
    """Dispatch a repo-level proactive codebase review (opens issues for findings)."""
    repo = await db.get_github_repo(slug)
    if not repo:
        return None
    return await _start_github_run(db, engine, repo, f"🔍 review · {slug}",
                                   review_directive(slug, repo.get("local_path")))
