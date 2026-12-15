"""The final fix round of plan CLI B2: the final review's findings (I1–I4, Minors 1–7) and the
items the ledger carried to it. Each test here fails on a0dfc7ad.

The fake gateway is test_cli_session.py's; what the person sees is asserted on the replayed screen.
"""
from __future__ import annotations

import io
import json

import pytest
from prompt_toolkit.input import create_pipe_input
from rich.console import Console

from glyph.cli_session import app as session_app
from glyph.cli_session.app import slash_completions
from glyph.cli_session.theme import load_theme
from glyph.key_mask import KEY_MASK
from tests.backend.test_cli_models import model_server
from tests.backend.test_cli_session import (DOWN, FIXTURES, FakeServer, at_prompt, blueprint_node,
                                            make_app, message, run_keys, screen_of, until)

THEME = load_theme(themes_dir=FIXTURES / "absent")
C = THEME.colors
SID = "c" * 32
SECRET = "hunter2"
LEAKY = (f"Client error '401 Unauthorized' for url "
         f"'https://admin:{SECRET}@gpu.lan/v1/models?key=sk-{SECRET}&page=1'")


@pytest.fixture(autouse=True)
def _fast_poll(monkeypatch):
    monkeypatch.setattr(session_app, "POLL_SECONDS", 0.05)


def resumed(server, tmp_path, pipe, sid=SID, **kw):
    return make_app(server, tmp_path, pt_input=pipe, options=session_app.Options(resume=sid), **kw)


def plan_server(tmp_path, bp) -> FakeServer:
    server = FakeServer(tmp_path)
    server.sessions["p1"] = [{"id": SID, "project_id": "p1", "title": "Build it",
                              "status": "done"}]
    server.blueprints[SID] = bp
    return server


def milestone_tree(*, check=None, unjudged="", plan=None) -> dict:
    """Every task done, under one milestone the rollup set to done."""
    n = blueprint_node
    m1 = n("m1", "Milestone 1", "done", children=["t1", "t2"])
    m1["check_results"] = check or []
    m1["unjudged"] = unjudged
    return {"plan": plan or {}, "nodes": [m1, n("t1", "Parse", "done", "m1"),
                                          n("t2", "Emit", "done", "m1")]}


async def plan_screen(tmp_path, bp, *, pending=()):
    server = plan_server(tmp_path, bp)
    server.pending = list(pending)
    with create_pipe_input() as pipe:
        app = resumed(server, tmp_path, pipe)

        async def listed():
            await until(lambda: "PLAN · " in screen_of(app).text)
            await at_prompt(app)

        await run_keys(app, pipe, "/plan\r", listed, "/exit\r")
    return app, screen_of(app)


# ---- I1: /plan says what the web says when the plan does not hold ------------------------------
async def test_a_milestone_that_does_not_hold_is_said_and_the_bar_is_not_green(tmp_path):
    bp = milestone_tree(check=[{"container": True, "passed": False, "reason": "no output"}])
    app, screen = await plan_screen(tmp_path, bp)
    assert "! Every task is done, but 'Milestone 1' does not hold" in screen.lines
    assert screen.fg("! Every task") == C["warn"]
    assert screen.fg("2/2") == C["warn"] and screen.fg("█") == C["warn"]
    assert screen.fg("█") != C["ok"]
    assert "plan 2/2" in app.renderer.status_line().plain
    assert app.renderer._plan_holds is False                     # the status line's count: warn


async def test_an_unjudged_milestone_is_said(tmp_path):
    app, screen = await plan_screen(tmp_path, milestone_tree(unjudged="the run was stopped"))
    assert "! 'Milestone 1' has not been judged yet" in screen.lines
    assert screen.fg("█") == C["warn"]


async def test_a_missing_deliverable_is_said_with_who_promised_it(tmp_path):
    plan = {"census": {"ok": False, "reason": "missing", "missing": ["game/main.gd"],
                       "promised_by": {"game/main.gd": ["Emit"]}}}
    app, screen = await plan_screen(tmp_path, milestone_tree(plan=plan))
    assert ("! The plan finished without its deliverable — missing game/main.gd "
            "(promised by 'Emit')") in screen.lines


async def test_a_decision_waiting_is_said_as_the_web_says_it(tmp_path):
    n = blueprint_node
    bp = {"plan": {}, "nodes": [n("t1", "Parse", "done"), n("t2", "Emit", "blocked")]}
    pending = [{"type": "blocked_task", "id": "bk1", "task_id": "t2", "title": "Emit",
                "feedback": "failed", "session_id": SID}]
    app, screen = await plan_screen(tmp_path, bp, pending=pending)
    assert "! Waiting for your decision" in screen.lines


