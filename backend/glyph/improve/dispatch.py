"""Dispatch a gated fix run for a single proposal: verify a test net exists, create a session scoped
to the project's working dir, link the proposal, mark it in_progress, and enqueue the fix directive
under the harden skill. Mirrors github/dispatch.py::_start_github_run."""
from __future__ import annotations

import os
import time
import uuid
from typing import Awaitable, Callable

from glyph import config
from glyph.knowledge.improve import ProposalStore
from glyph.improve.execute import (baseline_build_state, baseline_suite_state, build_fix_directive,
                                   detect_pkg_manager, gate_feedback, has_verification)
from glyph.improve.merge import AUTOPILOT_BRANCH
from glyph.improve.setaside import give_back, on_a_clean_tree, with_restore_note
from glyph.improve.sources import run_scanners


def project_dir(project_id: str) -> str:
    """Where a project's app data (incl. the proposal ledger) lives — mirrors server.project_dir."""
    return os.path.join(config.GLYPH_HOME, "projects", project_id)


async def _root_for(db, project_id: str, proposal=None) -> str | None:
    """The repository a fix for `proposal` must be worked on in.

    This branches and commits. It used the project's single root, so on a multi-repo project a
    proposal about one part was worked on in another part's checkout — Glyph editing one repository
    while hunting for code that lives in a different one. On a real four-repo solution 10 of 12
    proposals named a part that was not that root.

    A proposal that names its part resolves to that part. One that names none, in a project with
    SEVERAL parts, resolves to nothing: guessing is what caused the damage, and a refusal is visible
    to the user while a wrong guess is not.

    With exactly ONE part there is nothing to guess — it is the only repository the proposal could
    possibly mean — and refusing there was a quiet disaster. Five of six real projects have exactly
    one part row (`Database.backfill_parts` gives every pre-existing project's root_dir one), and
    every proposal written before `part` existed has none, so Fix, Merge, PR and Review answered
    "no project directory" for all of them. `server._resolve_project_parts` already draws
    this line the same way, and names a single part `""` for exactly this reason."""
    parts = await db.list_parts(project_id)
    if parts:
        want = str(getattr(proposal, "part", "") or "")
        if not want:
            return (str(parts[0].get("root_dir") or "") or None) if len(parts) == 1 else None
        match = next((p for p in parts if str(p.get("name") or "") == want), None)
        return str(match.get("root_dir") or "") or None if match else None
    proj = await db.get_project(project_id)
    root = (proj or {}).get("root_dir") or ""
    if root:
        return root
    for s in await db.list_sessions(project_id):
        if s.get("working_dir"):
            return s["working_dir"]
    return None


def _field(proposal, name: str, default=None):
    """Read a proposal field off either shape — the ledger's `Proposal` or the dict the board and
    autopilot pass around."""
    if isinstance(proposal, dict):
        return proposal.get(name, default)
    return getattr(proposal, name, default)


def _parts_of(proposal) -> list[str]:
    """Every repository this finding was seen in: its own `part` plus each site's, sorted. An
    unrecorded part ("") is not a repository — it is the absence of one."""
    names = {str(_field(proposal, "part", "") or "").strip()}
    for site in _field(proposal, "sites", None) or []:
        if isinstance(site, dict):
            names.add(str(site.get("part") or "").strip())
    return sorted(n for n in names if n)


def path_for(proposal) -> str:
    """"fix" or "plan": whether an approved finding fits one pull request.

    Small — `verifiable`, or `subjective` scoped to an `area`, in one repository — goes through the
    gated Fix. Large goes to Plan: an `advisory` finding (a judgement no gate can hold a single change
    to), a `subjective` one with no area (a whole-project change has no scope to enforce), or
    evidence in two or more repositories (one pull request lives in one). Pure: read off the proposal
    alone, so the board, autopilot and Fix all answer the same way.

    An initiative is always "fix" here: it has its own path (Build, on its own branch), and the size
    rule is not about it — it has no area by construction, and would otherwise read as a plan."""
    if str(_field(proposal, "category", "") or "") == "initiative":
        return "fix"
    tier = str(_field(proposal, "tier", "") or "")
    if tier == "advisory":
        return "plan"
    if tier == "subjective" and not str(_field(proposal, "area", "") or "").strip():
        return "plan"
    if len(_parts_of(proposal)) >= 2:
        return "plan"
    return "fix"


def loop_can_take(proposal) -> bool:
    """Could the autopilot run this `proposed` item itself? Not when it needs a Plan: that is the
    person's decision, and dispatching it would only be refused after the work issue was leased.
    Never an idea (tools/file_ideas.py): an idea waits for the person's Build — the autopilot
    building what an unattended run imagined would ship a guess."""
    source = _field(proposal, "source", None) or {}
    if isinstance(source, dict) and source.get("kind") == "idea":
        return False
    return path_for(proposal) == "fix"


async def _any_live_fix(db, proposals) -> bool:
    """Is some OTHER fix genuinely running right now? `in_progress` alone is not the answer — a
    proposal killed mid-run keeps that status forever, which is why `_lease_is_live` exists."""
    for p in proposals:
        if p.status == "in_progress" and await _lease_is_live(db, p):
            return True
    return False


async def ensure_on_work_branch(run_command, root: str, work_branch: str) -> dict:
    """Put this repository's checkout on the project's working line before a fix is cut from it.

    A project can nominate a branch autopilot works on — a release line like `beta` — so a shift's
    fixes accumulate somewhere the user tests before merging to production. The fix has to be CUT
    from that line, not merely merged into it: a fix verified against `main` and then landed on
    `beta` was never run against the code it ends up in, and the gate's green would mean less than
    it looks.

    A line that does not exist here is REFUSED, never created. One project is several repositories,
    and a release branch is a decision about how a repository is released — inventing a `beta` in a
    repository that has no such concept is the kind of thing nobody can explain six months later.
    The error names the branch so the UI can offer to create it, which is the user's click.
    """
    if not work_branch:
        return {"ok": True}
    current = await _git(run_command, ["rev-parse", "--abbrev-ref", "HEAD"], root)
    if current == work_branch:
        return {"ok": True}
    if not await _git(run_command, ["rev-parse", "--verify", "--quiet", work_branch], root):
        return {"ok": False, "missing_branch": work_branch,
                "error": f"this repository has no '{work_branch}' branch — create it there (or "
                         f"clear the working line) before autopilot can work on it"}
    await run_command(["git", "checkout", work_branch], root)
    if await _git(run_command, ["rev-parse", "--abbrev-ref", "HEAD"], root) != work_branch:
        return {"ok": False, "error": f"could not switch this repository to '{work_branch}'"}
    return {"ok": True}


