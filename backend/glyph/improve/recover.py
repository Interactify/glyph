"""Release work — and give back work — that a restart left mid-flight.

Two recoveries, one seam, because they answer the same question from opposite ends: what did the
last Glyph leave behind that nothing alive will ever come back for? `release_stuck_fixes` frees the
PROPOSAL; `recover_set_aside_work` frees the PERSON'S OWN uncommitted changes.

A proposal is `in_progress` only while its fix run works. If that run is interrupted — the user
stops it, the server restarts, the machine reboots — nothing clears the status. The card reads
"Fixing…" forever, and `in_progress` is not in the set that offers Fix, so the only action left is
Dismiss: throw the work away rather than retry it.

It is not one card either. `merge_proposal` and `open_proposal_pr` both refuse while ANY proposal
is `in_progress`, so a single stuck item blocks delivery for the whole board.

At startup nothing is running, by definition. That is the same reasoning the process and session
cleanups already apply next to this one in the server's lifespan.

It goes back to `proposed`, not `failed`. This used to record `failed` on the grounds that a cut-off
try IS what happened and should not read as "nobody has tried this" — true, but it cost more than it
said. Nothing JUDGED that fix: no gate ran, no verdict exists. `failed` is also outside the set
autopilot picks from, so every item interrupted by closing Glyph mid-shift was silently dropped out
of the autonomous queue and could only come back by a human pressing Retry and waiting for that run
to finish. Closing a laptop is not a verdict. The distinction survives in the `interrupted` marker,
where the board can show it without also meaning "autopilot must not touch this".
"""
from __future__ import annotations

from datetime import datetime, timezone
import uuid

from glyph.knowledge.improve import ProposalStore


def release_stuck_fixes(project_dir: str, *, now: str | None = None) -> int:
    """Put this project's interrupted fixes back in the queue. Returns how many moved.

    The `interrupted` marker is what tells a later reader — and the card — that this one was cut
    off rather than never attempted, so the honesty of the record does not depend on the status."""
    store = ProposalStore(project_dir)
    proposals = store.load()
    stamp = now or datetime.now(timezone.utc).isoformat()
    moved = 0
    for p in proposals:
        if p.status == "in_progress":
            p.status = "proposed"
            p.source = {**(p.source or {}), "interrupted": True, "interrupted_at": stamp}
            moved += 1
    if moved:
        store.save(proposals)
    return moved


async def project_roots(db, project: dict) -> list[str]:
    """Every working tree this project's fixes can run in.

    Deliberately the same three places `dispatch._root_for` looks, in the same order — the part's
    root, the project's own, and a session's working directory — because a sweep that looks anywhere
    else than where fixes actually run is a sweep that finds nothing. A multi-repo project's fix runs
    in the PART's repository, and a project with no root_dir at all falls back to a session's working
    dir; either one missing from this list is a set-aside nobody ever comes back for.

    Never raises: a project whose parts or sessions cannot be read still contributes its own root
    rather than taking the whole start-up sweep down with it."""
    project_id = str(project.get("id") or "")
    roots = [str(project.get("root_dir") or "")]
    for reader in (lambda: db.list_parts(project_id), lambda: db.list_sessions(project_id)):
        try:
            roots += [str(r.get("root_dir") or r.get("working_dir") or "") for r in await reader()]
        except Exception:
            pass
    seen, out = set(), []
    for r in roots:
        if r and r not in seen:
            seen.add(r)
            out.append(r)
    return out


