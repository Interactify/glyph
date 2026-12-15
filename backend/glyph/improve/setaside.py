"""Set a person's uncommitted work aside for the length of a fix, and give it back afterwards.

Improve used to REFUSE outright on a dirty tree — "commit or stash them first" — and the refusal's
reason was a good one: a fix is cut from the checkout the user is standing in, uncommitted changes
travel across `git checkout -b`, and `finalize_fix` then commits whatever is left in the tree onto
the fix branch. The user's half-finished work would go out in the PR under someone else's title.

But the remedy was wrong. Someone mid-edit had to leave the app and commit work they were not
finished with before Glyph would fix anything. So: set the work aside, work on a clean tree, give it
back. `git stash push --include-untracked` / `git stash pop`, with three things this module exists to
get right:

  * The entry is found by TOKEN, never by position. `stash@{0}` is whatever was stashed most
    recently, and a person is free to stash their own work while a fix sits in the queue.
  * Nothing is assumed. `run_command` returns stdout and drops the exit code (server.py::_run_command),
    so "the command ran" is not evidence that it worked — every step here is verified by asking git
    what is true afterwards.

Losing a person's uncommitted work is the one outcome this feature must make impossible. So when a
restore does not complete, the stash entry STAYS, and the caller is handed its ref and message to put
in front of the user. A kept stash is recoverable by hand; a dropped one is not.
"""
from __future__ import annotations

import uuid

#: On every set-aside stash subject, so `give_back` can recognise its own entry among the user's.
MARKER = "glyph-set-aside"

#: On the subject of an entry a PERSON put there themselves, from the source-control bar's Set aside
#: button — as its own WORD, immediately after the token, so it can be READ.
#:
#: It has to be structure rather than prose because two features meet here and mean opposite things
#: by the same stash. `why` is free text for the person to recognise their entry by; the startup
#: sweep needs to make a decision. The sweep exists to rescue work a KILLED run abandoned — nothing
#: alive is coming back for that — and a deliberate set-aside is the exact opposite: the person IS
#: coming back for it, when it suits them. Popping it at the next start puts changes they removed on
#: purpose back into their tree, uninvited and unannounced. Reading the reason out of the sentence
#: would be the same mistake one grammar change later, so the reason is a token.
BY_HAND_TAG = "by-hand"


async def _out(run_command, args: list[str], root: str) -> str:
    """git stdout, stripped, or "" — never raises. Mirrors dispatch._git."""
    try:
        return (await run_command(["git", *args], root)).strip()
    except Exception:
        return ""


async def uncommitted(root: str, *, run_command, paths: list[str] | None = None) -> str:
    """What is uncommitted in `root` that belongs to the USER, or "" when there is nothing.

    Everything uncommitted is the user's: nothing here exempts a path from being protected. A
    leftover `docs/atlas/` used to be read past, back when Glyph generated it; the atlas is deleted
    and a file sitting there now is an ordinary file in the person's repository, which is precisely
    what this module exists to set aside and give back. Leaving it out meant a tree dirty with only
    that read as "nothing to protect" while the stash pathspec still stashed it — the asymmetry that
    loses work.

    `-uall` is load-bearing for a different reason: without it git collapses an untracked directory
    into one line with a trailing slash, so what is reported is a folder rather than the files in
    it. `describe_uncommitted` passes it for the same reason. What this does NOT cover: a path
    ignored by .gitignore is invisible to git status, so work in an ignored file is neither seen
    here nor set aside — it also never travels onto a branch, which is why that is the right answer
    rather than an oversight.
    """
    spec = ["--", *paths] if paths else []
    return (await _out(run_command, ["status", "--porcelain", "-uall", *spec], root)).strip()


async def _entry(root: str, token: str, *, run_command) -> str:
    """The `stash@{N}` holding the set-aside for `token`, or "" when it is not in the list.

    Looked up by token every single time rather than remembered, because stash refs are POSITIONS:
    a fix can sit in the queue for hours, and one `git stash` by the user in the meantime renumbers
    every entry. Popping the wrong one is precisely the loss this module exists to prevent."""
    if not token:
        return ""
    for line in (await _out(run_command, ["stash", "list"], root)).splitlines():
        ref, _, subject = line.partition(":")
        if MARKER in subject and token in subject:
            return ref.strip()
    return ""


