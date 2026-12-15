"""The rest of an Improve card's controls, inline (plan CLI B3, Tasks 3 and 4).

One handler per action. Each sends exactly the request the web's handler sends
(frontend/src/components/ImprovePanel.tsx, through lib/api.ts) — the same route, the same body (none
for every proposal action but Merge PR) — and says what the web's toast says, with the server's own
error when it gave one. A decision that starts a session offers it through `app._offer_session`,
as B2's Fix does; a log opens its session (`app._open_session`).

A slow action (a run to start, a diff, a push, a merge) waits under `app._busy(...)` with
LONG_SECONDS, never the client's 15 s default.

Where the CLI differs from the web, on purpose:
- Everything that lands or pushes confirms first, with `Keep (recommended)` first and highlighted:
  Merge, Accept / Accept (PR), Open PR, a session task's Open PR (Merge PR confirms in the web too).
  The web merges on one click, but it has no highlighted default a stray Enter can hit; here the
  first decision on a card is the highlighted one, so one Enter must never merge or push.
- Reject confirms first. The web's button does not, but it deletes the feature branch, and every
  destructive action here confirms: `Reject this initiative?` with the button's own title as the
  body ("Discard the feature branch").

This module is imported only when a card's control is chosen.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Awaitable, Callable, Mapping

if TYPE_CHECKING:
    from glyph.cli_session.app import SessionApp
    from glyph.cli_session.improve import BoardRead

from glyph.cli_session.improve import LONG_SECONDS  # noqa: E402 — one bound for every slow step
#: The most diff lines printed; the rest is counted (the app shows the whole diff).
DIFF_LIMIT = 400

# The web's words, each with the line it comes from (ImprovePanel.tsx).
WORDS = {
    # a run started in a session of its own: the toast's lead, then the session is offered
    "review_started": "Review started",                         # :228
    "fix_started": "Fix started",                               # :248
    "takeover_started": "A session to take this over",          # :258
    "build_started": "Building",                                # :307
    "no_review": "Could not start the review",                  # :231
    "no_fix": "Could not start the fix",                        # :251
    "no_takeover": "Could not open a takeover session",         # :261
    "no_build": "Could not start the build",                    # :310
    # back in the queue (:267-302)
    "requeue_q": "Make this fix again?",                        # :273
    "requeue_body": "This fix already passed the gate. Putting it back in the queue discards it "
                    "and builds it again from the current branch — useful when it was cut before "
                    "a sibling fix landed.",                    # :274-275
    "requeued": "Back in the queue — the next autopilot shift will take it",   # :280
    "no_requeue": "Could not put it back in the queue",         # :283
    "brought_back": "Back on the board, waiting for your decision",            # :298
    "no_bring_back": "Could not bring it back",                 # :301
    # file as issue (:313-318)
    "issue_linked": "Linked to existing issue #{n}",
    "issue_filed": "Filed issue #{n}",
    "no_issue": "Could not file the issue",
    # an initiative (:345-355, :960)
    "pr_opened_at": "PR opened: {url}",
    "merged_into_yours": "Merged into your branch",
    "no_accept": "Could not accept",
    "reject_q": "Reject this initiative?",
    "reject_body": "Discard the feature branch",
    "rejected": "Rejected — branch discarded",
    "no_reject": "Could not reject",
    # delivery (:475-504) and a session task's (:194-198)
    "merged": "Merged into your branch",                        # :477
    "set_aside_kept": "Your uncommitted work was kept aside: {name}",
    "merge_failed": "Merge failed",                             # :484
    "pr_opened": "Pull request opened",                         # :489
    "no_pr": "Could not open PR",                               # :489
    "merge_pr_q": "Merge this pull request?",                   # :495
    "merge_pr_body": "Squash-merges the PR into {into} on GitHub and deletes the fix branch. "
                     "Glyph verified this commit locally before opening the PR.",   # :496-497
    "default_branch": "the default branch",                     # :492
    "merge_pr_confirm": "Merge",                                # :498
    "merged_synced": "Merged — your clone is up to date",       # :502
    "merged_not_synced": "Merged (could not refresh your clone)",   # :502
    "delivered": "Delivered",                                   # :196
    # the CLI's own confirms before a landing or a push (see the module docstring); each body is
    # the web button's title where it has one (:967, :975-976, :1172)
    "merge_q": "Merge this fix?",
    "merge_body": "Merges its verified branch into your current branch.",
    "open_pr_q": "Open a pull request for this fix?",
    "open_pr_body": "Pushes its verified branch to GitHub and opens a PR.",
    "accept_q": "Accept this initiative?",
    "accept_body_pr": "Push the branch and open a PR",
    "accept_body": "Merge the branch into your current branch",
    "deliver_q": "Open a pull request for this session's work?",
    "deliver_body": "Pushes {branch} to GitHub and opens a PR.",
    "no_deliver": "Could not deliver",                          # :197
    # the diff (:505-510)
    "no_diff": "(no diff)",
    "diff_more": "… {k} more lines — the app shows the whole diff",
    "no_session_for": "{label}: no session to open",
    "open_pr_busy": "Open PR",
    # the board's Scan, Sweep and Clear (:108-184)
    "scan_found": "Found {shown} proposals{extra}",             # :123
    "scan_none_new": "No new proposals{extra}",                 # :124
    "scan_none": "No proposals found",                          # :124
    "scan_hidden": "{n} hidden — low severity / per-category cap",   # :115
    "scan_swept": "{n} suppressed by a sweep marker",           # :116
    "sweep_label": "Sweep {cat}{part}",                         # :836
    "sweep_q": "Sweep {cat}{where}?",                           # :134
    "sweep_body": "Declares every current finding, in a file unchanged since right now, dealt "
                  "with — future scans stop reporting them. A file touched again after this keeps "
                  "reporting normally, and this never affects dependencies or build findings.",
    "sweep_confirm": "Sweep",                                   # :138
    "swept": "Swept {cat}{where} as of {commit}",               # :142
    "no_sweep": "Could not sweep",                              # :143
    "cleared": "Cleared the {cat}{part} sweep marker",          # :181
    "no_clear": "Could not clear",                              # :182
}

Handler = Callable[["SessionApp", dict, "BoardRead", str], Awaitable[None]]


def _path(app: "SessionApp", p: Mapping, act: str) -> str:
    return f"/api/projects/{app.project['id']}/improve/proposals/{p['id']}/{act}"


def _src(p: Mapping) -> Mapping:
    return p.get("source") if isinstance(p.get("source"), Mapping) else {}


async def _post(app: "SessionApp", p: Mapping, act: str, label: str,
                body: dict | None = None) -> dict:
    """The web's POST for `act`, under a spinner with the long timeout. The answer as a dict (an
    empty one when there was none)."""
    async with app._busy(f"{label}…"):
        answer = await app.api.post(_path(app, p, act), body, timeout=LONG_SECONDS)
    return answer if isinstance(answer, dict) else {}


async def _started(app: "SessionApp", p: dict, act: str, label: str, started: str,
                   refused: str) -> None:
    """A control that starts a run in a session of its own (Review, Fix findings, Take over,
    Build / Rebuild): offered like B2's Fix, or the server's refusal."""
    answer = await _post(app, p, act, label)
    sid = answer.get("session_id")
    if answer.get("ok") and sid:
        await app._offer_session(WORDS[started], str(sid))
    else:
        app._error(str(answer.get("error") or WORDS[refused]))


async def _review(app, p, board, label):
    await _started(app, p, "review", label, "review_started", "no_review")


async def _fix_findings(app, p, board, label):
    await _started(app, p, "fix-findings", label, "fix_started", "no_fix")


async def _takeover(app, p, board, label):
    await _started(app, p, "takeover", label, "takeover_started", "no_takeover")


async def _build(app, p, board, label):
    await _started(app, p, "build", label, "build_started", "no_build")


async def _requeue(app, p, board, label, *, done: str = "requeued", failed: str = "no_requeue"):
    """Queue again / Release / Bring back: the same POST (…/requeue, no body). A delivered fix passed
    the gate: putting it back discards it, so that one asks first (:271-276)."""
    from glyph.cli_session.prompts import WORDS as PW

    if p.get("status") == "delivered" and not await app._confirm(
            WORDS["requeue_q"], PW["make_it_again"], WORDS["requeue_body"]):
        return
    answer = await _post(app, p, "requeue", label)
    if answer.get("ok"):
        app._ok(WORDS[done])
    else:
        app._error(str(answer.get("error") or WORDS[failed]))


async def _bring_back(app, p, board, label):
    await _requeue(app, p, board, label, done="brought_back", failed="no_bring_back")


async def _issue(app, p, board, label):
    answer = await _post(app, p, "issue", label)
    if answer.get("ok"):
        key = "issue_linked" if answer.get("deduped") else "issue_filed"
        app._ok(WORDS[key].format(n=answer.get("issue_number")))
    else:
        app._error(str(answer.get("error") or WORDS["no_issue"]))


async def _accept(app, p, board, label):
    body = WORDS["accept_body_pr" if board.github else "accept_body"]
    if not await app._confirm(WORDS["accept_q"], label, body):
        return
    answer = await _post(app, p, "accept", label)
    if answer.get("ok"):
        app._ok(WORDS["pr_opened_at"].format(url=answer["pr_url"]) if answer.get("pr_url")
                else str(answer.get("reason") or WORDS["merged_into_yours"]))
    else:
        app._error(str(answer.get("error") or answer.get("reason") or WORDS["no_accept"]))


async def _reject(app, p, board, label):
    """The web rejects on one click; Reject deletes the feature branch, so here it confirms first."""
    from glyph.cli_session.prompts import WORDS as PW

    if not await app._confirm(WORDS["reject_q"], PW["improve_reject"], WORDS["reject_body"]):
        return
    answer = await _post(app, p, "reject", label)
    if answer.get("ok"):
        app._ok(WORDS["rejected"])
    else:
        app._error(str(answer.get("error") or WORDS["no_reject"]))


async def _merge(app, p, board, label):
    """Merge a verified fix into the person's branch. A merge can succeed and still fail to give
    back the uncommitted work it set aside (server.merge_proposal answers `ok` WITH `error`): both
    are said — the success, then the error in the warn colour — as the web now does
    (ImprovePanel.tsx:476-479)."""
    if not await app._confirm(WORDS["merge_q"], label, WORDS["merge_body"]):
        return
    answer = await _post(app, p, "merge", label)
    if answer.get("ok"):
        app._ok(WORDS["merged"])
        if answer.get("error"):
            app._say(str(answer["error"]), "warn")
        if answer.get("set_aside_kept"):
            app._note(WORDS["set_aside_kept"].format(name=answer["set_aside_kept"]))
    else:
        app._error(str(answer.get("error") or WORDS["merge_failed"]))


async def _open_pr(app, p, board, label):
    if not await app._confirm(WORDS["open_pr_q"], label, WORDS["open_pr_body"]):
        return
    answer = await _post(app, p, "pr", label)
    if answer.get("ok"):
        app._ok(WORDS["pr_opened"] + (f" · {answer['pr_url']}" if answer.get("pr_url") else ""))
    else:
        app._error(str(answer.get("error") or WORDS["no_pr"]))


async def _merge_pr(app, p, board, label):
    """Merging lands the change for everyone, so it asks first, naming the branch the PR targets:
    the autopilot's working line when one is set, else the default branch (:487-499)."""
    into = str((board.autopilot or {}).get("work_branch") or "") or WORDS["default_branch"]
    if not await app._confirm(WORDS["merge_pr_q"], WORDS["merge_pr_confirm"],
                              WORDS["merge_pr_body"].format(into=into)):
        return
    answer = await _post(app, p, "merge-pr", label, {"strategy": "squash"})
    if not answer.get("ok"):
        app._error(str(answer.get("error") or WORDS["merge_failed"]))
    elif answer.get("synced"):
        app._ok(WORDS["merged_synced"])
    else:
        app._say(WORDS["merged_not_synced"], "warn")


