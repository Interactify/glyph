"""Regressions from the B1 final review (I1–I6, M1–M6) — the reviewer's probes, made tests.

Each drives the session against the fake gateway in test_cli_session.py and asserts what the person
would see or what reached the server. The I-tests failed on 20b380e2.
"""
from __future__ import annotations

import asyncio
import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output.vt100 import Vt100_Output

from glyph.cli_session import app as session_app
from glyph.cli_session.prompts import Ask, Chooser
from glyph.cli_session.render import Renderer
from glyph.cli_session.theme import TOKYO_NIGHT, load_theme
from tests.backend.cli_screen import Screen
from tests.backend.test_cli_prompts import answer_with, asking, asks, password
from tests.backend.test_cli_session import (FIXTURES, FakeServer, at_prompt, finished_turn,
                                            make_app, message, run_keys, screen_of, tty_console,
                                            until)

THEME = load_theme(themes_dir=FIXTURES / "absent")
REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _fast(monkeypatch):
    monkeypatch.setattr(session_app, "POLL_SECONDS", 0.05)


def history(tmp_path) -> str:
    f = tmp_path / "config" / "glyph" / "history"
    return f.read_text() if f.exists() else ""


# ---- I1: Esc on the project picker ----------------------------------------------------------
async def test_esc_on_the_project_picker_leaves(tmp_path):
    server = FakeServer(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe, cwd=tmp_path / "elsewhere")
        task = asyncio.create_task(app.run())
        try:
            await until(lambda: app.choosing)
            pipe.send_text("\x1b")
            code = await asyncio.wait_for(task, 3)
        finally:
            task.cancel()
    assert code == 0
    assert app.project is None
    assert not server.posts("/sessions") and not server.posts("/tasks")