def _read_subject(subject: str) -> tuple[str, bool]:
    """`(token, by_hand)` out of a stash subject, or `("", False)` when it is not one of ours.

    The subject `set_aside` writes is `<MARKER> <token>[ <BY_HAND_TAG>]: …`, so both facts sit at
    fixed positions right after the marker and neither is read out of the prose that follows. An
    entry mentioning the marker but carrying no token is left alone rather than guessed at: popping
    the wrong entry is the loss this module exists to prevent.

    Entries written before the tag existed carry no tag and therefore read as the loop's — which is
    what they were, in all but the handful a person made by hand in that window."""
    words = subject.split()
    if MARKER not in words:
        return "", False
    at = words.index(MARKER)
    token = words[at + 1].rstrip(":") if at + 1 < len(words) else ""
    if not token:
        return "", False
    tagged = at + 2 < len(words) and words[at + 2].rstrip(":") == BY_HAND_TAG
    return token, tagged


async def entries(root: str, *, run_command) -> list[dict]:
    """Every set-aside entry in `root`'s stash list, newest first, as `give_back` states.

    Glyph's own entries are identifiable because the subject carries MARKER. A person is free to
    stash their own work with plain `git stash`, and only what Glyph put there is Glyph's to return.

    The `stashed` key is set so a result can go straight to `give_back`, which re-finds the entry by
    TOKEN rather than trusting the `stash@{N}` position read here — the two calls are separated by a
    pop that renumbers everything after it. `by_hand` says which of the two features put it there."""
    out: list[dict] = []
    for line in (await _out(run_command, ["stash", "list"], root)).splitlines():
        ref, _, subject = line.partition(":")
        if MARKER not in subject:
            continue
        token, by_hand = _read_subject(subject)
        if token:
            out.append({"stashed": True, "token": token, "by_hand": by_hand,
                        "ref": ref.strip(), "message": subject.strip()})
    return out


async def orphans(root: str, *, run_command) -> list[dict]:
    """The set-aside entries in `root` that nothing alive is coming back for.

    Which is precisely what makes this safe to run on a startup sweep, and it is now two exclusions
    rather than one. A stash the PERSON made with plain `git stash` carries no MARKER, so it is not
    Glyph's to return — popping someone's half-finished work into a tree they did not expect it in
    is a fresh harm rather than a repair. And an entry the person made THROUGH GLYPH carries
    BY_HAND_TAG: also theirs, also not abandoned, and the sweep that used to take it undid a
    deliberate action at the next restart. What is left is what a killed run walked away from."""
    return [e for e in await entries(root, run_command=run_command) if not e["by_hand"]]


async def set_aside(root: str, *, run_command, why: str = "a fix", by_hand: bool = False,
                    paths: list[str] | None = None) -> dict:
    """Stash the user's uncommitted work so `root` is clean, and describe what was put where.

    Returns a state dict — pass it to `give_back` to undo, whatever it says. `stashed` False with no
    `error` means there was nothing to set aside (the ordinary case). A non-empty `error` means the
    tree could NOT be made clean and the caller must refuse rather than proceed: the whole point of
    the old refusal was that a fix cut from a dirty tree carries the user's work into its PR, and
    that hazard is unchanged when the stash fails.

    `by_hand=True` marks the entry as the person's own — a deliberate Set aside rather than a bracket
    around a run. It changes nothing about the stash and everything about who is coming back for it:
    the startup sweep leaves a marked one alone. See BY_HAND_TAG.

    `paths` limits it to those files (the Changes tab's Discard): only they are stashed, and "clean"
    then means clean for THEM — the rest of the tree is not this call's to empty."""
    if not root:
        return {"stashed": False, "token": "", "message": "", "ref": "", "error": ""}
    if not await uncommitted(root, run_command=run_command, paths=paths):
        return {"stashed": False, "token": "", "message": "", "ref": "", "error": ""}

    token = uuid.uuid4().hex[:8]
    # `by_hand` is written as a tag, not folded into `why`: the startup sweep reads it. See
    # BY_HAND_TAG for why the difference cannot live in the sentence.
    tag = f" {BY_HAND_TAG}" if by_hand else ""
    message = f"{MARKER} {token}{tag}: your uncommitted work, set aside for {why}"
    await _out(run_command, ["stash", "push", "--include-untracked", "-m", message,
                             *(["--", *paths] if paths else [])], root)
    # Ask git what happened rather than believing the call. Both answers matter and they are
    # different questions: whether an entry now exists (is the work safe?) and whether the tree is
    # clean (may the fix be cut from here?). A `stash push` refused by a pre-push hook, a repository
    # in the middle of a merge, or a git too old for `--include-untracked` with a pathspec all land
    # in the same place — nothing stashed, tree still dirty — and none of them announce themselves.
    ref = await _entry(root, token, run_command=run_command)
    left = await uncommitted(root, run_command=run_command, paths=paths)
    state = {"stashed": bool(ref), "token": token, "message": message, "ref": ref, "error": ""}
    if ref and not left:
        return state
    if ref:
        return {**state, "error": (
            f"only part of your uncommitted work could be set aside — {left.splitlines()[0].strip()}"
            f" and possibly more is still in the tree. The rest is safe in `git stash list` as "
            f"{ref} ({message}).")}
    return {**state, "error": "your uncommitted work could not be set aside (git stash did nothing) "
                              "— nothing was touched"}


