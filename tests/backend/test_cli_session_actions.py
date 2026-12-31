"""Session actions, the session's switches and the composer's choices, inline (plan CLI B2, Task 5
and its final fix): `/rename`, `/pin`, `/unpin`, `/delete`, `/project`; `/approve-all`,
`/plan-mode`; `/think` and `/verify` (kept per session until changed, as the web keeps them) and
`/research` (one-shot).

The fake gateway of test_cli_session.py serves the session's record as db.list_sessions does
(`pinned`, `auto_approve`, `plan_mode` are 0/1 columns), `PATCH`/`DELETE /api/sessions/{id}` as
server.patch_session / delete_session answer, and the two switches as server.set_auto_approve /
set_plan_mode answer (`{ok, auto_approve}` / `{ok, plan_mode}`). What the person sees is asserted
on the replayed screen; the status line on the renderer's own status line.
"""
from __future__ import annotations

import asyncio
import io

from prompt_toolkit.input import create_pipe_input

from glyph.cli_session.app import COMMANDS, slash_completions
from tests.backend.test_cli_parity import CLI_COVERED, UI_ONLY
from tests.backend.test_cli_session import (DOWN, FakeServer, at_prompt, make_app, message,
                                            run_keys, screen_of, until)

A, B, C = "a" * 32, "b" * 32, "c" * 32


def row(sid: str, title: str, pid: str = "p1", **over) -> dict:
    """A session as db.list_sessions serves it (`SELECT *`)."""
    r = {"id": sid, "project_id": pid, "title": title, "status": "done", "pinned": 0,
         "auto_approve": 0, "plan_mode": 0, "category": "", "working_dir": ""}
    r.update(over)
    return r


def server_with_sessions(tmp_path, **over) -> FakeServer:
    server = FakeServer(tmp_path)
    server.sessions["p1"] = [row(A, "Encoder split", **over), row(B, "Relay errors")]
    server.sessions["p2"] = [row(C, "Landing page", pid="p2")]
    return server


def tasks(server, sid=A) -> list[dict]:
    return server.posts(f"/api/sessions/{sid}/tasks")


def status(app) -> str:
    return app.renderer.status_line().plain


def resumed(app, sid=A):
    async def wait():
        await until(lambda: app.session_id == sid)
    return wait


async def turn_over(app, server, n, sid=A):
    await until(lambda: len(tasks(server, sid)) == n)
    await at_prompt(app)


# ---- /rename, /pin, /unpin ------------------------------------------------------------------------
async def test_rename_patches_the_title_and_the_session_carries_it(tmp_path):
    server = server_with_sessions(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe, options=_resume(A))

        async def renamed():
            await until(lambda: server.patches(f"/api/sessions/{A}"))
            await until(lambda: "Renamed · Encoder split, part two" in screen_of(app).text)

        await run_keys(app, pipe, "/rename  Encoder split, part two \r", renamed, "/exit\r")
    assert server.patches(f"/api/sessions/{A}") == [{"title": "Encoder split, part two"}]
    assert app.title == "Encoder split, part two"


async def test_rename_without_a_title_says_how_and_sends_nothing(tmp_path):
    server = server_with_sessions(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe, options=_resume(A))

        async def said():
            await until(lambda: "/rename <title>" in screen_of(app).text)

        await run_keys(app, pipe, "/rename\r", said, "/exit\r")
    assert not [r for r in server.requests if r[0] == "PATCH"]


async def test_pin_and_unpin_patch_pinned(tmp_path):
    server = server_with_sessions(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe, options=_resume(A))

        async def pinned():
            await until(lambda: len(server.patches(f"/api/sessions/{A}")) == 1)
            await until(lambda: "Pinned · Encoder split" in screen_of(app).text)

        async def unpinned():
            await until(lambda: len(server.patches(f"/api/sessions/{A}")) == 2)
            await until(lambda: "Unpinned · Encoder split" in screen_of(app).text)

        await run_keys(app, pipe, "/pin\r", pinned, "/unpin\r", unpinned, "/exit\r")
    assert server.patches(f"/api/sessions/{A}") == [{"pinned": True}, {"pinned": False}]


