"""Put a fix run on its own branch, at the moment the run actually starts.

The symmetric partner to `finalize_fix`. Dispatch creates the branch ref and stops there, because a
dispatched fix can sit in the queue for hours: checking it out at button-press time moves the working
tree away from whatever is running right now. Pressing Fix on four issues fired four checkouts in
eighteen seconds while the first run was still going, and every run after it worked — and committed —
on someone else's branch.

The branch name is derived from the proposal id, never sniffed from the working tree."""
from __future__ import annotations

import os

from glyph import config


def project_dir(project_id: str) -> str:
    return os.path.join(config.GLYPH_HOME, "projects", project_id)


def fix_branch_for(proposal_id: str, category: str = "") -> str:
    """The one place the name is decided. Deterministic, so dispatch, prepare, finalize and the PR all
    agree without any of them having to ask git where it happens to be. Initiatives are BUILT rather
    than fixed and get their own `initiative/<id>` branch (see dispatch_initiative_build)."""
    return f"initiative/{proposal_id}" if category == "initiative" else f"improve/fix-{proposal_id}"


async def prepare_fix(db, session_id: str, working_dir: str, *, run_command) -> dict | None:
    """Check out this run's fix branch. None when the session isn't a fix run (nothing to do), OR
    when it's a read-only explore run (kind='explore') — that session carries a proposal id too (so
    its report lands on the right proposal), but Explore reads whatever the user currently has
    checked out and must never move it: checking out `improve/fix-<id>` before a fix has ever run
    would either fail outright (the branch doesn't exist yet) or, worse, silently switch the user's
    tree out from under them for a run that isn't supposed to touch anything."""
    proposal_id = await db.get_session_proposal(session_id)
    if not proposal_id or not working_dir:
        return None
    from glyph.knowledge.improve import ProposalStore
    session = await db.get_session(session_id)
    if session and session.get("kind") == "explore":
        return None
    category = ""
    if session:
        match = [p for p in ProposalStore(project_dir(session["project_id"])).load()
                 if p.id == proposal_id]
        category = match[0].category if match else ""
    branch = fix_branch_for(proposal_id, category)

    # Set the user's uncommitted work aside for the length of the run. THIS is the moment that
    # matters, not the button press: dispatch only creates the branch ref and a dispatched fix can
    # sit in the queue for hours, so whatever is in the tree right now is what `git checkout` carries
    # onto the fix branch — and `finalize_fix`'s leftover-capture then commits it there, from where
    # it goes out in the PR under the fix's name. It also makes the checkout itself possible: a
    # dirty tree is what used to fail it, producing "refusing to run the fix on the wrong branch"
    # for someone who had merely been editing a file.
    #
    # Recorded on the PROPOSAL, because the giving-back happens in a different call minutes or hours
    # later (`finalize_fix`, `finalize_review`, or `restore_after_crash` when the run blew up), and
    # nothing is carried between them in memory.
    #
    # A session row that has vanished is the one case this skips: without it there is no proposal to
    # record on, so nothing could ever give the work back, and holding a stash nobody will restore is
    # worse than the old dirty-tree checkout failure.
    if session:
        from glyph.improve.setaside import set_aside
        aside = await set_aside(working_dir, run_command=run_command, why=f"the run on {branch}")
        if aside.get("stashed"):
            # Recorded even when the set-aside came back with an error: a HALF-taken stash is the
            # one state where refusing without recording would orphan the entry, since the failing
            # return below is answered by `restore_after_crash`, which reads this key and nothing else.
            ProposalStore(project_dir(session["project_id"])).update(
                proposal_id, source={"set_aside": aside})
        if aside.get("error"):
            # Refuse rather than run: this is exactly the state the old dirty-tree guard existed for,
            # and running anyway would put the user's changes on the fix branch.
            return {"ok": False, "error": aside["error"]}

    await run_command(["git", "checkout", branch], working_dir)
    # `run_command` swallows exit codes, so asking git where we ended up is the only honest check —
    # and running the fix on the wrong branch is exactly how another proposal's work gets committed.
    cur = (await run_command(["git", "rev-parse", "--abbrev-ref", "HEAD"], working_dir)).strip()
    if cur != branch:
        return {"ok": False, "error": f"could not switch to the fix branch '{branch}' (still on "
                                      f"'{cur}') — refusing to run the fix on the wrong branch"}
    return {"ok": True, "branch": branch}
