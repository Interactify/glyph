"""Phase 1b-ii: view a fix branch's diff + merge it into the user's original branch. Only merges a
DELIVERED (gate-passed) fix, and aborts on conflict rather than leaving a half-merge. The subprocess
run_command(argv, cwd)->stdout is injected (testable without git).

"Only on a clean tree" used to be literal: every entry point here opened with `git status
--porcelain` and refused. It is now a tree MADE clean — `setaside.on_a_clean_tree` puts the user's
uncommitted work away for the length of the merge and gives it back afterwards — because a fix is
dispatched and gated while the person keeps editing, and meeting them at the Merge button with
"working tree not clean" leaves the work done, judged and undeliverable."""
from __future__ import annotations

from typing import Awaitable, Callable

_RC = Callable[[list[str], str], Awaitable[str]]

#: The dedicated long-lived branch autopilot delivers accepted fixes onto (never the user's branch).
AUTOPILOT_BRANCH = "improve/autopilot"


def autopilot_merge_subject(proposal: dict, fix: str) -> str:
    """The merge commit's subject for a delivered fix. The proposal's title may be in the person's
    language; git history is read by everyone, so a title that does not read as English is left out."""
    from glyph.tools.english_check import english_subject
    return f"Autopilot: {english_subject(proposal.get('title') or 'fix', 'fix')} ({fix})"


async def diff_fix(working_dir: str, proposal: dict, *, run_command: _RC) -> str:
    src = proposal.get("source", {})
    base_ref = src.get("base_ref") or "HEAD~1"
    fix_branch = src.get("fix_branch")
    if not fix_branch:
        return ""
    try:
        return await run_command(["git", "diff", base_ref, fix_branch, "--"], working_dir)
    except Exception:
        return ""


async def deliver_to_branch(working_dir: str, proposal: dict, *, run_command: _RC,
                            branch: str = AUTOPILOT_BRANCH) -> dict:
    """Autopilot delivery: merge a DELIVERED fix onto a dedicated long-lived branch (never the user's
    branch), then restore the user's branch. The branch is created from the fix's baseline on first use
    and accumulates every accepted fix. Aborts + restores on conflict; always returns the user to their
    branch. run_command is injected (testable without git)."""
    if proposal.get("status") != "delivered":
        return {"ok": False, "reason": "proposal is not delivered"}
    src = proposal.get("source", {})
    orig, fix = src.get("orig_branch"), src.get("fix_branch")
    base = src.get("base_ref") or "HEAD"
    if not orig or not fix:
        return {"ok": False, "reason": "missing branch info"}

    if orig == branch:
        return {"ok": False, "reason": "original branch is the autopilot branch"}

    async def _rc(*args) -> str:
        return (await run_command(["git", *args], working_dir)).strip()

    async def _merge_onto_branch() -> dict:
        if not await _rc("rev-parse", "--verify", "--quiet", branch):     # create on first use
            await run_command(["git", "branch", branch, base], working_dir)
        await run_command(["git", "checkout", branch], working_dir)
        if await _rc("rev-parse", "--abbrev-ref", "HEAD") != branch:      # checkout swallows exit codes
            return {"ok": False, "reason": f"could not switch to '{branch}'"}
        await run_command(["git", "merge", "--no-ff", "-m",
                           autopilot_merge_subject(proposal, fix), fix], working_dir)
        if await _rc("diff", "--name-only", "--diff-filter=U"):
            await run_command(["git", "merge", "--abort"], working_dir)
            return {"ok": False, "reason": "merge conflict"}
        applied = await _rc("rev-list", "--count", fix, "^HEAD") == "0"   # fix reachable from branch HEAD
        return {"ok": applied, "reason": "delivered to branch" if applied else "merge did not apply the fix"}

    landed = {"branch": None}

    async def _restore() -> None:
        # ALWAYS run — even on exception OR cancellation mid-merge — so the user's checkout is never
        # left on the autopilot branch.
        try:
            await run_command(["git", "checkout", orig], working_dir)
            landed["branch"] = await _rc("rev-parse", "--abbrev-ref", "HEAD")
        except Exception:
            landed["branch"] = ""

    async def _deliver(_aside) -> dict:
        try:
            result = await _merge_onto_branch()
        except Exception as e:
            result = {"ok": False, "reason": f"deliver error: {e}"}
        finally:
            await _restore()

        # A failed restore halts the loop (ok False) instead of letting it run on with HEAD on the
        # wrong branch — which the next fix would capture as orig_branch, abandoning the user's real
        # branch.
        if landed["branch"] != orig:
            return {"ok": False, "halt": True,
                    "reason": f"delivered but could NOT restore '{orig}' (on '{landed['branch']}') — halting"}
        return result

    # The dirty-tree refusal that used to open `_merge_onto_branch` is now this bracket. Autopilot
    # delivers while the user is at the keyboard — that is the whole point of an autonomous shift —
    # so refusing on their uncommitted work stranded verified fixes on their own branches. `_restore`
    # runs first (inside `_deliver`), so the work comes back in the branch they were standing in
    # rather than on the autopilot branch.
    from glyph.improve.setaside import on_a_clean_tree
    return await on_a_clean_tree(
        working_dir, _deliver, run_command=run_command, field="reason",
        why=f"delivering a fix to {branch}",
        hazard=f"so this delivery would have carried your changes onto '{branch}'. Commit or stash "
               f"them and try again.")