async def test_an_action_with_no_session_yet_says_so_and_sends_nothing(tmp_path):
    server = server_with_sessions(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def said():
            await until(lambda: screen_of(app).text.count("No session yet") == 5)

        await run_keys(app, pipe, "/rename x\r", "/pin\r", "/delete\r", "/approve-all on\r",
                       "/plan-mode on\r", said, "/exit\r")
    assert not [r for r in server.requests if r[0] in ("PATCH", "DELETE")]
    assert not server.posts("/auto-approve") and not server.posts("/plan-mode")


# ---- /delete -------------------------------------------------------------------------------------
async def test_delete_confirms_with_keep_recommended_and_keep_does_nothing(tmp_path):
    server = server_with_sessions(tmp_path)
    seen = {}
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe, options=_resume(A))

        async def keep():
            await until(lambda: app._picker is not None)
            seen["question"] = app._picker.ask.plain_question
            seen["options"] = list(app._picker.ask.options)
            seen["selected"] = app._picker.selected
            pipe.send_text("\r")                          # Enter on the highlighted one: Keep
            await until(lambda: app._picker is None)

        await run_keys(app, pipe, "/delete\r", keep, "/exit\r")
    assert seen["options"] == ["Keep (recommended)", "Delete"]
    assert seen["selected"] == 0
    assert 'Delete "Encoder split"?' in seen["question"]
    assert "permanently removed" in seen["question"]
    assert server.deletes(f"/api/sessions/{A}") == 0
    assert app.session_id == A


async def test_delete_on_esc_does_nothing(tmp_path):
    server = server_with_sessions(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe, options=_resume(A))

        async def esc():
            await until(lambda: app._picker is not None)
            pipe.send_text("\x1b")
            await until(lambda: app._picker is None)

        await run_keys(app, pipe, "/delete\r", esc, "/exit\r")
    assert server.deletes(f"/api/sessions/{A}") == 0
    assert app.session_id == A


async def test_delete_deletes_then_offers_the_sessions_left(tmp_path):
    server = server_with_sessions(tmp_path)
    seen = {}
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe, options=_resume(A))

        async def delete_then_pick():
            await until(lambda: app._picker is not None)
            pipe.send_text(DOWN + "\r")                   # Delete
            await until(lambda: server.deletes(f"/api/sessions/{A}") == 1)
            # the session picker, with what is left
            await until(lambda: app._picker is not None
                        and app._picker.ask.plain_question == "Resume which session?")
            seen["options"] = list(app._picker.ask.options)
            pipe.send_text("\r")
            await until(lambda: app.session_id == B)

        await run_keys(app, pipe, "/delete\r", delete_then_pick, "go on\r",
                       lambda: turn_over(app, server, 1, B), "/exit\r")
    assert len(seen["options"]) == 1 and seen["options"][0].startswith("Relay errors")
    text = screen_of(app).text
    assert "Deleted · Encoder split" in text and "Resumed · Relay errors" in text
    assert tasks(server, B) == [message("go on")]
    assert not tasks(server, A)


async def test_delete_then_no_pick_leaves_no_session_and_the_next_message_starts_one(tmp_path):
    server = server_with_sessions(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe, options=_resume(A))

        async def delete_then_esc():
            await until(lambda: app._picker is not None)
            pipe.send_text(DOWN + "\r")
            await until(lambda: app._picker is not None
                        and app._picker.ask.plain_question == "Resume which session?")
            pipe.send_text("\x1b")
            await until(lambda: app._picker is None and app.session_id is None)

        async def created():
            await until(lambda: server.posts("/api/projects/p1/sessions"))
            await at_prompt(app)

        await run_keys(app, pipe, "/delete\r", delete_then_esc, "fresh start\r", created,
                       "/exit\r")
    assert server.posts("/api/projects/p1/sessions") == [{"title": "fresh start"}]
    assert "the next message starts a new one" in screen_of(app).text


