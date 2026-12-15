"""Deliver work done in an ordinary chat session, not just an Improve-panel proposal.

The observable moment (do not replace this with a guess): a repository is on a branch that is
NOT its default and has commits AHEAD of it. That is unambiguously "there is work here to land" —
regardless of what the session's transcript says it was trying to do. `part_status` reads exactly
that off disk, per part of a multi-repo project, and never claims to know more than it read: a
part whose git state could not be determined (`examined=False`) must never look like a part that
was read and found clean (`examined=True, deliverable=False`) — that confusion is the whole reason
this module exists.

`deliver_part` does the outward half — push + open a PR — reusing `RepoManager.push`/`open_pr`
and the same "name the head branch explicitly" fix `open_fix_pr` (pr.py) already needed, for the
same reason: an adopted repo is pushed via a bare HTTPS URL for one invocation so the user's own
SSH remote is untouched, which leaves the branch with no tracking ref for `gh` to infer a head
from. Unlike a proposal's fix, a session's branch is already checked out and already the one the
user is looking at — there is no separate fix branch to switch to and back from."""
from __future__ import annotations

from glyph.improve.issues import GLYPH_LABEL, find_duplicate_issue, _short_title


async def _detect_default_branch(run_command, root: str) -> str | None:
    """Mirrors `RepoManager._detect_default_branch` (the origin/HEAD pointer, then a lone remote
    branch) but through the `run_command(argv, cwd) -> str` shape this module takes — for a part
    with no registered repo, and so no stored `default_branch`, to ask instead. Returns None on a
    genuinely ambiguous repo rather than guessing "main" about a directory nothing registered."""
    out = await run_command(["git", "symbolic-ref", "refs/remotes/origin/HEAD"], root)
    if out.strip():
        return out.strip().rsplit("/", 1)[-1]
    out = await run_command(["git", "branch", "-r", "--format=%(refname:short)"], root)
    names = [ln.strip() for ln in out.splitlines() if ln.strip() and "->" not in ln]
    heads = [n.split("/", 1)[1] for n in names if n.startswith("origin/") and "/" in n]
    if len(heads) == 1:
        return heads[0]
    return None


async def _ahead_count(run_command, root: str, default_branch: str) -> int | None:
    """Commits on HEAD not on `default_branch` — purely local (no fetch), trying the local branch
    ref first and the remote-tracking one when the repo has no local ref for it (a clone that only
    ever checked out its default branch via `origin/<name>`)."""
    for ref in (default_branch, f"origin/{default_branch}"):
        out = (await run_command(["git", "rev-list", "--count", f"{ref}..HEAD"], root)).strip()
        if out.isdigit():
            return int(out)
    return None


async def _commit_times(run_command, root: str, default_branch: str) -> list[int] | None:
    """When each commit on HEAD not on `default_branch` was committed (unix seconds), through the
    same two refs `_ahead_count` tries. Only asked once that count is above zero, so an empty
    answer means the ref was not there — never "no commits". None when neither ref answered.

    Compared here rather than with `git log --since`, which may stop walking at the first commit
    older than the date and so miss a newer one behind a skewed clock."""
    for ref in (default_branch, f"origin/{default_branch}"):
        out = (await run_command(["git", "log", "--format=%ct", f"{ref}..HEAD"], root)).split()
        if out and all(t.isdigit() for t in out):
            return [int(t) for t in out]
    return None


