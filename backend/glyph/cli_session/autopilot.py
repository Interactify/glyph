"""`/autopilot`: the Improve tab's autopilot bar, inline (plan CLI B3, Task 5).

- `/autopilot` — its state as the bar says it (`Autopilot running · ✓ 3 · ✗ 1 · improve/autopilot`),
  the last error, whether a GitHub project ships per fix, and the last lines of its activity feed.
- `/autopilot start` / `pause` — the bar's Start / Pause (`POST …/improve/autopilot {action}`). A
  start refused for uncommitted changes shows the web's card and offers what it offers: Commit and
  start (`POST …/autopilot/commit {part, root, message, paths}`, with the paths the card named),
  the message to edit, or Not now.
- `/autopilot ship on|off` — the "Open and merge a PR for each fix" switch (GitHub projects only).
- `/autopilot diff`, `/autopilot merge` (a local project) or `/autopilot pr` (a GitHub one) — the
  bar's Branch diff, Merge branch and Open PR. Merge and PR are refused while the autopilot runs,
  as the web's buttons are disabled then, and confirm first (the CLI's own: they land or push).

Every request is the web's (frontend/src/components/ImprovePanel.tsx:394-459, lib/api.ts), and
every line its words. The rest of the bar (the category checkboxes, the work line) stays in the app.

This module is imported only when `/autopilot` runs.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any, Mapping

if TYPE_CHECKING:
    from rich.text import Text

    from glyph.cli_session.app import SessionApp

ARGS_HELP = "[start | pause | ship on|off | diff | merge | pr]"
FEED_LINES = 10          # the activity feed's last lines /autopilot prints

WORDS = {
    "off": "Autopilot off",                                          # :586
    "state": "Autopilot {state}",                                    # :586
    "counts": " · ✓ {fixed} · ✗ {failed}",                          # :587
    "ship": "Open and merge a PR for each fix · {state}",           # :601
    "feed": "IMPROVE ACTIVITY",                                      # :1194
    "watch": "/resume {sid}",                                        # :1201 ("watch")
    "failed": "Autopilot failed",                                    # :406, :412
    "uncommitted_part": "{part} has uncommitted changes, so the shift won’t start — every fix "
                        "would be built on top of them. Commit them?",          # :628-630
    "uncommitted": "There are uncommitted changes, so the shift won’t start — every fix would "
                   "be built on top of them. Commit them?",                     # :628-630
    "commit_them": "Commit them?",                                   # :630
    "commit_note": "Commits on your own branch, with your git identity and your hooks.",  # :654
    "commit_and_start": "Commit and start",                          # :647
    "edit_message": "Edit the message…",
    "not_now": "Not now",                                            # :650
    "committing": "Committing…",                                     # :647
    "committed": "Committed {sha}",                                  # :430
    "no_commit": "Could not commit",                                 # :426
    "starting": "Starting autopilot…",
    "no_delivery": "Could not change how fixes are delivered",       # :379
    "blocked": "These repositories will still be delivered to a branch until they are set to "
               "“auto”:",                                            # :664
    "no_branch_changes": "(no changes on the autopilot branch)",     # :446
    "branch_merged": "Autopilot branch merged",                      # :452
    "merge_failed": "Merge failed",                                  # :453
    "pr_opened": "PR opened: {url}",                                 # :457
    "no_pr": "Could not open PR",                                    # :458
    "reading": "Reading the autopilot…",
    "merge_q": "Merge the autopilot branch?",
    "merge_label": "Merge branch",                                   # :621
    "merge_body": "Merge the autopilot branch into your current branch",   # :620
    "pr_q": "Open a PR for the autopilot branch?",
    "pr_label": "Open PR",                                           # :618
    "pr_body": "Push the autopilot branch to GitHub and open a PR for review",   # :617
    "diffing": "Branch diff…",
    "merging": "Merge branch…",
    "opening_pr": "Open PR…",
}


def _base(app: "SessionApp") -> str:
    return f"/api/projects/{app.project['id']}/improve"


async def _board(app: "SessionApp"):
    from glyph.cli_session.improve import read_board

    async with app._busy(WORDS["reading"]):
        return await read_board(app)


def status_lines(autopilot: Mapping, log: list, github: bool, theme: Any) -> list["Text"]:
    """The bar and the feed as lines: the state (:585-590), the last error (:604-608), the ship
    switch on a GitHub project (:591-603), then the feed's last FEED_LINES lines (:1179-1207) —
    local time, the text in its kind's colour, and where to watch its session."""
    import time

    from rich.text import Text

    dim = theme.style("dim")
    state = str(autopilot.get("state") or "off")
    head = Text(WORDS["off"] if state == "off" else WORDS["state"].format(state=state))
    head.append(WORDS["counts"].format(fixed=autopilot.get("fixed") or 0,
                                       failed=autopilot.get("failed") or 0), style=dim)
    if autopilot.get("branch"):
        head.append(f" · {autopilot['branch']}", style=dim)
    out = [head]
    if autopilot.get("last_error"):
        out.append(Text(f"! {autopilot['last_error']}", style=theme.style("warn")))
    if github:
        out.append(Text(WORDS["ship"].format(
            state="on" if autopilot.get("delivery") == "ship" else "off"), style=dim))
    lines = [ln for ln in log if isinstance(ln, Mapping)][-FEED_LINES:]
    if lines:
        out.append(Text(WORDS["feed"], style=dim))
    for ln in lines:
        try:
            at = time.strftime("%H:%M:%S", time.localtime(float(ln.get("t") or 0)))
        except (TypeError, ValueError, OverflowError):
            at = "--:--:--"
        role = {"error": "error", "success": "ok"}.get(str(ln.get("kind") or ""))
        row = Text(f"{at}  ", style=dim)
        row.append(str(ln.get("text") or ""), style=theme.style(role) if role else "")
        sid = ln.get("session_id")
        if isinstance(sid, str) and sid:
            row.append("  " + WORDS["watch"].format(sid=sid[:8]), style=dim)
        out.append(row)
    return out


