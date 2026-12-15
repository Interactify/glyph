"""Live slot counts in the inline session (plan CLI B3, Task 1).

The server reports each model server's in-flight calls (`GET /api/model-servers/load`) and every
change to them (the server-wide `llm_queue` event, each call naming its server). The CLI reads the
counts with the settings — at startup and on `/servers`, at the same time — and moves its meters on
each event without asking again. An older server has neither: the meters then count what B2's did,
this session's own sub-agents, and `/servers` shows a capacity only.

The fake gateway (test_cli_session.py) answers the load route in the real shape, or 404s it
(`server.load = None`, which every B2 test runs with). What the person sees is asserted on the
replayed screen.
"""
from __future__ import annotations

import asyncio
import io

from prompt_toolkit.input import create_pipe_input
from rich.console import Console

from glyph.cli_session.theme import load_theme
from glyph.key_mask import KEY_MASK
from tests.backend.test_cli_models import model_server
from tests.backend.test_cli_parity import CLI_COVERED, UI_ONLY
from tests.backend.test_cli_session import (FIXTURES, at_prompt, make_app, run_keys, screen_of,
                                            until)

THEME = load_theme(themes_dir=FIXTURES / "absent")
C = THEME.colors


def call(cid: str, server: str | None, state: str = "running") -> dict:
    """One entry of an `llm_queue` event, as agent/llm.py llm_queue_snapshot builds it."""
    c = {"id": cid, "model": "m", "state": state, "since": 0.0, "elapsed_ms": 0}
    if server is not None:
        c["server"] = server
    return c


async def test_servers_shows_the_servers_own_counts(tmp_path):
    server = model_server(tmp_path)
    server.load = {"sparks": (2, 1)}
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        await run_keys(app, pipe, "/servers\r", "/exit\r")
    screen = screen_of(app)
    lines = screen.lines
    at = lines.index(f"sparks  gpubox.lan:8000  ▮▮▯▯ 2/4 · 1 waiting  key {KEY_MASK}")
    assert lines[at + 1] == "mac     mac.local:1234   ▯▯ 0/2" + " " * 16 + "no key"
    assert screen.fg("▮▮▯▯ 2/4") == C["accent"]
    assert screen.fg("2/4 · 1") == C["dim"]
    assert screen.fg("1 waiting") == C["dim"]
    assert screen.fg("0/2") == C["dim"]


async def test_servers_reads_the_counts_with_the_settings_at_once(tmp_path):
    server = model_server(tmp_path)
    server.load = {}
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def slow_reads():
            await at_prompt(app)
            server.reads_peak = 0
            server.settings_delay = server.load_delay = 0.2

        await run_keys(app, pipe, slow_reads, "/servers\r", "/exit\r")
    assert server.reads_peak == 2
    assert sum(1 for m, p, _ in server.requests if (m, p) == ("GET", "/api/model-servers/load")) == 2


async def test_an_llm_queue_event_moves_the_status_line_meter_without_a_read(tmp_path):
    server = model_server(tmp_path)
    server.load = {}
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        seen = {}

        async def event():
            await at_prompt(app)
            assert "slots ▯▯▯▯" in app.renderer.status_line().plain
            before = len(server.requests)
            server.push({"type": "llm_queue", "calls": [
                call("a", "sparks"), call("b", "sparks"), call("c", "sparks", "queued"),
                call("d", "mac")]})
            await until(lambda: "slots ▮▮▯▯" in app.renderer.status_line().plain)
            seen["reads"] = len(server.requests) - before
            seen["load"] = dict(app._load)
            server.push({"type": "llm_queue", "calls": [call("d", "mac")]})
            await until(lambda: "slots ▯▯▯▯" in app.renderer.status_line().plain)
            seen["after"] = dict(app._load)

        await run_keys(app, pipe, event, "/exit\r")
    assert seen["reads"] == 0
    assert seen["load"] == {"sparks": (2, 1), "mac": (1, 0)}
    assert seen["after"] == {"sparks": (0, 0), "mac": (1, 0)}     # gone from it: nothing running
    assert "llm_queue" not in screen_of(app).text                 # a meter moves; nothing is said