async def _work_branch(db, project_id: str) -> str:
    """The project's nominated working line, or "" when it works on each repository's own branch."""
    try:
        row = await db.get_autopilot(project_id)
    except Exception:
        return ""
    return str((row or {}).get("work_branch") or "")


async def _ships_each_fix(db, project_id: str, root: str) -> bool:
    """Will a passed fix in THIS repository become its own merged PR, rather than land on the shared
    `improve/autopilot` branch?

    Both conditions, not just the project switch. `delivery='ship'` says what the user wants;
    `may_ship` says whether this repository has been opted in — and when it has not, `_ship_one`
    falls back to branch delivery. Deciding on the project flag alone meant a fix stopped stacking
    while still being merged onto that branch, so two fixes touching the same file collided at
    delivery and the second was handed to a human. That is the DEFAULT state of every repository
    (`autonomy_level` starts at 'propose'), so turning the switch on without opting a repo in made
    delivery worse, not different.

    Tolerant of a db double without these methods, and of a project with no autopilot row: both mean
    "not shipping", which is the long-standing behaviour."""
    try:
        row = await db.get_autopilot(project_id)
    except (AttributeError, TypeError):
        return False
    if (row or {}).get("delivery") != "ship":
        return False
    try:
        repos = [r for r in await db.list_github_repos() if r.get("project_id") == project_id]
    except (AttributeError, TypeError):
        return False
    import os as _os
    here = _os.path.realpath(root)
    repo = next((r for r in repos
                 if _os.path.realpath(str(r.get("local_path") or "")) == here), None)
    from glyph.improve.ship import may_ship
    allowed, _why = may_ship(repo)
    return allowed


async def _lease_is_live(db, proposal) -> bool:
    """Is the `in_progress` lease backed by a run that is actually going?

    The lease is only released by the engine's run tail, so stopping a run — or deleting its session —
    left the proposal claimed forever: the board kept showing "Fixing…", the Fix button stayed hidden,
    and a re-dispatch was refused on behalf of a session that no longer existed. A lease whose session
    is gone, finished or errored is stale, and reclaiming it is the point of asking."""
    sid = (getattr(proposal, "source", None) or {}).get("fix_session_id")
    if not sid:
        return False
    session = await db.get_session(sid)
    return bool(session) and session.get("status") in ("running", "queued")


async def _default_branch(run_command, cwd: str) -> str:
    """The repo's own default branch, from origin/HEAD ("origin/main" → "main"), else whichever of
    `main`/`master` actually exists. Empty only when neither can be observed.

    `refs/remotes/origin/HEAD` is written by `clone` or an explicit `remote set-head`, so a repo
    created locally — or one with no remote at all — has none. Stopping there returned "" and left
    every caller to fall back to whatever the checkout happened to be sitting on."""
    ref = await _git(run_command, ["symbolic-ref", "--short", "refs/remotes/origin/HEAD"], cwd)
    if "/" in ref and not ref.endswith("/HEAD"):
        return ref.split("/", 1)[1]
    for name in ("main", "master"):
        if await _git(run_command, ["rev-parse", "--verify", "--quiet", name], cwd):
            return name
    return ""


async def _current_ref(run_command, cwd: str) -> str:
    """What to check out to come back here: the current branch, or the commit when HEAD is detached.
    `rev-parse --abbrev-ref HEAD` answers the literal "HEAD" on a detached checkout, and checking
    THAT out again is a no-op that would strand the user wherever the run moved them."""
    ref = await _git(run_command, ["rev-parse", "--abbrev-ref", "HEAD"], cwd)
    if ref and ref != "HEAD":
        return ref
    return await _git(run_command, ["rev-parse", "HEAD"], cwd)


async def _git(run_command, args: list[str], cwd: str) -> str:
    try:
        return (await run_command(["git", *args], cwd)).strip()
    except Exception:
        return ""


async def dispatch_fix_run(db, engine, project_id: str, proposal_id: str, *,
                           run_command: Callable[[list[str], str], Awaitable[str]],
                           self_repair: bool = False, unattended: bool = False) -> dict:
    """Start a gated fix run. `self_repair=True` marks the loop re-dispatching itself after a gate
    rejection — the one caller that must NOT get a fresh attempt budget, since finalize_fix has just
    counted this attempt up and the budget is what ends the loop.

    `unattended=True` says nobody is watching this one (autopilot). Every human-in-the-loop gate in
    the engine then answers instead of waiting — see `UNATTENDED_GATES`. A run that stops to ask
    with nobody there does not just pause itself: it keeps this repository's lease, and every later
    item in that repository is refused as busy until someone happens to look."""
    store = ProposalStore(project_dir(project_id))
    proposals = store.load()
    proposal = next((p for p in proposals if p.id == proposal_id), None)
    if proposal is None:
        return {"ok": False, "session_id": None, "status": "invalid",
                "error": "no such fixable proposal"}
    if path_for(proposal) == "plan":
        # Too large for one pull request: an advisory finding, a whole-project subjective change (no
        # scope gate to hold it to), or evidence in two repositories. It used to be refused as
        # invalid or parked as needs_manual — unfixable, with nothing to press. Plan is the way
        # through, and the card's status is left alone: refusing is not a verdict on the finding.
        return {"ok": False, "session_id": None, "status": "needs_plan",
                "error": "too large for one pull request — plan it instead"}
    if proposal.tier not in ("verifiable", "subjective"):
        return {"ok": False, "session_id": None, "status": "invalid",
                "error": "no such fixable proposal"}
    if proposal.status == "in_progress" and await _lease_is_live(db, proposal):
        return {"ok": False, "session_id": None, "status": "in_progress",
                "error": "a fix is already running for this proposal"}
    if proposal.tier == "subjective" and not (proposal.area or "").strip():
        # Only an initiative reaches this now (path_for sends every other unscoped subjective item
        # to Plan): it is built, not fixed, and a fix with no scope gate must not run blind.
        store.set_status(proposal_id, "needs_manual")
        return {"ok": False, "session_id": None, "status": "needs_manual",
                "error": "a whole-project subjective change can't be auto-scoped — review a specific area"}
    root = await _root_for(db, project_id, proposal)
    if not root:
        return {"ok": False, "session_id": None, "status": "invalid", "error": "no project directory"}
    # A fix must be machine-verifiable: unit tests, OR a build/typecheck/lint script, OR a preview URL
    # (boot smoke). A test-less web app with a `build` script is fine — the gate uses build + smoke.
    preview_url = ((await db.get_project(project_id)) or {}).get("preview_url") or ""
    if not has_verification(root, preview_url):
        store.set_status(proposal_id, "needs_manual")
        return {"ok": False, "session_id": None, "status": "needs_manual",
                "error": "no way to verify a fix here — add a test or build/lint script, or set a preview URL"}
    # A dirty tree used to be refused outright, for a reason that is still true: the fix branches
    # from here, so uncommitted work would be carried onto the fix branch and entangled into the
    # "scoped" diff — and `finalize_fix` commits whatever is left in the tree, so it would go out in
    # the PR. But the refusal made someone mid-edit leave the app and commit work they were not
    # finished with before Glyph would fix anything. So set the work aside instead, run on a clean
    # tree, and give it back. Twice over, on purpose: the successful path gives it back just before
    # the enqueue (the body's tail, where it explains why the timing matters), and the bracket's own
    # `finally` is the guarantee for every OTHER exit — a dozen returns and any raise between them.
    # `give_back` is idempotent, so whichever runs second finds nothing to do.
    #
    # What this does NOT cover: the tree the RUN starts on. Dispatch only creates the branch ref;
    # the checkout happens hours later in `prepare_fix`, which does its own set-aside for exactly
    # that reason. This one covers what dispatch itself does while standing in the user's tree —
    # checking out the working line, and reading HEAD as the fix's base.
    return await on_a_clean_tree(
        root, lambda aside: _dispatch_fix_on_clean_tree(
            db, engine, project_id, proposal_id, proposal, proposals, store, root, aside,
            run_command=run_command, self_repair=self_repair, unattended=unattended),
        run_command=run_command, why="a fix run", refusal_extra={"session_id": None, "status": "dirty"},
        hazard="so this fix would have carried your changes onto its branch. Commit or stash them "
               "and try again.")