# ---- I2: only this session's events --------------------------------------------------------
async def test_another_sessions_events_are_never_rendered_here(tmp_path):
    server = FakeServer(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def other():
            await at_prompt(app)
            server.push(*finished_turn("OTHER" + "0" * 27, "Secret of another session.")[2:-1])
            await asyncio.sleep(0.3)

        async def sent():
            await until(lambda: server.posts("/tasks"))
            await at_prompt(app)

        await run_keys(app, pipe, other, "hello\r", sent, "/exit\r")
    lines = screen_of(app).lines
    assert "Secret of another session." not in lines
    assert "You said: hello" in lines


async def test_an_idle_prompt_keeps_no_backlog_of_other_sessions(tmp_path):
    server = FakeServer(tmp_path)
    held = []
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def other():
            await at_prompt(app)
            for _ in range(500):
                server.push({"type": "assistant_token", "session_id": "x" * 32, "delta": "t"})
            await until(lambda: server.queue.empty())
            await asyncio.sleep(0.05)
            held.append(len(app._backlog))

        await run_keys(app, pipe, other, "/exit\r")
    assert held == [0]


def test_a_renderer_without_a_session_ignores_scoped_events():
    r = Renderer(tty_console(), theme=THEME)
    r.handle({"type": "run_started", "session_id": "someone-else"})
    assert not r.working
    r.handle({"type": "notice", "message": "unscoped notices still show"})
    assert "unscoped notices still show" in Screen(r.console.file.getvalue()).text


# ---- I3: a turn whose end was lost ---------------------------------------------------------
async def test_esc_on_a_run_that_already_ended_gives_the_prompt_back(tmp_path):
    server = FakeServer(tmp_path)
    server.on_task = lambda sid, text: [{"type": "run_started", "session_id": sid, "task": text}]
    server.on_stop = lambda sid: []            # the real stop emits nothing for an idle session
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def lost_end():
            await until(lambda: app.renderer.working)
            server.sessions["p1"][0]["status"] = "done"     # it ended; the event never came
            pipe.send_text("\x1b")
            await until(lambda: server.posts("/stop"))
            await asyncio.wait_for(at_prompt(app), 2)

        await run_keys(app, pipe, "go\r", lost_end, "/exit\r")
    assert not app.renderer.working


async def test_a_reconnect_ends_a_turn_whose_end_went_by_while_the_stream_was_down(tmp_path):
    server = FakeServer(tmp_path)
    server.on_task = lambda sid, text: [{"type": "run_started", "session_id": sid, "task": text}]
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def dropped():
            await until(lambda: app.renderer.working)
            server.sessions["p1"][0]["status"] = "done"
            server.drop()
            await asyncio.wait_for(at_prompt(app), 4)

        await run_keys(app, pipe, "go\r", dropped, "/exit\r")
    assert server.connects >= 2
    assert not server.posts("/stop")
    text = screen_of(app).text
    assert "reconnecting" in text and "Reconnected." in text


# ---- I4: a refused send --------------------------------------------------------------------
async def test_a_send_the_server_refuses_is_an_error_not_a_turn(tmp_path):
    server = FakeServer(tmp_path)
    server.refuse_tasks = "no such session"
    working = []
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        real = app.renderer._on_run_started
        app.renderer._on_run_started = lambda e: (working.append(e), real(e))

        async def refused():
            await until(lambda: server.posts("/tasks"))
            await asyncio.wait_for(at_prompt(app), 2)

        await run_keys(app, pipe, "hello\r", refused, "\x15/exit\r")
    scr = screen_of(app)
    assert "no such session" in scr.text
    assert scr.fg("no such session") == THEME.colors["error"]
    assert not working and not app.renderer.working


@pytest.mark.parametrize("http_error", [False, True], ids=["refusal", "http-error"])
async def test_a_failed_first_send_removes_its_empty_session(tmp_path, http_error):
    server = FakeServer(tmp_path)
    server.refuse_tasks = "no such session"
    if http_error:
        original_handler = server.handler
        first_task = True

        def handler(request):
            nonlocal first_task
            if first_task and request.method == "POST" and request.url.path.endswith("/tasks"):
                first_task = False
                original_handler(request)       # record the request and its refusal response
                return httpx.Response(500, json={"detail": "task failed"}, request=request)
            return original_handler(request)

        server.handler = handler
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def refused():
            await until(lambda: "Sending failed:" in screen_of(app).text)
            await at_prompt(app)
            assert app.session_id is None
            server.refuse_tasks = None
            pipe.send_text("\x15")                          # clear the draft that came back

        async def sent():
            await until(lambda: len(server.posts("/tasks")) == 2)
            await at_prompt(app)

        await run_keys(app, pipe, "first\r", refused, "second\r", sent, "/exit\r")
    task_paths = [p for m, p, _ in server.requests
                  if m == "POST" and p.endswith("/tasks")]
    assert len(task_paths) == 2
    first_sid, second_sid = (p.split("/")[3] for p in task_paths)
    assert first_sid != second_sid                       # the retry does not reuse the failed one
    assert server.deletes(f"/api/sessions/{first_sid}") == 1
    assert [r["id"] for r in server.sessions["p1"]] == [second_sid]


async def _first_send_that_ends_in(tmp_path, error, accepted):
    server = FakeServer(tmp_path)
    original = server.handler
    failed_once = []

    def handler(request):
        if not failed_once and request.method == "POST" and request.url.path.endswith("/tasks"):
            failed_once.append(True)
            if accepted:
                original(request)
            raise error("no answer", request=request)
        return original(request)
    server.handler = handler
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def told():
            await until(lambda: bool(failed_once) and "no answer" in screen_of(app).text)
            await at_prompt(app)
        await run_keys(app, pipe, "important\r", told, "\x15/exit\r")
    return server, app


async def test_a_message_the_server_may_have_taken_keeps_its_conversation(tmp_path):
    """A late answer is not a refusal: the run may be going, and deleting its conversation loses it."""
    server, app = await _first_send_that_ends_in(tmp_path, httpx.ReadTimeout, accepted=True)
    assert not [p for m, p, _ in server.requests if m == "DELETE"]
    assert [r["id"] for r in server.sessions["p1"]] == [app.session_id]
    assert "may have" in screen_of(app).text


def test_a_proxys_timeout_does_not_say_the_message_was_refused():
    from glyph.cli_session.app import _never_taken
    request = httpx.Request("POST", "http://x/tasks")

    def answered(code):
        return httpx.HTTPStatusError("x", request=request, response=httpx.Response(code, request=request))
    assert _never_taken(answered(404)) and _never_taken(answered(500))
    assert not _never_taken(answered(502)) and not _never_taken(answered(504))
    assert not _never_taken(httpx.RemoteProtocolError("dropped"))


async def test_a_message_that_never_left_takes_its_empty_conversation_along(tmp_path):
    server, app = await _first_send_that_ends_in(tmp_path, httpx.ConnectError, accepted=False)
    assert server.sessions["p1"] == [] and app.session_id is None


# ---- I5: a password never becomes a message ----------------------------------------------------
SECRET_TAIL = "er2-SECRET"


@pytest.mark.parametrize("gone", ["withdrawn", "run_ended", "answered_elsewhere"])
async def test_a_password_typed_into_a_closing_box_goes_nowhere(tmp_path, gone):
    server = FakeServer(tmp_path)
    server.on_task = lambda sid, text: asks(sid, password())
    pt_screen = io.StringIO()
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        app._pt_output = Vt100_Output(pt_screen, lambda: Size(rows=40, columns=100),
                                      term="xterm-256color")

        async def typing_when_it_goes():
            await asking(app)
            pipe.send_text("hunt")
            await asyncio.sleep(0.1)
            sid = server.sessions["p1"][0]["id"]
            if gone == "withdrawn":
                server.push({"type": "prompt_withdrawn", "id": "pw1", "session_id": sid})
            elif gone == "run_ended":
                server.push({"type": "run_finished", "session_id": sid})
            else:
                server.pending.clear()
            await asyncio.sleep(0.2)
            pipe.send_text(SECRET_TAIL + "\r")          # the person's fingers keep going
            await asyncio.sleep(0.2)
            server.push({"type": "run_finished", "session_id": sid})
            await at_prompt(app)
            await asyncio.sleep(0.1)
            assert app._prompt.default_buffer.text == ""

        await run_keys(app, pipe, "install it\r", typing_when_it_goes, "/exit\r")
    assert server.posts("/tasks") == [message("install it")]
    assert not server.posts("/api/passwords/pw1")
    for where in (history(tmp_path), app.renderer.console.file.getvalue(),
                  pt_screen.getvalue()):
        assert SECRET_TAIL not in where and "hunt" not in where


async def test_enter_typed_during_a_turn_never_sends_by_itself(tmp_path):
    server = FakeServer(tmp_path)
    server.on_task = lambda sid, text: [{"type": "run_started", "session_id": sid, "task": text}]
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def type_ahead():
            await until(lambda: app.renderer.working)
            pipe.send_text("next thing\r")
            await asyncio.sleep(0.2)
            server.push({"type": "run_finished",
                         "session_id": server.sessions["p1"][0]["id"]})
            await at_prompt(app)
            await asyncio.sleep(0.2)
            assert server.posts("/tasks") == [message("go")]
            assert app._prompt.default_buffer.text == "next thing"   # waiting, not sent

        await run_keys(app, pipe, "go\r", type_ahead, "\x15/exit\r")


# ---- I6: the event stream's errors -------------------------------------------------------------
def test_the_websockets_floor_has_the_module_the_cli_imports():
    text = (REPO / "backend" / "pyproject.toml").read_text()
    assert '"websockets>=13.0"' in text           # websockets.asyncio arrived in 13.0
    import websockets.asyncio.client  # noqa: F401


async def test_a_stream_that_cannot_start_says_why_and_does_not_retry(tmp_path):
    server = FakeServer(tmp_path)
    server.stream_error = ImportError("No module named 'websockets.asyncio'")
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def look():
            await at_prompt(app)
            await asyncio.sleep(1.2)

        await run_keys(app, pipe, look, "/exit\r")
    text = screen_of(app).text
    assert "websockets.asyncio" in text
    assert "reconnecting" not in text
    assert server.connects == 1


async def test_a_refused_handshake_is_said_plainly(tmp_path):
    from websockets.exceptions import InvalidURI

    server = FakeServer(tmp_path)
    server.stream_error = InvalidURI("ws://nowhere", "not a websocket URI")
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def look():
            await at_prompt(app)
            await asyncio.sleep(0.3)

        await run_keys(app, pipe, look, "/exit\r")
    text = screen_of(app).text
    assert "not a websocket URI" in text and "reconnecting" not in text


async def test_an_event_that_fails_to_render_is_not_a_lost_stream(tmp_path):
    server = FakeServer(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        real = app.renderer.handle

        def handle(e):
            if e.get("type") == "tool_call_start":
                raise ValueError("odd event")
            real(e)
        app.renderer.handle = handle

        async def turn_done():
            await until(lambda: server.posts("/tasks"))
            await asyncio.wait_for(at_prompt(app), 3)

        await run_keys(app, pipe, "hello\r", turn_done, "/exit\r")
    text = screen_of(app).text
    assert "odd event" in text and "tool_call_start" in text
    assert "Lost the server's event stream" not in text
    assert "You said: hello" in text                  # the events after it still arrived
    assert server.connects == 1


async def test_a_dropped_connection_still_reconnects(tmp_path):
    server = FakeServer(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def dropped():
            await at_prompt(app)
            server.drop()
            await until(lambda: server.connects >= 2)

        async def sent():
            await until(lambda: server.posts("/tasks"))
            await at_prompt(app)

        await run_keys(app, pipe, dropped, "hi\r", sent, "/exit\r")
    assert "You said: hi" in screen_of(app).text


# ---- M1: ^C^C in one read ----------------------------------------------------------------
async def test_ctrl_c_twice_at_once_still_stops_the_run(tmp_path):
    server = FakeServer(tmp_path)
    server.on_task = lambda sid, text: [{"type": "run_started", "session_id": sid, "task": text}]
    server.on_stop = lambda sid: []
    server.stop_delay = 0.3
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def both():
            await until(lambda: app.renderer.working)
            pipe.send_text("\x03\x03")

        code = await run_keys(app, pipe, "go\r", both)
    assert code == 0
    assert len(server.posts("/stop")) == 1


# ---- M2: piped stdin is plain ---------------------------------------------------------------
def test_piped_stdin_gets_a_plain_console():
    c = session_app.make_console(stdin_tty=False)
    assert not c.is_terminal and c.no_color
    assert Renderer(c, theme=THEME).plain


# ---- M3: first paint -----------------------------------------------------------------------
@pytest.mark.skipif(bool(os.environ.get("CI_SLOW")) or "coverage" in sys.modules
                    or sys.gettrace() is not None, reason="timing is meaningless here")
async def test_the_header_renders_within_150_ms(tmp_path):
    server = FakeServer(tmp_path)
    painted = []
    with create_pipe_input() as pipe:
        t0 = time.perf_counter()
        app = make_app(server, tmp_path, pt_input=pipe)
        real = app.renderer.update_header
        app.renderer.update_header = lambda info: (real(info), painted.append(
            time.perf_counter() - t0))

        async def look():
            await at_prompt(app)

        await run_keys(app, pipe, look, "/exit\r")
    assert painted, "the header was never filled in"
    assert painted[0] < 0.150, f"the header took {painted[0] * 1000:.0f} ms"
    assert any("project  Acme" in ln for ln in screen_of(app).lines)


# ---- M4: a send that cannot go out -----------------------------------------------------------
async def test_a_send_without_a_stream_creates_nothing_and_keeps_the_text(tmp_path, monkeypatch):
    monkeypatch.setattr(session_app, "CONNECT_SECONDS", 0.2)
    server = FakeServer(tmp_path)
    server.stream_error = ConnectionRefusedError("refused")
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def failed():
            await until(lambda: "No event stream" in screen_of(app).text)
            await at_prompt(app)
            await asyncio.sleep(0.05)
            assert app._prompt.default_buffer.text == "hello there"

        await run_keys(app, pipe, "hello there\r", failed, "\x15/exit\r")
    assert not server.posts("/sessions")                  # no empty session left behind
    assert not server.posts("/tasks")


# ---- M5: a late error never prints over the prompt -----------------------------------------------
async def test_a_stop_that_fails_after_the_turn_never_prints_under_the_prompt(tmp_path):
    server = FakeServer(tmp_path)
    server.on_task = lambda sid, text: [{"type": "run_started", "session_id": sid, "task": text}]
    server.on_stop = lambda sid: []
    server.stop_delay, server.stop_code = 0.4, 500
    printed_while_prompting = []
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        real_say = app.renderer.say

        def say(lines, kind="info"):
            if any("Stopping failed" in getattr(ln, "plain", "") for ln in lines):
                printed_while_prompting.append(
                    app._prompt is not None and app._prompt.app.is_running)
            real_say(lines, kind)
        app.renderer.say = say

        async def late():
            await until(lambda: app.renderer.working)
            pipe.send_text("half")                          # typed ahead into the next prompt
            await asyncio.sleep(0.1)
            pipe.send_text("\x1b")
            await until(lambda: app._stopping)
            sid = server.sessions["p1"][0]["id"]
            server.push({"type": "session_status", "session_id": sid, "status": "stopped"})
            await at_prompt(app)
            await until(lambda: "Stopping failed" in screen_of(app).text)
            await at_prompt(app)
            await asyncio.sleep(0.1)
            assert app._prompt.default_buffer.text == "half"   # the prompt came back as it was

        await run_keys(app, pipe, "go\r", late, "\x15/exit\r")
    assert printed_while_prompting == [False]


# ---- M6: the Chooser's own fields ----------------------------------------------------------------
def test_the_chooser_declares_what_the_loop_sets():
    c = Chooser(Ask(question=[("", "q")], options=["a"]), THEME)
    assert c.withdrawable is True and c.gone == ""


# ---- M7: the fallback theme against the web's real file --------------------------------------------
def test_the_fallback_theme_matches_the_redesign_branch_when_it_is_there(tmp_path):
    try:
        raw = subprocess.run(["git", "-C", str(REPO), "show",
                              "feat/redesign:frontend/src/themes/tokyo-night.json"],
                             capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        pytest.skip("git is not available")
    if raw.returncode != 0:
        pytest.skip("feat/redesign is not in this repository")
    (tmp_path / "tokyo-night.json").write_text(raw.stdout)
    assert load_theme("tokyo-night", themes_dir=tmp_path).colors == TOKYO_NIGHT
    assert json.loads(raw.stdout)["id"] == "tokyo-night"


# =====================================================================================================
# The re-review of 412a3dbe (N1–N4). The fake server now emits a run AFTER the tasks POST returns,
# as the real engine does, so a status read before the message was accepted can race it.
# =====================================================================================================
def _later_run(server, sid, answer):
    """The run of a message the server accepted earlier, arriving now."""
    server.push(*finished_turn(sid, answer)[1:])


# ---- N1: a status read before this turn's message was accepted never ends the turn -------------
async def test_a_reconnect_at_the_idle_prompt_does_not_end_the_next_turn(tmp_path):
    server = FakeServer(tmp_path)
    n = {"i": 0}

    def on_task(sid, text):
        n["i"] += 1
        if n["i"] == 1:
            return finished_turn(sid, f"You said: {text}")
        return [{"type": "session_status", "session_id": sid, "status": "queued"}]
    server.on_task = on_task
    seen = {}
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def first_done():
            await until(lambda: server.posts("/tasks"))
            await at_prompt(app)
            server.drop()                                   # the laptop sleeps …
            await until(lambda: server.connects >= 2)
            await asyncio.sleep(0.3)                        # … and a status re-read could land

        async def second_sent():
            await until(lambda: len(server.posts("/tasks")) == 2)
            await asyncio.sleep(0.3)
            seen["mode_after_send"] = app.mode
            _later_run(server, server.sessions["p1"][0]["id"], "Second answer.")
            await until(lambda: "Second answer." in screen_of(app).text)
            await at_prompt(app)

        await run_keys(app, pipe, "first\r", first_done, "second\r", second_sent, "/exit\r")
    assert seen["mode_after_send"] == "turn"


async def test_a_send_that_waits_for_a_reconnect_is_not_ended_by_the_old_status(tmp_path):
    server = FakeServer(tmp_path)
    n = {"i": 0}

    def on_task(sid, text):
        n["i"] += 1
        return finished_turn(sid, f"You said: {text}") if n["i"] == 1 else []
    server.on_task = on_task
    seen = {}
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def first_done():
            await until(lambda: server.posts("/tasks"))
            await at_prompt(app)
            server.drop()
            await until(lambda: app._stream_lost)          # "second" is typed while it is down

        async def second_sent():
            await until(lambda: len(server.posts("/tasks")) == 2)
            await asyncio.sleep(0.3)
            seen["mode_after_send"] = app.mode
            _later_run(server, server.sessions["p1"][0]["id"], "Second answer.")
            await until(lambda: "Second answer." in screen_of(app).text)
            await at_prompt(app)

        await run_keys(app, pipe, "first\r", first_done, "second\r", second_sent, "/exit\r")
    assert seen["mode_after_send"] == "turn"


async def test_a_stop_whose_re_read_answers_after_the_turn_does_not_end_the_next(tmp_path):
    server = FakeServer(tmp_path)
    n = {"i": 0}

    def on_task(sid, text):
        n["i"] += 1
        if n["i"] == 1:
            return [{"type": "session_status", "session_id": sid, "status": "running"},
                    {"type": "run_started", "session_id": sid, "task": text}]
        return [{"type": "session_status", "session_id": sid, "status": "queued"}]
    server.on_task = on_task
    # the stop takes at once ("stopped" is what a read now says) and its events end the turn;
    # the stop's status re-read is read then, but answers only after the next turn began
    server.on_stop = lambda sid: (server._set_status(sid, "stopped"), [
        {"type": "run_finished", "session_id": sid},
        {"type": "session_status", "session_id": sid, "status": "stopped"}])[1]
    slow = {"on": False}

    def handler(request):
        if slow["on"] and request.method == "GET" and request.url.path.endswith("/sessions"):
            answer = server._handle(request)       # read now ("stopped") …
            answer.read()

            async def later():                     # … answered after the next turn began
                await asyncio.sleep(0.4)
                return answer
            return later()
        return server.handler(request)
    seen = {}
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        app.api._c._transport = __import__("httpx").MockTransport(handler)

        async def stopped():
            await until(lambda: app.renderer.working)
            slow["on"] = True
            pipe.send_text("\x1b")
            await at_prompt(app)

        async def second_sent():
            await until(lambda: len(server.posts("/tasks")) == 2)
            await asyncio.sleep(0.6)                       # the late re-read has answered
            seen["mode_after_send"] = app.mode
            _later_run(server, server.sessions["p1"][0]["id"], "Second answer.")
            await until(lambda: "Second answer." in screen_of(app).text)
            await at_prompt(app)

        await run_keys(app, pipe, "first\r", stopped, "second\r", second_sent, "/exit\r")
    assert seen["mode_after_send"] == "turn"


# ---- N2: a stream error never prints under the project picker --------------------------------
async def test_a_stream_error_during_the_picker_waits_for_it(tmp_path):
    server = FakeServer(tmp_path)
    server.stream_error = ImportError("No module named 'websockets.asyncio'")
    under_picker = []
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe, cwd=tmp_path / "elsewhere")
        real_say = app.renderer.say

        def say(lines, kind="info"):
            if any("cannot start" in getattr(ln, "plain", "") for ln in lines):
                under_picker.append(app.choosing)
            real_say(lines, kind)
        app.renderer.say = say

        async def pick():
            await until(lambda: app.choosing)
            await asyncio.sleep(0.2)                       # the stream has failed by now
            pipe.send_text("1")

        async def shown():
            await until(lambda: "cannot start" in screen_of(app).text)

        await run_keys(app, pipe, pick, shown, "/exit\r")
    assert under_picker == [False]


# ---- N3: the stream's two edges ------------------------------------------------------------
async def test_an_error_after_a_good_connect_reconnects_and_is_not_cannot_start(tmp_path):
    server = FakeServer(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def broken():
            await at_prompt(app)
            await app._connected.wait()
            server.break_with(RuntimeError("a bug in the reader"))
            await until(lambda: server.connects >= 2)

        async def sent():
            await until(lambda: server.posts("/tasks"))
            await until(lambda: "You said: hi" in screen_of(app).text)
            await at_prompt(app)

        await run_keys(app, pipe, broken, "hi\r", sent, "/exit\r")
    text = screen_of(app).text
    assert "a bug in the reader" in text and "cannot start" not in text


async def test_a_run_finished_that_fails_to_render_still_ends_the_turn(tmp_path):
    server = FakeServer(tmp_path)
    # no status after it: run_finished alone must end the turn
    server.on_task = lambda sid, text: finished_turn(sid, f"You said: {text}")[:-1]
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        real = app.renderer.handle

        def handle(e):
            if e.get("type") == "run_finished":
                raise ValueError("cannot draw the end")
            real(e)
        app.renderer.handle = handle

        async def ended():
            await until(lambda: server.posts("/tasks"))
            await asyncio.wait_for(at_prompt(app), 3)

        await run_keys(app, pipe, "hello\r", ended, "/exit\r")
    assert "cannot draw the end" in screen_of(app).text


async def test_a_synthetic_end_that_fails_to_render_still_ends_the_turn(tmp_path):
    server = FakeServer(tmp_path)
    server.on_task = lambda sid, text: [{"type": "run_started", "session_id": sid, "task": text}]
    server.on_stop = lambda sid: []
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        real = app.renderer.handle

        def handle(e):
            if e.get("type") == "run_finished":
                raise ValueError("cannot draw the end")
            real(e)
        app.renderer.handle = handle

        async def lost_end():
            await until(lambda: app.renderer.working)
            server.sessions["p1"][0]["status"] = "done"
            pipe.send_text("\x1b")
            await asyncio.wait_for(at_prompt(app), 3)

        await run_keys(app, pipe, "go\r", lost_end, "/exit\r")


# ---- N4: the parts of the last round no test held ------------------------------------------
async def test_an_answer_the_server_refuses_is_said_in_red(tmp_path):
    server = FakeServer(tmp_path)
    server.on_task = lambda sid, text: asks(sid, {"type": "approval_requested", "id": "ap1",
                                                  "command": "npm test"})
    server.refuse_answers = "that question has gone"
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def answer():
            await asking(app)
            pipe.send_text("\r")
            await until(lambda: "that question has gone" in screen_of(app).text)
            server.push({"type": "run_finished", "session_id": server.sessions["p1"][0]["id"]})
            await at_prompt(app)

        await run_keys(app, pipe, "run it\r", answer, "/exit\r")
    assert screen_of(app).fg("that question has gone") == THEME.colors["error"]


async def test_a_session_the_server_will_not_create_is_an_error(tmp_path):
    server = FakeServer(tmp_path)
    server.refuse_sessions = "the project is archived"
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def refused():
            await until(lambda: "the project is archived" in screen_of(app).text)
            await at_prompt(app)
            await asyncio.sleep(0.05)
            assert app._prompt.default_buffer.text == "hello"

        await run_keys(app, pipe, "hello\r", refused, "\x15/exit\r")
    assert not server.posts("/tasks") and app.session_id is None


async def test_a_second_esc_re_reads_the_status(tmp_path):
    server = FakeServer(tmp_path)
    server.on_task = lambda sid, text: [
        {"type": "session_status", "session_id": sid, "status": "running"},
        {"type": "run_started", "session_id": sid, "task": text}]
    server.on_stop = lambda sid: []            # the stop is taken; the run goes on for now
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def twice():
            await until(lambda: app.renderer.working)
            pipe.send_text("\x1b")
            await until(lambda: server.posts("/stop"))
            gets = len([r for r in server.requests if r[0] == "GET"
                        and r[1].endswith("/sessions")])
            await until(lambda: len([r for r in server.requests if r[0] == "GET" and
                                     r[1].endswith("/sessions")]) > gets - 1)
            await asyncio.sleep(0.2)
            assert app.mode == "turn"                       # still running: the turn goes on
            server.sessions["p1"][0]["status"] = "stopped"  # it ended; the event was lost
            pipe.send_text("\x1b")
            await asyncio.wait_for(at_prompt(app), 3)

        await run_keys(app, pipe, "go\r", twice, "/exit\r")
    assert len(server.posts("/stop")) == 1


async def test_a_deleted_session_ends_the_turn(tmp_path):
    server = FakeServer(tmp_path)
    server.on_task = lambda sid, text: [{"type": "run_started", "session_id": sid, "task": text}]
    server.on_stop = lambda sid: []
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def deleted():
            await until(lambda: app.renderer.working)
            server.sessions["p1"].clear()                   # deleted in the web app
            pipe.send_text("\x1b")
            await asyncio.wait_for(at_prompt(app), 3)

        await run_keys(app, pipe, "go\r", deleted, "/exit\r")


def test_main_gives_piped_stdin_a_plain_console(monkeypatch):
    made = {}

    class Stub:
        def __init__(self, *, renderer, **kw):
            made["renderer"] = renderer

        async def run(self):
            return 0

    monkeypatch.setattr(session_app, "SessionApp", Stub)
    monkeypatch.setattr(session_app.sys, "stdin", io.StringIO(""))
    assert session_app.main([]) == 0
    assert made["renderer"].plain and made["renderer"].console.no_color


async def test_a_line_of_the_loops_own_waits_while_a_question_is_up(tmp_path):
    server = FakeServer(tmp_path)
    server.on_task = lambda sid, text: asks(sid, {"type": "approval_requested", "id": "ap1",
                                                  "command": "npm test"})
    during = []
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        real_say = app.renderer.say

        def say(lines, kind="info"):
            if any("a late line" in getattr(ln, "plain", "") for ln in lines):
                during.append(app._chooser is not None and app._chooser.running)
            real_say(lines, kind)
        app.renderer.say = say

        async def answer():
            await asking(app)
            app._error("a late line")                       # e.g. a stop that failed late
            await asyncio.sleep(0.1)
            pipe.send_text("\r")
            await until(lambda: "a late line" in screen_of(app).text)
            await at_prompt(app)

        await run_keys(app, pipe, "run it\r", answer, "/exit\r")
    assert during == [False]


async def test_a_refused_handshake_is_said_once_however_often_it_is_retried(tmp_path):
    from websockets.exceptions import InvalidURI

    server = FakeServer(tmp_path)
    server.stream_error = InvalidURI("ws://nowhere", "not a websocket URI")
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def retried():
            await until(lambda: server.connects >= 3, timeout=6)

        await run_keys(app, pipe, retried, "/exit\r")
    assert screen_of(app).text.count("not a websocket URI") == 1


async def test_an_end_that_arrived_at_the_prompt_does_not_end_the_next_turn(tmp_path):
    server = FakeServer(tmp_path)
    n = {"i": 0}

    def on_task(sid, text):
        n["i"] += 1
        if n["i"] == 1:
            return finished_turn(sid, f"You said: {text}")[:-1]    # its final status comes late
        return [{"type": "session_status", "session_id": sid, "status": "queued"}]
    server.on_task = on_task
    seen = {}
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def late_status():
            await until(lambda: "You said: first" in screen_of(app).text)
            await at_prompt(app)
            sid = server.sessions["p1"][0]["id"]
            server.push({"type": "session_status", "session_id": sid, "status": "done"})
            await until(lambda: server.queue.empty())

        async def second_sent():
            await until(lambda: len(server.posts("/tasks")) == 2)
            await asyncio.sleep(0.3)
            seen["mode_after_send"] = app.mode
            _later_run(server, server.sessions["p1"][0]["id"], "Second answer.")
            await until(lambda: "Second answer." in screen_of(app).text)
            await at_prompt(app)

        await run_keys(app, pipe, "first\r", late_status, "second\r", second_sent, "/exit\r")
    assert seen["mode_after_send"] == "turn"


async def test_a_run_that_ends_before_the_post_returns_still_ends_its_turn(tmp_path):
    # The stream can deliver a fast run (one that fails at once, say) before the client has read
    # the POST's answer: it showed itself (queued), so its end is this turn's.
    server = FakeServer(tmp_path)
    server.on_task = lambda sid, text: []
    server.during_post = lambda sid: finished_turn(sid, "Fast answer.")
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def ended():
            await until(lambda: server.posts("/tasks"))
            await asyncio.wait_for(at_prompt(app), 3)

        await run_keys(app, pipe, "quick\r", ended, "/exit\r")
    assert "Fast answer." in screen_of(app).text


async def test_the_previous_runs_late_end_during_the_next_post_does_not_end_it(tmp_path):
    server = FakeServer(tmp_path)
    n = {"i": 0}

    def on_task(sid, text):
        n["i"] += 1
        if n["i"] == 1:
            return finished_turn(sid, f"You said: {text}")[:-1]    # its final status comes late
        return [{"type": "session_status", "session_id": sid, "status": "queued"}]
    server.on_task = on_task
    seen = {}
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def first_done():
            await until(lambda: "You said: first" in screen_of(app).text)
            await at_prompt(app)
            # the first run's last word arrives while the second message is being sent
            server.during_post = lambda sid: [
                {"type": "session_status", "session_id": sid, "status": "done"}]

        async def second_sent():
            await until(lambda: len(server.posts("/tasks")) == 2)
            await asyncio.sleep(0.3)
            seen["mode_after_send"] = app.mode
            _later_run(server, server.sessions["p1"][0]["id"], "Second answer.")
            await until(lambda: "Second answer." in screen_of(app).text)
            await at_prompt(app)

        await run_keys(app, pipe, "first\r", first_done, "second\r", second_sent, "/exit\r")
    assert seen["mode_after_send"] == "turn"


async def test_a_task_queued_and_stopped_elsewhere_at_the_prompt_does_not_end_the_next_turn(
        tmp_path):
    server = FakeServer(tmp_path)
    sid = "q" * 32
    server.sessions["p1"] = [{"id": sid, "project_id": "p1", "title": "x", "status": "idle"}]
    server.on_task = lambda s, text: [
        {"type": "session_status", "session_id": s, "status": "queued"}]
    seen = {}
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe,
                       options=session_app.Options(resume=sid))

        async def elsewhere():
            await at_prompt(app)
            await app._connected.wait()
            # the web app queued a task and stopped it before it ran: no run_started
            server.push({"type": "session_status", "session_id": sid, "status": "queued"},
                        {"type": "session_status", "session_id": sid, "status": "stopped"})
            await until(lambda: server.queue.empty())
            await asyncio.sleep(0.05)

        async def sent():
            await until(lambda: server.posts("/tasks"))
            await asyncio.sleep(0.3)
            seen["mode_after_send"] = app.mode
            _later_run(server, sid, "The answer.")
            await until(lambda: "The answer." in screen_of(app).text)
            await at_prompt(app)

        await run_keys(app, pipe, elsewhere, "go\r", sent, "/exit\r")
    assert seen["mode_after_send"] == "turn"


async def test_a_run_never_seen_on_the_stream_is_ended_by_its_own_status_read(tmp_path):
    # The stream went down right after the message was accepted; the whole run came and went
    # unseen. The re-read on reconnect is this turn's, and it ends the turn.
    server = FakeServer(tmp_path)
    server.on_task = lambda sid, text: []                  # nothing reaches this terminal
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def unseen():
            await until(lambda: server.posts("/tasks") and app.mode == "turn")
            await asyncio.sleep(0.1)
            server.sessions["p1"][0]["status"] = "done"
            server.drop()
            await asyncio.wait_for(at_prompt(app), 4)

        await run_keys(app, pipe, "go\r", unseen, "/exit\r")


# =====================================================================================================
# N5: what the tasks POST says about where the message went (engine.user_said / _enqueue_reserved).
# =====================================================================================================
def _resumed(server, sid):
    server.sessions["p1"] = [{"id": sid, "project_id": "p1", "title": "x", "status": "idle"}]
    return session_app.Options(resume=sid)


async def test_a_message_into_a_running_plan_is_answered_at_its_next_step(tmp_path):
    server = FakeServer(tmp_path)
    sid = "p" * 32
    server.plan_running.add(sid)                   # answered_during_run: true, and no events
    working = []
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe, options=_resumed(server, sid))
        real = app.renderer.tick
        app.renderer.tick = lambda: (working.append(app.renderer.working
                                                    or app.renderer.queued), real())

        async def answered():
            await until(lambda: server.posts("/tasks"))
            await asyncio.wait_for(at_prompt(app), 2)

        await run_keys(app, pipe, "and check the logs too\r", answered, "/exit\r")
    scr = screen_of(app)
    note = "Sent to the running plan — it will pick it up at its next step."
    assert note in scr.text
    assert scr.fg(note) == THEME.colors["dim"]
    assert not any(working)                        # no working line for it
    assert not server.posts("/stop")


async def test_a_message_behind_the_current_run_shows_it_is_queued_until_it_runs(tmp_path):
    server = FakeServer(tmp_path)
    sid = "b" * 32
    server.busy.add(sid)
    server.on_task = lambda s, text: finished_turn(s, "Done at last.")
    seen = {}
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe, options=_resumed(server, sid))

        async def queued_then_runs():
            await until(lambda: server.posts("/tasks"))
            await asyncio.sleep(0.3)
            seen["queued"] = (app.mode, app.renderer.queued, app.renderer.working)
            seen["line"] = "Queued behind the current run…" in screen_of(app).text
            server.dequeue(sid)
            await until(lambda: "Done at last." in screen_of(app).text)
            await at_prompt(app)
            seen["after"] = app.renderer.queued

        await run_keys(app, pipe, "next thing\r", queued_then_runs, "/exit\r")
    assert seen["queued"] == ("turn", True, False)
    assert seen["line"]
    assert seen["after"] is False


async def test_esc_while_queued_takes_it_out_of_the_queue_and_stops_nothing(tmp_path):
    server = FakeServer(tmp_path)
    sid = "c" * 32
    server.busy.add(sid)
    server.on_task = lambda s, text: finished_turn(s, "never")
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe, options=_resumed(server, sid))

        async def cancel():
            await until(lambda: server.posts("/tasks") and app.renderer.queued)
            pipe.send_text("\x1b")
            await asyncio.wait_for(at_prompt(app), 3)

        await run_keys(app, pipe, "next thing\r", cancel, "/exit\r")
    assert server.posts("/api/queue/remove") == [{"session_id": sid}]
    assert not server.posts("/stop")
    assert sid not in server.waiting
    assert "Taken out of the queue" in screen_of(app).text