async def part_status(root: str, repo: dict | None, *, run_command, repo_manager=None,
                      work_branch: str = "", since: float | None = None) -> dict:
    """Git facts about one part of a project, plus (when `repo_manager` and a registered `repo`
    are given) whether a PR already exists for its branch.

    `examined` is the load-bearing field: False means we could not determine the state at all
    (never guessed at), distinct from a part that WAS read and simply has nothing to deliver.

    `work_branch` is the project's working line, and idling on it is NOT undelivered session work.
    "Not on the default branch and ahead of it" was a safe reading of disk while the only branch a
    repository idled on was its default; a project that nominates a line idles on it by design and
    the line carries commits main does not — that is the point of nominating one. Without this, every
    repository reported undelivered work forever, and the Deliver button on those cards offered a
    line→main PR titled after a chat session: a production release behind a button that means
    "share what we just did".

    `since` is when the asking session began (unix seconds). Being ahead of the default says there
    is work on the branch — not whose. A read-only review (2026-10-09) ended under "The fix is on
    beta" for a repository that idles on `beta`, ahead of `main` by commits made weeks before the
    session existed. With `since`, a branch none of whose commits were made after it is not this
    session's to deliver. None = no session asking (the explicit Deliver), as before."""
    def _not_examined(reason: str, *, branch=None, default_branch=None, ahead=None, dirty=None) -> dict:
        return {"examined": False, "branch": branch, "default_branch": default_branch,
                "ahead": ahead, "dirty": dirty, "has_repo": repo is not None,
                "deliverable": False, "reason": reason, "pr": None}

    branch = (await run_command(["git", "rev-parse", "--abbrev-ref", "HEAD"], root)).strip()
    if not branch or branch == "HEAD":
        return _not_examined("could not read git state for this repository")

    default_branch = (repo or {}).get("default_branch") or await _detect_default_branch(run_command, root)
    if not default_branch:
        return _not_examined("could not determine the default branch", branch=branch)

    idle_on = {default_branch, work_branch} - {""}
    ahead = 0 if branch in idle_on else await _ahead_count(run_command, root, default_branch)
    if ahead is None:
        return _not_examined("could not count commits ahead of the default branch",
                             branch=branch, default_branch=default_branch)

    made_since = True
    if since is not None and branch not in idle_on and ahead:
        times = await _commit_times(run_command, root, default_branch)
        if times is None:
            return _not_examined("could not read when this branch's commits were made",
                                 branch=branch, default_branch=default_branch, ahead=ahead)
        made_since = any(t >= since for t in times)

    dirty = bool((await run_command(["git", "status", "--porcelain"], root)).strip())

    has_repo = repo is not None
    if branch in idle_on:
        where = ("the default branch" if branch == default_branch else "this project's working line")
        reason = f"on {where} (`{branch}`) — nothing to deliver"
        deliverable = False
    elif ahead == 0:
        reason = f"no commits ahead of `{default_branch}` — nothing to deliver"
        deliverable = False
    elif not made_since:
        reason = (f"no commit on `{branch}` since this session started — what it holds ahead "
                  f"of `{default_branch}` is not this session's to deliver")
        deliverable = False
    elif not has_repo:
        reason = "no GitHub repository is registered for this directory — nothing to push to"
        deliverable = False
    else:
        reason, deliverable = None, True

    pr = None
    if repo_manager is not None and has_repo and branch not in idle_on:
        res = await repo_manager.find_pr_for_branch(repo["slug"], branch)
        if res.get("ok"):
            pulls = res.get("pulls") or []
            pr = {"exists": bool(pulls), "url": pulls[0].get("url") if pulls else None,
                  "number": pulls[0].get("number") if pulls else None}
        # else: couldn't check (e.g. no `gh`) — leave pr as None rather than claim it doesn't exist

    return {"examined": True, "branch": branch, "default_branch": default_branch, "ahead": ahead,
            "dirty": dirty, "has_repo": has_repo, "deliverable": deliverable, "reason": reason,
            "pr": pr}


def _issue_number_from_url(url: str) -> int | None:
    try:
        return int((url or "").rstrip("/").rsplit("/", 1)[-1])
    except (ValueError, AttributeError):
        return None