async def test_a_pipe_confirms_delete_from_its_next_line(tmp_path):
    from rich.console import Console

    server = server_with_sessions(tmp_path)
    console = Console(file=io.StringIO(), width=120, force_terminal=False)
    app = make_app(server, tmp_path, console=console, interactive=False, options=_resume(A),
                   lines=io.StringIO("/delete\n1\n/delete\n2\n"))
    assert await app.run() == 0
    out = console.file.getvalue()
    assert "\x1b[" not in out
    assert "1. Keep (recommended)" in out and "2. Delete" in out
    assert server.deletes(f"/api/sessions/{A}") == 1          # the first said Keep
    assert "Deleted · Encoder split" in out


# ---- /project ------------------------------------------------------------------------------------
async def test_project_picks_a_project_then_one_of_its_sessions(tmp_path):
    server = server_with_sessions(tmp_path)
    seen = {}
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe, options=_resume(A))

        async def pick():
            await until(lambda: app._picker is not None)
            seen["projects"] = list(app._picker.ask.options)
            seen["selected"] = app._picker.selected
            pipe.send_text(DOWN + "\r")                   # Website
            await until(lambda: app._picker is not None
                        and app._picker.ask.plain_question == "Resume which session?")
            seen["sessions"] = list(app._picker.ask.options)
            pipe.send_text("\r")
            await until(lambda: app.session_id == C)

        await run_keys(app, pipe, "/project\r", pick, "hello\r",
                       lambda: turn_over(app, server, 1, C), "/exit\r")
    assert seen["projects"] == ["Acme (current)", "Website"]
    assert seen["selected"] == 0
    assert len(seen["sessions"]) == 1 and seen["sessions"][0].startswith("Landing page")
    assert app.project["id"] == "p2"
    assert tasks(server, C) == [message("hello")]
    assert "project · Website" in screen_of(app).text


async def test_another_project_with_no_session_picked_opens_none_there(tmp_path):
    server = server_with_sessions(tmp_path, auto_approve=1)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe, options=_resume(A))

        async def pick_then_esc():
            await until(lambda: app._picker is not None)
            pipe.send_text(DOWN + "\r")                   # Website
            await until(lambda: app._picker is not None
                        and app._picker.ask.plain_question == "Resume which session?")
            pipe.send_text("\x1b")
            await until(lambda: app._picker is None)

        async def created():
            await until(lambda: server.posts("/api/projects/p2/sessions"))
            await at_prompt(app)

        await run_keys(app, pipe, "/project\r", pick_then_esc, "/think high\r", "new work\r",
                       created, "/exit\r")
    assert server.posts("/api/projects/p2/sessions") == [{"title": "new work"}]
    sid = server.posts("/api/projects/p2/sessions") and server.sessions["p2"][0]["id"]
    assert tasks(server, sid) == [message("new work", reasoning_effort="high")]
    assert not tasks(server, A)
    assert "approve-all" not in status(app)                # the old session's switch went with it


async def test_project_on_esc_changes_nothing(tmp_path):
    server = server_with_sessions(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe, options=_resume(A))

        async def esc():
            await until(lambda: app._picker is not None)
            pipe.send_text("\x1b")
            await until(lambda: app._picker is None)

        await run_keys(app, pipe, "/project\r", esc, "/exit\r")
    assert app.project["id"] == "p1" and app.session_id == A


# ---- /approve-all, /plan-mode: the session's record ------------------------------------------
async def test_approve_all_posts_and_the_status_line_reads_the_record(tmp_path):
    server = server_with_sessions(tmp_path)
    seen = {}
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe, options=_resume(A))

        async def on():
            await until(lambda: len(server.posts(f"/api/sessions/{A}/auto-approve")) == 1)
            await at_prompt(app)
            seen["on"] = status(app)

        async def off():
            await until(lambda: len(server.posts(f"/api/sessions/{A}/auto-approve")) == 2)
            await at_prompt(app)
            seen["off"] = status(app)

        await run_keys(app, pipe, "/approve-all on\r", on, "/approve-all off\r", off, "/exit\r")
    assert server.posts(f"/api/sessions/{A}/auto-approve") == [{"enabled": True},
                                                              {"enabled": False}]
    assert seen["on"].startswith("? shortcuts · approve-all · ")
    assert "approve-all" not in seen["off"]
    assert "Approve all · on" in screen_of(app).text