async def test_an_llm_queue_event_from_an_older_server_changes_nothing(tmp_path):
    server = model_server(tmp_path)
    server.load = {"sparks": (1, 0)}
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        seen = {}

        async def old_event():
            await at_prompt(app)
            server.push({"type": "llm_queue", "calls": [call("a", None), call("b", None)]})
            await until(lambda: server.queue.empty())
            await asyncio.sleep(0.05)
            seen["load"] = dict(app._load)

        await run_keys(app, pipe, old_event, "/exit\r")
    assert seen["load"] == {"sparks": (1, 0), "mac": (0, 0)}


async def test_an_older_server_without_the_load_route_keeps_capacity_only(tmp_path):
    server = model_server(tmp_path)
    assert server.load is None                                    # the route answers 404
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        seen = {}

        async def agents():
            await at_prompt(app)
            server.push({"type": "llm_queue", "calls": [call("a", None)]},
                        {"type": "llm_queue", "calls": []})
            await until(lambda: server.queue.empty())
            await asyncio.sleep(0.05)
            seen["load"] = app._load                  # neither event says the server reports one
            app.renderer._on_delegation_started({"id": "d1", "task": "look"})   # one sub-agent
            seen["status"] = app.renderer.status_line().plain

        await run_keys(app, pipe, agents, "/servers\r", "/exit\r")
    assert seen["load"] is None and app._load is None
    assert "slots ▮▯▯▯" in seen["status"]                        # this session's sub-agent
    lines = screen_of(app).lines
    assert f"sparks  gpubox.lan:8000  4 slots  key {KEY_MASK}" in lines
    assert "mac     mac.local:1234   2 slots  no key" in lines


async def test_a_known_load_replaces_the_sessions_own_count(tmp_path):
    """A count says what it measures: the server's calls, never mixed with this session's
    sub-agents on one meter."""
    server = model_server(tmp_path)
    server.load = {"sparks": (0, 0)}
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        seen = {}

        async def agents():
            await at_prompt(app)
            app.renderer._on_delegation_started({"id": "d1", "task": "look"})
            seen["status"] = app.renderer.status_line().plain

        await run_keys(app, pipe, agents, "/exit\r")
    assert "slots ▯▯▯▯" in seen["status"]


async def test_the_header_at_startup_shows_the_servers_count(tmp_path):
    server = model_server(tmp_path)
    server.load = {"sparks": (2, 1)}
    server.settings_delay = server.load_delay = 0.2
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        await run_keys(app, pipe, "/exit\r")
    screen = screen_of(app)
    assert any("sparks · GLM-5.3 ▮▮▯▯ 2/4 · 1 waiting" in ln for ln in screen.lines)
    assert screen.fg("1 waiting") == C["dim"]
    assert server.reads_peak == 2                         # read with the settings, not after them


async def test_the_header_in_plain_mode_prints_the_count_without_meter_cells(tmp_path):
    server = model_server(tmp_path)
    server.load = {"sparks": (2, 1)}
    console = Console(file=io.StringIO(), width=120, force_terminal=False)
    app = make_app(server, tmp_path, console=console, interactive=False, lines=io.StringIO(""))
    assert await app.run() == 0
    out = console.file.getvalue()
    assert "sparks · GLM-5.3 2/4 · 1 waiting" in out
    assert "▮" not in out and "▯" not in out


def test_the_load_route_is_covered_and_the_queue_route_stays_in_the_app():
    assert CLI_COVERED[("GET", "/api/model-servers/load")] == "glyph (inline) /servers, the header"
    assert ("GET", "/api/llm-queue") in UI_ONLY