async def run(app: "SessionApp", arg: str) -> None:
    say = app.SAY
    word, _, rest = arg.strip().partition(" ")
    if not word:
        board = await _board(app)
        app.renderer.say(status_lines(board.autopilot, board.log, board.github,
                                      app.renderer.theme), "improve")
    elif word == "start":
        await start(app)
    elif word == "pause":
        await pause(app)
    elif word == "ship":
        await ship(app, rest.strip())
    elif word == "diff":
        await branch_diff(app)
    elif word in ("merge", "pr"):
        await branch_deliver(app, word)
    else:
        app._error(say["autopilot_usage"].format(usage=ARGS_HELP))


async def _action(app: "SessionApp", action: str) -> dict:
    from glyph.cli_session.improve import LONG_SECONDS

    async with app._busy(WORDS["starting"] if action == "play" else f"{action}…"):
        answer = await app.api.post(f"{_base(app)}/autopilot", {"action": action},
                                    timeout=LONG_SECONDS)
    return answer if isinstance(answer, dict) else {}


async def start(app: "SessionApp") -> None:
    """Start a shift (:394-404). Refused for uncommitted changes, the web's card is shown and its
    choices offered; any other refusal is said."""
    answer = await _action(app, "play")
    if answer.get("ok"):
        app._ok(WORDS["state"].format(state=answer.get("state") or "running"))
        return
    app._error(str(answer.get("error") or WORDS["failed"]))
    blocker = answer.get("uncommitted")
    if isinstance(blocker, Mapping) and blocker.get("files"):
        await _commit_card(app, blocker)


def card_lines(blocker: Mapping, message: str, theme: Any) -> list["Text"]:
    """The refusal card (:625-659): what blocks the shift, each file, the message, the note."""
    from rich.text import Text

    dim = theme.style("dim")
    part = str(blocker.get("part") or "")
    out = [Text(WORDS["uncommitted_part"].format(part=part) if part else WORDS["uncommitted"],
                style=theme.style("warn"))]
    for f in blocker.get("files") or []:
        if isinstance(f, Mapping):
            row = Text("  ")
            row.append(str(f.get("code") or ""), style=theme.style("tool"))
            row.append(f" {f.get('path') or ''}")
            out.append(row)
    out.extend(Text("  " + ln, style=dim) for ln in (message or "").splitlines() or [""])
    out.append(Text(WORDS["commit_note"], style=dim))
    return out


async def _commit_card(app: "SessionApp", blocker: Mapping) -> None:
    """Commit and start / Edit the message… / Not now. A refused commit (a pre-commit hook,
    usually) is said and the card asked again with the message kept (:418-434)."""
    from glyph.cli_session.improve import LONG_SECONDS

    message = str(blocker.get("message") or "")
    say = app.SAY
    while True:
        app.renderer.say(card_lines(blocker, message, app.renderer.theme), "improve")
        i = await app._choose(WORDS["commit_them"],
                              [WORDS["commit_and_start"], WORDS["edit_message"],
                               WORDS["not_now"]], default=0)
        if i is None or i == 2:
            return
        if i == 1:
            typed = await app._ask_text(say["commit_message"], hint=message, required=True)
            if typed is not None and typed.strip():
                message = typed.strip()
            continue
        paths = [str(f.get("path")) for f in blocker.get("files") or []
                 if isinstance(f, Mapping) and f.get("path")]
        async with app._busy(WORDS["committing"]):
            answer = await app.api.post(
                f"{_base(app)}/autopilot/commit",
                {"part": str(blocker.get("part") or ""), "root": str(blocker.get("root") or ""),
                 "message": message, "paths": paths}, timeout=LONG_SECONDS)
        answer = answer if isinstance(answer, dict) else {}
        if not answer.get("ok"):
            app._error(str(answer.get("error") or WORDS["no_commit"]))
            continue
        app._ok(WORDS["committed"].format(sha=answer.get("sha") or "").strip())
        await start(app)
        return