async def _dispatch_fix_on_clean_tree(db, engine, project_id: str, proposal_id: str, proposal,
                                      proposals, store, root: str, aside: dict, *,
                                      run_command: Callable[[list[str], str], Awaitable[str]],
                                      self_repair: bool, unattended: bool) -> dict:
    """The body of `dispatch_fix_run`, everything it does once the tree is guaranteed clean.

    Split out so the set-aside/give-back pair can be a single try/finally around the whole thing
    rather than a restore repeated at each of a dozen `return`s — one of which would eventually be
    added without it. It must not be called directly: every path in here branches from, measures, or
    checks out the working tree, and all of that is only honest on a clean one.

    `aside` is threaded through for one reason, at the very end: the happy path has to give the work
    back BEFORE it enqueues, which the caller's `finally` runs too late to do."""
    # STACK fixes on the integration branch so independent fixes don't conflict at delivery: build this
    # fix FROM improve/autopilot's tip (if it exists) rather than the user's HEAD, so each fix sees the
    # ones before it and delivering is a clean fast-forward. The first fix falls back to HEAD (the branch
    # doesn't exist yet). base_ref (a SHA) is what the gate diffs against — so it still sees only THIS
    # fix's change. The fix lives on its OWN branch off the integration tip, so a gate failure never
    # pollutes improve/autopilot.
    fix_branch = f"improve/fix-{proposal_id}"
    orig_branch = await _git(run_command, ["rev-parse", "--abbrev-ref", "HEAD"], root)
    if orig_branch == fix_branch:
        # An earlier dispatch for this proposal was interrupted and left the checkout parked here.
        # Recording the fix branch as "the branch to return to" destroys the way back: finalize would
        # restore the user onto the very branch it is meant to take them off. Prefer what the previous
        # (good) lease recorded, then the repo's own default — and refuse rather than guess, because
        # guessing wrong strands the checkout on a fix branch permanently.
        previous = (proposal.source or {}).get("orig_branch") or ""
        orig_branch = (previous if previous and previous != fix_branch
                       else await _default_branch(run_command, root))
        if not orig_branch or orig_branch == fix_branch:
            return {"ok": False, "session_id": None, "status": "dirty",
                    "error": f"the checkout is parked on '{fix_branch}' and I can't tell which branch "
                             f"to return you to — switch back to your working branch first"}
    elif ((orig_branch.startswith("improve/fix-") or orig_branch == AUTOPILOT_BRANCH)
          and await _any_live_fix(db, proposals)):
        # ANOTHER proposal's branch. The engine holds its checkout on `improve/fix-X` for the whole
        # of X's run, and the tree is clean for long stretches of it — right after the checkout, and
        # again from the agent's last commit through the gate's build and full suite. So a dispatch
        # landing in that window passed the clean-tree guard above, recorded `improve/fix-X` as ITS
        # way back, and every restore afterwards took the checkout there instead of to the user's
        # own branch, which was then abandoned silently. The baseline build measured X's tree too.
        # Reachable from Fix-all, from a manual Fix during a shift, and from auto-on-scan.
        return {"ok": False, "session_id": None, "status": "busy",
                "error": f"another fix is using this repository right now (it is on '{orig_branch}') "
                         f"— try again when it finishes"}
    elif orig_branch.startswith("improve/fix-") or orig_branch == AUTOPILOT_BRANCH:
        # One of Glyph's own branches with NO live run behind it: a leftover from a shift that was
        # killed or a fix nobody merged. Refusing there was too blunt — a real checkout sat on
        # yesterday's fix branch and every one of that repository's 25 cards answered "another fix
        # is using this repository right now", which was not true and had no remedy on the screen.
        # The way back is the repo's own default branch, exactly as `_current_ref`'s sibling case
        # resolves it; the leftover branch is left alone.
        orig_branch = await _default_branch(run_command, root) or orig_branch
    # The project's working line, when it has one. Still BEFORE base_ref is taken, so the fix is cut
    # from the line and gated against the code it lands in — but AFTER the guards above, which read
    # busy-ness off whatever branch HEAD is on. Checking the line out first answered 'beta' to those
    # guards: a second dispatch landing in one of a live run's clean windows passed the busy check,
    # yanked that run's tree off `improve/fix-X` mid-run, and its agent then committed onto the
    # working line — ungated work on the branch the user tests and merges. A repository missing the
    # line is handed back as needs_manual; the feed shows the reason and the shift carries on.
    line = await _work_branch(db, project_id)
    if line:
        moved = await ensure_on_work_branch(run_command, root, line)
        if not moved["ok"]:
            return {"ok": False, "session_id": None, "status": "needs_manual",
                    "error": moved["error"]}
        orig_branch = line          # the way back, exactly as the rev-parse above would have read it

    # Stacking exists so independent fixes deliver onto ONE integration branch without conflicting.
    # Ship mode has no such branch — each fix becomes its own PR, merged on its own — so basing on
    # that tip there would put every earlier unmerged fix inside this fix's PR, which is precisely
    # what taking work one item at a time is meant to prevent. A repository carrying the branch from
    # an earlier branch-mode shift is the ordinary case, since branch mode is the default.
    #
    # Decided here rather than by the caller: the autopilot, the manual Fix button and finalize's
    # self-repair all reach this line, and only one of them knows about delivery modes.
    ap_sha = ""
    if not await _ships_each_fix(db, project_id, root):
        ap_sha = await _git(run_command, ["rev-parse", "--verify", "--quiet", AUTOPILOT_BRANCH], root)
        # ...but only when that branch actually descends from the line this project works on.
        # `improve/autopilot` is created once, from the first fix's base, and never re-rooted, so a
        # project that ran any shift before nominating a line has one forked from `main`. Stacking
        # there would mean the checkout was moved onto the line for nothing and the gate verifies
        # the fix against the OTHER line's code — precisely what cutting from the line prevents.
        if ap_sha and line:
            # Asked with rev-list, not `merge-base --is-ancestor`: `run_command` returns stdout and
            # drops the exit code, so an answer carried only by exit status is invisible here — the
            # same reason the delivered-branch guard above counts commits instead. Zero of the
            # line's commits missing from the branch means the branch descends from it.
            missing = await _git(run_command,
                                 ["rev-list", "--count", f"{AUTOPILOT_BRANCH}..{line}"], root)
            if not (missing.isdigit() and int(missing) == 0):
                ap_sha = ""          # base on the line instead; the branch belongs to another root
    base_ref = ap_sha or await _git(run_command, ["rev-parse", "HEAD"], root) or "HEAD"
    # Never let `branch -f` discard DELIVERED work. An existing fix branch that holds commits
    # `base_ref` does not, on a proposal that already passed the gate, is a finished change —
    # resetting it orphans those commits (reflog-only recovery). "Fix findings" on a delivered
    # proposal is exactly that case, and continuing the delivered work is also the semantically
    # right base for it: the new run should build ON the change it was asked to repair.
    #
    # ONLY when delivered. `finalize_fix` commits leftover working changes onto the fix branch on
    # every run, pass or fail, so a gate-REJECTED attempt is also "ahead" of base_ref — and basing
    # its retry on that tip would move the gate's baseline over the rejected work: the out-of-scope
    # files vanish from `changed`, `scoped_diff` flips to True, and the retry delivers precisely what
    # the gate refused (regression_check's counterfactual base moves with it, execute.py:352). That
    # inverts the gate, which is worse than the bug this guard exists to prevent. Every retry and
    # self-repair path resets exactly as it always did.
    #
    # Asked with rev-list rather than `merge-base --is-ancestor` because `run_command` returns stdout
    # and drops the exit code (server.py::_run_command), so an answer carried ONLY by the exit status
    # is invisible here. `rev-list --count base..branch` == 0 is the same question, answered in
    # stdout. Empty output (no such branch, or git failed) reads as "nothing to lose" and keeps the
    # old behaviour exactly.
    ahead = ((await _git(run_command, ["rev-list", "--count", f"{base_ref}..{fix_branch}"], root)).strip()
             if proposal.status == "delivered" else "")
    if ahead.isdigit() and int(ahead) > 0:
        # Accepted trade, do not "fix" it back: keeping the branch means this run does NOT restack
        # onto improve/autopilot, so delivering it is not guaranteed to be a clean fast-forward if
        # other fixes landed meanwhile. You cannot both keep the delivered commits and rebase off
        # them, and keeping committed work is the more important half.
        base_ref = await _git(run_command, ["rev-parse", fix_branch], root) or base_ref
    else:
        # Create the branch ref, but do NOT check it out. The run happens later — the queue is serial
        # and a fix can wait hours — so moving the working tree now only moves it away from whatever
        # is running right now. Pressing Fix on four issues used to fire four checkouts in eighteen
        # seconds while the first run was still going, and every run after it executed on the wrong
        # branch. `prepare_fix` checks out this branch when the run actually starts.
        async with engine.repo_locks.for_root(root):          # never race a concurrent session's git ops
            await run_command(["git", "branch", "-f", fix_branch, base_ref], root)

    # Measure the build BEFORE the fix exists. The tree is at base_ref and untouched right now, so this
    # is the only honest moment to learn whether the build was already broken. Without it the gate
    # blames the fix for inherited breakage and rejects every fix the repo will ever produce.
    baseline_build = await baseline_build_state(root)
    # And the suite. `npm init`'s placeholder `test` script exits 1, so a repo that has never had a
    # test still looks verifiable to `has_verification` and then fails every fix on arrival.
    baseline_suite = await baseline_suite_state(root)
    # And what every OTHER repository of this solution looks like right now. Scoping the run to its
    # own part stops `files` and the shell approver treating a sibling as in-bounds, but a shell can
    # name any absolute path and no reading of a command tells you what it will write. So measure,
    # and let `finalize_fix` refuse a fix that moved one.
    from glyph.improve.siblings import snapshot as _sib_snapshot
    _all_parts = {str(x.get("name") or ""): str(x.get("root_dir") or "")
                  for x in await db.list_parts(project_id)}
    sibling_state = (await _sib_snapshot(_all_parts, run_command=run_command)
                     if len(_all_parts) > 1 else {})
    # And what was ALREADY vulnerable. A finding with no file (every dependency advisory) can't use
    # "no new finding in the same file" as its oracle — they all share the empty path — so the gate
    # compares identities against this instead. Only for file-less findings: a category re-scan is not
    # free (npm audit hits the network) and the same-file rule works fine for the rest.
    baseline_findings = None
    if not (proposal.source or {}).get("file"):
        try:
            found = await run_scanners(root, {proposal.category}, run_command)
            baseline_findings = sorted({f.rule_id for f in found})
        except Exception:
            baseline_findings = None       # unmeasurable → the gate drops the check rather than guess

    session_id = uuid.uuid4().hex
    await db.create_session(session_id, project_id, f"Fix: {proposal.title}"[:80], proposal_id=proposal_id)
    await db.set_session_working_dir(session_id, root)
    if unattended:
        await engine.set_unattended(session_id, True)
    src = {**(proposal.source or {}), "base_ref": base_ref, "orig_branch": orig_branch, "baseline_suite": baseline_suite,
           "sibling_state": sibling_state,
           # When this run began, so the gate can tell what it wrote into gitignored
           # dependency directories, which no diff can show it.
           "deps_started": time.time(),
           # WHERE the siblings are, not just what they looked like: the gate searches their
           # source for names this fix removes, and it has no database handle of its own.
           **({"sibling_roots": _all_parts} if len(_all_parts) > 1 else {}),
           "fix_branch": fix_branch, "fix_session_id": session_id,
           "baseline_build": baseline_build,
           **({"baseline_findings": baseline_findings} if baseline_findings is not None else {})}
    # A user-triggered Retry of a gate-REJECTED proposal: feed the recorded reason back (route-back) and
    # refresh the self-repair budget, so the retry is informed instead of repeating the same failure.
    last_gate = src.pop("last_gate", None)
    if last_gate:
        src["repair_feedback"] = gate_feedback(last_gate)
    if not self_repair:
        # A human pressing Fix is a deliberate NEW attempt, so it gets the whole budget. This used to
        # depend on a `last_gate` happening to be sitting there: once a self-repair chain had already
        # converted its history into `repair_feedback`, the next manual run inherited the exhausted
        # count and a single rejection ended it terminally. The recorded reason still rides along —
        # refreshing the budget must not throw away WHY the last attempt failed.
        src["attempts"] = 1
    # Write ONLY this proposal. `proposals` was read before several minutes of awaits above, so saving
    # the whole list back would undo any dispatch that landed in the meantime.
    # `last_gate` is consumed here: it became `repair_feedback` above, and leaving it on disk would
    # replay the same stale rejection on the next dispatch.
    store.update(proposal_id, status="in_progress", source=src, drop=("last_gate",))
    proposal.source = src            # the directive below is built from this object, not from disk
    skill = "improve-code" if proposal.tier == "subjective" else "harden"
    directive = build_fix_directive(proposal.to_dict(), pkg_manager=detect_pkg_manager(root))
    directive += (f"\n\nYou are ALREADY on a fresh working branch (`{fix_branch}`) based on the team's "
                  f"integration branch — do not switch branches; make your change and commit here.")
    # Give the work back BEFORE handing the tree over, not in the caller's `finally` after it.
    # `enqueue` notifies the queue worker, which is a separate task: it can start the run on the very
    # next await, and `prepare_fix` would then measure a tree the pop had not reached yet, take the
    # fix branch clean, and have the user's changes land ON that branch a few milliseconds later —
    # where `finalize_fix` commits them into the PR. The caller's `finally` still runs and is still
    # the guarantee for every other exit; `give_back` is idempotent, so the second call is a no-op.
    back = await give_back(aside, root, run_command=run_command)
    await engine.enqueue(session_id, project_id, directive, force_skill=skill, verify=True)
    return with_restore_note({"ok": True, "session_id": session_id, "status": "in_progress"}, back)