async def test_esc_on_a_queued_item_that_has_just_started_says_so_then_stops_it(tmp_path):
    server = FakeServer(tmp_path)
    sid = "d" * 32
    server.busy.add(sid)
    server.on_task = lambda s, text: finished_turn(s, "never")
    server.on_stop = lambda s: [{"type": "run_finished", "session_id": s},
                                {"type": "session_status", "session_id": s, "status": "stopped"}]
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe, options=_resumed(server, sid))

        async def too_late():
            await until(lambda: server.posts("/tasks") and app.renderer.queued)
            server.dequeue(sid, silently=True)            # it left the queue a moment ago
            pipe.send_text("\x1b")
            await until(lambda: "already started" in screen_of(app).text)
            assert not server.posts("/stop") and app.mode == "turn"
            server.push({"type": "session_status", "session_id": sid, "status": "running"},
                        {"type": "run_started", "session_id": sid, "task": "x"})
            await until(lambda: app.renderer.working)
            pipe.send_text("\x1b")                         # now Esc stops it, as ever
            await asyncio.wait_for(at_prompt(app), 3)

        await run_keys(app, pipe, "next thing\r", too_late, "/exit\r")
    assert len(server.posts("/stop")) == 1


async def test_what_to_do_instead_sent_into_a_running_plan_says_where_it_went(tmp_path):
    server = FakeServer(tmp_path)
    server.on_task = lambda sid, text: asks(sid, {"type": "approval_requested", "id": "ap1",
                                                  "command": "npm test"})
    server.on_answer = lambda kind, prompt, body: []
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def deny():
            await asking(app)
            server.plan_running.add(server.sessions["p1"][0]["id"])   # it is a plan's run
            pipe.send_text("2")
            await until(lambda: app._chooser is not None and app._chooser.typing
                        and app._chooser.ready)
            pipe.send_text("use pytest\r")
            await until(lambda: "Sent to the running plan" in screen_of(app).text)
            server.push({"type": "run_finished", "session_id": server.sessions["p1"][0]["id"]})
            await at_prompt(app)

        await run_keys(app, pipe, "run it\r", deny, "/exit\r")
    assert server.posts("/tasks")[-1] == message("use pytest")


