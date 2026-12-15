"""Branch cards inline: a sub-agent's branch that did not land (plan CLI B3, Task 6).

Nothing awaits a `branch_conflict` card (agent/approval.py), so — like a blocked task — it is one
warn line wherever it arrives, said once until the server resolves it, and `/branches` asks it
with the web card's words (frontend/src/components/Actions.tsx:88-131) and says each outcome as
store/conflicts.ts does. The fake gateway answers `POST /api/branch-conflicts/{id}` the way
engine.resolve_branch_conflict does (agent/engine.py:1365-1440): keep, retry (landed, or still
blocked with what stops it now), discard, and a busy 409.
"""
from __future__ import annotations

import asyncio
import io

import pytest
from prompt_toolkit.input import create_pipe_input
from rich.console import Console

from glyph.cli_session import prompts
from glyph.cli_session.render import conflict_lines
from glyph.cli_session.theme import load_theme
from tests.backend.test_cli_parity import CLI_COVERED, UI_ONLY
from tests.backend.test_cli_plan import SID, plan_server, resumed, run_end, run_with
from tests.backend.test_cli_session import (FIXTURES, at_prompt, make_app, run_keys, screen_of,
                                            until)
from glyph.cli_session import app as session_app

THEME = load_theme(themes_dir=FIXTURES / "absent")
C = THEME.colors
LINE = "! Landing conflict: Read the keys — /branches to answer"


def conflict(cid="bc1", *, kind="conflict", reason="it conflicts with earlier work in keys.py",
             task="Read the keys", onto="main", commands=(), files=("keys.py",)) -> dict:
    """The event as agent/events.py BranchConflict carries it (engine._show_card)."""
    return {"type": "branch_conflict", "id": cid, "session_id": SID, "delegation_id": "d1",
            "task": task, "branch": "glyph/d1-keys", "files": list(files), "kind": kind,
            "reason": reason, "onto": onto, "commands": list(commands)}


def said(app, line=LINE) -> int:
    return screen_of(app).lines.count(line)


def at_card(app, pipe, keys: str):
    async def go():
        await until(lambda: app._chooser is not None and app._chooser.ready)
        pipe.send_text(keys)
        await until(lambda: app._chooser is None or not app._chooser.ready)
    return go


# ---- a live card ------------------------------------------------------------------------------
async def test_a_live_card_is_one_warn_line_and_nothing_is_asked(tmp_path):
    server = plan_server(tmp_path)
    server.on_run_plan = lambda sid: run_with(
        conflict(), {"type": "assistant_message_complete", "session_id": SID,
                     "content": "Went on with the rest."}, *run_end())
    modes = []
    with create_pipe_input() as pipe:
        app = resumed(server, tmp_path, pipe)

        async def ran():
            while "Went on with the rest." not in screen_of(app).text:
                modes.append(app.mode)
                await asyncio.sleep(0.005)
            await at_prompt(app)

        await run_keys(app, pipe, "/plan run\r", ran, "/exit\r")
    assert "asking" not in modes and app._chooser is None
    assert said(app) == 1
    lines = screen_of(app).lines
    assert lines.index(LINE) < lines.index("Went on with the rest.")
    assert screen_of(app).fg("! Landing conflict") == C["warn"]
    assert not server.posts("/api/branch-conflicts/bc1") and not server.posts("/stop")


@pytest.mark.parametrize("kind, title", [("interrupted", "Landing interrupted"),
                                         ("conflict", "Landing conflict"),
                                         ("dirty", "Did not land"), ("", "Landing conflict")])
def test_each_kind_has_the_webs_title(kind, title):
    card = conflict(kind=kind)
    assert prompts.conflict_title(card) == title
    assert conflict_lines(card, THEME)[0].plain == title
    assert prompts.conflict_ask(card).label == f"{title}: Read the keys"


async def test_a_card_is_said_once_until_resolved(tmp_path):
    server = plan_server(tmp_path, status="done")
    server.pending = [conflict()]
    with create_pipe_input() as pipe:
        app = resumed(server, tmp_path, pipe)

        async def again():
            await until(lambda: said(app) == 1)
            await at_prompt(app)
            server.push(conflict())                              # the same card, live
            server.drop()                                        # and a reconnect re-reads it
            await until(lambda: server.connects == 2 and len(
                [p for m, p, _ in server.requests if p.endswith("/pending")]) >= 2)
            await asyncio.sleep(0.1)
            assert said(app) == 1 and app.mode == "prompt"       # nothing took the screen
            server.push({"type": "branch_conflict_resolved", "id": "bc1", "session_id": SID,
                         "note": "Kept on branch glyph/d1-keys."}, conflict())
            await until(lambda: said(app) == 2)
            await at_prompt(app)

        await run_keys(app, pipe, again, "/exit\r")
    assert said(app) == 2


