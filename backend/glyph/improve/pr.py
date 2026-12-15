"""Phase 1b-iii: deliver a fix as a GitHub PR (for a github-repo project) instead of a local merge.
Checks out the fix branch (so `gh pr create` infers it as the PR head), pushes it, opens the PR against
the repo's default branch, and always restores the user's original branch. run_command + repo_manager
are injected (testable without git/gh)."""
from __future__ import annotations

import re

_PR_NUMBER = re.compile(r"/pull/(\d+)(?:[/?#]|$)")


def pr_number_from_url(url: str) -> int | None:
    """The number out of a stored `.../pull/72` URL, or None when it isn't one. The number is what
    `gh pr merge` takes, and it is the only part of the URL we ever act on — so a URL that doesn't
    carry one is refused rather than guessed at."""
    m = _PR_NUMBER.search(url or "")
    return int(m.group(1)) if m else None


async def open_fix_pr(repo_manager, repo: dict, proposal: dict, *, run_command,
                      base_branch: str = "") -> dict:
    """`base_branch` is the project's working line — the branch this shift's fixes are being
    collected on (a release line like `beta`), so the PR targets it instead of the default branch.
    Empty means the project has not nominated one and the default branch is the line."""
    if proposal.get("status") != "delivered":
        return {"ok": False, "error": "proposal is not delivered"}
    src = proposal.get("source", {})
    orig, fix = src.get("orig_branch"), src.get("fix_branch")
    if not fix or not orig:
        return {"ok": False, "error": "missing branch info"}
    slug, root = repo["slug"], repo["local_path"]
    # This used to answer "working tree not clean" and stop. That refusal was always reachable, but
    # once dispatch stopped locking the tree it became the NORMAL case: a fix is now cut, run and
    # gated while the user keeps editing, and "Open PR" was where they found out the work was done
    # and undeliverable. One lock replaced by a later one is worse than the lock it replaced, so this
    # takes the same remedy the dispatch side took — the same bracket, not a second copy of it.
    from glyph.improve.setaside import on_a_clean_tree
    return await on_a_clean_tree(
        root, lambda _aside: _open_pr_on_clean_tree(repo_manager, repo, proposal, slug, root, orig,
                                                    fix, src, base_branch, run_command=run_command),
        run_command=run_command, why="opening this fix's PR",
        hazard="so this PR would have carried your changes into it. Commit or stash them and try "
               "again.")


async def _open_pr_on_clean_tree(repo_manager, repo: dict, proposal: dict, slug: str, root: str,
                                 orig: str, fix: str, src: dict, base_branch: str, *,
                                 run_command) -> dict:
    """The body of `open_fix_pr`, everything it does once the tree is guaranteed clean.

    Split out so the set-aside/give-back pair is one bracket around the whole thing rather than a
    restore repeated at each of a dozen returns — one of which would eventually be added without it.
    Its own `finally` puts the user back on their branch FIRST; the bracket's pop then lands in the
    tree they were actually standing in, never on the fix branch."""
    try:
        await run_command(["git", "checkout", fix], root)
        cur = (await run_command(["git", "rev-parse", "--abbrev-ref", "HEAD"], root)).strip()
        if cur != fix:                                  # checkout failed (run_command swallows exit codes)
            return {"ok": False, "error": f"could not switch to fix branch '{fix}'"}
        pushed = await repo_manager.push(slug, fix)
        if not pushed.get("ok"):
            return {"ok": False, "error": pushed.get("error", "push failed")}
        # Body + title come from the same formatters the issues use — a clickable permalink, the
        # evidence, and the gate result this fix ACTUALLY got. (`format_pr` also emits `Closes #N`.)
        from glyph.improve.issues import format_pr, issue_labels
        # Permalinks are built against the branch the finding was READ from, which is the base
        # this PR targets — the working line when there is one. Against the default branch they
        # point at a file the line may have added, or at a different version of it.
        title, body = format_pr(proposal, repo_url=repo.get("url", ""),
                                ref=base_branch or repo.get("default_branch", ""))
        issue_no = src.get("issue_number")
        # Labels are what GitHub filters and triages on, and `gh` fails the whole create when one does
        # not exist yet — so ensure first, exactly as label_issue does. Opening the PR is the point,
        # though: on a repo where the bot may not manage labels, drop them rather than lose the PR.
        labels = issue_labels(proposal)
        try:
            for lbl in labels:
                await repo_manager.ensure_label(slug, lbl)
        except Exception:
            labels = []
        # Name the head branch. `gh pr create` otherwise infers it from the CURRENT branch's
        # upstream — and the push above deliberately names the HTTPS url for that one invocation so
        # the user's own SSH remote is left untouched, which leaves the branch with no tracking ref.
        # `gh` then had nothing to infer from and the whole thing ended as "branch pushed but PR
        # failed". `push_and_open_pr` already passed `head`; this path was the one that did not.
        base = base_branch or repo.get("default_branch")
        if base_branch:
            # A working line that only exists in the clone cannot be a PR base. GitHub's own answer
            # to that ("Base sha can't be blank … Base ref must be a branch") names nothing the
            # reader can act on, and the fix branch has already been pushed by then — so say it
            # here, before asking for something impossible.
            on_remote = (await run_command(["git", "ls-remote", "--heads", "origin", base_branch],
                                           root) or "").strip()
            if not on_remote:
                return {"ok": False, "pushed": True, "error": (
                    f"the working line '{base_branch}' is not on the remote, so no PR can target "
                    f"it — push it (`git push -u origin {base_branch}`), or clear the working line, "
                    f"then open this PR again")}
        pr = await repo_manager.open_pr(slug, title, body, base=base, head=fix, labels=labels)
        if not pr.get("ok"):
            # The branch IS on the remote. Say so in a field a caller can act on, not only in prose:
            # ship mode could not tell this apart from "nothing was pushed" and fell back to branch
            # delivery, landing the same commits twice and orphaning the pushed branch.
            #
            # And a PR may already exist for it — `gh pr create` fails with "already exists" after a
            # restart between creating one and recording its url. Recovering it here reconnects the
            # proposal to its own PR instead of stranding a live PR nobody can find.
            try:
                found = await repo_manager.find_pr_for_branch(slug, fix)
                pulls = found.get("pulls") or [] if found.get("ok") else []
            except Exception:
                pulls = []
            if pulls and pulls[0].get("url"):
                return {"ok": True, "pr_url": pulls[0]["url"], "pushed": True, "recovered": True}
            return {"ok": False, "pushed": True,
                    "error": f"branch pushed but PR failed: {pr.get('error', 'unknown')}"}
        if issue_no and pr.get("pr_url"):               # tell the issue a fix is on the way (best-effort)
            try:
                await repo_manager.comment_issue(slug, issue_no, f"Opened a PR for this: {pr['pr_url']}")
            except Exception:
                pass
        return {"ok": True, "pr_url": pr.get("pr_url")}
    finally:
        if orig:                                        # always put the user back on their branch
            try:
                await run_command(["git", "checkout", orig], root)
            except Exception:
                pass