# How much diff the reviewer gets. Past this the run stops being a review and becomes a reading
# exercise the model will skim — better to say plainly that it was cut than to pretend it saw it all.
_MAX_DIFF_CHARS = 60_000


async def dispatch_review_run(db, engine, project_id: str, proposal_id: str, *,
                              run_command: Callable[[list[str], str], Awaitable[str]]) -> dict:
    """Review a DELIVERED fix independently: read the diff, judge it, report findings.

    Runs as a queued session like every other dispatch here. It is deliberately not an
    `llm.complete` call — a direct completion has no timeout, no context accounting and no
    transcript, which is exactly why deep research's synthesis stalls silently."""
    from glyph.improve.merge import diff_fix
    from glyph.improve.prepare import fix_branch_for
    from glyph.improve.review_findings import REVIEW_OUTPUT_CONTRACT

    store = ProposalStore(project_dir(project_id))
    proposal = next((p for p in store.load() if p.id == proposal_id), None)
    if proposal is None:
        return {"ok": False, "session_id": None, "error": "no such proposal"}
    if proposal.status != "delivered":
        return {"ok": False, "session_id": None,
                "error": "only a delivered fix can be reviewed — there is no finished change yet"}
    # `proposal` — not just the project. `_root_for` without it takes the parts branch
    # with want="" and returns None for every project that has parts, so this action was
    # dead on a multi-repo project while the directory it wanted is named precisely.
    root = await _root_for(db, project_id, proposal)
    if not root:
        return {"ok": False, "session_id": None, "error": "no project directory"}
    # No dirty-tree refusal here any more, and deliberately no set-aside either. This function never
    # touches the working tree — it reads a diff between two refs and enqueues a session. The reason
    # the refusal existed is real but it belongs to the RUN: `prepare_fix` checks out the fix branch
    # (the reviewer has to read the post-fix source) and that checkout fails on a dirty tree, which
    # is where the run died with "refusing to run the fix on the wrong branch". `prepare_fix` now
    # sets the user's work aside before that checkout and `finalize_review` gives it back, so
    # blocking someone here — hours before the run — bought nothing and cost them their edit.
    diff = (await diff_fix(root, proposal.to_dict(), run_command=run_command) or "").strip()
    if not diff:
        # An empty diff means the branch holds nothing (or the branch is gone). Asking a model to
        # review nothing yields confident nonsense, so refuse and say why.
        return {"ok": False, "session_id": None,
                "error": "this fix's branch has no diff to review — there are no changes"}
    truncated = len(diff) > _MAX_DIFF_CHARS
    if truncated:
        diff = diff[:_MAX_DIFF_CHARS]

    # Where the user is standing right now. The engine's `prepare_fix` checks out the fix branch for
    # every run that carries a proposal id — a review included — and `finalize_fix`, the only place
    # that restores, returns early for a review. So the way back has to be recorded here or the
    # checkout is silently left parked, and the NEXT dispatch for another proposal then records THAT
    # branch as "the branch to return to" (the failure the comments above exist to prevent).
    # Its own key: `orig_branch` belongs to the fix flow and must not be overwritten by a review.
    orig_branch = await _current_ref(run_command, root)
    fix_branch = fix_branch_for(proposal_id, proposal.category)
    if orig_branch == fix_branch:
        # The checkout is ALREADY parked here — what a review (or a fix) that died before its
        # finalize ran leaves behind. Recording the fix branch as the way back makes the restore a
        # permanent no-op, and the next dispatch for another proposal then inherits this branch as
        # ITS way back. Same order of preference as `dispatch_fix_run`'s guard: the previous good
        # record, then the repo's own default, and refuse rather than guess — guessing wrong strands
        # the checkout on a fix branch for good.
        previous = (proposal.source or {}).get("orig_branch") or ""
        orig_branch = (previous if previous and previous != fix_branch
                       else await _default_branch(run_command, root))
        if not orig_branch or orig_branch == fix_branch:
            return {"ok": False, "session_id": None,
                    "error": f"the checkout is parked on '{fix_branch}' and I can't tell which "
                             f"branch to put you back on afterwards — switch back to your working "
                             f"branch first, then start the review"}

    session_id = uuid.uuid4().hex
    await db.create_session(session_id, project_id, f"Review: {proposal.title}"[:80],
                            kind="review", proposal_id=proposal_id)
    await db.set_session_working_dir(session_id, root)
    # `review_diff_truncated` travels to `finalize_review`, which puts it on `source.review` and into
    # the notification title. Telling only the model is not enough: a cut diff can hide the defect in
    # its tail, and the run would then report itself "clean" — the false all-clear the spec forbids.
    store.update(proposal_id, source={"review_session_id": session_id,
                                      "review_orig_branch": orig_branch,
                                      "review_diff_truncated": truncated})

    directive = (
        f"Review this finished change the way you would review a colleague's pull request. You are "
        f"NOT fixing anything — you cannot write files or run commands, and that is deliberate.\n\n"
        f"WHAT IT WAS MEANT TO DO\n"
        f"Title: {proposal.title}\n"
        f"Why: {proposal.rationale}\n"
        f"Planned change: {proposal.planned_change}\n\n"
        f"THE DIFF"
        + ("  (truncated — this is the first part of a large diff)\n" if truncated else "\n")
        + f"```diff\n{diff}\n```\n\n"
        f"Judge three things, in this order:\n"
        f"1. Does it do what it was meant to do?\n"
        f"2. Is it correct — will it work at runtime, on the paths the diff does not show? Read the "
        f"surrounding files with the `files` tool to check how the changed code is actually called. "
        f"The worst defects are never visible in the diff alone.\n"
        f"3. Does it fit this codebase's conventions?\n\n"
        + REVIEW_OUTPUT_CONTRACT
    )
    await engine.enqueue(session_id, project_id, directive, verify=False)
    return {"ok": True, "session_id": session_id, "error": ""}