async def give_back(state: dict, root: str, *, run_command) -> dict:
    """Put the set-aside work back in `root`. Idempotent, and safe on any state `set_aside` returned.

    Three outcomes, and the caller must be able to tell them apart:
      * restored — the entry is gone from the stash list because git dropped it on a clean pop.
      * kept + conflict — the fix touched the same file the user was editing. git leaves the entry
        in place and writes conflict markers into the tree. Unavoidable, and only on genuine overlap.
      * kept, no conflict — the pop failed for some other reason (a checkout the pop refuses to run
        over, a broken repository). Same rule: the entry stays.

    In every failing case the stash is KEPT and named, because a person can recover a stash by hand
    and cannot recover a dropped one. This never drops an entry itself."""
    if not (state or {}).get("stashed"):
        return {"restored": False, "kept": False, "conflict": False, "ref": "", "error": ""}
    token = str(state.get("token") or "")
    message = str(state.get("message") or "")
    ref = await _entry(root, token, run_command=run_command)
    if not ref:
        # Already given back (this is called twice on some paths, deliberately), or someone dropped
        # it. Both are "there is nothing here to restore" — and saying so beats popping whatever
        # happens to be at stash@{0} instead.
        return {"restored": False, "kept": False, "conflict": False, "ref": "", "error": ""}

    await _out(run_command, ["stash", "pop", ref], root)
    # git drops the entry on a clean pop and keeps it on a conflicted or failed one. That is the
    # oracle — not the command's output, which we cannot read an exit code out of.
    still = await _entry(root, token, run_command=run_command)
    if not still:
        return {"restored": True, "kept": False, "conflict": False, "ref": "", "error": ""}

    unmerged = [p.strip() for p in
                (await _out(run_command, ["diff", "--name-only", "--diff-filter=U"], root)).splitlines()
                if p.strip()]
    where = ", ".join(unmerged[:5]) if unmerged else ""
    detail = (f"it conflicts with the change in {where}" if unmerged
              else "git would not restore it")
    return {"restored": False, "kept": True, "conflict": bool(unmerged), "ref": still,
            "files": unmerged, "message": message,
            "error": (f"your uncommitted work could not be put back — {detail}. Nothing is lost: it "
                      f"is still in `git stash list` as {still} (\"{message}\"). Resolve the files "
                      f"and drop it, or run `git stash pop {still}` again when the tree is clear.")}


async def _plain_git(argv: list[str], cwd: str) -> str:
    """The default runner for `restore_after_crash`: stdout only, the same shape the engine's own
    improve hooks use. Injected in tests; used for real only on the path where the caller (an
    exception handler in the queue worker) has no runner of its own to hand over."""
    import asyncio
    p = await asyncio.create_subprocess_exec(*argv, cwd=cwd, stdout=asyncio.subprocess.PIPE,
                                             stderr=asyncio.subprocess.DEVNULL)
    out, _ = await p.communicate()
    return (out or b"").decode("utf-8", "replace")


