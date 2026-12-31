"""The inline CLI's command registry and ctrl+o (plan CLI B2, Task 1).

Commands go through one registry — `Command(name, help, args_help, run, complete=None)` — which
both dispatches them and completes their names and their arguments. ctrl+o (and `/expand <n>`)
prints a recent tool call in full: the arguments as indented JSON, the whole summary as markdown,
its duration and how it ended. The server has no route that returns one call's output by id (the
web's action view is built from the same event the CLI already has), so what is printed is what the
renderer kept from the stream.

Driven against the fake gateway of test_cli_session.py; what the person sees is asserted on the
replayed screen.
"""
from __future__ import annotations

import asyncio
import json

from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document
from prompt_toolkit.input import create_pipe_input

from glyph.cli_session import commands
from glyph.cli_session.app import COMMANDS, slash_completions
from glyph.cli_session.commands import Command
from glyph.cli_session.render import KEPT_CALLS, Renderer
from glyph.cli_session.theme import load_theme
from tests.backend.cli_screen import Screen
from tests.backend.test_cli_session import (FIXTURES, FakeServer, at_prompt, make_app, message,
                                            run_keys, screen_of, tty_console, until)

CTRL_O = "\x0f"
B1 = ("/help", "/sessions", "/resume", "/new", "/stop", "/theme", "/clear", "/exit")


def three_calls(sid: str) -> list[dict]:
    """A run with three tool calls; the last one's summary is several lines of markdown."""
    def call(i, tool, args, summary, ms, ok=True):
        return [
            {"type": "tool_call_start", "session_id": sid, "id": f"c{i}", "tool": tool,
             "args_raw": json.dumps(args)},
            {"type": "tool_call_result", "session_id": sid, "id": f"c{i}", "tool": tool,
             "ok": ok, "summary": summary, "result": {}, "ms": ms},
        ]
    return [
        {"type": "session_status", "session_id": sid, "status": "queued"},
        {"type": "session_status", "session_id": sid, "status": "running"},
        {"type": "run_started", "session_id": sid, "task": "x"},
        *call(1, "files", {"action": "read", "path": "src/alpha.py"}, "read 12 lines", 40),
        *call(2, "search", {"query": "handbrake encoder"}, "found beta-match in two places\n"
              "- beta/one.py\n- beta/two.py", 350),
        *call(3, "shell", {"command": "pytest -q tests/gamma", "timeout": 120},
              "## gamma results\n\n3 failed, 41 passed\n\n- test_gamma_one\n- test_gamma_two",
              1234, ok=False),
        {"type": "assistant_message_complete", "session_id": sid, "content": "Done."},
        {"type": "run_finished", "session_id": sid},
        {"type": "session_status", "session_id": sid, "status": "done"},
    ]


def renderer() -> Renderer:
    return Renderer(tty_console(), theme=load_theme(themes_dir=FIXTURES / "absent"),
                    session_id="s")


# ---- the registry ---------------------------------------------------------------------------
def test_the_b1_commands_are_registered_in_order_with_their_argument_help():
    assert list(COMMANDS)[:len(B1)] == list(B1)
    for name in B1:
        cmd = COMMANDS[name]
        assert isinstance(cmd, Command) and cmd.name == name and cmd.help and callable(cmd.run)
    assert COMMANDS["/theme"].args_help == "[id]"
    assert COMMANDS["/theme"].complete is not None         # moved onto the new mechanism
    assert COMMANDS["/expand"].args_help == "[n]"


async def test_the_registry_dispatches_a_command_with_words_as_its_argument(tmp_path):
    seen = []

    async def probe(app, arg):
        seen.append((app.mode, arg))

    commands.register(Command("/probe-it", "a test command", "<words>", probe))
    try:
        server = FakeServer(tmp_path)
        with create_pipe_input() as pipe:
            app = make_app(server, tmp_path, pt_input=pipe)

            async def ran():
                await until(lambda: seen)

            await run_keys(app, pipe, "/probe-it  three words here \r", ran, "/exit\r")
    finally:
        commands.unregister("/probe-it")
    assert seen == [("idle", "three words here")]
    assert "/probe-it" not in COMMANDS
    assert not server.posts("/tasks")                       # a command is never a message