async def _explore_is_live(db, proposal) -> bool:
    """Is a previously dispatched investigation for this proposal still going? Same shape as
    `_lease_is_live`: the record is only meaningful while its session is actually running, so a
    stopped or deleted session must not block a fresh Explore forever."""
    sid = (getattr(proposal, "source", None) or {}).get("explore_session_id")
    if not sid:
        return False
    session = await db.get_session(sid)
    return bool(session) and session.get("status") in ("running", "queued")


async def dispatch_explore_run(db, engine, project_id: str, proposal_id: str, *,
                               run_command: Callable[[list[str], str], Awaitable[str]]) -> dict:
    """Investigate ONE proposal before anyone commits to fixing it: read-only, no edits, no commits,
    no branches. Same three moves as `dispatch_review_run` — create_session with the gating kind, set
    the working directory, enqueue the directive — and the same `_root_for` discipline `dispatch_fix_run`
    uses: a multi-repo project whose proposal names no part is refused rather than guessed at,
    because investigating the wrong repository would be worse than useless — the report would then be
    confidently wrong.

    Offered on every tier, `advisory` included: an advisory proposal can never be Fixed, but whether
    its premise holds and whether it is worth pursuing by hand is exactly what this answers.

    `run_command` is accepted (not used) to match the shape of every other dispatcher here and so a
    future check that needs it (e.g. a working-tree read) can be added without changing the signature
    every caller already uses."""
    from glyph.improve.explore_findings import EXPLORE_OUTPUT_CONTRACT

    store = ProposalStore(project_dir(project_id))
    proposal = next((p for p in store.load() if p.id == proposal_id), None)
    if proposal is None:
        return {"ok": False, "session_id": None, "error": "no such proposal"}
    if await _explore_is_live(db, proposal):
        return {"ok": False, "session_id": None,
                "error": "an investigation is already running for this proposal"}
    root = await _root_for(db, project_id, proposal)
    if not root:
        return {"ok": False, "session_id": None, "error": "no project directory"}

    session_id = uuid.uuid4().hex
    await db.create_session(session_id, project_id, f"Explore: {proposal.title}"[:80],
                            kind="explore", proposal_id=proposal_id)
    await db.set_session_working_dir(session_id, root)
    store.update(proposal_id, source={"explore_session_id": session_id})

    directive = (
        f"Investigate this proposal before anyone commits to fixing it. You are NOT fixing "
        f"anything — but you may read AND run things to find out. What you must not do is change "
        f"the code: no edits, no commits, no branches, no pushes. Leave the checkout exactly as you "
        f"found it; it is the user's, and a shift refuses to start on a tree someone dirtied.\n\n"
        f"THE PROPOSAL\n"
        f"Title: {proposal.title}\n"
        f"Category: {proposal.category}   Area: {proposal.area or 'repo-wide'}\n"
        f"Why it was proposed: {proposal.rationale}\n"
        f"What it suggests doing: {proposal.planned_change}\n\n"
        f"Answer three questions, in this order, by actually CHECKING — not by reasoning about it. "
        f"You have `files` and `code_search` to read, `search` for the web, and `shell`/`python` to "
        f"run things. Running is usually the shortest route to the truth and always the more "
        f"reliable one.\n"
        f"1. PREMISE — is what this proposal claims actually true in this codebase, right now? Read "
        f"the file(s) it names (or find the relevant ones if it doesn't) and check, don't assume the "
        f"scan was right. Two ways a premise goes wrong that reading alone will not catch:\n"
        f"   - It turns on how a DEPENDENCY behaves. Open that dependency's own code under "
        f"`node_modules`/`vendor` (`code_search` skips those, so give `files` the path directly), or "
        f"simply run it: one line of `node -e` or `php -r` settles what an hour of reasoning will "
        f"not.\n"
        f"   - It is a COUNT. Re-run the count and LOOK at what it matched. \"514 error "
        f"suppressions\" was a real number counting docblock tags.\n"
        f"   Put what you ran or opened in `checked_by`. If you only reasoned, leave it empty and "
        f"say so — a weaker answer honestly labelled beats a confident one nobody can weigh.\n"
        f"2. SCOPE — if the premise holds, what would the change actually touch: which files, how "
        f"far does it reach?\n"
        f"3. PROOF — how would you know it worked? Not \"tests pass\" in the abstract — name the "
        f"concrete test or check a fix should add or run, specific enough that a gate could enforce "
        f"it later. A recommendation from a review usually leaves this out, and without it nobody "
        f"can verify a fix.\n\n"
        + EXPLORE_OUTPUT_CONTRACT
    )
    await engine.enqueue(session_id, project_id, directive, verify=False)
    return {"ok": True, "session_id": session_id, "error": ""}