async def deliver_part(repo_manager, repo: dict, branch: str, default_branch: str,
                       session_title: str, session_id: str, *, open_issue: bool = False) -> dict:
    """Push `branch` and open a PR for it. The caller has already refused a dirty tree, a branch
    that is the default, and zero commits ahead — this only does the outward part.

    `open_issue` is opt-in and OFF by default: a session carries no category the way a proposal
    does, so there is no signal here to tell a security-shaped change apart from an ordinary one —
    exactly the case `_NEVER_PUBLIC` (server.py) exists to protect, and filing automatically would
    be the wrong default for it. When asked, the issue is filed BEFORE the PR (deduped against
    open issues, same as `file_proposal_as_issue`) so the PR body can say `Closes #N`; a failure to
    file it is reported but never blocks the push/PR that follows."""
    slug = repo["slug"]
    title = _short_title(f"Deliver: {session_title}" if session_title else "Deliver session work", 120)
    issue_number, issue_url, issue_error = None, None, None
    if open_issue:
        try:
            listing = await repo_manager.list_issues(slug, "open")
            dup = find_duplicate_issue(title, listing.get("issues", []) if listing.get("ok") else [])
        except Exception:
            dup = None
        if dup:
            issue_number = dup.get("number")
            issue_url = dup.get("url") or f"{repo.get('url', '').rstrip('/')}/issues/{issue_number}"
        else:
            body = (f"Glyph is delivering work from a chat session.\n\n"
                    f"Session: {session_title or '(untitled)'} (`{session_id}`)\n"
                    f"Branch: `{branch}`")
            try:
                await repo_manager.ensure_label(slug, GLYPH_LABEL)
            except Exception:
                pass
            res = await repo_manager.create_issue(slug, title, body, labels=[GLYPH_LABEL])
            if res.get("ok"):
                issue_url = res.get("issue_url")
                issue_number = _issue_number_from_url(issue_url)
            else:
                issue_error = res.get("error", "could not create the issue")

    pushed = await repo_manager.push(slug, branch)
    if not pushed.get("ok"):
        return {"ok": False, "error": pushed.get("error", "push failed"),
                "issue_url": issue_url, "issue_number": issue_number, "issue_error": issue_error}

    body = (f"Work from a Glyph chat session, pushed to `{branch}`.\n\n"
           f"Session: {session_title or '(untitled)'} (`{session_id}`)")
    if issue_number:
        body += f"\n\nCloses #{issue_number}"
    labels = [GLYPH_LABEL]
    try:
        await repo_manager.ensure_label(slug, GLYPH_LABEL)
    except Exception:
        labels = []
    # Name the head branch explicitly — `gh pr create` otherwise infers it from the current
    # branch's upstream, and the push above may have named the HTTPS URL for one invocation on an
    # adopted repo, leaving no tracking ref to infer from. See pr.py's `open_fix_pr` for the same fix.
    pr = await repo_manager.open_pr(slug, title, body, base=default_branch, head=branch, labels=labels)
    if not pr.get("ok"):
        return {"ok": False, "error": f"branch pushed but PR failed: {pr.get('error', 'unknown')}",
                "issue_url": issue_url, "issue_number": issue_number, "issue_error": issue_error}
    if issue_number and pr.get("pr_url"):
        try:
            await repo_manager.comment_issue(slug, issue_number, f"Opened a PR for this: {pr['pr_url']}")
        except Exception:
            pass
    return {"ok": True, "pr_url": pr.get("pr_url"), "issue_url": issue_url,
            "issue_number": issue_number, "issue_error": issue_error}


# ---- merging a branch into the default branch, from the Changes tab -----------------------------
#
# The conversation used to carry a "The fix is on <branch>" card with a Deliver button (push + open a
# PR). Nobody reading it knew what it would do, and its attribution — "the most recently updated
# session in that repository" — put it in a brand-new empty session. It now lives in the Changes
# tab, per repository, asked as the question the person actually has: merge this into main?
#
# Two routes, and the button names which:
# - GitHub (Glyph manages the repository): push → open (or reuse) a PR into the default branch →
#   merge it. Held to the repository's autonomy dial, like every other outward write.
# - local: `git fetch . <branch>:<default>` — moves only the default branch's REF, and only as a
#   fast-forward. The checkout is never touched and nothing that can conflict is ever run in it.


async def _quiet(run_command, argv: list[str], root: str) -> str:
    """stdout, stripped, or "" — a status read on every poll must never raise."""
    try:
        return (await run_command(argv, root)).strip()
    except Exception:
        return ""


async def _local_default_branch(run_command, root: str) -> str | None:
    """A repository with no remote has no origin/HEAD to ask. When exactly one of `main` and
    `master` exists locally, that is the default; anything else is ambiguous and gets no offer."""
    have = [b for b in ("main", "master")
            if await _quiet(run_command, ["git", "rev-parse", "--verify", "--quiet",
                                          f"refs/heads/{b}"], root)]
    return have[0] if len(have) == 1 else None


def may_merge_on_github(repo: dict) -> tuple[bool, str]:
    """Whether a person's press may push and merge on this repository. `manual` is the one level
    at which Glyph does not write to GitHub at all; `propose` asks first, and the confirm dialog in
    front of this button is that ask; `auto` acts."""
    level = (repo.get("autonomy_level") or "propose").strip()
    if level == "manual":
        return False, (f"{repo.get('slug', 'this repository')} is set to Manual, so Glyph does not "
                       f"write to it on GitHub — merge it there yourself, or set it to Propose "
                       f"under Repos")
    return True, ""


def _moved_on(branch: str, default: str) -> str:
    return (f"{default} has moved on since {branch} branched off — the two must be combined first; "
            f"ask Glyph in a conversation to merge them.")


async def _checked_out_elsewhere(run_command, root: str, branch: str) -> str:
    """The worktree path where `branch` is checked out, or "" — git refuses to move such a ref."""
    out = await _quiet(run_command, ["git", "worktree", "list", "--porcelain"], root)
    path = ""
    for line in out.splitlines():
        if line.startswith("worktree "):
            path = line[len("worktree "):]
        elif line.strip() == f"branch refs/heads/{branch}":
            return path
    return ""