async def restore_after_crash(db, session_id: str, working_dir: str = "", *,
                              run_command=None) -> dict:
    """Give back work a run set aside but never got to return, because the run raised.

    `finalize_fix` and `finalize_review` are both in the engine's post-run tail, and an exception
    inside the run skips that tail entirely — the queue worker catches it, marks the session errored
    and moves on. That is the one exit `prepare_fix`'s partner cannot reach, so the worker calls this
    instead. Safe on any session: without a recorded set-aside it does nothing at all.

    What this does NOT do is put the checkout back on the user's branch. A crashed run leaves it
    parked on the fix branch (it always has), so the work is restored as files wherever the tree is
    standing rather than not at all — and if the half-finished run's own edits conflict with it, the
    stash is kept and named exactly as everywhere else."""
    from glyph.knowledge.improve import ProposalStore
    from glyph.improve.prepare import project_dir

    run_command = run_command or _plain_git
    try:
        proposal_id = await db.get_session_proposal(session_id)
        session = await db.get_session(session_id)
    except Exception:
        return {"restored": False, "kept": False, "error": ""}
    if not proposal_id or not session:
        return {"restored": False, "kept": False, "error": ""}
    root = working_dir or str(session.get("working_dir") or "")
    if not root:
        return {"restored": False, "kept": False, "error": ""}
    store = ProposalStore(project_dir(str(session.get("project_id") or "")))
    proposal = next((p for p in store.load() if p.id == proposal_id), None)
    aside = ((proposal.source or {}) if proposal is not None else {}).get("set_aside") or {}
    if not aside.get("stashed"):
        return {"restored": False, "kept": False, "error": ""}

    back = await give_back(aside, root, run_command=run_command)
    if back.get("error"):
        store.update(proposal_id, source={"set_aside_error": back["error"]})
    else:
        store.update(proposal_id, source={}, drop=("set_aside",))
    return back


def with_restore_note(result: dict, back: dict, *, field: str = "error") -> dict:
    """Fold a `give_back` outcome into a dispatcher's result.

    A clean restore is silent — the work simply came back and there is nothing to say. A kept stash
    is the opposite: it is the one thing the user must be told, so it goes into the result under its
    own keys AND into the field the caller's result is actually rendered from. `ok` is left alone on
    purpose: the fix really was dispatched (or merged, or opened as a PR), and reporting it as a
    failure would make the board offer a retry for something that already happened.

    `field` exists because the two families of result in improve/ disagree about the name: dispatch
    and `pr.py` say `error`, `merge.py` says `reason` — and a note written into a key nobody renders
    is the same as not telling anyone."""
    if not back or not back.get("error"):
        return result
    note = back["error"]
    merged = {**result, "set_aside_kept": back.get("ref", ""), "set_aside_error": note}
    existing = str(result.get(field) or "")
    merged[field] = f"{existing} — {note}" if existing else note
    return merged


async def on_a_clean_tree(root: str, body, *, run_command, why: str, hazard: str,
                          field: str = "error", refusal_extra: dict | None = None) -> dict:
    """Run `body()` on a tree made clean by setting the user's work aside, and give it back after.

    The bracket, in one place. There are now five moments that must stand in a clean tree — dispatch,
    an initiative build, a local merge, an autopilot delivery, opening a PR — and each of them checks
    something out immediately afterwards. Writing the same set-aside/try-finally/report dance at each
    of them is how one of the five eventually drifts, and the one that drifts loses a person's work.

    Three obligations it discharges for every caller:

      * A tree that CANNOT be made clean is still refused. The old dirty-tree guard's reason has not
        gone away — it has only stopped being the first answer — and a half-taken stash is given back
        before the refusal returns, or the refusal would be the one path that keeps someone's work.
      * `finally`, not "after the return". These bodies have a dozen exits and can raise between
        them; none of them may walk away holding uncommitted work.
      * A restore that did not complete is REPORTED, in the field the caller renders. `give_back`
        never drops an entry it did not restore, so the work still exists — but a kept stash nobody
        is told about is a stash nobody recovers, which is the same as losing it.

    `body` must not be given the tree before this returns from `set_aside`, and must leave the
    checkout back on the user's branch itself: popping onto a fix branch is where a leftover-capture
    would commit the user's work into someone else's PR. Callers that hand the tree to ANOTHER task
    (dispatch's `enqueue`) call `give_back` inside the body first — it is idempotent, so the bracket's
    own call then finds nothing to do."""
    aside = await set_aside(root, run_command=run_command, why=why)
    if aside.get("error"):
        undone = await give_back(aside, root, run_command=run_command)
        return with_restore_note({"ok": False, **(refusal_extra or {}),
                                  field: f"{aside['error']} — {hazard}"}, undone, field=field)
    try:
        result = await body(aside)
    finally:
        back = await give_back(aside, root, run_command=run_command)
    return with_restore_note(result, back, field=field)