async def deliver_task(app: "SessionApp", t: Mapping) -> None:
    """A session task's Open PR: `POST /api/sessions/{id}/deliver` with its part verbatim ("" too)
    and no issue, as the web's store sends it (store/improve.ts:316-317). It pushes: it confirms
    first."""
    from glyph.cli_session.prompts import WORDS as PW

    if not await app._confirm(WORDS["deliver_q"], PW["improve_open_pr"],
                              WORDS["deliver_body"].format(branch=t.get("branch") or "the branch")):
        return
    async with app._busy(f"{WORDS['open_pr_busy']}…"):
        answer = await app.api.post(f"/api/sessions/{t['session_id']}/deliver",
                                    {"part": t.get("part", ""), "open_issue": False},
                                    timeout=LONG_SECONDS)
    answer = answer if isinstance(answer, dict) else {}
    if answer.get("ok"):
        app._ok(WORDS["pr_opened_at"].format(url=answer["pr_url"]) if answer.get("pr_url")
                else WORDS["delivered"])
    else:
        app._error(str(answer.get("error") or WORDS["no_deliver"]))


async def _diff(app, p, board, label):
    async with app._busy(f"{label}…"):
        answer = await app.api.get(_path(app, p, "diff"), timeout=LONG_SECONDS)
    answer = answer if isinstance(answer, dict) else {}
    if answer.get("ok") is False:
        app._error(str(answer.get("error") or "refused"))
        return
    show_diff(app, str(answer.get("diff") or ""), WORDS["no_diff"])


