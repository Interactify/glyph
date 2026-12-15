"""Questions, approvals and passwords, inline (spec §4, plan B1 Task 4).

The fake gateway from the session tests stands in for the server (its `pending` list is what
`GET /api/sessions/{id}/pending` serves; an answer removes the prompt, as the ApprovalManager does).
Keys go in through prompt_toolkit's pipe input. The choice widget's drawing is asserted on its own
lines (`Chooser.lines`), which is exactly what the Application puts on screen.
"""
from __future__ import annotations

import asyncio
import io
import json
import logging

import pytest
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output.vt100 import Vt100_Output
from rich.console import Console

from glyph.cli_session import app as session_app
from glyph.cli_session import prompts
from glyph.cli_session.prompts import Answer, Ask, Chooser
from glyph.cli_session.render import Renderer
from glyph.cli_session.theme import load_theme
from tests.backend.cli_screen import Screen
from tests.backend.test_cli_session import (FIXTURES, FakeServer, at_prompt, make_app, message,
                                            run_keys, screen_of, tty_console, until)

DOWN = "\x1b[B"
THEME = load_theme(themes_dir=FIXTURES / "absent")
WARN, BORDER, BG = THEME.colors["warn"], THEME.colors["border"], THEME.colors["bg"]


@pytest.fixture(autouse=True)
def _fast_poll(monkeypatch):
    monkeypatch.setattr(session_app, "POLL_SECONDS", 0.05)


def asks(sid: str, *prompts_: dict) -> list[dict]:
    """A run that starts, has a shell call waiting, and asks."""
    return [
        {"type": "session_status", "session_id": sid, "status": "running"},
        {"type": "run_started", "session_id": sid, "task": "x"},
        {"type": "tool_call_start", "session_id": sid, "id": "t1", "tool": "shell",
         "args_raw": json.dumps({"command": "npm test"})},
        *({**p, "session_id": sid} for p in prompts_),
    ]


def approval(pid="ap1", command="npm test"):
    return {"type": "approval_requested", "id": pid, "command": command}


def clarify(pid="q1", question="Which database?", options=("Postgres", "SQLite", "MySQL"),
            multi=False, **extra):
    return {"type": "clarify_requested", "id": pid, "question": question,
            "options": list(options), "multi": multi, **extra}


def password(pid="pw1", prompt="sudo password required"):
    return {"type": "password_requested", "id": pid, "prompt": prompt}


async def asking(app):
    await until(lambda: app.mode == "asking" and app._chooser is not None and app._chooser.ready)


async def answer_with(app, pipe, keys: str):
    await asking(app)
    pipe.send_text(keys)


# ---- the widget's drawing ---------------------------------------------------------------------
def plain(line) -> str:
    return "".join(text for _, text in line)


def test_an_approval_is_the_artboards_box():
    ask = prompts.approval_ask({"id": "ap1", "command": "npm test"})
    top, bottom = Chooser(ask, THEME, clock=lambda: 0.0).lines(60, now=0.0)
    drawn = [plain(ln) for ln in top + bottom]
    assert drawn[0] == "┌" + "─" * 58 + "┐"
    assert drawn[1] == "│ ? Run npm test?".ljust(59) + "│"
    assert drawn[2] == "│ ❯ 1. Yes".ljust(59) + "│"
    assert drawn[3] == "│   2. No — tell me what to do instead".ljust(59) + "│"
    assert drawn[-1] == "└" + "─" * 58 + "┘"
    assert all(len(d) == 60 for d in drawn)
    # the chosen line is the artboard's: the warn colour behind the background colour
    chosen = next(style for style, text in top[2] if "❯ 1. Yes" in text)
    assert f"bg:{WARN}" in chosen and f"fg:{BG}" in chosen
    # the command reads in the tool colour
    assert "".join(text for style, text in top[1] if THEME.colors["tool"] in style) == "npm test"


def test_a_waiting_prompt_blinks_its_border_and_marker_in_steps():
    ask = prompts.approval_ask({"id": "ap1", "command": "npm test"})
    chooser = Chooser(ask, THEME, clock=lambda: 0.0)

    def colours(t):
        top, _ = chooser.lines(60, now=t)
        border = top[0][0][0]
        marker = next(style for style, text in top[1] if text.startswith("?"))
        return border, marker

    on = (f"fg:{WARN}", f"fg:{WARN}")
    assert colours(0.0) == on
    assert colours(0.3) == on                         # a step, not a fade
    assert colours(prompts.BLINK_SECONDS) == (f"fg:{BORDER}", f"fg:{BORDER}")
    assert colours(2 * prompts.BLINK_SECONDS) == on
    assert prompts.BLINK_SECONDS >= 0.5               # redrawn at most twice a second


