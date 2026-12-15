"""Deliver one passed fix all the way: open its PR, merge it, leave the checkout current.

Autopilot's original delivery stacks every accepted fix onto a shared `improve/autopilot` branch and
stops there, waiting for a person to read the accumulated diff and merge it. That is the right
default — but it means an unattended shift produces a pile, not shipped work, and the pile grows
until someone reads all of it at once. The opposite of "one item, one branch, one PR, tested
separately", which is the whole reason the board takes work one at a time.

Ship mode closes the loop instead: the issue already exists (autopilot files it before touching
code), the fix is already on its own branch and has already passed the local gate, so what is left
is push → PR → merge → pull. Each step can fail on its own and each failure is a reason, not an
exception: the caller records it on the issue and moves to the next item.

Everything is injected — repo_manager, run_command — so the sequence is tested without git or gh.

TWO SWITCHES, DELIBERATELY. This runs only when the project's autopilot is set to `ship` AND the
repository's own `autonomy_level` is `auto`. `autonomy_level` is the per-repo dial for every outward
action Glyph takes (see `agent/github_gate.make_github_approver`), and a loop that merges to a
default branch must not have more authority over a repository than the rest of Glyph does. A repo
that has not been opted in falls back to branch delivery and says so.
"""
from __future__ import annotations

#: Squash, and delete the branch after. One fix, one commit on the default branch — the same choice
#: `RepoManager.merge_pr` makes for the manual button, kept identical so an autopilot merge and a
#: hand-pressed one leave the same history.
MERGE_STRATEGY = "squash"


def may_ship(repo: dict | None) -> tuple[bool, str]:
    """Whether this repository has been opted in to being shipped to unattended.

    Returns (allowed, reason). The reason is shown to the user, so it says what to change."""
    if not repo:
        return False, "no GitHub repository is registered for this part"
    level = (repo.get("autonomy_level") or "propose").strip()
    if level != "auto":
        return False, (f"{repo.get('slug', 'this repo')} is set to '{level}' — set it to 'auto' "
                       f"to let Glyph open and merge its PRs on its own")
    return True, ""


async def ship_fix(repo_manager, repo: dict, proposal: dict, *, run_command,
                   base_branch: str = "") -> dict:
    """Push the fix branch, open its PR, merge it, and pull the merge back into the checkout.

    Returns {ok, pr_url, pr_number, merged, pushed, reason}. `pushed` says whether the fix branch
    reached the remote, which the caller needs in order NOT to deliver the same commits a second
    time. `ok` False is always accompanied by a reason
    the caller can put on the issue — never a raised exception, because one unshippable fix must
    not end the shift."""
    from glyph.improve.pr import open_fix_pr, pr_number_from_url

    allowed, why = may_ship(repo)
    if not allowed:
        return {"ok": False, "merged": False, "reason": why}

    try:
        opened = await open_fix_pr(repo_manager, repo, proposal, run_command=run_command,
                                   base_branch=base_branch)
    except Exception as exc:
        # The contract above is not decorative: `Autopilot.run` awaits `deliver` bare, so anything
        # raised here ends the whole shift — 88 of 91 items never worked because one `gh` call hit
        # `RepoManager`'s own 120s timeout, which has no handler. Branch delivery already degrades
        # this way (`deliver_to_branch` returns a reason); ship mode only claimed to.
        #
        # `pushed=True` because we do NOT know: the push happens before the PR can fail, so
        # assuming otherwise risks pushing the same commits again. Handing the item to a person is
        # recoverable; an orphan branch on origin that nothing points at is not.
        return {"ok": False, "merged": False, "pushed": True,
                "reason": f"could not open the PR: {exc}"}
    if not opened.get("ok"):
        # `pushed` distinguishes "the branch is on the remote, the PR is not" from "nothing left the
        # machine". Without it the caller falls back to branch delivery and the same commits land
        # twice, with an orphan branch on origin that no PR points at.
        return {"ok": False, "merged": False, "pushed": bool(opened.get("pushed")),
                "reason": opened.get("error", "could not open the PR")}
    url = opened.get("url") or opened.get("pr_url") or ""
    number = opened.get("number") or pr_number_from_url(url)
    if not number:
        # The PR exists — saying otherwise would lose it. It just cannot be merged from here.
        return {"ok": False, "merged": False, "pr_url": url,
                "reason": "the PR was opened but its number could not be read, so it was not merged"}

    try:
        merged = await repo_manager.merge_pr(repo["slug"], number, strategy=MERGE_STRATEGY,
                                             delete_branch=True)
    except Exception as exc:
        merged = {"ok": False, "error": str(exc)}
    if not merged.get("ok"):
        # A PR that will not merge is usually the default branch having moved under it. The PR is
        # open and reviewable, which is a perfectly good place for it to wait for a person.
        return {"ok": False, "merged": False, "pr_url": url, "pr_number": number,
                "reason": merged.get("error", "could not merge the PR")}

    # `Closes #N` in the PR body is GitHub's own mechanism, and GitHub honours it ONLY for a PR
    # merged into the repository's DEFAULT branch. Merging into a release line does nothing at all,
    # so every issue the shift filed, labelled and leased would stay open behind work that is done.
    # Close it here instead, saying where it landed — a line is not production, and the reader has
    # to be able to tell.
    if base_branch and base_branch != (repo.get("default_branch") or ""):
        issue_no = (proposal.get("source") or {}).get("issue_number")
        if issue_no:
            try:
                await repo_manager.close_issue(
                    repo["slug"], issue_no,
                    f"Merged into `{base_branch}` as #{number}. GitHub only auto-closes on the "
                    f"default branch, so this is closed here — the change reaches "
                    f"`{repo.get('default_branch') or 'the default branch'}` when that line is "
                    f"merged.")
            except Exception:
                pass          # the merge happened; a failed courtesy close must not report failure

    # Pull the merge back in, or the next fix branches off a default branch that is now behind and
    # every later PR carries a stale base. Best-effort: the merge itself already happened, and
    # reporting failure here would be reporting the wrong thing.
    try:
        synced = await repo_manager.sync(repo["slug"])
    except Exception as exc:
        synced = {"ok": False, "error": str(exc)}
    return {"ok": True, "merged": True, "pr_url": url, "pr_number": number,
            "reason": "" if synced.get("ok") else
                      f"merged, but could not pull it back: {synced.get('error', 'sync failed')}"}