def show_diff(app: "SessionApp", text: str, empty: str) -> None:
    from glyph.cli_session.render import diff_lines

    app.renderer.say(diff_lines(text, app.renderer.theme, limit=DIFF_LIMIT, empty=empty,
                                more=WORDS["diff_more"]), "improve")


def _opens(key: str) -> Handler:
    """A log (or the finished plan): switch to its session, following it when it runs."""
    async def run(app, p, board, label):
        src = _src(p)
        sid = {"log": src.get("fix_session_id"),
               "explore_log": (src.get("explore") or {}).get("session_id")
               if isinstance(src.get("explore"), Mapping) else None,
               "review_log": (src.get("review") or {}).get("session_id")
               if isinstance(src.get("review"), Mapping) else None,
               "open_plan": src.get("plan_session_id")}[key]
        if not isinstance(sid, str) or not sid:
            app._error(WORDS["no_session_for"].format(label=label))
            return
        await app._open_session(sid)
    return run


HANDLERS: dict[str, Handler] = {
    "review": _review, "fix_findings": _fix_findings, "takeover": _takeover, "build": _build,
    "requeue": _requeue, "release": _requeue, "bring_back": _bring_back, "issue": _issue,
    "accept": _accept, "reject": _reject, "diff": _diff,
    "merge": _merge, "pr": _open_pr, "merge_pr": _merge_pr,
    "log": _opens("log"), "explore_log": _opens("explore_log"),
    "review_log": _opens("review_log"), "open_plan": _opens("open_plan"),
}