def test_a_picker_does_not_blink():
    ask = Ask(question=[("", "Resume which session?")], options=["a", "b"], waiting=False)
    chooser = Chooser(ask, THEME, clock=lambda: 0.0)
    first = chooser.lines(60, now=0.0)
    assert chooser.lines(60, now=prompts.BLINK_SECONDS) == first
    assert first[0][0][0][0] == f"fg:{BORDER}"


def test_a_long_question_wraps_inside_the_box():
    ask = prompts.clarify_asks(clarify(question="word " * 30, options=()))[0]
    top, _ = Chooser(ask, THEME, clock=lambda: 0.0).lines(40, now=0.0)
    drawn = [plain(ln) for ln in top]
    assert len(drawn) > 3
    assert all(len(d) == 40 and d.endswith("│") for d in drawn[1:])


def test_clarify_answers_are_what_the_web_sends():
    ev = clarify(multi=True)
    ask = prompts.clarify_asks(ev)[0]
    assert ask.options[-1] == "Other…" and ask.text_option == len(ask.options) - 1
    # multi: the ticked options in the order they were ticked, then any text, joined with ", "
    assert prompts.clarify_answer(ev, [ask], [Answer(picked=[2, 0])]) == "MySQL, Postgres"
    assert prompts.clarify_answer(ev, [ask], [Answer(picked=[1], text="and Redis")]) == \
        "SQLite, and Redis"
    single = prompts.clarify_asks(clarify())[0]
    assert prompts.clarify_answer(clarify(), [single], [Answer(index=1)]) == "SQLite"
    assert prompts.clarify_answer(clarify(), [single], [Answer(index=3, text="Mongo")]) == "Mongo"
    # an area card: one list per question, the recommendation already chosen, JSON back
    area = clarify(question="", options=(), area="Storage", questions=[
        {"question": "Database?", "options": ["Postgres", "SQLite"], "recommended": "SQLite"},
        {"question": "Backups?", "options": ["nightly", "none"], "recommended": "nightly"}])
    area_asks = prompts.clarify_asks(area)
    assert [a.default for a in area_asks] == [1, 0]
    got = json.loads(prompts.clarify_answer(area, area_asks, [Answer(index=1), Answer(index=1)]))
    assert got == {"answers": [{"question": "Database?", "answer": "SQLite"},
                               {"question": "Backups?", "answer": "none"}]}


# ---- clarify ---------------------------------------------------------------------------------
async def test_a_question_is_answered_with_a_number_key(tmp_path):
    server = FakeServer(tmp_path)
    server.on_task = lambda sid, text: asks(sid, clarify())
    seen = {}
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def answer():
            await asking(app)
            seen["live"] = app.renderer._live
            pipe.send_text("2")
            await until(lambda: server.posts("/api/clarify/q1"))
            await at_prompt(app)

        await run_keys(app, pipe, "set it up\r", answer, "/exit\r")
    assert server.posts("/api/clarify/q1") == [{"answer": "SQLite"}]
    assert seen["live"] is None                 # the Live region is off the screen while it asks
    assert "? Which database?  SQLite" in screen_of(app).lines


async def test_a_question_is_answered_with_arrows_and_enter(tmp_path):
    server = FakeServer(tmp_path)
    server.on_task = lambda sid, text: asks(sid, clarify())
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def answer():
            await answer_with(app, pipe, DOWN + DOWN + "\r")
            await until(lambda: server.posts("/api/clarify/q1"))

        await run_keys(app, pipe, "set it up\r", answer, "/exit\r")
    assert server.posts("/api/clarify/q1") == [{"answer": "MySQL"}]


async def test_other_opens_free_text(tmp_path):
    server = FakeServer(tmp_path)
    server.on_task = lambda sid, text: asks(sid, clarify())
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def answer():
            await answer_with(app, pipe, "4")               # 4. Other…
            await until(lambda: app._chooser.typing)
            pipe.send_text("DuckDB, 2 files\r")             # digits are text now, not options
            await until(lambda: server.posts("/api/clarify/q1"))

        await run_keys(app, pipe, "set it up\r", answer, "/exit\r")
    assert server.posts("/api/clarify/q1") == [{"answer": "DuckDB, 2 files"}]