async def test_resume_says_a_pending_card(tmp_path):
    server = plan_server(tmp_path, status="done")
    server.pending = [conflict(task="", kind="dirty")]
    with create_pipe_input() as pipe:
        app = resumed(server, tmp_path, pipe)

        async def said_once():
            await until(lambda: said(app, "! Did not land: glyph/d1-keys — /branches to answer"))
            await at_prompt(app)

        await run_keys(app, pipe, said_once, "/exit\r")
    assert not server.posts("/api/branch-conflicts/bc1")


# ---- /branches --------------------------------------------------------------------------------
async def test_branches_prints_the_card_with_reason_fallback_and_onto(tmp_path):
    server = plan_server(tmp_path, status="done")
    server.pending = [conflict(reason="", files=("a.py", "b.py"))]
    with create_pipe_input() as pipe:
        app = resumed(server, tmp_path, pipe)
        await run_keys(app, pipe, "/branches\r", at_card(app, pipe, "\x1b"), "/exit\r")
    lines = screen_of(app).lines
    at = lines.index("Landing conflict")
    assert lines[at + 1:at + 4] == [
        "Read the keys",
        "Sub-agent's work did not land — it conflicts with earlier work in a.py, b.py. It is on "
        "branch glyph/d1-keys.",
        "Trying again lands it on main."]
    assert screen_of(app).fg("Landing conflict") == C["warn"]
    assert conflict_lines(conflict(), THEME)[1].style == THEME.style("dim")     # the task
    text = [t.plain for t in conflict_lines(conflict(reason="", files=(), onto=""), THEME)]
    assert "it conflicts with earlier work in the same files" in text[2]
    assert not any(t.startswith("Trying again") for t in text)


async def test_interrupted_card_prints_its_commands_and_runs_none(tmp_path):
    commands = ["# the landing stopped part-way: finish or undo it",
                "git -C /r/app cherry-pick --abort",
                "git -C /r/app push https://bot:ghp_secret@github.com/o/r.git main"]
    server = plan_server(tmp_path, status="done")
    server.pending = [conflict(kind="interrupted", reason="a landing was interrupted part-way",
                               commands=commands)]
    with create_pipe_input() as pipe:
        app = resumed(server, tmp_path, pipe)
        await run_keys(app, pipe, "/branches\r", at_card(app, pipe, "\x1b"), "/exit\r")
    screen = screen_of(app)
    lines = screen.lines
    at = lines.index("Commands to run by hand — Glyph never runs them:")
    assert lines[at + 1:at + 4] == [commands[0], commands[1],
                                    "git -C /r/app push https://github.com/o/r.git main"]
    assert "ghp_secret" not in screen.text
    assert screen.fg("# the landing") == C["dim"]
    assert screen.fg("git -C /r/app cherry") == C["tool"]
    # nothing went anywhere that runs a command
    assert [p for m, p, _ in server.requests if m == "POST"] == []
    assert "? Landing interrupted: Read the keys · still open — /branches" in lines


async def test_keep_is_recommended_and_the_default(tmp_path):
    server = plan_server(tmp_path, status="done")
    server.pending = [conflict()]
    seen = {}
    with create_pipe_input() as pipe:
        app = resumed(server, tmp_path, pipe)

        async def look():
            await until(lambda: app._chooser is not None and app._chooser.ready)
            seen["ask"], seen["selected"] = app._chooser.ask, app._chooser.selected
            pipe.send_text("\r")
            await until(lambda: server.posts("/api/branch-conflicts/bc1"))
            await at_prompt(app)

        await run_keys(app, pipe, "/branches\r", look, "/exit\r")
    assert seen["ask"].options == ["Keep the branch (recommended)", "Try landing it again",
                                   "Discard it"]
    assert seen["selected"] == 0
    assert server.posts("/api/branch-conflicts/bc1") == [{"action": "keep"}]