async def pause(app: "SessionApp") -> None:
    answer = await _action(app, "pause")
    if answer.get("ok"):
        app._note(WORDS["state"].format(state=answer.get("state") or "paused"))
    else:
        app._error(str(answer.get("error") or WORDS["failed"]))


async def ship(app: "SessionApp", arg: str) -> None:
    """The ship switch (:376-382): only on a GitHub project; says which repositories will still be
    delivered to a branch until they are set to "auto"."""
    say = app.SAY
    on = {"on": True, "off": False}.get(arg.lower())
    if on is None:
        app._error(say["ship_usage"])
        return
    board = await _board(app)
    if not board.github:
        app._error(say["ap_github_only"])
        return
    answer = await app.api.post(f"{_base(app)}/autopilot/delivery",
                                {"delivery": "ship" if on else "branch"})
    answer = answer if isinstance(answer, dict) else {}
    if not answer.get("ok"):
        app._error(WORDS["no_delivery"])
        return
    app._note(WORDS["ship"].format(state="on" if answer.get("delivery") == "ship" else "off"))
    blocked = [str(b) for b in answer.get("blocked") or []]
    if blocked:
        app._say(WORDS["blocked"], "warn")
        for b in blocked:
            app._say(b, "warn")


async def branch_diff(app: "SessionApp") -> None:
    from glyph.cli_session.improve import LONG_SECONDS
    from glyph.cli_session.improve_actions import show_diff

    async with app._busy(WORDS["diffing"]):
        answer = await app.api.get(f"{_base(app)}/autopilot/diff", timeout=LONG_SECONDS)
    answer = answer if isinstance(answer, dict) else {}
    if answer.get("ok") is False and answer.get("error"):
        app._error(str(answer["error"]))
        return
    show_diff(app, str(answer.get("diff") or ""), WORDS["no_branch_changes"])


async def branch_deliver(app: "SessionApp", word: str) -> None:
    """Merge branch (a local project) or Open PR (a GitHub one) — only the one the web shows for
    this project, and not while the autopilot runs: the web's button is disabled then, titled
    "pause autopilot first" (:615-622)."""
    from glyph.cli_session.improve import LONG_SECONDS

    say = app.SAY
    board = await _board(app)
    if word == "merge" and board.github:
        app._error(say["ap_use_pr"])
        return
    if word == "pr" and not board.github:
        app._error(say["ap_use_merge"])
        return
    if not board.autopilot.get("branch"):
        app._note(say["no_ap_branch"].format(what="merge" if word == "merge" else "open"))
        return
    if board.autopilot.get("state") == "running":
        app._error(say["pause_first"])
        return
    # It lands or pushes: it confirms first, Keep highlighted — the web's button is one click, but
    # it has no default for a stray Enter to hit. The body is the web button's title (:617, :620).
    if not await app._confirm(*((WORDS["merge_q"], WORDS["merge_label"], WORDS["merge_body"])
                                if word == "merge" else
                                (WORDS["pr_q"], WORDS["pr_label"], WORDS["pr_body"]))):
        return
    async with app._busy(WORDS["merging" if word == "merge" else "opening_pr"]):
        answer = await app.api.post(f"{_base(app)}/autopilot/{word}", timeout=LONG_SECONDS)
    answer = answer if isinstance(answer, dict) else {}
    if word == "merge":
        if answer.get("ok"):
            app._ok(str(answer.get("reason") or WORDS["branch_merged"]))
        else:
            app._error(str(answer.get("error") or answer.get("reason") or WORDS["merge_failed"]))
    elif answer.get("ok"):
        app._ok(WORDS["pr_opened"].format(url=answer.get("pr_url") or ""))
    else:
        app._error(str(answer.get("error") or WORDS["no_pr"]))


def complete(app: Any, arg: str) -> list[tuple[str, str]]:
    """`start`, `pause`, `ship`, `diff`, and `merge` or `pr` by the last board read's `github`;
    `on`/`off` after `ship`. No I/O."""
    word, space, rest = arg.partition(" ")
    if space:
        return [("on", ""), ("off", "")] if word == "ship" and " " not in rest else []
    github = bool(getattr(app, "_improve_github", False))
    return [("start", "start a shift"), ("pause", "pause the shift"),
            ("ship", "open and merge a PR for each fix (GitHub)"),
            ("diff", "what the autopilot branch adds"),
            ("pr", "open the autopilot branch as a PR") if github
            else ("merge", "merge the autopilot branch into yours")]