async def test_plan_mode_posts_and_shows_while_on(tmp_path):
    server = server_with_sessions(tmp_path)
    seen = {}
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe, options=_resume(A))

        async def on():
            await until(lambda: len(server.posts(f"/api/sessions/{A}/plan-mode")) == 1)
            await at_prompt(app)
            seen["on"] = status(app)

        async def off():
            await until(lambda: len(server.posts(f"/api/sessions/{A}/plan-mode")) == 2)
            await at_prompt(app)
            seen["off"] = status(app)

        await run_keys(app, pipe, "/plan-mode on\r", on, "/plan-mode off\r", off, "/exit\r")
    assert server.posts(f"/api/sessions/{A}/plan-mode") == [{"enabled": True}, {"enabled": False}]
    assert "plan-mode" in seen["on"] and "plan-mode" not in seen["off"]


async def test_a_resumed_sessions_switches_show_from_its_record(tmp_path):
    server = server_with_sessions(tmp_path, auto_approve=1, plan_mode=1)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe, options=_resume(A))
        await run_keys(app, pipe, "/exit\r")
    assert status(app).startswith("? shortcuts · approve-all · plan-mode · ")
    assert not server.posts("/auto-approve") and not server.posts("/plan-mode")


async def test_a_switch_the_server_refused_is_not_shown_on(tmp_path):
    server = server_with_sessions(tmp_path)
    server.switch_code = 500
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe, options=_resume(A))

        async def refused():
            await until(lambda: "/approve-all failed" in screen_of(app).text)

        await run_keys(app, pipe, "/approve-all on\r", refused, "/exit\r")
    assert "approve-all" not in status(app)


async def test_a_switch_changed_elsewhere_shows_at_the_next_read_of_the_record(tmp_path):
    server = server_with_sessions(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe, options=_resume(A))

        async def elsewhere():
            await at_prompt(app)
            assert "plan-mode" not in status(app)
            server.sessions["p1"][0]["plan_mode"] = 1    # turned on in the web app

        async def listed():
            await until(lambda: "Relay errors" in screen_of(app).text)
            await at_prompt(app)

        await run_keys(app, pipe, elsewhere, "/sessions\r", listed, "/exit\r")
    assert "plan-mode" in status(app)


async def test_switching_session_shows_that_sessions_switches(tmp_path):
    server = server_with_sessions(tmp_path, auto_approve=1)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe, options=_resume(A))

        async def switched():
            await until(lambda: app.session_id == B)
            await at_prompt(app)

        await run_keys(app, pipe, "/resume 2\r", switched, "/exit\r")
    assert "approve-all" not in status(app)


async def test_on_off_is_required(tmp_path):
    server = server_with_sessions(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe, options=_resume(A))

        async def said():
            await until(lambda: screen_of(app).text.count(" on|off") == 3)

        await run_keys(app, pipe, "/approve-all maybe\r", "/plan-mode\r", "/verify yes\r", said,
                       "/exit\r")
    assert not server.posts("/auto-approve") and not server.posts("/plan-mode")


# ---- /think, /verify stick to the session; /research is one-shot ----------------------------------
async def test_a_plain_message_sends_the_webs_body_with_verify_from_settings(tmp_path):
    """A message posts what the web composer posts (api.ts enqueueTask), verify included — from
    Settings' `verify_before_done`, not the server's own default."""
    server = server_with_sessions(tmp_path)
    server.settings["verify_before_done"] = True
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe, options=_resume(A))
        await run_keys(app, pipe, "one\r", lambda: turn_over(app, server, 1), "/exit\r")
    assert tasks(server) == [{"text": "one", "reasoning_effort": "", "deep_research": False,
                              "depth": "grundig", "verify": True, "attachments": []}]


async def test_a_plain_message_is_not_verified_when_settings_say_so(tmp_path):
    server = server_with_sessions(tmp_path)
    server.settings["verify_before_done"] = False
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe, options=_resume(A))
        await run_keys(app, pipe, "one\r", lambda: turn_over(app, server, 1), "/exit\r")
    assert tasks(server)[0]["verify"] is False