async def test_keep_says_the_servers_note(tmp_path):
    server = plan_server(tmp_path, status="done")
    server.pending = [conflict()]
    with create_pipe_input() as pipe:
        app = resumed(server, tmp_path, pipe)

        await run_keys(app, pipe, "/branches\r", at_card(app, pipe, "1"), "/exit\r")
    screen = screen_of(app)
    assert "✓ Kept on branch glyph/d1-keys." in screen.lines
    assert screen.fg("✓ Kept") == C["ok"]


async def test_retry_that_still_does_not_land_reasks_with_the_new_reason_and_commands(tmp_path):
    server = plan_server(tmp_path, status="done")
    server.pending = [conflict(commands=["# stale", "git old"])]
    server.retry_lands = False
    asked = []
    with create_pipe_input() as pipe:
        app = resumed(server, tmp_path, pipe)

        async def retry_then_keep():
            await until(lambda: app._chooser is not None and app._chooser.ready)
            asked.append(app._chooser.ask.label)
            pipe.send_text("2")
            await until(lambda: len(server.posts("/api/branch-conflicts/bc1")) == 1)
            await until(lambda: app._chooser is not None and app._chooser.ready
                        and app._chooser.ask.label != asked[0])
            asked.append(app._chooser.ask.label)
            pipe.send_text("1")
            await until(lambda: len(server.posts("/api/branch-conflicts/bc1")) == 2)
            # the re-shown copy and then its resolution have both come (they wait for the next
            # line at the prompt, as every event that takes no screen does)
            await until(lambda: any(e.get("type") == "branch_conflict_resolved"
                                    for e in app._backlog))
            await at_prompt(app)

        await run_keys(app, pipe, "/branches\r", retry_then_keep, "\r", "/exit\r")
    assert "bc1" not in app._conflict_said                   # the resolution took it off
    assert server.posts("/api/branch-conflicts/bc1") == [{"action": "retry"}, {"action": "keep"}]
    assert asked == ["Landing conflict: Read the keys", "Landing interrupted: Read the keys"]
    screen = screen_of(app)
    lines = screen.lines
    assert "! Still did not land — a landing was interrupted part-way." in lines
    at = len(lines) - 1 - lines[::-1].index("Landing interrupted")
    assert lines[at + 2] == ("Sub-agent's work did not land — a landing was interrupted part-way. "
                             "It is on branch glyph/d1-keys.")
    tail = lines[at:]
    assert "git cherry-pick --abort" in tail and "git old" not in tail      # the commands replaced
    assert said(app, "! Landing interrupted: Read the keys — /branches to answer") == 0   # said once


async def test_discard_confirms_and_keep_posts_nothing(tmp_path):
    server = plan_server(tmp_path, status="done")
    server.pending = [conflict()]
    seen = {}
    with create_pipe_input() as pipe:
        app = resumed(server, tmp_path, pipe)

        async def discard_then_keep():
            await until(lambda: app._chooser is not None and app._chooser.ready)
            pipe.send_text("3")
            await until(lambda: app._picker is not None and app._picker.ready)
            seen["q"] = app._picker.ask.plain_question
            seen["options"], seen["selected"] = app._picker.ask.options, app._picker.selected
            pipe.send_text("\r")
            await at_prompt(app)

        await run_keys(app, pipe, "/branches\r", discard_then_keep, "/branches\r",
                       at_card(app, pipe, "3"), lambda: _confirm(app, pipe), "/exit\r")
    assert seen["q"] == ("Discard this branch?\nThe branch glyph/d1-keys and the sub-agent's work "
                         "on it are deleted. This cannot be undone.")
    assert seen["options"] == ["Keep (recommended)", "Discard it"] and seen["selected"] == 0
    assert server.posts("/api/branch-conflicts/bc1") == [{"action": "discard"}]
    assert "✓ Deleted branch glyph/d1-keys." in screen_of(app).lines


async def _confirm(app, pipe):
    await until(lambda: app._picker is not None and app._picker.ready)
    pipe.send_text("2")
    await at_prompt(app)


async def test_a_busy_409_is_said_and_the_card_stays(tmp_path):
    server = plan_server(tmp_path, status="done")
    server.pending = [conflict(), conflict("bc2", task="Theme it")]
    server.conflict_busy = True
    with create_pipe_input() as pipe:
        app = resumed(server, tmp_path, pipe)

        async def retry_then_next():
            await until(lambda: app._chooser is not None and app._chooser.ready
                        and "Read the keys" in app._chooser.ask.label)
            pipe.send_text("2")
            await until(lambda: app._chooser is not None and app._chooser.ready
                        and "Theme it" in app._chooser.ask.label)
            pipe.send_text("\x1b")
            await at_prompt(app)

        await run_keys(app, pipe, "/branches\r", retry_then_next, "/exit\r")
    screen = screen_of(app)
    line = "✗ Git is busy with another run in this repository — try again when it finishes."
    assert line in screen.lines and screen.fg(line) == C["error"]
    assert [p["id"] for p in server.pending] == ["bc1", "bc2"]
    assert "bc1" in app._conflict_said                       # still standing: not said again


