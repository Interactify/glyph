"""`/model` and `/servers`: the model per role and the configured servers, inline (plan CLI B2,
Task 4).

The fake gateway of test_cli_session.py serves `GET /api/settings` in the real shape
(server.get_settings: the role fields, `single_model`, the masked top-level key, and
`model_servers` as model_servers.public_rows — the mask, never a key), each server's model list as
server.model_server_models does, and `PUT /api/settings/roles` as server.put_role_model validates
it. What the person sees is asserted on the replayed screen.
"""
from __future__ import annotations

import asyncio
import time

import pytest
from prompt_toolkit.input import create_pipe_input

from glyph.cli_session import models
from glyph.cli_session.app import COMMANDS, slash_completions
from glyph.cli_session.theme import load_theme
from glyph.key_mask import KEY_MASK
from tests.backend.test_cli_parity import CLI_COVERED, UI_ONLY
from tests.backend.test_cli_session import (FIXTURES, FakeServer, at_prompt, make_app, run_keys,
                                            screen_of, until)

THEME = load_theme(themes_dir=FIXTURES / "absent")
C = THEME.colors
#: a key the server stores — which must never reach the screen, whatever the server sends
REAL_KEY = "sk-live-abc123"


def settings(**over) -> dict:
    """GET /api/settings as server.get_settings answers it: two servers, the primary's key set."""
    s = {
        "base_url": "http://gpubox.lan:8000/v1", "api_key": KEY_MASK, "api_key_set": True,
        "model": "Qwen/GLM-5.3", "utility_model": "", "execution_model": "",
        "decomposition_model": "", "verification_model": "mac::qwen-27b", "escalation_model": "",
        "single_model": False,
        "model_servers": [
            {"id": "sparks", "name": "sparks", "base_url": "http://gpubox.lan:8000/v1",
             "parallel": 4, "api_key": KEY_MASK, "api_key_set": True},
            {"id": "mac", "name": "mac", "base_url": "http://user:pw@mac.local:1234/v1",
             "parallel": 2, "api_key": "", "api_key_set": False}],
    }
    s.update(over)
    return s


def listing(*ids, context=None) -> dict:
    return {"ok": True, "models": list(ids), "context": dict(context or {})}


def model_server(tmp_path, **over) -> FakeServer:
    server = FakeServer(tmp_path, settings=settings(**over))
    server.server_models = {
        "sparks": listing("Qwen/GLM-5.3", "glm-air", context={"Qwen/GLM-5.3": 850_000}),
        "mac": listing("qwen-27b", "qwen-8b", context={"qwen-27b": 38_400}),
    }
    return server


def settings_gets(server) -> int:
    return sum(1 for m, p, _ in server.requests if (m, p) == ("GET", "/api/settings"))