async def _local_refusal(run_command, root: str, branch: str, default: str) -> str:
    """Why the local fast-forward cannot happen, or "" when it can."""
    if not await _quiet(run_command, ["git", "rev-parse", "--verify", "--quiet",
                                      f"refs/heads/{default}"], root):
        return f"there is no local {default} branch to move"
    behind = await _quiet(run_command, ["git", "rev-list", "--count", f"{branch}..{default}"], root)
    if not behind.isdigit():
        return f"could not compare {branch} with {default}"
    if int(behind) > 0:
        return _moved_on(branch, default)
    where = await _checked_out_elsewhere(run_command, root, default)
    if where:
        return (f"{default} is checked out in {where}, and git will not move a branch that is "
                f"checked out — merge it from there")
    return ""


async def merge_offer(root: str, repo: dict | None, *, run_command, work_branch: str = "") -> dict | None:
    """What the Changes tab offers for one repository, or None for no line at all.

    No line on the default branch, on the project's work line (idling there is by design, see
    `part_status`), or when the branch has nothing its target lacks. Otherwise
    `{branch, sha, default_branch, is_work_line, ahead, route, allowed, reason, own_branch}` — a
    line is shown even when the merge is not allowed, with the reason, because "you can't, and here
    is why" is what someone looking at an unmerged branch needs to read.

    `default_branch` is the branch it merges INTO: the project's work line when it has one, else the
    repository's default. A branch cut from the work line offered "Merge into main" would ship the
    whole line — every commit main has not had yet — to production in one click.

    `sha` is the branch head the line was drawn from; the merge route refuses if it moved since.
    `ahead` counts against `origin/<target>` first on the GitHub route, where a stale local copy of
    the target would inflate it, and against the local branch first on the local route, which is
    the ref that is moved."""
    branch = await _quiet(run_command, ["git", "rev-parse", "--abbrev-ref", "HEAD"], root)
    if not branch or branch == "HEAD":
        return None
    default = ((repo or {}).get("default_branch")
               or await _safe_detect(run_command, root)
               or await _local_default_branch(run_command, root))
    if not default or branch in {default, work_branch} - {""}:
        return None
    target = work_branch or default
    refs = (f"origin/{target}", target) if repo is not None else (target, f"origin/{target}")
    ahead = None
    for ref in refs:
        out = await _quiet(run_command, ["git", "rev-list", "--count", f"{ref}..HEAD"], root)
        if out.isdigit():
            ahead = int(out)
            break
    if not ahead:
        return None
    sha = await _quiet(run_command, ["git", "rev-parse", "HEAD"], root)
    if repo is not None:
        allowed, reason = may_merge_on_github(repo)
        route = "github"
    else:
        reason = await _local_refusal(run_command, root, branch, target)
        allowed, route = not reason, "local"
    from glyph.github.manager import RepoManager
    return {"branch": branch, "sha": sha, "default_branch": target,
            "is_work_line": bool(work_branch), "ahead": ahead, "route": route,
            "allowed": allowed, "reason": reason,
            # A push of Glyph's own fix branch may force-update its remote copy (RepoManager.push).
            "own_branch": route == "github" and branch.startswith(RepoManager._OWN_BRANCH_PREFIXES)}


async def _safe_detect(run_command, root: str) -> str | None:
    try:
        return await _detect_default_branch(run_command, root)
    except Exception:
        return None


async def merge_locally(root: str, branch: str, default: str, *, run_command) -> dict:
    """Fast-forward `default` to `branch` without touching the working tree.

    `git fetch . <branch>:<default>` is fast-forward-only by construction (no `+`), writes only the
    ref, and git refuses it for a branch checked out anywhere. The refusals are checked FIRST so the
    person reads a sentence rather than git's, and the ref is read back afterwards because
    `run_command` drops the exit code."""
    head = await _quiet(run_command, ["git", "rev-parse", "--abbrev-ref", "HEAD"], root)
    if head != branch:
        return {"ok": False, "error": (f"this repository is on {head or 'a detached HEAD'} now, "
                                       f"not {branch} — reopen the Changes tab to see where it is")}
    refusal = await _local_refusal(run_command, root, branch, default)
    if refusal:
        return {"ok": False, "error": refusal}
    want = await _quiet(run_command, ["git", "rev-parse", f"refs/heads/{branch}"], root)
    await _quiet(run_command, ["git", "fetch", "--quiet", ".", f"{branch}:{default}"], root)
    got = await _quiet(run_command, ["git", "rev-parse", f"refs/heads/{default}"], root)
    if not want or got != want:
        return {"ok": False, "error": f"git did not move {default} to {branch} — nothing was changed"}
    return {"ok": True, "route": "local", "branch": branch, "default_branch": default,
            "sha": got[:12]}