async def test_a_question_without_options_is_free_text(tmp_path):
    server = FakeServer(tmp_path)
    server.on_task = lambda sid, text: asks(sid, clarify(question="What is the port?", options=()))
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def answer():
            await asking(app)
            assert app._chooser.typing
            pipe.send_text("8080\r")
            await until(lambda: server.posts("/api/clarify/q1"))

        await run_keys(app, pipe, "set it up\r", answer, "/exit\r")
    assert server.posts("/api/clarify/q1") == [{"answer": "8080"}]


async def test_multi_select_toggles_with_space_and_sends_with_enter(tmp_path):
    server = FakeServer(tmp_path)
    server.on_task = lambda sid, text: asks(sid, clarify(multi=True))
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def answer():
            # tick MySQL (3), then Postgres (space on the first), untick nothing, send
            await answer_with(app, pipe, "3")
            await until(lambda: app._chooser.picked == [2])
            pipe.send_text(" \r")
            await until(lambda: server.posts("/api/clarify/q1"))

        await run_keys(app, pipe, "set it up\r", answer, "/exit\r")
    assert server.posts("/api/clarify/q1") == [{"answer": "MySQL, Postgres"}]


async def test_an_area_card_is_one_list_per_question(tmp_path):
    server = FakeServer(tmp_path)
    area = clarify(question="", options=(), area="Storage", questions=[
        {"question": "Database?", "options": ["Postgres", "SQLite"], "recommended": "SQLite"},
        {"question": "Backups?", "options": ["nightly", "none"], "recommended": "nightly"}])
    server.on_task = lambda sid, text: asks(sid, area)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def answer():
            await answer_with(app, pipe, "\r")             # the recommendation stands
            await until(lambda: app._chooser is not None and app._chooser.ask.question[-1][1]
                        .startswith("Backups?") and app._chooser.ready)
            pipe.send_text("2")
            await until(lambda: server.posts("/api/clarify/q1"))

        await run_keys(app, pipe, "set it up\r", answer, "/exit\r")
    got = json.loads(server.posts("/api/clarify/q1")[0]["answer"])
    assert got == {"answers": [{"question": "Database?", "answer": "SQLite"},
                               {"question": "Backups?", "answer": "none"}]}


# ---- approvals -----------------------------------------------------------------------------
async def test_an_approval_is_yes_with_enter(tmp_path):
    server = FakeServer(tmp_path)
    server.on_task = lambda sid, text: asks(sid, approval())
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def answer():
            await answer_with(app, pipe, "\r")
            await until(lambda: server.posts("/api/approvals/ap1"))
            await at_prompt(app)

        await run_keys(app, pipe, "run the tests\r", answer, "/exit\r")
    assert server.posts("/api/approvals/ap1") == [{"approved": True}]
    assert "? Run npm test?  Yes" in screen_of(app).lines


async def test_no_denies_then_what_to_do_instead_is_the_next_message(tmp_path):
    server = FakeServer(tmp_path)
    server.on_task = lambda sid, text: asks(sid, approval()) if text == "run the tests" else []
    server.on_answer = lambda kind, prompt, body: []         # the run goes on after the denial
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def answer():
            await answer_with(app, pipe, "2")
            await until(lambda: server.posts("/api/approvals/ap1"))
            # denied at once, before anything is typed
            assert server.posts("/api/approvals/ap1") == [{"approved": False}]
            await until(lambda: app._chooser is not None and app._chooser.typing
                        and app._chooser.ready)
            pipe.send_text("use pytest instead\r")
            await until(lambda: len(server.posts("/tasks")) == 2)
            sid = server.sessions["p1"][0]["id"]
            server.push({"type": "run_finished", "session_id": sid})
            await at_prompt(app)

        await run_keys(app, pipe, "run the tests\r", answer, "/exit\r")
    assert server.posts("/tasks") == [message("run the tests"), message("use pytest instead")]
    assert "› use pytest instead" in screen_of(app).lines


async def test_keys_typed_during_the_turn_never_answer_an_approval(tmp_path):
    server = FakeServer(tmp_path)
    server.on_task = lambda sid, text: [{"type": "run_started", "session_id": sid, "task": text}]
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def type_then_ask():
            await until(lambda: app.renderer.working)
            pipe.send_text("1")                            # typed ahead, for the next prompt
            await asyncio.sleep(0.2)
            sid = server.sessions["p1"][0]["id"]
            server.push({**approval(), "session_id": sid})
            await asking(app)
            await asyncio.sleep(0.2)
            assert not server.posts("/api/approvals/ap1")  # "1" did not say Yes
            pipe.send_text(DOWN + "\r")                    # the person says No …
            await until(lambda: app._chooser is not None and app._chooser.typing
                        and app._chooser.ready)
            pipe.send_text("\x1b")                         # … and has nothing to add
            await at_prompt(app)

        await run_keys(app, pipe, "go\r", type_then_ask, "\x15/exit\r")
    assert server.posts("/api/approvals/ap1") == [{"approved": False}]
    assert server.posts("/tasks") == [message("go")]      # Esc on "instead" sends nothing