async def test_think_sticks_to_the_session_until_changed(tmp_path):
    server = server_with_sessions(tmp_path)
    seen = {}
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe, options=_resume(A))

        async def chosen():
            await until(lambda: "think at high" in screen_of(app).text)
            await at_prompt(app)
            seen["chosen"] = status(app)

        async def after_two():
            await turn_over(app, server, 2)
            seen["after"] = status(app)

        await run_keys(app, pipe, "/think high\r", chosen, "one\r",
                       lambda: turn_over(app, server, 1), "two\r", after_two,
                       "/think inherit\r", "three\r", lambda: turn_over(app, server, 3), "/exit\r")
    assert tasks(server) == [message("one", reasoning_effort="high"),
                             message("two", reasoning_effort="high"), message("three")]
    assert "think high" in seen["chosen"] and "think high" in seen["after"]
    assert "think" not in status(app)


async def test_think_off(tmp_path):
    server = server_with_sessions(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe, options=_resume(A))
        await run_keys(app, pipe, "/think off\r", "one\r", lambda: turn_over(app, server, 1),
                       "/exit\r")
    assert tasks(server) == [message("one", reasoning_effort="off")]


async def test_think_refuses_a_level_the_server_does_not_have(tmp_path):
    server = server_with_sessions(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe, options=_resume(A))

        async def said():
            await until(lambda: "/think <level> — inherit, off, low, medium, high"
                        in screen_of(app).text)

        await run_keys(app, pipe, "/think xhigh\r", said, "one\r",
                       lambda: turn_over(app, server, 1), "/exit\r")
    assert tasks(server) == [message("one")]


async def test_verify_sticks_to_the_session_until_changed(tmp_path):
    server = server_with_sessions(tmp_path)
    seen = {}
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe, options=_resume(A))

        async def chosen():
            await at_prompt(app)
            await until(lambda: "verify off" in status(app))
            seen["chosen"] = status(app)

        await run_keys(app, pipe, "/think low\r", "/verify off\r", chosen, "one\r",
                       lambda: turn_over(app, server, 1), "two\r",
                       lambda: turn_over(app, server, 2), "/verify on\r", "three\r",
                       lambda: turn_over(app, server, 3), "/exit\r")
    assert seen["chosen"].startswith("? shortcuts · think low · verify off · ")
    assert tasks(server) == [message("one", reasoning_effort="low", verify=False),
                             message("two", reasoning_effort="low", verify=False),
                             message("three", reasoning_effort="low", verify=True)]


async def test_a_changed_settings_default_wins_over_the_sessions_verify(tmp_path):
    """The web's composer follows Settings' default again when it changes (redesign
    store/composer.ts followVerifyDefault)."""
    server = server_with_sessions(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe, options=_resume(A))

        async def changed_in_the_app():
            await at_prompt(app)
            server.settings["verify_before_done"] = True

        async def read():
            await until(lambda: "keys are typed masked" in screen_of(app).text)
            await at_prompt(app)

        await run_keys(app, pipe, "/verify off\r", changed_in_the_app, "/servers\r", read,
                       "one\r", lambda: turn_over(app, server, 1), "/exit\r")
    assert tasks(server) == [message("one", verify=True)]
    assert "verify" not in status(app)


async def test_research_is_one_shot_and_carries_the_sessions_choices(tmp_path):
    server = server_with_sessions(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe, options=_resume(A))
        await run_keys(app, pipe, "/think medium\r", "/research  which codecs does it support? \r",
                       lambda: turn_over(app, server, 1), "and then\r",
                       lambda: turn_over(app, server, 2), "/exit\r")
    assert tasks(server) == [
        message("which codecs does it support?", reasoning_effort="medium", deep_research=True),
        message("and then", reasoning_effort="medium")]
    assert "› which codecs does it support?" in screen_of(app).text


async def test_research_without_a_question_says_how(tmp_path):
    server = server_with_sessions(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe, options=_resume(A))

        async def said():
            await until(lambda: "/research <question>" in screen_of(app).text)

        await run_keys(app, pipe, "/research\r", said, "/exit\r")
    assert not tasks(server)


