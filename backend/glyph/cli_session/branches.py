"""`/branches`: a sub-agent's branch that did not land — keep it, try landing it again, or discard
it (plan CLI B3, Task 6; the web's card: frontend/src/components/Actions.tsx:88-131).

A writing sub-agent of a concurrent turn works on its own branch. When that branch cannot land — it
conflicts with earlier work, something else stops it, or a landing was interrupted part-way — the
engine keeps the branch and raises a `branch_conflict` card. Nothing awaits the card
(agent/approval.py): the run goes on. So, like a blocked task, it never takes the screen; the
session says it once as a warn line (app.py `_conflict_arrived`), and `/branches` asks it.

`/branches` reads the session's pending prompts (the list resume reads), prints each card whole —
its reason, where a retry lands it, and, for a landing cut short, the exact commands that settle
it BY HAND, which Glyph never runs — and offers the web's three answers, Keep marked and
highlighted. Discard asks first, with the web's text. Each answer is
`POST /api/branch-conflicts/{id} {action}`, and each outcome is said as the web's store says it
(store/conflicts.ts:76-107):

- resolved → the server's note, or "Done";
- tried again and still not landing → the note, or "It still did not land", and the card is shown
  again with what stops it now and asked again;
- refused → the server's error, or "That could not be done"; a busy repository (409, `kept`) leaves
  the card standing, and the next card is asked;
- Glyph not reachable → "Could not reach Glyph — the card is unchanged".

This module is imported only when `/branches` runs.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from glyph.cli_session.app import SessionApp

#: How long a retry or a discard may take (git in the repository, under its lock).
LAND_SECONDS = 300.0

WORDS = {
    "done": "Done",                                                  # conflicts.ts:92
    "still": "It still did not land",                                # :100
    "refused": "That could not be done",                             # :105
    "unreachable": "Could not reach Glyph — the card is unchanged",  # :86
    "landing": "Landing…",                                           # Actions.tsx:123
    "discarding": "Discarding…",                                     # Actions.tsx:126
    "keeping": "Keeping the branch…",
    "discard_q": "Discard this branch?",                             # Actions.tsx:96
    "discard_body": "The branch {branch} and the sub-agent's work on it are deleted. This cannot "
                    "be undone.",                                    # Actions.tsx:97
}


async def run(app: "SessionApp", arg: str) -> None:
    from glyph.cli_session.prompts import CONFLICT

    say = app.SAY
    if not app.session_id:
        app._note(say["no_session"])
        return
    sid = app.session_id
    data = await app.api.get(f"/api/sessions/{sid}/pending")
    cards = [dict(p) for p in (data or {}).get("pending") or [] if isinstance(p, dict)
             and p.get("type") == CONFLICT and (p.get("session_id") or sid) == sid
             and p.get("id")] if isinstance(data, dict) else []
    if not cards:
        app._note(say["no_conflicts"])
        return
    for card in cards:
        if await ask(app, card) == "stop":
            return


async def ask(app: "SessionApp", card: dict) -> str:
    """Ask one card until it is answered or left: "next" (go on to the next card) or "stop" (Esc,
    or a pipe's input ended: the rest stay open too)."""
    from glyph.cli_session import prompts
    from glyph.cli_session.prompts import CONFLICT, CONFLICT_ACTIONS
    from glyph.cli_session.render import conflict_lines

    say = app.SAY
    while True:
        app.renderer.say(conflict_lines(card, app.renderer.theme), "notice")
        if app.interactive:
            app.mode = "asking"
        app._asking_id, app._asking_type = str(card["id"]), CONFLICT
        app._frozen = ("", "")
        try:
            a = await app._answer_of(prompts.conflict_ask(card), stops=False,
                                     still_open=say["branch_still_open"])
        finally:
            app._asking_id = app._asking_type = ""
            if app.mode == "asking":
                app.mode = "idle"
        if a is None or a.index is None:
            if app._refused or not app.interactive:
                return "stop"
            return "next"                       # it went (answered elsewhere): the next card
        action = CONFLICT_ACTIONS[a.index]
        if action == "discard" and not await app._confirm(
                WORDS["discard_q"], prompts.WORDS["discard_it"],
                WORDS["discard_body"].format(branch=card.get("branch") or "")):
            return "next"                       # kept after all: nothing was sent
        outcome = await answer(app, card, action)
        if outcome != "again":
            return "next"


async def answer(app: "SessionApp", card: dict, action: str) -> str:
    """Send one answer and say how it went: "done", "again" (tried again, still not landing — the
    card now says what stops it), or "left" (refused, or Glyph unreachable)."""
    import httpx

    busy = {"retry": WORDS["landing"], "discard": WORDS["discarding"]}.get(action,
                                                                            WORDS["keeping"])
    try:
        async with app._busy(busy):
            res = await app.api.post(f"/api/branch-conflicts/{card['id']}", {"action": action},
                                     timeout=LAND_SECONDS, accept=(409,))
    except httpx.HTTPError:
        app._error(WORDS["unreachable"])
        return "left"
    res: Any = res if isinstance(res, dict) else {}
    if res.get("ok") and res.get("resolved"):
        # The id leaves the said cards with the server's `branch_conflict_resolved`, which follows
        # on the stream every copy of the card sent before it (a retry that did not land re-shows
        # the card) — so no copy older than this answer is ever said as a new card.
        app._ok(str(res.get("note") or WORDS["done"]))
        return "done"
    if res.get("ok"):
        # What stops it now, with ITS commands (none: an earlier landing's are stale).
        if res.get("files") is not None:
            card["files"] = list(res.get("files") or [])
        if res.get("kind"):
            card["kind"] = res["kind"]
            card["commands"] = list(res.get("commands") or [])
        if res.get("reason"):
            card["reason"] = res["reason"]
        app._say(str(res.get("note") or WORDS["still"]), "warn")
        return "again"
    if not res.get("kept"):
        # the server holds it no more, and no resolution will follow: the same id raised again
        # is a new card, and is said
        app._conflict_said.pop(str(card["id"]), None)
    app._error(str(res.get("error") or WORDS["refused"]))
    return "left"