async def merge_on_github(repo_manager, repo: dict, branch: str, default: str) -> dict:
    """Push `branch`, open a PR into `default` (or reuse the open one), and merge it.

    The same calls the Improve board and the `github` tool make — `push`, `open_pr`,
    `pr_merge_facts` + `merge_refusal`, `choose_merge_method`, `merge_pr` — in that order, each
    failure returned as a sentence with the PR link once there is one. A merge commit is preferred
    (the repository's own settings decide), which keeps the branch's commits reachable from the
    default branch, and the branch is kept: it is the one checked out in the person's tree."""
    from glyph.github.guards import choose_merge_method, merge_refusal
    from glyph.improve.pr import pr_number_from_url

    allowed, why = may_merge_on_github(repo)
    if not allowed:
        return {"ok": False, "error": why}
    slug = repo["slug"]
    pushed = await repo_manager.push(slug, branch)
    if not pushed.get("ok"):
        return {"ok": False, "error": f"could not push {branch}: {pushed.get('error', 'push failed')}"}

    found = await repo_manager.find_pr_for_branch(slug, branch)
    pulls = (found.get("pulls") or []) if found.get("ok") else []
    if pulls:
        number, url = pulls[0].get("number"), pulls[0].get("url") or ""
        number = number or pr_number_from_url(url)
    else:
        title = _short_title(f"Merge {branch} into {default}", 120)
        body = f"Merging `{branch}` into `{default}`, asked for from Glyph's Changes tab."
        opened = await repo_manager.open_pr(slug, title, body, base=default, head=branch)
        if not opened.get("ok"):
            return {"ok": False, "error": (f"{branch} was pushed, but the pull request could not be "
                                           f"opened: {opened.get('error', 'unknown')}")}
        url = opened.get("pr_url") or ""
        number = pr_number_from_url(url)
    if not number:
        return {"ok": False, "pr_url": url,
                "error": "the pull request exists but its number could not be read, so it was not merged"}

    facts = await repo_manager.pr_merge_facts(slug, number)
    pr = (facts.get("pr") or {}) if facts.get("ok") else {}
    base = pr.get("baseRefName") or ""
    if base and base != default:
        return {"ok": False, "pr_url": url, "number": number,
                "error": (f"the open pull request for {branch} (#{number}) goes into {base}, not "
                          f"{default} — merge or close it on GitHub first")}
    # GitHub answers UNKNOWN for a PR it has only just been handed; that alone is not a reason to
    # refuse (`merge_pr` gets GitHub's own answer either way) — but a draft or a closed PR still is.
    if pr:
        if str(pr.get("mergeable") or "").upper() == "UNKNOWN":
            pr = {**pr, "mergeable": ""}
        refusal = merge_refusal(pr)
        if refusal:
            return {"ok": False, "pr_url": url, "number": number, "error": refusal}

    try:
        settings = await repo_manager.merge_settings(slug)
    except Exception:
        settings = None
    method, err = choose_merge_method(None, settings)
    if err:
        return {"ok": False, "pr_url": url, "number": number, "error": err}
    merged = await repo_manager.merge_pr(slug, number, strategy=method, delete_branch=False)
    if not merged.get("ok"):
        return {"ok": False, "pr_url": url, "number": number,
                "error": f"the pull request is open but GitHub did not merge it: "
                         f"{merged.get('error', 'merge failed')}"}
    try:
        updated = await repo_manager.update_local_branch(slug, default)
    except Exception as exc:
        updated = {"ok": False, "error": str(exc)}
    notes = []
    if method != "merge":
        # Squash and rebase write NEW commits onto the target; the branch's own stay outside it.
        notes.append(f"merged as a {method} — {branch}'s own commits stay outside {default}, so it "
                     f"will still be listed here; delete or reset the branch when you're done")
    if not updated.get("ok"):
        notes.append(f"merged on GitHub, but the local {default} could not be brought up to date: "
                     f"{updated.get('error', 'fetch failed')}")
    note = "; ".join(notes)
    return {"ok": True, "route": "github", "branch": branch, "default_branch": default,
            "pr_url": url, "number": number, "method": method, "note": note}