# ---- the final fix round ------------------------------------------------------------------------
async def test_a_reconnect_reads_the_load_again(tmp_path):
    """Review I2: calls that ended while the stream was down (or a server that restarted) sent
    events nobody read; the reconnect reads the load, so the meters stop showing them."""
    server = model_server(tmp_path)
    server.load = {"sparks": (2, 1)}
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def drop_and_come_back():
            await at_prompt(app)
            assert "slots ▮▮▯▯" in app.renderer.status_line().plain
            server.load = {}                                   # the calls ended meanwhile
            server.drop()
            await until(lambda: server.connects == 2)
            await until(lambda: app._load == {"sparks": (0, 0), "mac": (0, 0)})
            await at_prompt(app)

        await run_keys(app, pipe, drop_and_come_back, "/exit\r")
    assert "slots ▯▯▯▯" in app.renderer.status_line().plain
    reads = [p for m, p, _ in server.requests if (m, p) == ("GET", "/api/model-servers/load")]
    assert len(reads) == 2                                      # startup, then the reconnect


async def test_a_load_read_never_overwrites_a_newer_event(tmp_path):
    """Review Minor 3: an llm_queue event applied while a load read was on its way is newer than
    that read's answer."""
    server = model_server(tmp_path)
    server.load = {"sparks": (3, 2)}                             # what the slow read will say
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def event_during_read():
            await at_prompt(app)
            server.load_delay = 0.3
            pipe.send_text("/servers\r")
            await until(lambda: server.reads_now > 0)
            server.push({"type": "llm_queue", "calls": [call("a", "sparks")]})
            await until(lambda: app._load == {"sparks": (1, 0), "mac": (0, 0)})
            await until(lambda: server.reads_now == 0)
            await at_prompt(app)

        await run_keys(app, pipe, event_during_read, "/exit\r")
    assert app._load == {"sparks": (1, 0), "mac": (0, 0)}
    assert "slots ▮▯▯▯" in app.renderer.status_line().plain


def test_a_count_above_a_lowered_parallel_is_shown_as_it_is():
    """Review Minor 8: calls still holding the old semaphore finish on it after `parallel` is
    lowered — 5/4 is the truth for a moment, never clamped."""
    from glyph.cli_session.header import HeaderInfo, ModelRow, header_lines
    info = HeaderInfo(project="P", rows=(ModelRow("model", "sparks", "sparks", "GLM", 4, True),),
                      agent_server="sparks", agent_parallel=4)
    assert "sparks · GLM 5/4" in header_lines(info, 0, {"sparks": (5, 0)})[1]


def test_set_load_redraws_a_live_header():
    """Review Minor 9: the header, while live, moves with the load — no other redraw needed."""
    from glyph.cli_session.header import HeaderInfo, ModelRow
    from glyph.cli_session.render import Renderer
    from tests.backend.cli_screen import Screen
    from tests.backend.test_cli_session import tty_console

    r = Renderer(tty_console(), theme=THEME)
    r.show_header(HeaderInfo(project="P", rows=(
        ModelRow("model", "sparks", "sparks", "GLM", 4, True),), agent_server="sparks",
        agent_parallel=4))
    r.set_load({"sparks": (3, 0)})
    assert "3/4" in Screen(r.console.file.getvalue()).text
    r.close()


async def test_an_llm_queue_event_redraws_the_prompts_status_line(tmp_path):
    """Review Minor 9: the status line under a waiting prompt is redrawn when the meter moves."""
    server = model_server(tmp_path)
    server.load = {}
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        seen = {}

        async def event():
            await at_prompt(app)
            pt = app._prompt.app
            real, count = pt.invalidate, [0]

            def counted():
                count[0] += 1
                real()
            pt.invalidate = counted
            await asyncio.sleep(0.2)
            seen["quiet"] = count[0]
            server.push({"type": "llm_queue", "calls": [call("a", "sparks")]})
            await until(lambda: app._load == {"sparks": (1, 0), "mac": (0, 0)})
            seen["after"] = count[0]

        await run_keys(app, pipe, event, "/exit\r")
    assert seen["quiet"] == 0 and seen["after"] >= 1