async def test_a_command_that_returns_false_leaves_and_an_unknown_one_is_refused(tmp_path):
    server = FakeServer(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def refused():
            await until(lambda: "Unknown command /nope" in screen_of(app).text)

        code = await run_keys(app, pipe, "/nope with args\r", refused, "/exit now\r")
    assert code == 0
    assert not server.posts("/tasks")


async def test_a_path_at_the_start_of_a_message_is_still_a_message(tmp_path):
    server = FakeServer(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def sent():
            await until(lambda: server.posts("/tasks"))
            await at_prompt(app)

        await run_keys(app, pipe, "/usr/bin/env is slow\r", sent, "/exit\r")
    sid = server.sessions["p1"][0]["id"]
    assert server.posts(f"/api/sessions/{sid}/tasks") == [message("/usr/bin/env is slow")]


# ---- completion ----------------------------------------------------------------------------
def test_names_complete_from_the_registry_and_arguments_from_the_commands_completer(tmp_path):
    (tmp_path / "tokyo-night.json").write_text("{}")
    (tmp_path / "paper.json").write_text("{}")
    assert [c for c, _ in slash_completions("/ex")] == ["/exit", "/expand"]
    assert [c for c, _ in slash_completions("/theme p", themes_dir=tmp_path)] == ["paper"]
    assert [c for c, _ in slash_completions("/theme ", themes_dir=tmp_path)] == \
        ["paper", "tokyo-night"]
    assert slash_completions("/help ") == []                 # no completer: nothing offered

    def colours(app, arg):
        return [("red", "warm"), ("green", "cool"), ("grey", "")]

    commands.register(Command("/paint", "paint", "<what> <colour>", lambda app, arg: None,
                              complete=colours))
    try:
        # the completer's candidates are for the word being typed, whatever came before it
        assert slash_completions("/paint wall gr") == [("green", "cool"), ("grey", "")]
        assert slash_completions("/paint r") == [("red", "warm")]
    finally:
        commands.unregister("/paint")


def test_the_prompt_completer_replaces_only_the_word_being_typed(tmp_path):
    server = FakeServer(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        completer = app._make_prompt().completer
        got = list(completer.get_completions(Document("/theme te"), CompleteEvent()))
        assert [(c.text, c.start_position) for c in got] == [("test-contrast", -2)]
        got = list(completer.get_completions(Document("/th"), CompleteEvent()))
        assert [(c.text, c.start_position) for c in got] == [("/theme", -3), ("/think", -3)]


def test_expand_completes_the_kept_calls_by_number_with_what_they_were():
    r = renderer()
    for i, (tool, args) in enumerate((("files", {"action": "read", "path": "a/alpha.py"}),
                                      ("shell", {"command": "make beta"})), 1):
        r.handle({"type": "tool_call_start", "session_id": "s", "id": f"c{i}", "tool": tool,
                  "args_raw": json.dumps(args)})

    class App:
        renderer = r
    got = commands.COMMANDS["/expand"].complete(App(), "")
    assert [(n, meta) for n, meta in got] == [("1", "shell(make beta)"),
                                             ("2", "files(read a/alpha.py)")]


# ---- what the renderer keeps ----------------------------------------------------------------
def test_the_renderer_keeps_the_last_20_calls_whole():
    r = renderer()
    long_args = json.dumps({"command": "echo " + "x" * 500})
    for i in range(25):
        r.handle({"type": "tool_call_start", "session_id": "s", "id": f"c{i}", "tool": "shell",
                  "args_raw": long_args})
        r.handle({"type": "tool_call_result", "session_id": "s", "id": f"c{i}", "tool": "shell",
                  "ok": i % 2 == 0, "summary": f"line one {i}\nline two {i}", "result": {},
                  "ms": 10 * i})
    kept = r.recent_calls()
    assert KEPT_CALLS == 20 and len(kept) == 20
    assert [c.call_id for c in kept[:2]] == ["c24", "c23"] and kept[-1].call_id == "c5"
    assert kept[0].args == long_args                         # never clipped
    assert kept[0].summary == "line one 24\nline two 24"     # the whole summary, not its first line
    assert (kept[0].status, kept[0].ms, kept[1].status) == ("done", 240, "failed")
    assert kept[0].delegation_id is None


def test_a_sub_agents_calls_are_kept_with_its_delegation_and_a_running_call_says_so():
    r = renderer()
    r.handle({"type": "delegation_started", "session_id": "s", "id": "d1", "playbook": "research",
              "task": "look"})
    r.handle({"type": "tool_call_start", "session_id": "s", "id": "c1", "tool": "search",
              "args_raw": "{\"query\": \"q\"}", "delegation_id": "d1"})
    r.handle({"type": "tool_call_start", "session_id": "s", "id": "c2", "tool": "shell",
              "args_raw": "{\"command\": \"ls\"}"})
    r.handle({"type": "tool_call_result", "session_id": "s", "id": "c1", "tool": "search",
              "ok": True, "summary": "3 hits", "result": {}, "ms": 5, "delegation_id": "d1"})
    main, sub = r.recent_calls()
    assert (main.call_id, main.status, main.delegation_id) == ("c2", "running", None)
    assert (sub.call_id, sub.status, sub.delegation_id, sub.agent) == ("c1", "done", "d1",
                                                                       "research")
    r.handle({"type": "run_finished", "session_id": "s"})
    assert r.recent_calls()[0].status == "no result"        # never claimed stopped or done


def test_a_checklist_is_not_a_kept_call():
    r = renderer()
    r.handle({"type": "tool_call_start", "session_id": "s", "id": "c1", "tool": "checklist",
              "args_raw": "{}"})
    assert r.recent_calls() == []


def test_switching_session_forgets_the_previous_tool_calls():
    r = renderer()
    r.handle({"type": "tool_call_start", "session_id": "s", "id": "old", "tool": "shell",
              "args_raw": json.dumps({"command": "make secret"})})

    r.switch_session("other")

    assert r.recent_calls() == []
    assert r.expand(1) is False
    r.handle({"type": "tool_call_start", "session_id": "other", "id": "new", "tool": "shell",
              "args_raw": json.dumps({"command": "make current"})})
    assert [call.call_id for call in r.recent_calls()] == ["new"]
    assert r.expand(1) is True


def test_the_expanded_call_in_plain_mode():
    import io

    from rich.console import Console

    console = Console(file=io.StringIO(), width=100, force_terminal=False)
    r = Renderer(console, theme=load_theme(themes_dir=FIXTURES / "absent"), session_id="s")
    r.handle({"type": "tool_call_start", "session_id": "s", "id": "c1", "tool": "shell",
              "args_raw": json.dumps({"command": "make", "env": {"A": "1"}})})
    r.handle({"type": "tool_call_result", "session_id": "s", "id": "c1", "tool": "shell",
              "ok": True, "summary": "built\nall of it", "result": {}, "ms": 2500})
    console.file.truncate(0)
    console.file.seek(0)
    assert r.expand(1) is True
    out = console.file.getvalue().splitlines()
    assert out[out.index("  {"):out.index("  }") + 1] == [
        "  {", '    "command": "make",', '    "env": {', '      "A": "1"', "    }", "  }"]
    assert "  built" in out and "  all of it" in out
    assert "  done · 2.5s" in out
    assert r.expand(2) is False


def test_args_that_are_not_json_are_shown_as_they_came():
    r = renderer()
    r.handle({"type": "tool_call_start", "session_id": "s", "id": "c1", "tool": "python",
              "args_raw": "print('hi')  # not json"})
    r.expand(1)
    assert "print('hi')  # not json" in Screen(r.console.file.getvalue()).text


# ---- ctrl+o and /expand in the session -----------------------------------------------------
async def test_ctrl_o_prints_the_last_tool_call_in_full_after_a_stream_of_three(tmp_path):
    server = FakeServer(tmp_path)
    server.on_task = lambda sid, text: three_calls(sid)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def turn_done():
            await until(lambda: "Done." in screen_of(app).text)
            await at_prompt(app)
            await asyncio.sleep(0.05)
            pipe.send_text(CTRL_O)
            await until(lambda: "test_gamma_two" in screen_of(app).text)

        await run_keys(app, pipe, "go\r", turn_done, "/exit\r")
    lines = screen_of(app).lines
    start = lines.index("● shell(pytest -q tests/gamma)", lines.index("Done."))
    shown = lines[start:]
    # the arguments, pretty-printed as JSON, right under the call's line
    assert shown[1:5] == ["  {", '    "command": "pytest -q tests/gamma",',
                          '    "timeout": 120', "  }"]
    text = "\n".join(shown)
    # the whole summary, as markdown (the heading's hashes are gone, every bullet is there)
    assert "gamma results" in text and "## gamma" not in text
    assert "3 failed, 41 passed" in text and "test_gamma_one" in text and "test_gamma_two" in text
    assert "failed · 1.2s" in text
    # the most recent only
    assert "beta-match" not in text and "alpha.py" not in text
    assert not server.posts("/tasks")[1:]                    # ctrl+o sent nothing


async def test_expand_2_prints_the_second_most_recent(tmp_path):
    server = FakeServer(tmp_path)
    server.on_task = lambda sid, text: three_calls(sid)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def turn_done():
            await until(lambda: "Done." in screen_of(app).text)
            await at_prompt(app)

        async def expanded():
            await until(lambda: "beta/two.py" in screen_of(app).text)

        await run_keys(app, pipe, "go\r", turn_done, "/expand 2\r", expanded, "/exit\r")
    lines = screen_of(app).lines
    shown = lines[lines.index("● search(handbrake encoder)", lines.index("Done.")):]
    text = "\n".join(shown)
    assert '"query": "handbrake encoder"' in text
    assert "beta/one.py" in text and "beta/two.py" in text and "done · 350ms" in text
    assert "gamma" not in text


async def test_expand_out_of_range_says_how_many_there_are(tmp_path):
    server = FakeServer(tmp_path)
    server.on_task = lambda sid, text: three_calls(sid)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def turn_done():
            await until(lambda: "Done." in screen_of(app).text)
            await at_prompt(app)

        async def refused():
            await until(lambda: "No tool call 9" in screen_of(app).text)
            await at_prompt(app)

        async def refused_word():
            await until(lambda: "/expand takes a number" in screen_of(app).text)

        await run_keys(app, pipe, "go\r", turn_done, "/expand 9\r", refused, "/expand two\r",
                       refused_word, "/exit\r")
    assert "1–3" in screen_of(app).text


async def test_ctrl_o_with_no_calls_says_so(tmp_path):
    server = FakeServer(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def pressed():
            await at_prompt(app)
            await asyncio.sleep(0.05)
            pipe.send_text(CTRL_O)
            await until(lambda: "No tool calls yet" in screen_of(app).text)

        await run_keys(app, pipe, pressed, "/exit\r")
    assert not server.posts("/tasks")


async def test_the_prompt_text_survives_ctrl_o(tmp_path):
    server = FakeServer(tmp_path)
    server.on_task = lambda sid, text: three_calls(sid)
    printed_over_the_prompt = []
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        real_commit = app.renderer._commit

        def commit(lines, kind):
            if kind == "expanded":
                # printed while the prompt is off the screen (run_in_terminal), never over it
                pt = app._prompt.app
                printed_over_the_prompt.append(pt.is_running and not pt._running_in_terminal)
            real_commit(lines, kind)
        app.renderer._commit = commit

        async def turn_done():
            await until(lambda: "Done." in screen_of(app).text)
            await at_prompt(app)
            await asyncio.sleep(0.05)
            pipe.send_text("half typed")
            await until(lambda: app._prompt.default_buffer.text == "half typed")
            pipe.send_text(CTRL_O)
            await until(lambda: "test_gamma_two" in screen_of(app).text)
            await asyncio.sleep(0.1)
            assert app.mode == "prompt" and app._prompt.app.is_running
            assert app._prompt.default_buffer.text == "half typed"

        await run_keys(app, pipe, "go\r", turn_done, "\x15/exit\r")
    assert server.posts("/tasks")[1:] == []                  # the half-typed line was not sent
    assert printed_over_the_prompt == [False]


async def test_ctrl_o_during_a_turn_prints_above_the_live_region(tmp_path):
    server = FakeServer(tmp_path)

    def running(sid, text):
        return [
            {"type": "session_status", "session_id": sid, "status": "queued"},
            {"type": "run_started", "session_id": sid, "task": "x"},
            {"type": "tool_call_start", "session_id": sid, "id": "c1", "tool": "shell",
             "args_raw": json.dumps({"command": "make delta"})},
            {"type": "tool_call_result", "session_id": sid, "id": "c1", "tool": "shell",
             "ok": True, "summary": "delta built\nwith two lines", "result": {}, "ms": 70},
            {"type": "tool_call_start", "session_id": sid, "id": "c2", "tool": "shell",
             "args_raw": json.dumps({"command": "make epsilon"})},
        ]
    server.on_task = running
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def during():
            await until(lambda: len(app.renderer.recent_calls()) == 2)
            await asyncio.sleep(0.05)
            pipe.send_text(CTRL_O)
            await until(lambda: "running" in screen_of(app).text)
            await asyncio.sleep(0.15)
            # the live region is still there, under what was printed, and the turn goes on
            assert app.mode == "turn" and app.renderer.working and app.renderer._live is not None
            lines = screen_of(app).lines
            assert any("Thinking" in ln for ln in lines[lines.index("  running"):])
            sid = server.sessions["p1"][0]["id"]
            server.push({"type": "tool_call_result", "session_id": sid, "id": "c2",
                         "tool": "shell", "ok": True, "summary": "eps", "result": {}},
                        {"type": "run_finished", "session_id": sid},
                        {"type": "session_status", "session_id": sid, "status": "done"})
            await at_prompt(app)
            await asyncio.sleep(0.05)
            assert app._prompt.default_buffer.text == ""    # ctrl+o is not typed ahead

        await run_keys(app, pipe, "go\r", during, "/exit\r")
    text = screen_of(app).text
    assert '"command": "make epsilon"' in text