async def test_a_refusal_without_kept_drops_the_card(tmp_path):
    server = plan_server(tmp_path, status="done")
    server.pending = [conflict()]
    server.conflict_refusal = {"ok": False, "error": "that card is no longer known — the branch, "
                                                     "if it is still there, is yours to handle in git"}
    with create_pipe_input() as pipe:
        app = resumed(server, tmp_path, pipe)

        async def answered():
            await until(lambda: said(app) == 1)
            await at_prompt(app)

        await run_keys(app, pipe, answered, "/branches\r", at_card(app, pipe, "1"), "/exit\r")
    assert ("✗ that card is no longer known — the branch, if it is still there, is yours to "
            "handle in git") in screen_of(app).lines
    assert "bc1" not in app._conflict_said                   # dropped: a new one is said again
    server = plan_server(tmp_path / "f", status="done")
    server.pending = [conflict()]
    server.conflict_refusal = {"ok": False}
    with create_pipe_input() as pipe:
        app = resumed(server, tmp_path / "f", pipe)
        await run_keys(app, pipe, "/branches\r", at_card(app, pipe, "1"), "/exit\r")
    assert "✗ That could not be done" in screen_of(app).lines


async def test_an_unreachable_server_leaves_the_card_unchanged(tmp_path):
    server = plan_server(tmp_path, status="done")
    server.pending = [conflict()]
    with create_pipe_input() as pipe:
        app = resumed(server, tmp_path, pipe)

        async def down_then_keep():
            await until(lambda: app._chooser is not None and app._chooser.ready)
            server.down = True
            pipe.send_text("1")
            await until(lambda: "✗ Could not reach Glyph — the card is unchanged"
                        in screen_of(app).lines)
            server.down = False
            await at_prompt(app)

        await run_keys(app, pipe, "/branches\r", down_then_keep, "/exit\r")
    assert [p["id"] for p in server.pending] == ["bc1"]
    assert screen_of(app).fg("✗ Could not reach") == C["error"]


async def test_a_pipe_answers_a_card_from_its_next_line(tmp_path):
    server = plan_server(tmp_path, status="done")
    server.pending = [conflict(), conflict("bc2", task="Theme it")]
    console = Console(file=io.StringIO(), width=120, force_terminal=False)
    app = make_app(server, tmp_path, console=console, interactive=False,
                   options=session_app.Options(resume=SID),
                   lines=io.StringIO("/branches\n3\n1\n"))
    assert await app.run() == 0
    out = console.file.getvalue()
    assert "\x1b[" not in out
    assert "Sub-agent's work did not land — it conflicts with earlier work in keys.py." in out
    assert "  1. Keep the branch (recommended)" in out
    # 3 = Discard, and the confirm reads the next line: "1" is Keep, so nothing is discarded
    assert server.posts("/api/branch-conflicts/bc1") == []
    assert server.posts("/api/branch-conflicts/bc2") == []


async def test_a_pipe_discards_only_with_the_confirm_line(tmp_path):
    server = plan_server(tmp_path, status="done")
    server.pending = [conflict()]
    console = Console(file=io.StringIO(), width=120, force_terminal=False)
    app = make_app(server, tmp_path, console=console, interactive=False,
                   options=session_app.Options(resume=SID),
                   lines=io.StringIO("/branches\n3\n2\n"))
    assert await app.run() == 0
    assert server.posts("/api/branch-conflicts/bc1") == [{"action": "discard"}]