async def autopilot_branch_diff(working_dir: str, *, run_command: _RC,
                                branch: str = AUTOPILOT_BRANCH) -> str:
    """The accumulated diff the autopilot branch adds over the current HEAD (three-dot = since they
    diverged). Empty when the branch doesn't exist yet."""
    try:
        if not (await run_command(["git", "rev-parse", "--verify", "--quiet", branch], working_dir)).strip():
            return ""
        return await run_command(["git", "diff", f"HEAD...{branch}", "--"], working_dir)
    except Exception:
        return ""


async def merge_autopilot_branch(working_dir: str, *, run_command: _RC,
                                 branch: str = AUTOPILOT_BRANCH) -> dict:
    """Land the autopilot branch into the user's current branch — the one-click "accept everything
    autopilot did". Aborts + reports on conflict; confirms the branch is reachable; and the user's
    uncommitted work is set aside for the length of it rather than blocking it."""
    async def _rc(*args) -> str:
        return (await run_command(["git", *args], working_dir)).strip()

    from glyph.improve.setaside import on_a_clean_tree
    return await on_a_clean_tree(
        working_dir, lambda _aside: _merge_the_branch(_rc, working_dir, branch,
                                                      run_command=run_command),
        run_command=run_command, field="reason", why=f"merging {branch} into your branch",
        hazard="so this merge would have run over your changes. Commit or stash them and try again.")


async def _merge_the_branch(_rc, working_dir: str, branch: str, *, run_command: _RC) -> dict:
    """The body of `merge_autopilot_branch`, once the tree is guaranteed clean — split out for the
    same reason as everywhere else here: one bracket beats a restore at each of six returns."""
    try:
        if not await _rc("rev-parse", "--verify", "--quiet", branch):
            return {"ok": False, "reason": f"no '{branch}' branch yet"}
        cur = await _rc("rev-parse", "--abbrev-ref", "HEAD")
        if cur == branch:
            return {"ok": False, "reason": f"already on '{branch}'"}
        if await _rc("rev-list", "--count", branch, "^HEAD") == "0":
            return {"ok": False, "reason": "nothing to merge — already up to date"}
        await run_command(["git", "merge", "--no-ff", "-m",
                           f"Merge {branch} (autopilot fixes)", branch], working_dir)
        if await _rc("diff", "--name-only", "--diff-filter=U"):
            await run_command(["git", "merge", "--abort"], working_dir)
            return {"ok": False, "reason": "merge conflict — resolve manually"}
        applied = await _rc("rev-list", "--count", branch, "^HEAD") == "0"
        return {"ok": applied, "reason": f"merged into '{cur}'" if applied else "merge did not apply"}
    except Exception as e:
        return {"ok": False, "reason": f"merge error: {e}"}