# ---- /model ---------------------------------------------------------------------------------------
async def test_model_lists_the_six_roles_in_the_webs_order(tmp_path):
    server = model_server(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        await run_keys(app, pipe, "/model\r", "/exit\r")
    lines = screen_of(app).lines
    at = lines.index("Orchestrator   sparks · GLM-5.3")
    assert lines[at:at + 6] == [
        "Orchestrator   sparks · GLM-5.3",
        "Decomposition  inherits sparks · GLM-5.3",
        "Verification   mac · qwen-27b",
        "Execution      inherits sparks · GLM-5.3",
        "Utility        inherits sparks · GLM-5.3",
        "Escalation     inherits sparks · GLM-5.3",
    ]
    assert screen_of(app).fg("inherits sparks") == C["dim"]


async def test_model_in_single_model_mode_says_which_roles_collapse(tmp_path):
    server = model_server(tmp_path, single_model=True, utility_model="glm-air",
                          verification_model="mac::qwen-27b")
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        await run_keys(app, pipe, "/model\r", "/exit\r")
    lines = screen_of(app).lines
    assert "Verification   mac · qwen-27b" in lines          # on another server: honoured
    assert "Utility        inherits sparks · GLM-5.3 · one model for everything" in lines


async def test_picking_another_servers_model_puts_the_qualified_id(tmp_path):
    server = model_server(tmp_path)
    seen = {}
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def pick():
            await until(lambda: app._picker is not None and app._picker.ready)
            seen["options"] = list(app._picker.ask.options)
            seen["selected"] = app._picker.selected
            pipe.send_text("5")                            # mac · qwen-8b
            await until(lambda: not app.choosing)
            await at_prompt(app)

        await run_keys(app, pipe, "/model decomposition\r", pick, "/exit\r")
    assert seen["options"] == [
        "(inherit main) (current)",
        "sparks · Qwen/GLM-5.3 · 850k ctx",
        "sparks · glm-air",
        "mac · qwen-27b · 38k ctx",
        "mac · qwen-8b",
        "Type a model name…",
    ]
    assert seen["selected"] == 0                                  # what it is now
    assert server.puts("/api/settings/roles") == [{"role": "decomposition_model",
                                                   "model": "mac::qwen-8b"}]
    assert app._settings["decomposition_model"] == "mac::qwen-8b"
    assert "Decomposition · mac · qwen-8b" in screen_of(app).lines


async def test_picking_a_primary_model_puts_it_unqualified_as_settings_does(tmp_path):
    """modelServers.ts `qualify`: the primary's models stay unqualified, so a role the CLI sets
    reads in the web's picker as the model it is, not as "not offered"."""
    server = model_server(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def pick():
            await until(lambda: app._picker is not None and app._picker.ready)
            pipe.send_text("3")      # sparks · glm-air (1 is "Keep inheriting …": it inherits)
            await until(lambda: not app.choosing)
            await at_prompt(app)

        await run_keys(app, pipe, "/model execution\r", pick, "/exit\r")
    assert server.puts("/api/settings/roles") == [{"role": "execution_model", "model": "glm-air"}]


async def test_the_main_model_has_no_inherit_choice_and_marks_the_current_one(tmp_path):
    server = model_server(tmp_path)
    seen = {}
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def look():
            await until(lambda: app._picker is not None and app._picker.ready)
            seen["options"] = list(app._picker.ask.options)
            seen["selected"] = app._picker.selected
            pipe.send_text("\x1b")
            await until(lambda: not app.choosing)
            await at_prompt(app)

        await run_keys(app, pipe, "/model orchestrator\r", look, "/exit\r")
    assert seen["options"][:2] == ["sparks · Qwen/GLM-5.3 · 850k ctx (current)", "sparks · glm-air"]
    assert seen["selected"] == 0
    assert not any("inherit" in o for o in seen["options"])
    assert server.puts("/api/settings/roles") == []                # Esc changes nothing


async def test_inherit_puts_an_empty_model(tmp_path):
    server = model_server(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def pick():
            await until(lambda: app._picker is not None and app._picker.ready)
            assert app._picker.ask.options[0] == "(inherit main)"
            pipe.send_text("1")
            await until(lambda: not app.choosing)
            await at_prompt(app)

        await run_keys(app, pipe, "/model verification\r", pick, "/exit\r")
    assert server.puts("/api/settings/roles") == [{"role": "verification_model", "model": ""}]
    assert "Verification · inherits the main model" in screen_of(app).lines


async def test_typing_a_model_name_puts_what_was_typed(tmp_path):
    server = model_server(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def type_one():
            await until(lambda: app._picker is not None and app._picker.ready)
            pipe.send_text("6")                  # Type a model name… (after "Keep inheriting")
            await until(lambda: app._picker is not None and app._picker.ready
                        and app._picker.typing)
            pipe.send_text("mac::deepseek\r")
            await until(lambda: not app.choosing)
            await at_prompt(app)

        await run_keys(app, pipe, "/model utility\r", type_one, "/exit\r")
    assert server.puts("/api/settings/roles") == [{"role": "utility_model",
                                                   "model": "mac::deepseek"}]


async def test_a_refused_model_is_said_and_nothing_changes(tmp_path):
    server = model_server(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def type_one():
            await until(lambda: app._picker is not None and app._picker.ready)
            pipe.send_text("6")                  # Type a model name… (after "Keep inheriting")
            await until(lambda: app._picker is not None and app._picker.ready
                        and app._picker.typing)
            pipe.send_text("gone::qwen\r")
            await until(lambda: not app.choosing)
            await at_prompt(app)

        await run_keys(app, pipe, "/model utility\r", type_one, "/exit\r")
    screen = screen_of(app)
    assert "✗ Setting the Utility model failed: No model server 'gone'" in screen.lines
    assert screen.fg("✗ Setting the Utility") == C["error"]
    assert app._settings["utility_model"] == ""


async def test_the_lists_are_fetched_at_once_under_a_spinner_line(tmp_path):
    server = model_server(tmp_path)
    server.models_delay = {"sparks": 0.3, "mac": 0.3}
    seen = {}
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def spinning():
            await until(lambda: server.listing_now > 0)
            seen["busy"] = app.renderer._busy and app.renderer._busy[0]
            seen["live"] = app.renderer._live is not None
            await until(lambda: app._picker is not None and app._picker.ready)
            seen["after"] = app.renderer._busy
            pipe.send_text("\x1b")
            await until(lambda: not app.choosing)
            await at_prompt(app)

        await run_keys(app, pipe, "/model verification\r", spinning, "/exit\r")
    assert server.listing_peak == 2                                   # both at once
    assert seen["busy"] == "Asking sparks, mac for their models…" and seen["live"]
    assert seen["after"] is None                                      # gone before the choice


async def test_a_server_that_cannot_list_is_said_and_the_others_are_offered(tmp_path):
    server = model_server(tmp_path)
    server.server_models["mac"] = {"ok": False, "error": "mac did not answer within 10 s"}
    seen = {}
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def look():
            await until(lambda: app._picker is not None and app._picker.ready)
            seen["options"] = list(app._picker.ask.options)
            pipe.send_text("\x1b")
            await until(lambda: not app.choosing)
            await at_prompt(app)

        await run_keys(app, pipe, "/model decomposition\r", look, "/exit\r")
    assert seen["options"] == ["(inherit main) (current)", "sparks · Qwen/GLM-5.3 · 850k ctx",
                               "sparks · glm-air", "Type a model name…"]
    assert "! mac did not answer within 10 s" in screen_of(app).lines
    assert screen_of(app).fg("! mac did not") == C["warn"]


async def test_single_model_offers_only_the_other_servers_as_settings_does(tmp_path):
    """SettingsPanel's OtherServerPicker: with one model for everything, a role can only be moved
    to ANOTHER server than the main model's (qualified), or run as the main model."""
    server = model_server(tmp_path, single_model=True, verification_model="")
    seen = {}
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def pick():
            await until(lambda: app._picker is not None and app._picker.ready)
            seen["options"] = list(app._picker.ask.options)
            pipe.send_text("2")
            await until(lambda: not app.choosing)
            await at_prompt(app)

        await run_keys(app, pipe, "/model verification\r", pick, "/exit\r")
    assert seen["options"] == ["Same as the main model (current)", "mac · qwen-27b · 38k ctx",
                               "mac · qwen-8b"]
    assert server.puts("/api/settings/roles") == [{"role": "verification_model",
                                                   "model": "mac::qwen-27b"}]


async def test_single_model_with_one_server_has_nothing_to_choose(tmp_path):
    server = model_server(tmp_path, single_model=True, model_servers=[
        {"id": "primary", "name": "Primary", "base_url": "http://gpubox.lan:8000/v1",
         "parallel": 1, "api_key": "", "api_key_set": False}], verification_model="")
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        await run_keys(app, pipe, "/model verification\r", "/exit\r")
    assert ("One model runs every role — turn off “Use one model for everything” in the app's "
            "Settings to choose one") in screen_of(app).lines
    assert server.puts("/api/settings/roles") == []


async def test_an_unknown_role_is_refused(tmp_path):
    server = model_server(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        await run_keys(app, pipe, "/model painter\r", "/exit\r")
    assert ("✗ No role painter — orchestrator, decomposition, verification, execution, utility, "
            "escalation") in screen_of(app).lines


async def test_a_change_moves_the_header_data_without_fetching_again(tmp_path):
    """The header's rows and the status line's meter come from the same cached settings: picking
    the execution model on mac moves the meter to mac's slots, and nothing is re-read."""
    server = model_server(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def pick():
            await until(lambda: app._picker is not None and app._picker.ready)
            pipe.send_text("4")                            # mac · qwen-8b
            await until(lambda: not app.choosing)
            await at_prompt(app)

        await run_keys(app, pipe, "/model execution\r", pick, "/exit\r")
    assert app.renderer._info.agent_server == "mac"
    assert app.renderer._info.agent_parallel == 2
    assert settings_gets(server) == 2                          # startup, then /model's one read


# ---- /servers ------------------------------------------------------------------------------------
async def test_servers_lists_name_host_slots_and_the_masked_key(tmp_path):
    server = model_server(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        await run_keys(app, pipe, "/servers\r", "/exit\r")
    screen = screen_of(app)
    lines = screen.lines
    at = lines.index(f"sparks  gpubox.lan:8000  4 slots  key {KEY_MASK}")
    assert lines[at:at + 3] == [
        f"sparks  gpubox.lan:8000  4 slots  key {KEY_MASK}",
        "mac     mac.local:1234   2 slots  no key",
        "/servers add, edit <name>, remove <name>, test <name> — keys are typed masked and "
        "never shown.",
    ]
    assert "user" not in screen.text and "pw@" not in screen.text     # host only
    assert screen.fg("4 slots") == C["accent"]
    assert "▯" not in "\n".join(lines[at:at + 2])        # a capacity, never a load it cannot know


async def test_servers_never_prints_a_key_even_one_an_older_server_sends(tmp_path):
    server = model_server(tmp_path)
    server.settings["model_servers"][1]["api_key"] = REAL_KEY
    server.settings["api_key"] = REAL_KEY
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        await run_keys(app, pipe, "/servers\r", "/exit\r")
    screen = screen_of(app)
    assert REAL_KEY not in screen.text
    assert f"mac     mac.local:1234   2 slots  key {KEY_MASK}" in screen.lines


async def test_servers_and_the_header_read_one_settings(tmp_path):
    """/servers reads the settings once and the header's meter follows the same read: a server
    whose slots changed in the app shows the new number in both."""
    server = model_server(tmp_path, execution_model="mac::qwen-8b")
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def changed_in_the_app():
            await at_prompt(app)
            assert app.renderer._info.agent_parallel == 2
            server.settings["model_servers"][1]["parallel"] = 3

        await run_keys(app, pipe, changed_in_the_app, "/servers\r", "/exit\r")
    assert settings_gets(server) == 2
    assert app.renderer._info.agent_parallel == 3
    assert "mac     mac.local:1234   3 slots  no key" in screen_of(app).lines


async def test_servers_test_reports_ok_with_the_count(tmp_path):
    server = model_server(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        await run_keys(app, pipe, "/servers test mac\r", "/exit\r")
    screen = screen_of(app)
    assert "✓ mac · ok · 2 models" in screen.lines
    assert screen.fg("✓ mac") == C["ok"]
    assert ("GET", "/api/model-servers/mac/models", None) in server.requests


async def test_servers_test_reports_a_servers_error(tmp_path):
    server = model_server(tmp_path)
    server.server_models["sparks"] = {"ok": False, "error": "Connection refused"}
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        await run_keys(app, pipe, "/servers test sparks\r", "/exit\r")
    screen = screen_of(app)
    assert "✗ sparks: Connection refused" in screen.lines
    assert screen.fg("✗ sparks") == C["error"]


async def test_servers_test_gives_up_after_the_servers_bound(tmp_path, monkeypatch):
    monkeypatch.setattr(models, "MODELS_SECONDS", 0.2)
    server = model_server(tmp_path)
    server.models_delay = {"mac": 2.0}
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        started = {}

        async def timed():
            await until(lambda: server.listing_now > 0)
            started["t"] = time.monotonic()
            await until(lambda: "✗ mac did not answer within 10 s" in screen_of(app).lines)
            started["took"] = time.monotonic() - started["t"]
            await at_prompt(app)

        await run_keys(app, pipe, "/servers test mac\r", timed, "/exit\r")
    assert started["took"] < 1.0


async def test_servers_test_by_name_and_an_unknown_one(tmp_path):
    server = model_server(tmp_path)
    server.settings["model_servers"][1]["name"] = "Mac Studio"
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        await run_keys(app, pipe, "/servers test mac studio\r", "/servers test nope\r",
                       "/servers test\r", "/exit\r")
    lines = screen_of(app).lines
    assert "✓ Mac Studio · ok · 2 models" in lines
    assert "✗ No server nope — sparks, mac" in lines
    assert "✗ /servers test <name> — sparks, mac" in lines


# ---- a pipe ---------------------------------------------------------------------------------------
async def test_a_pipe_lists_plainly_and_picks_from_its_next_line(tmp_path):
    import io

    from rich.console import Console
    server = model_server(tmp_path)
    server.settings["model_servers"][1]["api_key"] = REAL_KEY
    console = Console(file=io.StringIO(), width=120, force_terminal=False)
    app = make_app(server, tmp_path, console=console, interactive=False,
                   lines=io.StringIO("/servers\n/model verification\n5\n/servers test mac\n"))
    assert await app.run() == 0
    out = console.file.getvalue()
    assert "\x1b[" not in out and REAL_KEY not in out and "⠋" not in out
    assert f"mac     mac.local:1234   2 slots  key {KEY_MASK}" in out
    assert server.puts("/api/settings/roles") == [{"role": "verification_model",
                                                   "model": "mac::qwen-8b"}]
    assert "✓ mac · ok · 2 models" in out


# ---- the registry --------------------------------------------------------------------------------
def test_both_commands_are_registered_and_servers_help_names_its_subcommands():
    assert "/model" in COMMANDS and "/servers" in COMMANDS
    assert COMMANDS["/servers"].help == "the model servers — add, edit, remove, test"


async def test_completion_offers_roles_then_test_then_the_servers(tmp_path):
    server = model_server(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        await run_keys(app, pipe, "/exit\r")
    assert [v for v, _ in slash_completions("/model ", app=app)] == [
        "orchestrator", "decomposition", "verification", "execution", "utility", "escalation"]
    assert [v for v, _ in slash_completions("/model ver", app=app)] == ["verification"]
    assert [v for v, _ in slash_completions("/servers ", app=app)] == [
        "add", "edit", "remove", "test"]
    assert [v for v, _ in slash_completions("/servers test ", app=app)] == ["sparks", "mac"]
    assert [v for v, _ in slash_completions("/servers edit ", app=app)] == ["sparks", "mac"]
    assert [v for v, _ in slash_completions("/servers remove ", app=app)] == ["mac"]
    assert [v for v, _ in slash_completions("/servers test m", app=app)] == ["mac"]


def test_the_routes_are_covered_by_the_inline_commands():
    assert CLI_COVERED[("PUT", "/api/settings/roles")] == "glyph (inline) /model"
    assert ("GET", "/api/model-servers/{server_id}/models") in CLI_COVERED
    assert ("GET", "/api/model-servers/{server_id}/models") not in UI_ONLY


def test_the_cli_path_imports_no_server():
    import subprocess
    import sys
    code = ("import sys; import glyph.cli_session.app, glyph.cli_session.commands, "
            "glyph.cli_session.models; "
            "bad = [m for m in sys.modules if m == 'glyph.server' or m.startswith('glyph.agent')]; "
            "print(bad)")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "[]"