def test_the_queued_line_gives_way_to_the_working_line_when_the_run_starts():
    clock = [0.0]
    r = Renderer(tty_console(), theme=THEME, clock=lambda: clock[0], session_id="s")
    r.set_queued(True)
    clock[0] = 2.0
    r.tick()
    assert "Queued behind the current run…" in Screen(r.console.file.getvalue()).text
    r.handle({"type": "run_started", "session_id": "s"})
    assert not r.queued and r.working
    r.close()


async def test_a_question_that_arrives_as_the_prompt_starts_still_takes_the_screen(tmp_path):
    # The gap between `mode = "prompt"` and prompt_toolkit's Application running: an event that
    # arrives there finds no running prompt to take the screen from. It must not wait for Enter.
    server = FakeServer(tmp_path)
    sid = "g" * 32
    server.sessions["p1"] = [{"id": sid, "project_id": "p1", "title": "x", "status": "idle"}]
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe, options=session_app.Options(resume=sid))
        real_make = app._make_prompt
        calls = []

        def make():
            session = real_make()
            real_prompt = session.prompt_async

            async def prompt_async(*a, **kw):
                calls.append(1)
                if len(calls) == 2:                # in the gap of the SECOND prompt (after
                    #                                /help), long after the resume's /pending read
                    ev = {"type": "approval_requested", "id": "ap1", "command": "npm test",
                          "session_id": sid}
                    server.pending.append(ev)      # the server holds it, as it does
                    app._arrive(ev)
                return await real_prompt(*a, **kw)
            session.prompt_async = prompt_async
            return session
        app._make_prompt = make

        async def answered():
            await asyncio.wait_for(answer_with(app, pipe, "1"), 3)
            await until(lambda: server.posts("/api/approvals/ap1"))
            await at_prompt(app)

        await run_keys(app, pipe, "/help\r", answered, "/exit\r")
    assert server.posts("/api/approvals/ap1") == [{"approved": True}]


async def test_two_claims_on_the_screen_at_once_take_it_once(tmp_path):
    # A run's start and its question arrive together while the prompt is up: the second claim
    # finds the prompt already exiting and must not exit it again (prompt_toolkit raises).
    server = FakeServer(tmp_path)
    sid = "t" * 32
    server.sessions["p1"] = [{"id": sid, "project_id": "p1", "title": "x", "status": "idle"}]
    errors = []
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe, options=session_app.Options(resume=sid))
        real_error = app._error
        app._error = lambda m: (errors.append(m), real_error(m))

        async def both():
            await at_prompt(app)
            await until(lambda: app._prompt is not None and app._prompt.app.is_running)
            ev = {"type": "approval_requested", "id": "ap1", "command": "npm test",
                  "session_id": sid}
            server.pending.append(ev)
            app._receive({"type": "run_started", "session_id": sid, "task": "x"})
            app._receive(ev)
            await asyncio.wait_for(answer_with(app, pipe, "1"), 3)
            await until(lambda: server.posts("/api/approvals/ap1"))
            await at_prompt(app)

        await run_keys(app, pipe, both, "/exit\r")
    assert errors == []