async def delete_branch(working_dir: str, branch: str, *, run_command: _RC) -> dict:
    """Discard a branch — how a rejected initiative is thrown away. Refuses to delete the branch that is
    currently checked out (force-delete is fine for unmerged work: reject means we don't want it)."""
    if not branch:
        return {"ok": False, "reason": "no branch"}
    try:
        cur = (await run_command(["git", "rev-parse", "--abbrev-ref", "HEAD"], working_dir)).strip()
        if cur == branch:
            return {"ok": False, "reason": f"'{branch}' is checked out"}
        if not (await run_command(["git", "rev-parse", "--verify", "--quiet", branch], working_dir)).strip():
            return {"ok": True, "reason": "already gone"}          # idempotent
        await run_command(["git", "branch", "-D", branch], working_dir)
        gone = not (await run_command(["git", "rev-parse", "--verify", "--quiet", branch], working_dir)).strip()
        return {"ok": gone, "reason": "deleted" if gone else "could not delete"}
    except Exception as e:
        return {"ok": False, "reason": f"delete error: {e}"}


async def merge_fix(working_dir: str, proposal: dict, *, run_command: _RC) -> dict:
    if proposal.get("status") != "delivered":
        return {"ok": False, "merged": False, "reason": "proposal is not delivered"}
    src = proposal.get("source", {})
    orig, fix = src.get("orig_branch"), src.get("fix_branch")
    if not orig or not fix:
        return {"ok": False, "merged": False, "reason": "missing branch info"}
    # Same bracket, same reason as `open_fix_pr`: this is the Merge button on the board, and after
    # `b9d2270` the person pressing it is very likely still mid-edit — the fix was dispatched and
    # gated without ever asking them to stop. Refusing here would mean the work is done, judged, and
    # undeliverable without leaving the app, which is the thing that change exists to remove.
    from glyph.improve.setaside import on_a_clean_tree
    return await on_a_clean_tree(
        working_dir, lambda _aside: _merge_fix_on_clean_tree(working_dir, orig, fix,
                                                             run_command=run_command),
        run_command=run_command, field="reason", refusal_extra={"merged": False},
        why="merging this fix into your branch",
        hazard="so this merge would have run over your changes. Commit or stash them and try again.")


async def _merge_fix_on_clean_tree(working_dir: str, orig: str, fix: str, *,
                                   run_command: _RC) -> dict:
    """The body of `merge_fix`, once the tree is guaranteed clean.

    It leaves the checkout on `orig` — the user's own branch — which is where the bracket's pop then
    lands. That ordering is not incidental: popping while parked on the fix branch is how a person's
    half-finished work gets captured into someone else's commit."""
    try:
        await run_command(["git", "checkout", orig], working_dir)
        # positively confirm the checkout landed on orig (run_command swallows exit codes, so a failed
        # checkout must not be mistaken for success and then merge into the wrong branch).
        cur = (await run_command(["git", "rev-parse", "--abbrev-ref", "HEAD"], working_dir)).strip()
        if cur != orig:
            return {"ok": False, "merged": False, "reason": f"could not switch to '{orig}'"}
        await run_command(["git", "merge", "--no-ff", "-m", f"Merge improvement fix ({fix})", fix], working_dir)
        unmerged = (await run_command(["git", "diff", "--name-only", "--diff-filter=U"], working_dir)).strip()
        if unmerged:
            await run_command(["git", "merge", "--abort"], working_dir)
            return {"ok": False, "merged": False, "reason": f"merge conflict ({unmerged.splitlines()[0]})"}
        # positively confirm the fix's commits are now reachable from HEAD (orig).
        missing = (await run_command(["git", "rev-list", "--count", fix, "^HEAD"], working_dir)).strip()
        if missing != "0":                       # fail-closed: empty output (rev-list error) also fails
            return {"ok": False, "merged": False, "reason": "merge did not apply the fix"}
        return {"ok": True, "merged": True, "reason": "merged"}
    except Exception as e:
        return {"ok": False, "merged": False, "reason": f"merge error: {e}"}