async def run(app: "SessionApp", p: dict, board: "BoardRead", action: str, label: str) -> None:
    await HANDLERS[action](app, p, board, label)



# ---- the board's own controls: Scan, Sweep, Clear (ImprovePanel.tsx:108-184) --------------------
async def board_scan(app: "SessionApp", words: list[str]) -> None:
    """`/improve scan [category …]`: the web's Scan over the verifiable categories (all of them by
    default), its toast computed as `handleScan` computes it, then the board again."""
    from glyph.cli_session import improve

    say = app.SAY
    cats = words or list(improve.VERIFIABLE)
    bad = [c for c in cats if c not in improve.VERIFIABLE]
    if bad:
        app._error(say["no_category"].format(name=bad[0], names=", ".join(improve.VERIFIABLE)))
        return
    async with app._busy(say["scanning"]):
        answer = await app.api.post(f"/api/projects/{app.project['id']}/improve/scan",
                                    {"categories": cats}, timeout=improve.SCAN_SECONDS)
    answer = answer if isinstance(answer, dict) else {}
    if answer.get("ok") is False:
        app._error(str(answer.get("error") or "refused"))
        return
    app._ok(scan_message(answer))
    await improve.show(app, show_all=False)


def scan_message(answer: Mapping) -> str:
    """store/improve.ts:120-131 (shown, dropped) and ImprovePanel.tsx:108-126 (the words)."""
    scanned = answer.get("scanned") if isinstance(answer.get("scanned"), Mapping) else {}
    proposals = [p for p in answer.get("proposals") or []
                 if isinstance(p, Mapping) and p.get("status") != "dismissed"]
    shown = scanned.get("shown", len(proposals)) if scanned else len(proposals)
    swept = int(scanned.get("dropped_swept") or 0)
    dropped = int(scanned.get("dropped_severity") or 0) + int(scanned.get("dropped_cap") or 0) \
        + swept
    other = dropped - swept
    bits = [WORDS["scan_hidden"].format(n=other) if other else "",
            WORDS["scan_swept"].format(n=swept) if swept else ""]
    bits = [b for b in bits if b]
    extra = f" ({'; '.join(bits)})" if bits else ""
    if shown:
        return WORDS["scan_found"].format(shown=shown, extra=extra)
    return WORDS["scan_none_new"].format(extra=extra) if bits else WORDS["scan_none"]