async def recover_set_aside_work(db, project_id: str, roots, *, run_command,
                                 project_dir: str = "") -> list[dict]:
    """Give back uncommitted work an orphaned set-aside is still holding, and SAY SO. One entry per
    outcome, in the order found.

    Every exit that reaches Python is already covered: a run that returns gives the work back, and a
    run that raises is caught by the queue worker, which calls `restore_after_crash`. A process that
    is KILLED reaches none of them. The stash entry survives — that part is right, and deliberate —
    but nothing tells the person it is there. They restart, see a clean tree, and their work is gone
    from view; recovering it means `git stash list` in a terminal, which is the leave-the-app problem
    the whole feature exists to remove. Out of sight is the same harm as lost.

    At startup nothing is running, by definition — the same reasoning `release_stuck_fixes` above
    applies, and the reason this can safely treat every set-aside it finds as abandoned.

    Three things it will not do, and the first two are the same rule from opposite ends: work a
    person put in the stash is not abandoned, whichever way they put it there. It will not touch a
    stash they made with plain `git stash` — only entries carrying `setaside.MARKER` are Glyph's to
    return, and popping someone's own half-finished work into a tree they did not expect it in is a
    fresh harm rather than a repair. It will not touch one they made THROUGH Glyph either, from the
    source-control bar's Set aside: `orphans` excludes anything carrying `setaside.BY_HAND_TAG`,
    because they are coming back for that themselves and a sweep that popped it would undo a
    deliberate action at the next restart, silently. (That work is not left invisible instead — the
    bar lists it and puts it back on a press.) And it will not drop an entry it could not restore —
    a conflicted pop keeps the entry and the notification names it, exactly as on every other path
    here.

    Announced either way, and the two announcements are different: work that is BACK is an
    explanation the person is owed (they left believing their edits were in the tree), and work still
    in a stash is an `error`, because they have to act. Silence on an ordinary start, though — this
    runs every time, and a notification that means nothing trains someone to ignore the one that
    matters."""
    from glyph.improve.setaside import give_back, orphans

    out: list[dict] = []
    for root in roots or []:
        if not root:
            continue
        try:
            found = await orphans(root, run_command=run_command)
        except Exception:                    # one unreadable repository must not stop the sweep
            continue
        for entry in found:
            try:
                back = await give_back(entry, root, run_command=run_command)
            except Exception as exc:
                back = {"restored": False, "kept": True, "ref": entry.get("ref", ""),
                        "error": f"your uncommitted work could not be put back: {exc}. It is still "
                                 f"in `git stash list` as {entry.get('ref', '')} "
                                 f"(\"{entry.get('message', '')}\")."}
            if not (back.get("restored") or back.get("kept")):
                continue                     # already gone — nothing happened, so nothing to report
            back = {**back, "root": root, "token": entry.get("token", "")}
            out.append(back)
            await _announce(db, project_id, root, back)
            if back.get("restored") and project_dir:
                _forget_set_aside(project_dir, entry.get("token", ""))
    return out


async def _announce(db, project_id: str, root: str, back: dict) -> None:
    """Put the outcome where the person will actually see it. Best-effort: a notification that
    cannot be written must not cost them the restore that already succeeded."""
    if back.get("restored"):
        kind, title = "improve", "Your uncommitted work has been put back"
        body = (f"Glyph stopped in the middle of a fix while your uncommitted changes were set "
                f"aside, so nothing was left running to give them back. They have been restored in "
                f"{root}.")
    else:
        kind, title = "error", "Your uncommitted work is still in a stash"
        body = f"{back.get('error') or 'it could not be restored'}\n\nRepository: {root}"
    try:
        await db.add_notification(uuid.uuid4().hex, project_id, kind, title, body, source="improve")
    except Exception:
        pass


def _forget_set_aside(project_dir: str, token: str) -> None:
    """Drop a restored set-aside from the proposal that recorded it.

    `prepare_fix` writes it there so a later call can give the work back; once the work IS back the
    record is a lie, and `restore_after_crash` would go on reporting about a stash that no longer
    exists. Matched by TOKEN, so a proposal holding a DIFFERENT (still live) set-aside is untouched."""
    try:
        store = ProposalStore(project_dir)
        for p in store.load():
            aside = (p.source or {}).get("set_aside") or {}
            if token and aside.get("token") == token:
                store.update(p.id, source={}, drop=("set_aside",))
    except Exception:
        pass