# ---- passwords -----------------------------------------------------------------------------
SECRET = "hunter2-Sekret!"


async def test_a_password_is_masked_posted_and_never_shown_or_logged(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    server = FakeServer(tmp_path)
    server.on_task = lambda sid, text: asks(sid, password())
    pt_screen = io.StringIO()
    pt_output = Vt100_Output(pt_screen, lambda: Size(rows=40, columns=100), term="xterm-256color")
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        app._pt_output = pt_output                  # what prompt_toolkit draws, recorded

        async def answer():
            await asking(app)
            assert app._chooser.typing and app._chooser.ask.password
            pipe.send_text(SECRET)
            # Wait for the evidence asserted below — the secret drawn masked — not for a duration:
            # a fixed sleep let Enter overtake a postponed redraw under load (phase 5 final review).
            # Counted, not matched as one run: a redraw may draw only the stars it had not drawn yet.
            await until(lambda: pt_screen.getvalue().count("*") >= len(SECRET))
            pipe.send_text("\r")
            await until(lambda: server.posts("/api/passwords/pw1"))
            await at_prompt(app)

        await run_keys(app, pipe, "install it\r", answer, "/exit\r")
    assert server.posts("/api/passwords/pw1") == [{"password": SECRET}]
    console_out = app.renderer.console.file.getvalue()
    assert SECRET not in console_out
    assert SECRET not in pt_screen.getvalue()
    assert "*" in pt_screen.getvalue()                   # it was drawn masked
    for rec in caplog.records:
        assert SECRET not in rec.getMessage()
    assert SECRET not in (tmp_path / "config" / "glyph" / "history").read_text()
    assert "? sudo password required  sent" in screen_of(app).lines


# ---- when the question goes away -------------------------------------------------------------
async def test_esc_on_a_question_stops_the_run(tmp_path):
    server = FakeServer(tmp_path)
    server.on_task = lambda sid, text: asks(sid, approval())
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def esc():
            await answer_with(app, pipe, "\x1b")
            await until(lambda: server.posts("/stop"))
            await at_prompt(app)

        await run_keys(app, pipe, "run the tests\r", esc, "/exit\r")
    assert not server.posts("/api/approvals/ap1")
    assert len(server.posts("/stop")) == 1


async def test_a_withdrawn_question_closes_without_an_answer(tmp_path):
    server = FakeServer(tmp_path)
    server.on_task = lambda sid, text: asks(sid, clarify())
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def withdrawn():
            await asking(app)
            sid = server.sessions["p1"][0]["id"]
            server.push({"type": "prompt_withdrawn", "id": "q1", "session_id": sid})
            await until(lambda: app.mode == "turn")
            server.push({"type": "run_finished", "session_id": sid})
            await at_prompt(app)

        await run_keys(app, pipe, "set it up\r", withdrawn, "/exit\r")
    assert not server.posts("/api/clarify/q1")
    assert "? Which database? · no longer asked" in screen_of(app).lines


async def test_a_question_answered_elsewhere_closes(tmp_path):
    server = FakeServer(tmp_path)
    server.on_task = lambda sid, text: asks(sid, approval())
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def elsewhere():
            await asking(app)
            server.pending.clear()                        # the web app said yes
            await until(lambda: app.mode == "turn")
            sid = server.sessions["p1"][0]["id"]
            server.push({"type": "run_finished", "session_id": sid})
            await at_prompt(app)

        await run_keys(app, pipe, "run the tests\r", elsewhere, "/exit\r")
    assert not server.posts("/api/approvals/ap1")
    assert "? Run npm test? · answered elsewhere" in screen_of(app).lines


async def test_a_run_that_ends_while_asking_takes_the_question_with_it(tmp_path):
    server = FakeServer(tmp_path)
    server.on_task = lambda sid, text: asks(sid, approval())
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def stopped_elsewhere():
            await asking(app)
            sid = server.sessions["p1"][0]["id"]
            server.push({"type": "session_status", "session_id": sid, "status": "stopped"})
            await at_prompt(app)

        code = await run_keys(app, pipe, "run the tests\r", stopped_elsewhere, "/exit\r")
    assert code == 0
    assert not server.posts("/api/approvals/ap1")
    assert app._chooser is None and not app._asks


async def test_two_questions_are_asked_one_after_the_other(tmp_path):
    server = FakeServer(tmp_path)
    server.on_task = lambda sid, text: asks(sid, approval("ap1", "npm test"),
                                            approval("ap2", "npm run build"))
    server.on_answer = lambda kind, prompt, body: (
        [{"type": "run_finished", "session_id": prompt["session_id"]}]
        if prompt.get("id") == "ap2" else [])
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def both():
            await answer_with(app, pipe, "1")
            await until(lambda: server.posts("/api/approvals/ap1"))
            await until(lambda: app._chooser is not None and app._chooser.ready
                        and "build" in plain(app._chooser.ask.question))
            pipe.send_text("1")
            await at_prompt(app)

        await run_keys(app, pipe, "ship it\r", both, "/exit\r")
    assert server.posts("/api/approvals/ap1") == [{"approved": True}]
    assert server.posts("/api/approvals/ap2") == [{"approved": True}]


# ---- questions asked while the CLI was not looking --------------------------------------------
async def test_resume_shows_a_question_asked_while_the_cli_was_closed(tmp_path):
    server = FakeServer(tmp_path)
    sid = "a" * 32
    server.sessions["p1"] = [{"id": sid, "project_id": "p1", "title": "Busy",
                              "status": "running"}]
    server.pending = [{**clarify(), "session_id": sid}]
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe, options=session_app.Options(resume=sid))

        async def answer():
            await answer_with(app, pipe, "1")
            await until(lambda: server.posts("/api/clarify/q1"))
            await at_prompt(app)

        await run_keys(app, pipe, answer, "/exit\r")
    assert server.posts("/api/clarify/q1") == [{"answer": "Postgres"}]