#: The status of a finding handed to a plan. Not open: it does not wait for the person's decision
#: (the cap counts only `proposed`), autopilot never picks it, and scans keep it like any other
#: non-proposed item. `source.plan_session_id` names the session that holds the plan.
PLANNED = "planned"

#: Where Plan may be pressed from — the statuses the board offers it on, plus a planned card whose
#: session is gone (so the plan can be made again) and a card set aside for now.
_PLANNABLE = {"proposed", "failed", "needs_manual", "deferred", PLANNED}


def _where_seen(proposal) -> str:
    """The evidence as `part/file:line`, comma-separated — the sites, else the single citation in
    `source`, else a plain statement that none was recorded (a finding about an absence has none)."""
    def cite(part: str, file: str, line) -> str:
        where = f"{part}/{file}" if part else file
        return f"{where}:{line}" if line not in (None, "") else where

    rows = []
    for s in proposal.sites or []:
        if isinstance(s, dict) and str(s.get("file") or "").strip():
            rows.append(cite(str(s.get("part") or ""), str(s["file"]), s.get("line")))
    if not rows:
        src = proposal.source or {}
        if str(src.get("file") or "").strip():
            rows.append(cite(proposal.part or "", str(src["file"]), src.get("line")))
    return ", ".join(rows) if rows else "not recorded"