async def test_a_refused_send_keeps_the_choice_for_the_retry(tmp_path):
    server = server_with_sessions(tmp_path)
    server.refuse_tasks = "busy"
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe, options=_resume(A))

        async def refused():
            await until(lambda: "Sending failed: busy" in screen_of(app).text)
            await at_prompt(app)
            server.refuse_tasks = None
            pipe.send_text("\x15")                          # clear the draft that came back

        await run_keys(app, pipe, "/verify on\r", "one\r", refused, "again\r",
                       lambda: turn_over(app, server, 2), "/exit\r")
    assert tasks(server) == [message("one", verify=True), message("again", verify=True)]


async def test_a_choice_before_a_failed_first_message_follows_the_replacement(tmp_path):
    server = server_with_sessions(tmp_path)
    server.refuse_tasks = "busy"
    seen = {}
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def refused():
            await until(lambda: "Sending failed: busy" in screen_of(app).text)
            await at_prompt(app)
            seen["status"] = status(app)
            server.refuse_tasks = None
            pipe.send_text("\x15")

        async def sent():
            await until(lambda: len(tasks(server, app.session_id)) == 1)
            await at_prompt(app)

        await run_keys(app, pipe, "/verify on\r", "one\r", refused, "again\r", sent, "/exit\r")
    assert "verify on" in seen["status"]
    task_paths = [p for m, p, _ in server.requests
                  if m == "POST" and p.endswith("/tasks")]
    assert len(task_paths) == 2
    first_sid, second_sid = (p.split("/")[3] for p in task_paths)
    assert first_sid != second_sid
    assert tasks(server, first_sid) == [message("one", verify=True)]
    assert tasks(server, second_sid) == [message("again", verify=True)]


async def test_a_choice_never_rides_into_another_session_and_waits_in_its_own(tmp_path):
    server = server_with_sessions(tmp_path)
    seen = {}
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe, options=_resume(A))

        async def in_b():
            await turn_over(app, server, 1, B)
            seen["b"] = status(app)

        await run_keys(app, pipe, "/think high\r", "/resume 2\r", resumed(app, B), "go\r", in_b,
                       "/resume 1\r", resumed(app, A), "back\r",
                       lambda: turn_over(app, server, 1, A), "/exit\r")
    assert tasks(server, B) == [message("go")]
    assert "think" not in seen["b"]
    assert tasks(server, A) == [message("back", reasoning_effort="high")]


# ---- the registry, completion, parity ----------------------------------------------------------
def test_the_commands_are_registered_with_their_arguments():
    for name, args in (("/rename", "<title>"), ("/pin", ""), ("/unpin", ""), ("/delete", ""),
                       ("/project", ""), ("/approve-all", "on|off"), ("/plan-mode", "on|off"),
                       ("/think", "<level>"), ("/verify", "on|off"),
                       ("/research", "<question>")):
        assert name in COMMANDS and COMMANDS[name].args_help == args


def test_completion_offers_levels_and_on_off():
    assert [v for v, _ in slash_completions("/think ")] == [
        "inherit", "off", "low", "medium", "high"]
    # Which wire value gives a level is measured per model (glyph/agent/effort_calibration.py), so
    # the CLI promises an order, not a cost measured on one model.
    assert dict(slash_completions("/think "))["high"] == "most thinking"
    assert [v for v, _ in slash_completions("/think m")] == ["medium"]
    for name in ("/verify", "/approve-all", "/plan-mode"):
        assert [v for v, _ in slash_completions(f"{name} ")] == ["on", "off"]
    assert [v for v, _ in slash_completions("/verify of")] == ["off"]


def test_the_routes_it_uses_are_covered():
    for route in (("POST", "/api/sessions/{session_id}/auto-approve"),
                  ("POST", "/api/sessions/{session_id}/plan-mode")):
        assert "glyph (inline)" in CLI_COVERED[route] and route not in UI_ONLY
    assert "/rename" in CLI_COVERED[("PATCH", "/api/sessions/{session_id}")]
    assert "/delete" in CLI_COVERED[("DELETE", "/api/sessions/{session_id}")]
    assert "/think" in CLI_COVERED[("POST", "/api/sessions/{session_id}/tasks")]


def _resume(sid):
    from glyph.cli_session.app import Options

    return Options(resume=sid)


_ = asyncio  # the loop the tests run in