async def _piles(app: "SessionApp") -> list[tuple[str, str]]:
    """(category, part) for each Sweep button the web draws: one per sweepable category on the
    board, per distinct repository among ALL its items (ImprovePanel.tsx:832-838) — read from the
    board now, never from a listing capped at LIMIT rows."""
    from glyph.cli_session import improve

    async with app._busy(app.SAY["reading_board"]):
        read = await improve.read_board(app)
    rows = improve.board(read.proposals).rows
    out: list[tuple[str, str]] = []
    for cat in improve.SWEEPABLE:
        for p in rows:
            pile = (cat, str(p.get("part") or ""))
            if p.get("category") == cat and pile not in out:
                out.append(pile)
    return out


async def board_sweep(app: "SessionApp", words: list[str]) -> None:
    from glyph.cli_session import improve

    say = app.SAY
    if not words:
        piles = await _piles(app)
        if not piles:
            app._note(say["nothing_to_sweep"])
            return
        i = await app._choose(say["sweep_which"], [
            WORDS["sweep_label"].format(cat=c, part=f" {part}" if part else "")
            for c, part in piles])
        if i is None:
            return
        cat, part = piles[i]
    else:
        cat, part = words[0], " ".join(words[1:])
        if cat not in improve.SWEEPABLE:
            app._error(say["sweep_usage"].format(names=", ".join(improve.SWEEPABLE)))
            return
    where = f" in {part}" if part else ""
    if not await app._confirm(WORDS["sweep_q"].format(cat=cat, where=where),
                              WORDS["sweep_confirm"], WORDS["sweep_body"]):
        return
    answer = await app.api.post(f"/api/projects/{app.project['id']}/improve/sweep",
                                {"category": cat, "part": part})
    answer = answer if isinstance(answer, dict) else {}
    if answer.get("ok"):
        app._ok(WORDS["swept"].format(cat=cat, where=where,
                                      commit=str(answer.get("commit") or "")[:7]))
    else:
        app._error(str(answer.get("error") or WORDS["no_sweep"]))


async def board_clear(app: "SessionApp", words: list[str]) -> None:
    """`/improve clear <category> [part]`: un-sweep — the safe direction, so no confirm
    (ImprovePanel.tsx:176-184). The part travels as a query, "" by default."""
    from urllib.parse import quote

    from glyph.cli_session import improve

    say = app.SAY
    if not words:
        app._error(say["clear_usage"].format(names=", ".join(improve.SWEEPABLE)))
        return
    cat, part = words[0], " ".join(words[1:])
    answer = await app.api.delete(f"/api/projects/{app.project['id']}/improve/sweep/"
                                  f"{quote(cat, safe='')}?part={quote(part, safe='')}")
    answer = answer if isinstance(answer, dict) else {}
    if answer.get("ok"):
        app._ok(WORDS["cleared"].format(cat=cat, part=f" ({part})" if part else ""))
    else:
        app._error(str(answer.get("error") or WORDS["no_clear"]))