def plan_directive(proposal) -> str:
    """The task text a plan run starts from. English; the model answers in the person's language."""
    return (
        "Plan this approved finding as a task tree. Build nothing yet.\n\n"
        f"Finding: {proposal.title}\n"
        f"Why: {proposal.rationale}\n"
        f"What should change: {proposal.planned_change}\n"
        f"Where it was seen: {_where_seen(proposal)}\n"
        f"Repositories: {', '.join(_parts_of(proposal)) or 'this one'}\n\n"
        "Order the work so every intermediate state still works; give each task its acceptance "
        "and a machine check where a command can decide it."
    )


async def dispatch_plan_run(db, engine, project_id: str, proposal_id: str) -> dict:
    """Plan an approved finding too large for one pull request.

    A new session in the project, working in the proposal's repository (`_root_for`), whose first
    task is the finding itself run with the `plan-task` skill: it writes a task tree and builds
    nothing — running that tree is the person's next decision, through the existing Run plan.

    The session carries NO proposal link on purpose. To the engine a session with a proposal id is a
    fix run: `prepare_fix` checks out a fix branch for it and the finalize tail gates it. A plan
    branches nothing and has nothing to gate; the proposal points at the session instead
    (`source.plan_session_id`).

    Idempotent. A second press returns the plan already made. Two presses at once make one. The
    session row is created FIRST, and only then claimed: re-reading the ledger and writing `planned`
    with the new id, with no await in between. Claiming first and creating after left a window in
    which the id named a session that did not exist yet, so a second press read it as a deleted plan
    and made another. Whichever press claims second finds the first one's id, deletes its own row,
    and returns the first.

    A plan run that could not be queued rolls the proposal back to what it was, and removes the
    session: a card reading "Planned" over a plan nobody will write is a lie with a link on it."""
    store = ProposalStore(project_dir(project_id))
    proposal = next((p for p in store.load() if p.id == proposal_id), None)
    if proposal is None:
        return {"ok": False, "session_id": None, "status": "invalid", "error": "no such proposal"}
    seen = str((proposal.source or {}).get("plan_session_id") or "")
    if seen and await db.get_session(seen):
        return {"ok": True, "session_id": seen, "status": PLANNED, "error": "", "already": True}
    if path_for(proposal) != "plan":
        return {"ok": False, "session_id": None, "status": "invalid",
                "error": "small enough for one pull request — fix it instead"}
    if proposal.status not in _PLANNABLE:
        return {"ok": False, "session_id": None, "status": "invalid",
                "error": f"this finding is '{proposal.status}' — there is nothing to plan"}
    root = await _root_for(db, project_id, proposal)
    if not root:
        return {"ok": False, "session_id": None, "status": "invalid", "error": "no project directory"}

    session_id = uuid.uuid4().hex
    await db.create_session(session_id, project_id, f"Plan: {proposal.title}"[:80])
    await db.set_session_working_dir(session_id, root)

    # The claim. No await from the re-read to the update.
    current = next((p for p in store.load() if p.id == proposal_id), None)
    claimed = str(((current.source if current else None) or {}).get("plan_session_id") or "")
    if current is None or (claimed and claimed != seen):
        await db.delete_session(session_id)
        if current is None:
            return {"ok": False, "session_id": None, "status": "invalid", "error": "no such proposal"}
        return {"ok": True, "session_id": claimed, "status": PLANNED, "error": "", "already": True}
    before = current.status
    store.update(proposal_id, status=PLANNED, source={"plan_session_id": session_id})

    try:
        queued = await engine.enqueue(session_id, project_id, plan_directive(proposal),
                                      force_skill="plan-task")
        error = "" if queued is not False else "the plan run could not be queued"
    except Exception as exc:                      # noqa: BLE001 — rolled back and reported below
        error = f"the plan run could not be queued: {exc}"
    if error:
        store.update(proposal_id, status=before,
                     **({"source": {"plan_session_id": seen}} if seen else {}),
                     drop=() if seen else ("plan_session_id",))
        await db.delete_session(session_id)
        return {"ok": False, "session_id": None, "status": "invalid", "error": error}
    return {"ok": True, "session_id": session_id, "status": PLANNED, "error": ""}


def settle_planned_findings(project_dir_path: str, session_id: str) -> list[str]:
    """A plan run finished with its whole task tree done: the findings it was made for are done too.

    Without this a planned card read "Planned" forever after the work it planned had shipped. The
    finding moves to `delivered` — the status a finished fix gets — and is tallied as ACCEPTED in the
    outcome history, the way merging a fix is: the person approved it by pressing Plan and again by
    running the plan, so clearing it must never read as a rejection. `source.plan_done` marks it as a
    plan's delivery, which has no fix branch to merge, diff or review.

    Returns the ids it settled. Best-effort on the outcome tally, like every other writer of it."""
    store = ProposalStore(project_dir_path)
    settled = [p for p in store.load()
               if p.status == PLANNED and (p.source or {}).get("plan_session_id") == session_id]
    for p in settled:
        store.update(p.id, status="delivered", source={"plan_done": True})
        try:
            from glyph.steward.outcomes import OutcomeStore
            OutcomeStore(project_dir_path).record(p.category, True)
        except Exception:                          # noqa: BLE001 — the tally is advisory
            pass
    return [p.id for p in settled]