# ---- the sub-agent line -----------------------------------------------------------------------
def test_the_sub_agent_line_shows_its_branch():
    from rich.console import Console as RichConsole

    from glyph.cli_session.render import Renderer
    from tests.backend.cli_screen import Screen

    console = RichConsole(file=io.StringIO(), width=100, force_terminal=False)
    r = Renderer(console, theme=THEME, session_id=SID)
    r.handle({"type": "delegation_started", "session_id": SID, "id": "d1", "playbook": "coder",
              "task": "Read the keys", "branch": "glyph/d1-keys"})
    r.handle({"type": "delegation_started", "session_id": SID, "id": "d2", "playbook": "coder",
              "task": "Theme it"})
    out = Screen(console.file.getvalue()).lines
    assert any(ln.endswith("Read the keys  glyph/d1-keys") for ln in out), out
    assert any(ln.endswith("Theme it") for ln in out)
    narrow = RichConsole(file=io.StringIO(), width=40, force_terminal=False)
    r = Renderer(narrow, theme=THEME, session_id=SID)
    r.handle({"type": "delegation_started", "session_id": SID, "id": "d1", "playbook": "coder",
              "task": "Read the keys from the manifest", "branch": "glyph/d1-a-very-long-branch"})
    assert "glyph/d1" not in narrow.file.getvalue()             # no room: the task wins


def test_branches_is_registered_and_its_route_covered():
    from glyph.cli_session.app import COMMANDS
    assert COMMANDS["/branches"].help == \
        "sub-agent branches that did not land — keep, retry or discard"
    assert CLI_COVERED[("POST", "/api/branch-conflicts/{card_id}")] == "glyph (inline) /branches"
    assert ("POST", "/api/branch-conflicts/{card_id}") not in UI_ONLY


def test_only_the_card_route_accepts_a_409():
    import inspect

    from glyph.cli_session import app as app_mod, branches
    assert inspect.signature(app_mod.Api.post).parameters["accept"].default == ()
    src = inspect.getsource(branches)
    assert "accept=(409,)" in src


# ---- the final fix round ------------------------------------------------------------------------
async def test_a_resolution_withdraws_the_card_being_asked(tmp_path):
    """Review Minor 9: answered in the app while /branches asks it — the question goes."""
    server = plan_server(tmp_path, status="done")
    server.pending = [conflict()]
    with create_pipe_input() as pipe:
        app = resumed(server, tmp_path, pipe)

        async def resolved_elsewhere():
            await until(lambda: app._chooser is not None and app._chooser.ready)
            server.pending.clear()
            server.push({"type": "branch_conflict_resolved", "id": "bc1", "session_id": SID,
                         "note": "Kept on branch glyph/d1-keys."})
            await until(lambda: app._chooser is None)
            await at_prompt(app)

        await run_keys(app, pipe, "/branches\r", resolved_elsewhere, "/exit\r")
    assert not server.posts("/api/branch-conflicts/bc1")
    assert "? Landing conflict: Read the keys · no longer asked" in screen_of(app).lines


async def test_a_runs_end_leaves_a_branch_card_question_standing(tmp_path):
    """Review Minor 9: nothing awaits a card — a run of the session ending while it is asked
    must not take the question away."""
    server = plan_server(tmp_path, status="done")
    server.pending = [conflict()]
    with create_pipe_input() as pipe:
        app = resumed(server, tmp_path, pipe)

        async def run_ends_then_keep():
            await until(lambda: app._chooser is not None and app._chooser.ready)
            chooser = app._chooser
            server.push({"type": "run_finished", "session_id": SID},
                        {"type": "session_status", "session_id": SID, "status": "done"})
            await until(lambda: server.queue.empty())
            await asyncio.sleep(0.2)
            assert app._chooser is chooser and not chooser.gone
            pipe.send_text("1")
            await until(lambda: server.posts("/api/branch-conflicts/bc1"))
            await at_prompt(app)

        await run_keys(app, pipe, "/branches\r", run_ends_then_keep, "/exit\r")
    assert server.posts("/api/branch-conflicts/bc1") == [{"action": "keep"}]


async def test_a_resolution_missed_while_the_stream_was_down_lets_the_card_be_said_again(tmp_path):
    """Review Minor 7: resolved while this terminal did not see it; the next re-read of the
    pending list says so, and the same id raised again is said again."""
    server = plan_server(tmp_path, status="done")
    server.pending = [conflict()]
    with create_pipe_input() as pipe:
        app = resumed(server, tmp_path, pipe)

        async def missed():
            await until(lambda: said(app) == 1)
            await at_prompt(app)
            server.pending.clear()                   # resolved in the app, event never seen
            server.drop()
            await until(lambda: server.connects == 2 and "bc1" not in app._conflict_said)
            server.push(conflict())                  # the same card raised again
            await until(lambda: said(app) == 2)
            await at_prompt(app)

        await run_keys(app, pipe, missed, "/exit\r")
    assert said(app) == 2