async def test_a_plan_that_holds_says_nothing_more_and_is_green(tmp_path):
    bp = milestone_tree(check=[{"container": True, "passed": True}])
    app, screen = await plan_screen(tmp_path, bp)
    assert not [ln for ln in screen.lines if ln.startswith("! ")]
    assert screen.fg("█") == C["ok"]


# ---- I2: a server's error text never prints a credential -----------------------------------------
def test_the_stripper_takes_userinfo_and_secret_parameters():
    from glyph.cli_session.header import host, strip_credentials

    out = strip_credentials(LEAKY)
    assert SECRET not in out and "admin" not in out
    assert "https://gpu.lan/v1/models?key=" + KEY_MASK + "&page=1" in out
    assert host("https://admin:hunter2@gpu.lan:8000/v1?key=abc") == "gpu.lan:8000"


async def test_servers_test_never_prints_a_password_from_the_servers_error(tmp_path):
    server = model_server(tmp_path)
    server.server_models["sparks"] = {"ok": False, "error": LEAKY}
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        await run_keys(app, pipe, "/servers test sparks\r", "/exit\r")
    text = screen_of(app).text
    assert SECRET not in text and "admin:" not in text
    assert "gpu.lan/v1/models?key=" + KEY_MASK in text


async def test_model_never_prints_a_password_from_a_servers_error(tmp_path):
    server = model_server(tmp_path)
    server.server_models["mac"] = {"ok": False, "error": LEAKY}
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def esc():
            await until(lambda: app._picker is not None and app._picker.ready)
            pipe.send_text("\x1b")
            await until(lambda: not app.choosing)

        await run_keys(app, pipe, "/model verification\r", esc, "/exit\r")
    text = screen_of(app).text
    assert "Client error '401 Unauthorized'" in text and SECRET not in text


async def test_a_run_error_never_prints_a_password(tmp_path):
    server = FakeServer(tmp_path)
    server.on_task = lambda sid, text: [
        {"type": "session_status", "session_id": sid, "status": "running"},
        {"type": "run_started", "session_id": sid, "task": text},
        {"type": "run_error", "session_id": sid, "message": LEAKY}]
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def failed():
            await until(lambda: "401 Unauthorized" in screen_of(app).text)
            await at_prompt(app)

        await run_keys(app, pipe, "go\r", failed, "/exit\r")
    assert SECRET not in screen_of(app).text