def _initiative_directive(proposal: dict, branch: str) -> str:
    src = proposal.get("source", {})
    gap = src.get("gauntlet_gap")
    if gap:
        # A gauntlet round: the feature already exists on `branch` and a fresh critic judged it against
        # the project's quality reference. Continue the SAME branch and close the one named gap — a new
        # branch (or a rebuild) would throw away the work the previous rounds already got right.
        return (f"Continue the feature on the EXISTING git branch `{branch}` (check it out first; do "
                f"not create a new branch and do not start over): {proposal.get('title')}.\n\n{gap}\n\n"
                f"Keep the FULL test suite and the build/typecheck GREEN, and commit on `{branch}`. Do "
                f"NOT merge, push, or switch back to the original branch.")
    return (
        f"Build this product initiative as a real feature, end to end, on a NEW git branch named "
        f"`{branch}` (create it from the current branch first): {proposal.get('title')}.\n"
        f"Why it matters (serves the site's goal): {proposal.get('rationale', '')}\n"
        f"What to build: {proposal.get('planned_change', '')}\n"
        f"NEVER SPEAK FOR A REAL CLIENT. This is a live site for a real business. Do not write client "
        f"names or logos, testimonials, quotes, reviews, ratings, awards, press mentions, headcounts, or "
        f"revenue/performance figures unless that exact material already exists in this repository — an "
        f"invented one is a false claim about real people, and a real one you weren't given is theirs to "
        f"publish, not yours.\n"
        f"Case studies and example work ARE allowed — as ARCHETYPES. Write them as TYPICAL APPROACH "
        f"pieces for a KIND of customer — \"for an online shop we usually…\", \"for a car dealer…\", "
        f"\"for a hairdresser…\" — with no named or identifiable client, no logo, no quote, and no figure "
        f"presented as an achieved result. Say plainly on the page that these describe how the team "
        f"typically works, not specific engagements. That respects real clients' privacy and is honest "
        f"content in its own right.\n"
        f"Guidance: touch whatever files the feature genuinely needs (this is a feature, not a scoped "
        f"fix), follow the project's existing conventions and design system, and keep the FULL test "
        f"suite and the build/typecheck GREEN (add tests where it makes sense). Commit your work on the "
        f"`{branch}` branch. Do NOT merge, push, or switch back to the original branch — a human will "
        f"review the branch and decide. If the feature is large, break it down and build it piece by piece.")


async def dispatch_initiative_build(db, engine, project_id: str, proposal_id: str, *,
                                    run_command: Callable[[list[str], str], Awaitable[str]],
                                    unattended: bool = False) -> dict:
    """Autonomously BUILD a goal-gap initiative (a feature) on its own branch for human accept/reject.
    Like dispatch_fix_run but: builds a feature (no scope skill), on a deterministic `initiative/<id>`
    branch the model creates, verify=True so the floor gate (build+suite+boot) runs in finalize."""
    store = ProposalStore(project_dir(project_id))
    proposals = store.load()
    proposal = next((p for p in proposals if p.id == proposal_id), None)
    if proposal is None or proposal.category != "initiative":
        return {"ok": False, "session_id": None, "status": "invalid", "error": "no such initiative"}
    if proposal.status == "in_progress":
        return {"ok": False, "session_id": None, "status": "in_progress",
                "error": "this initiative is already being built"}
    # `proposal` — not just the project. `_root_for` without it takes the parts branch
    # with want="" and returns None for every project that has parts, so this action was
    # dead on a multi-repo project while the directory it wanted is named precisely.
    root = await _root_for(db, project_id, proposal)
    if not root:
        return {"ok": False, "session_id": None, "status": "invalid", "error": "no project directory"}
    preview_url = ((await db.get_project(project_id)) or {}).get("preview_url") or ""
    if not has_verification(root, preview_url):
        store.set_status(proposal_id, "needs_manual")
        return {"ok": False, "session_id": None, "status": "needs_manual",
                "error": "no way to verify the build here — add a build/lint script or set a preview URL"}
    # Same set-aside as `dispatch_fix_run`, for the same reason and with the same limit: this
    # function checks out the working line and reads HEAD as the initiative's base, so it has to
    # stand in a clean tree — but the BUILD starts later, and `prepare_fix` covers that window.
    return await on_a_clean_tree(
        root, lambda aside: _build_initiative_on_clean_tree(
            db, engine, project_id, proposal_id, proposal, proposals, store, root, aside,
            run_command=run_command, unattended=unattended),
        run_command=run_command, why="an initiative build",
        refusal_extra={"session_id": None, "status": "dirty"},
        hazard="so this build would have carried your changes onto its branch. Commit or stash them "
               "and try again.")


async def _build_initiative_on_clean_tree(db, engine, project_id: str, proposal_id: str, proposal,
                                          proposals, store, root: str, aside: dict, *,
                                          run_command: Callable[[list[str], str], Awaitable[str]],
                                          unattended: bool) -> dict:
    """The body of `dispatch_initiative_build`, once the tree is guaranteed clean. Split out for the
    same reason as `_dispatch_fix_on_clean_tree`: one try/finally beats a restore at every exit."""
    # An initiative is built on the project's working line like everything else: Build is a button a
    # human presses, so nothing has run the shift's recovery and the checkout can be sitting on the
    # default branch — the feature would then be cut from code the line has already moved past, and
    # its PR would target the wrong branch.
    line = await _work_branch(db, project_id)
    if line:
        moved = await ensure_on_work_branch(run_command, root, line)
        if not moved["ok"]:
            return {"ok": False, "session_id": None, "status": "needs_manual",
                    "error": moved["error"]}
    base_ref = await _git(run_command, ["rev-parse", "HEAD"], root) or "HEAD"
    orig_branch = line or await _git(run_command, ["rev-parse", "--abbrev-ref", "HEAD"], root)
    branch = f"initiative/{proposal_id}"
    session_id = uuid.uuid4().hex
    await db.create_session(session_id, project_id, f"Build: {proposal.title}"[:80], proposal_id=proposal_id)
    await db.set_session_working_dir(session_id, root)
    if unattended:
        await engine.set_unattended(session_id, True)
    proposal.source = {**(proposal.source or {}), "base_ref": base_ref, "orig_branch": orig_branch,
                       "initiative_branch": branch, "fix_session_id": session_id}
    proposal.status = "in_progress"
    store.save(proposals)
    # Before the enqueue, for the reason `_dispatch_fix_on_clean_tree` spells out: the queue worker
    # is a separate task and can start the build on the next await.
    back = await give_back(aside, root, run_command=run_command)
    await engine.enqueue(session_id, project_id, _initiative_directive(proposal.to_dict(), branch),
                         verify=True)
    return with_restore_note({"ok": True, "session_id": session_id, "status": "in_progress"}, back)