async def test_a_question_that_arrives_at_the_prompt_takes_the_screen(tmp_path):
    server = FakeServer(tmp_path)
    sid = "b" * 32
    server.sessions["p1"] = [{"id": sid, "project_id": "p1", "title": "x", "status": "idle"}]
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe, options=session_app.Options(resume=sid))

        async def arrives():
            await at_prompt(app)
            server.push({**approval(), "session_id": sid})
            await answer_with(app, pipe, "1")
            await until(lambda: server.posts("/api/approvals/ap1"))
            await at_prompt(app)

        await run_keys(app, pipe, arrives, "/exit\r")
    assert server.posts("/api/approvals/ap1") == [{"approved": True}]


# ---- a pipe ---------------------------------------------------------------------------------
async def test_a_pipe_answers_a_question_from_the_next_line(tmp_path):
    server = FakeServer(tmp_path)
    server.on_task = lambda sid, text: asks(sid, clarify())
    console = Console(file=io.StringIO(), width=120, force_terminal=False)
    app = make_app(server, tmp_path, console=console, interactive=False,
                   lines=io.StringIO("set it up\n3\n"))
    code = await asyncio.wait_for(app.run(), 5)
    assert code == 0
    assert server.posts("/api/clarify/q1") == [{"answer": "MySQL"}]
    out = console.file.getvalue()
    assert "\x1b" not in out
    assert "? Which database?" in out and "  3. MySQL" in out


async def test_a_pipe_never_reads_a_password(tmp_path):
    server = FakeServer(tmp_path)
    server.on_task = lambda sid, text: asks(sid, password()) + [
        {"type": "run_finished", "session_id": sid}]
    console = Console(file=io.StringIO(), width=120, force_terminal=False)
    app = make_app(server, tmp_path, console=console, interactive=False,
                   lines=io.StringIO("install it\n"))
    code = await asyncio.wait_for(app.run(), 5)
    assert code == 0
    assert not server.posts("/api/passwords/pw1")
    out = console.file.getvalue()
    assert "? sudo password required" in out and "terminal" in out