# ---- I3: /servers shows capacity, never a load it cannot know -----------------------------------
async def test_servers_shows_slots_as_a_capacity(tmp_path):
    server = model_server(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        await run_keys(app, pipe, "/servers\r", "/exit\r")
    lines = screen_of(app).lines
    assert f"sparks  gpubox.lan:8000  4 slots  key {KEY_MASK}" in lines
    assert not [ln for ln in lines if ln.startswith(("sparks  ", "mac  ")) and "0/" in ln]


# ---- I4 and the stale model: the current state is the first highlighted option -----------------
async def pick_seen(tmp_path, role, keys, **settings):
    server = model_server(tmp_path, **settings)
    seen = {}
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def look():
            await until(lambda: app._picker is not None and app._picker.ready)
            seen["options"] = list(app._picker.ask.options)
            seen["selected"] = app._picker.selected
            pipe.send_text(keys)
            await until(lambda: not app.choosing)
            await at_prompt(app)

        await run_keys(app, pipe, f"/model {role}\r", look, "/exit\r")
    return server, seen


async def test_an_inheriting_role_opens_on_keep_inheriting_and_enter_changes_nothing(tmp_path):
    server, seen = await pick_seen(tmp_path, "execution", "\r", execution_model="")
    assert seen["options"][0] == "Keep inheriting sparks · GLM-5.3"
    assert seen["selected"] == 0
    assert server.puts("/api/settings/roles") == []


async def test_keep_inheriting_on_esc_changes_nothing(tmp_path):
    server, seen = await pick_seen(tmp_path, "utility", "\x1b", utility_model="")
    assert seen["options"][0] == "Keep inheriting sparks · GLM-5.3"
    assert server.puts("/api/settings/roles") == []


async def test_a_saved_model_no_server_lists_is_offered_labelled_and_kept(tmp_path):
    server, seen = await pick_seen(tmp_path, "verification", "\r",
                                   verification_model="mac::qwen-72b")
    assert seen["options"][:2] == ["(inherit main)", "qwen-72b — not listed by mac (current)"]
    assert seen["selected"] == 1
    assert server.puts("/api/settings/roles") == []


async def test_a_saved_model_on_a_removed_server_is_labelled_so(tmp_path):
    server, seen = await pick_seen(tmp_path, "execution", "\r", execution_model="old::m")
    assert seen["options"][0] == "m on old (missing server) (current)" and seen["selected"] == 0
    assert server.puts("/api/settings/roles") == []


async def test_an_unqualified_model_no_server_lists_is_labelled_as_the_web_labels_it(tmp_path):
    server, seen = await pick_seen(tmp_path, "execution", "\x1b", execution_model="ghost")
    assert seen["options"][0] == "ghost — not offered by this provider (current)"


async def test_a_stale_model_in_single_model_mode_is_labelled_as_the_web_labels_it(tmp_path):
    server, seen = await pick_seen(tmp_path, "verification", "\x1b", single_model=True,
                                   verification_model="mac::qwen-72b")
    assert seen["options"][:2] == ["Same as the main model",
                                   "qwen-72b — not listed by mac (current)"]
    assert seen["selected"] == 1


# ---- carried: /servers draws its spinner line before the settings read ----------------------------
async def test_servers_draws_a_spinner_line_while_the_settings_are_read(tmp_path):
    server = model_server(tmp_path)
    seen = {}
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def reading():
            await at_prompt(app)
            server.settings_delay = 0.3
            pipe.send_text("/servers\r")
            await until(lambda: app.renderer._busy is not None)
            seen["busy"] = app.renderer._busy[0]
            await until(lambda: "4 slots" in screen_of(app).text)
            await at_prompt(app)
            seen["after"] = app.renderer._busy

        await run_keys(app, pipe, reading, "/exit\r")
    assert seen["busy"] == "Reading the servers…"
    assert seen["after"] is None


# ---- Minor 4: the spinner names the servers the fresh read found --------------------------------
async def test_models_spinner_names_a_server_added_since(tmp_path):
    server = model_server(tmp_path)
    server.models_delay = {"sparks": 0.3, "mac": 0.3, "gpu": 0.3}
    seen = {}
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def added_then_look():
            await at_prompt(app)
            server.settings["model_servers"].append(
                {"id": "gpu", "name": "gpu", "base_url": "http://gpu.lan/v1", "parallel": 1,
                 "api_key": "", "api_key_set": False})
            pipe.send_text("/model verification\r")
            await until(lambda: server.listing_now > 0)
            seen["busy"] = app.renderer._busy and app.renderer._busy[0]
            await until(lambda: app._picker is not None and app._picker.ready)
            pipe.send_text("\x1b")
            await until(lambda: not app.choosing)

        await run_keys(app, pipe, added_then_look, "/exit\r")
    assert seen["busy"] == "Asking sparks, mac, gpu for their models…"


# ---- carried: ctrl+o shows the call's full result ----------------------------------------------
async def test_expand_shows_the_results_output_and_exit_code(tmp_path):
    server = FakeServer(tmp_path)
    server.on_task = lambda sid, text: [
        {"type": "session_status", "session_id": sid, "status": "running"},
        {"type": "run_started", "session_id": sid, "task": text},
        {"type": "tool_call_start", "session_id": sid, "id": "t1", "tool": "shell",
         "args_raw": json.dumps({"command": "pytest -q"})},
        {"type": "tool_call_result", "session_id": sid, "id": "t1", "tool": "shell", "ok": False,
         "summary": "tests failed", "ms": 1200,
         "result": {"ok": False, "exit_code": 1, "stdout": "F.\n1 failed, 1 passed",
                    "stderr": "warning: slow"}},
        {"type": "run_finished", "session_id": sid},
        {"type": "session_status", "session_id": sid, "status": "done"}]
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def done():
            await until(lambda: app.renderer.recent_calls())
            await at_prompt(app)

        async def expanded():
            await until(lambda: "Error output (stderr)" in screen_of(app).text)

        await run_keys(app, pipe, "go\r", done, "/expand\r", expanded, "/exit\r")
    lines = screen_of(app).lines
    at = lines.index("  exit 1")
    assert lines[at:at + 7] == ["  exit 1", "  Output", "    F.", "    1 failed, 1 passed",
                                "  Error output (stderr)", "    warning: slow",
                                "  failed · 1.2s"]
    assert screen_of(app).fg("  exit 1") == C["error"] or \
        screen_of(app).fg("exit 1") == C["error"]


# ---- Minor 1: a pipe's choice does not swallow a message ----------------------------------------
async def test_a_pipe_line_that_is_not_a_choice_is_read_as_itself(tmp_path):
    server = FakeServer(tmp_path)
    server.sessions["p1"] = [{"id": SID, "project_id": "p1", "title": "Build it",
                              "status": "done"}]
    console = Console(file=io.StringIO(), width=120, force_terminal=False)
    app = make_app(server, tmp_path, console=console, interactive=False,
                   options=session_app.Options(resume=SID),
                   lines=io.StringIO("/delete\nfix the login bug\n"))
    assert await app.run() == 0
    assert not [r for r in server.requests if r[0] == "DELETE"]
    assert server.posts(f"/api/sessions/{SID}/tasks") == [message("fix the login bug")]
    assert "Not a choice" in console.file.getvalue()


# ---- Minor 2: /help fits an 80-column terminal --------------------------------------------------
async def test_help_fits_eighty_columns(tmp_path):
    from tests.backend.test_cli_session import tty_console

    console = tty_console()
    console.width = 80
    server = FakeServer(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe, console=console)

        async def helped():
            await until(lambda: "/research" in screen_of(app).text)

        await run_keys(app, pipe, "/help\r", helped, "/exit\r")
    lines = screen_of(app).lines
    at = next(i for i, ln in enumerate(lines) if ln.startswith("/help"))
    helps = lines[at:at + 30]
    assert all(len(ln) <= 80 for ln in helps)
    assert lines[at].index("commands and keys") == 26
    plan = next(i for i, ln in enumerate(helps) if ln.startswith("/plan ["))
    assert helps[plan] == "/plan [run | review | blocked | reset [n] | split [n]]"
    assert helps[plan + 1].startswith(" " * 26 + "the task tree")


# ---- Minor 3: completion offers only numbers the command takes ----------------------------------
def test_plan_and_improve_complete_only_the_listing_of_where_you_are():
    from types import SimpleNamespace

    node = {"id": "t1", "title": "Parse"}
    here = SimpleNamespace(_plan_rows=[(node, 0, "todo")], _plan_rows_session="a",
                           session_id="a", _improve_rows=[{"id": "x", "title": "Fix it"}],
                           _improve_rows_project="p1", project={"id": "p1"}, themes_dir=None)
    assert [v for v, _ in slash_completions("/plan reset ", app=here)] == ["1"]
    assert [v for v, _ in slash_completions("/improve ", app=here)] == ["all", "1"]
    moved = SimpleNamespace(**{**here.__dict__, "session_id": "b", "project": {"id": "p2"}})
    assert slash_completions("/plan reset ", app=moved) == []
    assert [v for v, _ in slash_completions("/improve ", app=moved)] == ["all"]


# ---- Minor 5: the narrow route refuses a malformed reference ------------------------------------
# (server side: tests/backend/test_settings_roles.py::test_a_malformed_reference_is_refused)


# ---- Minor 6: a lone Dismiss is never the Enter default ------------------------------------------
async def test_enter_enter_on_a_card_whose_only_decision_is_dismiss_does_nothing(tmp_path):
    from tests.backend.test_cli_improve import improve_server

    server = improve_server(tmp_path)
    server.proposals["p1"][0]["status"] = "in_progress"           # only Dismiss is offered
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def enter_enter():
            await until(lambda: app._picker is not None and app._picker.ready)
            pipe.send_text("\r")
            await until(lambda: not app.choosing)
            await at_prompt(app)
            pipe.send_text("\r")

        await run_keys(app, pipe, "/improve\r", "/improve 4\r", enter_enter, "/exit\r")
    assert not [p for m, p, _ in server.requests if m == "POST" and p.endswith("/dismiss")]


# ---- Minor 7: a split that made nothing is not "broken down" ------------------------------------
async def test_a_split_that_made_no_subtasks_says_so(tmp_path):
    n = blueprint_node
    server = plan_server(tmp_path, {"plan": {}, "nodes": [n("t1", "Parse", "todo")]})
    server.split_into = 0
    with create_pipe_input() as pipe:
        app = resumed(server, tmp_path, pipe)

        async def said():
            await until(lambda: "was not broken down" in screen_of(app).text)
            await at_prompt(app)

        await run_keys(app, pipe, "/plan\r", "/plan split 1\r", said, "/exit\r")
    screen = screen_of(app)
    assert "! Parse was not broken down — no subtasks were made" in screen.lines
    assert "Parse broken down" not in screen.text


_ = (DOWN, pytest)