# ---- sub-agents left running when the turn ends ---------------------------------------------
@pytest.mark.parametrize("end", ["run_finished", "run_error"])
def test_sub_agents_still_running_at_the_end_of_a_run_are_closed_as_stopped(end):
    clock = [0.0]
    r = Renderer(tty_console(), theme=THEME, clock=lambda: clock[0], session_id="s")
    r.handle({"type": "run_started", "session_id": "s"})
    r.handle({"type": "delegation_started", "session_id": "s", "id": "d1", "role": "research",
              "task": "look around"})
    clock[0] = 5.0
    r.handle({"type": end, "session_id": "s", "message": "boom"})
    assert not r._agents
    r.close()
    lines = Screen(r.console.file.getvalue()).lines
    assert any(ln.startswith("  ■  research") and "stopped" in ln for ln in lines)
    # the next turn starts clean: no spinner line from the last one
    r.handle({"type": "run_started", "session_id": "s"})
    assert r._running() == 0


def test_plain_mode_closes_a_dangling_sub_agent_too():
    console = Console(file=io.StringIO(), width=120, force_terminal=False)
    r = Renderer(console, theme=THEME, clock=lambda: 0.0, session_id="s")
    r.handle({"type": "delegation_started", "session_id": "s", "id": "d1", "role": "research",
              "task": "look around"})
    r.handle({"type": "run_finished", "session_id": "s"})
    assert not r._agents
    assert "■" in console.file.getvalue() and "stopped" in console.file.getvalue()


def test_pause_takes_the_live_region_away_and_hands_back_the_working_line():
    clock = [0.0]
    r = Renderer(tty_console(), theme=THEME, clock=lambda: clock[0], session_id="s")
    r.handle({"type": "run_started", "session_id": "s"})
    r.handle({"type": "tool_call_start", "session_id": "s", "id": "t1", "tool": "shell",
              "args_raw": json.dumps({"command": "npm test"})})
    assert r._live is not None
    above, below = r.pause()
    assert r._live is None
    assert "npm test" in Screen(above).text and "Thinking" in Screen(below).text
    clock[0] = 3.0
    r.tick()                                   # the timer goes on; the screen stays the prompt's
    assert r._live is None
    r.resume()
    assert r._live is not None


# ---- computer use: the app card -------------------------------------------------------------
QUESTION = "Glyph wants to see and operate Calculator — allow for this session?"


def app_card(pid="c1"):
    return {"type": "app_access_requested", "id": pid, "app": "Calculator",
            "bundle_id": "com.apple.calculator", "question": QUESTION}


def test_the_app_card_is_the_question_as_given_with_yes_and_no():
    ask = prompts.app_access_ask(app_card())
    assert ask.plain_question == QUESTION
    assert ask.options == ["Yes", "No"]
    assert "app_access_requested" in prompts.PROMPT_EVENTS
    assert prompts.read_line(ask, "y").index == 0
    assert prompts.read_line(ask, "n").index == 1
    assert prompts.read_line(ask, "no").text == ""
    assert prompts.answer_text(ask, Answer(index=1)) == "No"


async def test_the_app_card_is_allowed_with_enter(tmp_path):
    server = FakeServer(tmp_path)
    server.on_task = lambda sid, text: asks(sid, app_card())
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def answer():
            await answer_with(app, pipe, "\r")
            await until(lambda: server.posts("/api/approvals/c1"))
            await at_prompt(app)

        await run_keys(app, pipe, "open calculator\r", answer, "/exit\r")
    assert server.posts("/api/approvals/c1") == [{"approved": True}]
    assert f"? {QUESTION}  Yes" in screen_of(app).lines


async def test_the_app_card_denied_asks_nothing_more(tmp_path):
    server = FakeServer(tmp_path)
    server.on_task = lambda sid, text: asks(sid, app_card())
    server.on_answer = lambda kind, prompt, body: []
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def answer():
            await answer_with(app, pipe, "2")
            await until(lambda: server.posts("/api/approvals/c1"))
            sid = server.sessions["p1"][0]["id"]
            server.push({"type": "run_finished", "session_id": sid})
            await at_prompt(app)

        await run_keys(app, pipe, "open calculator\r", answer, "/exit\r")
    assert server.posts("/api/approvals/c1") == [{"approved": False}]
    assert server.posts("/tasks") == [message("open calculator")]      # no "instead" follow-up


async def test_a_pipe_answers_the_app_card_with_y(tmp_path):
    server = FakeServer(tmp_path)
    server.on_task = lambda sid, text: asks(sid, app_card())
    console = Console(file=io.StringIO(), width=120, force_terminal=False)
    app = make_app(server, tmp_path, console=console, interactive=False,
                   lines=io.StringIO("open calculator\ny\n"))
    code = await asyncio.wait_for(app.run(), 5)
    assert code == 0
    assert server.posts("/api/approvals/c1") == [{"approved": True}]
