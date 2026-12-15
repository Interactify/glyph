"""The inline CLI's header, working line and status line (spec §4, the approved CLI artboard).

As in test_cli_render.py, every TTY assertion is on the SCREEN (tests/backend/cli_screen.py), not
on rich's recorded text, which keeps frames the terminal erased.
"""
from __future__ import annotations

import io
from pathlib import Path

from rich.console import Console

from glyph.cli_session.header import (WORDMARK, HeaderInfo, header_info, meter, plan_progress,
                                      short_count)
from glyph.cli_session.render import SPINNER, Renderer
from glyph.cli_session.theme import TOKYO_NIGHT, load_theme
from tests.backend.cli_screen import Screen

FIXTURES = Path(__file__).parent / "fixtures" / "cli_themes"
TN = TOKYO_NIGHT


class Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def tty(clock=None, width=120):
    console = Console(file=io.StringIO(), record=True, width=width, height=40,
                      force_terminal=True, color_system="truecolor")
    r = Renderer(console, theme=load_theme(themes_dir=FIXTURES / "absent"), clock=clock or Clock())
    return console, r


def plain():
    console = Console(file=io.StringIO(), width=120, force_terminal=False)
    return console, Renderer(console, theme=load_theme(themes_dir=FIXTURES / "absent"), clock=Clock())


def screen(console) -> Screen:
    return Screen(console.file.getvalue())


# What GET /api/settings returns (the fields the header reads), as on the artboard.
SETTINGS = {
    "model": "GLM-5.3",
    "model_servers": [
        {"id": "sparks", "name": "sparks", "base_url": "http://sparks:8000/v1", "parallel": 4,
         "api_key": "", "api_key_set": False},
        {"id": "mac", "name": "mac", "base_url": "http://mac:1234/v1", "parallel": 1,
         "api_key": "", "api_key_set": False},
    ],
    "execution_model": "",
    "verification_model": "mac::qwen-27b",
    "single_model": False,
}
PROJECT = {"id": "p1", "name": "Acme", "role": ""}
PARTS = [{"id": f"x{i}", "name": f"repo{i}", "root_dir": f"/r/{i}"} for i in range(4)]


def artboard_info() -> HeaderInfo:
    return header_info(SETTINGS, PROJECT, PARTS)


# ---- the data -----------------------------------------------------------------
def test_header_info_reads_settings_project_and_parts():
    info = artboard_info()
    assert (info.project, info.repos) == ("Acme", 4)
    assert [(r.label, r.server, r.model, r.parallel, r.meter) for r in info.rows] == [
        ("model", "sparks", "GLM-5.3", 4, True),       # unqualified → the primary
        ("verify", "mac", "qwen-27b", 1, False),       # qualified → that server
    ]
    assert info.agent_server == "sparks"               # sub-agents run on the main model's server


def test_an_execution_model_on_another_server_gets_its_own_row_and_the_agents_meter():
    info = header_info({**SETTINGS, "execution_model": "mac::qwen-27b", "verification_model": ""},
                       PROJECT, [])
    assert [(r.label, r.server, r.model, r.meter) for r in info.rows] == [
        ("model", "sparks", "GLM-5.3", True),
        ("agents", "mac", "qwen-27b", True),
        ("verify", "sparks", "GLM-5.3", False),        # "" = the main model verifies
    ]
    assert info.agent_server == "mac"
    assert info.repos == 0


def test_single_model_mode_runs_every_role_on_the_main_model_unless_it_names_another_server():
    s = {**SETTINGS, "single_model": True, "execution_model": "other-model",
         "verification_model": "mac::qwen-27b"}
    info = header_info(s, PROJECT, [])
    assert [(r.label, r.server, r.model) for r in info.rows] == [
        ("model", "sparks", "GLM-5.3"),
        ("verify", "mac", "qwen-27b"),
    ]


def test_a_model_path_shows_its_last_segment_and_an_unknown_server_falls_back_to_the_primary():
    s = {**SETTINGS, "model": "Qwen/Qwen3.6-27B-AWQ", "verification_model": "gone::judge"}
    info = header_info(s, None, None)
    assert [(r.server, r.model) for r in info.rows] == [("sparks", "Qwen3.6-27B-AWQ"),
                                                         ("sparks", "judge")]
    assert info.project == ""


def test_no_model_servers_is_one_primary_server():
    info = header_info({"model": "qwen3.8"}, PROJECT, [])
    assert [(r.server, r.model, r.parallel) for r in info.rows] == [("Primary", "qwen3.8", 1),
                                                                    ("Primary", "qwen3.8", 1)]


def test_meter_and_short_count():
    assert meter(2, 4) == "▮▮▯▯"
    assert meter(0, 1) == "▯"
    assert meter(9, 4) == "▮▮▮▮"                        # never more cells than slots
    assert meter(8, 16) == "▮▮▮▮▯▯▯▯"                   # more than 8 slots are drawn as 8 cells
    assert [short_count(n) for n in (0, 999, 1000, 1234, 12_345, 184_000, 850_000, 999_999,
                                     1_250_000)] == \
        ["0", "999", "1k", "1.2k", "12k", "184k", "850k", "1M", "1.2M"]


def test_plan_progress_counts_tasks_not_milestones():
    nodes = [
        {"id": "m", "status": "todo", "children": ["a", "b"], "parent": None},
        {"id": "a", "status": "done", "children": [], "parent": "m"},
        {"id": "b", "status": "todo", "children": [], "parent": "m"},
        {"id": "c", "status": "done", "children": [], "parent": None},
    ]
    assert plan_progress(nodes) == (2, 3)
    assert plan_progress([]) == (0, 0)


# ---- the header on screen ------------------------------------------------------
HEADER_LINES = [
    "                       ┌────────────────────────────────────┐",
    "█▀▀ █   █ █ █▀█ █ █    │ project  Acme · 4 repos            │",
    "█ █ █   ▀▄▀ █▀▀ █▀█    │ model    sparks · GLM-5.3 ▮▮▯▯ 2/4 │",
    "▀▀▀ ▀▀▀  ▀  ▀   ▀ ▀    │ verify   mac · qwen-27b            │",
    "                       └────────────────────────────────────┘",
]


def test_the_header_is_the_wordmark_beside_the_info_box():
    clock = Clock()
    console, r = tty(clock)
    r.show_header(artboard_info())
    r.handle({"type": "delegation_started", "id": "d1", "role": "research", "task": "a"})
    r.handle({"type": "delegation_started", "id": "d2", "role": "review", "task": "b"})
    s = screen(console)
    assert s.lines[:5] == HEADER_LINES
    assert s.fg("█▀▀ █") == TN["accent"]
    assert s.fg("project") == TN["dim"]
    assert s.fg("Acme") == TN["text"] or s.fg("Acme") is None
    assert s.fg("▮▮▯▯") == TN["accent"]
    assert s.fg("2/4") == TN["dim"]
    assert s.fg("┌") == TN["border"]


def test_the_wordmark_cycles_its_colour_in_steps_only_while_it_is_live():
    clock = Clock()
    console, r = tty(clock)
    r.show_header(artboard_info())
    seen = []
    for t in (0.0, 1.0, 1.4, 2.7, 4.0):
        clock.t = t
        r.tick()
        seen.append(screen(console).fg("█▀▀ █"))
    assert seen == [TN["accent"], TN["accent"], TN["agent"], TN["tool"], TN["accent"]]
    # The first line that goes to scrollback takes the header with it, static, in the accent colour.
    clock.t = 1.5
    r.user("hej")
    clock.t = 2.8
    r.tick()
    s = screen(console)
    assert s.lines == [*HEADER_LINES_IDLE, "", "› hej"]
    assert s.fg("█▀▀ █") == TN["accent"]
    frames = console.export_text(clear=False).count("█▀▀ █   █ █ █▀█ █ █")
    clock.t = 5.4
    r.tick()
    assert console.export_text(clear=False).count("█▀▀ █   █ █ █▀█ █ █") == frames  # not redrawn


HEADER_LINES_IDLE = [ln.replace("2/4", "0/4").replace("▮▮▯▯", "▯▯▯▯") for ln in HEADER_LINES]


def test_the_header_fills_in_when_the_server_answers():
    console, r = tty()
    r.show_header(HeaderInfo())                   # first paint, before the settings have arrived
    s = screen(console)
    assert any(ln.startswith("█▀▀") for ln in s.lines)
    assert "│ project  …" in s.text
    r.update_header(artboard_info())
    r.close()
    assert screen(console).lines == HEADER_LINES_IDLE


def test_a_narrow_terminal_shows_the_box_without_the_wordmark():
    console, r = tty(width=50)
    r.show_header(artboard_info())
    r.close()
    lines = screen(console).lines
    assert not any("█" in ln for ln in lines)
    assert lines[1] == "│ project  Acme · 4 repos            │"


def test_the_header_in_plain_mode_is_its_rows_without_art_or_colour():
    console, r = plain()
    r.show_header(artboard_info())
    r.user("hej")
    out = console.file.getvalue()
    assert "\x1b" not in out
    assert out.splitlines() == [
        "project  Acme · 4 repos",
        "model    sparks · GLM-5.3 0/4",
        "verify   mac · qwen-27b",
        "",
        "› hej",
    ]


# ---- the working line --------------------------------------------------------
def test_the_working_line_counts_the_runs_tokens():
    clock = Clock()
    console, r = tty(clock)
    r.handle({"type": "run_started", "task": "t"})
    assert screen(console).lines[-1] == f"{SPINNER[0]} Thinking    (0:00 · esc to interrupt)"
    r.handle({"type": "token_usage", "prompt": 120_000, "completion": 4_000})
    # a sub-agent's model calls are this turn's work too, tagged or not
    r.handle({"type": "token_usage", "prompt": 58_000, "completion": 2_000, "delegation_id": "d1"})
    clock.t = 252.0
    r.tick()
    line = screen(console).lines[-1]
    assert line.endswith("(4:12 · 184k tokens · esc to interrupt)")
    assert line.startswith(SPINNER[int(252.0 / (0.8 / len(SPINNER))) % len(SPINNER)] + " Thinking")
    r.handle({"type": "run_finished"})
    r.handle({"type": "run_started", "task": "next"})          # a new run starts counting at 0
    assert screen(console).lines[-1].endswith("(0:00 · esc to interrupt)")


def test_tokens_outside_a_run_are_not_counted():
    clock = Clock()
    console, r = tty(clock)
    r.handle({"type": "token_usage", "prompt": 9_000, "completion": 0})
    r.handle({"type": "run_started", "task": "t"})
    assert "tokens" not in screen(console).lines[-1]


# ---- the status line ----------------------------------------------------------
def test_the_status_line_says_what_the_session_holds():
    clock = Clock()
    console, r = tty(clock)
    r.show_header(artboard_info())
    r.handle({"type": "context_usage", "used": 184_000, "limit": 850_000})
    r.set_plan(3, 8)
    r.handle({"type": "delegation_started", "id": "d1", "role": "research", "task": "a"})
    r.handle({"type": "delegation_started", "id": "d2", "role": "review", "task": "b"})
    line = r.status_line()
    assert line.plain == "? shortcuts · ctx 184k/850k · slots ▮▮▯▯ · plan 3/8 · tokyo night"
    colours = {span_text(line, sp): str(sp.style.color.triplet.hex) if sp.style.color else None
               for sp in line.spans}
    assert colours["184k/850k"] == TN["muted"]
    assert colours["▮▮▯▯"] == TN["accent"]
    assert colours["3/8"] == TN["ok"]
    assert line.style.color.triplet.hex == TN["dim"]      # everything else is dim


def span_text(text, span) -> str:
    return text.plain[span.start:span.end]


def test_the_status_line_leaves_out_what_it_does_not_know():
    console, r = tty()
    assert r.status_line().plain == "? shortcuts · tokyo night"
    r.handle({"type": "context_usage", "used": 900, "limit": 0})
    assert r.status_line().plain == "? shortcuts · ctx 900 · tokyo night"


def test_a_sub_agents_context_never_reads_as_the_sessions():
    console, r = tty()
    r.handle({"type": "context_usage", "used": 50_000, "limit": 850_000})
    # tagged: another window
    r.handle({"type": "context_usage", "used": 7_000, "limit": 32_000, "delegation_id": "d9"})
    # untagged while a sub-agent runs: the main run is waiting on it, so it is the sub-agent's
    r.handle({"type": "delegation_started", "id": "d1", "role": "research", "task": "a"})
    r.handle({"type": "context_usage", "used": 9_000, "limit": 32_000})
    r.handle({"type": "delegation_complete", "id": "d1", "ok": True, "status": "done", "result": ""})
    assert "ctx 50k/850k" in r.status_line().plain
    r.handle({"type": "context_usage", "used": 61_000, "limit": 850_000})
    assert "ctx 61k/850k" in r.status_line().plain


def test_the_status_line_as_prompt_toolbar_text():
    console, r = tty()
    r.handle({"type": "context_usage", "used": 184_000, "limit": 850_000})
    ansi = r.status_ansi()
    assert "\x1b[" in ansi and "184k/850k" in ansi and "\n" not in ansi
    pc, pr = plain()
    pr.handle({"type": "context_usage", "used": 184_000, "limit": 850_000})
    assert pr.status_ansi() == "? shortcuts · ctx 184k/850k · tokyo night"


def test_wordmark_is_the_artboards():
    assert WORDMARK == ("█▀▀ █   █ █ █▀█ █ █", "█ █ █   ▀▄▀ █▀▀ █▀█", "▀▀▀ ▀▀▀  ▀  ▀   ▀ ▀")


def test_one_call_is_singular():
    clock = Clock()
    console, r = tty(clock)
    r.handle({"type": "delegation_started", "id": "d1", "role": "research", "task": "a"})
    r.handle({"type": "tool_call_start", "id": "s1", "tool": "shell", "args_raw": "{}",
              "delegation_id": "d1"})
    clock.t = 0.5
    r.tick()
    assert screen(console).lines[-1].endswith("   1 call · 0:00")


def test_a_header_alone_is_redrawn_only_when_its_colour_steps():
    clock = Clock()
    console, r = tty(clock)
    r.show_header(artboard_info())
    size = len(console.file.getvalue())
    for t in (0.1, 0.5, 1.0, 1.3):                  # the same colour step: nothing to draw
        clock.t = t
        r.tick()
    assert len(console.file.getvalue()) == size
    clock.t = 1.4
    r.tick()
    assert len(console.file.getvalue()) > size


def test_running_sub_agents_fill_the_meter_of_the_server_they_run_on():
    console, r = tty()
    s = {**SETTINGS, "model_servers": [{**SETTINGS["model_servers"][0]},
                                       {**SETTINGS["model_servers"][1], "parallel": 2}],
         "execution_model": "mac::qwen-27b"}
    r.show_header(header_info(s, PROJECT, PARTS))
    r.handle({"type": "delegation_started", "id": "d1", "role": "research", "task": "a"})
    text = screen(console).text
    assert "│ model    sparks · GLM-5.3 ▯▯▯▯ 0/4 │" in text
    assert "│ agents   mac · qwen-27b ▮▯ 1/2" in text
    assert "slots ▮▯ ·" in r.status_line().plain


def test_the_header_paints_without_the_server_or_asyncio():
    """First paint must not wait on heavy imports: the render path loads no server, no agent, and
    not model_servers (asyncio) — that comes with the settings, after the header is up."""
    import os
    import subprocess
    import sys
    backend = str(Path(__file__).resolve().parents[2] / "backend")
    code = ("import io, sys\n"
            "from rich.console import Console\n"
            "from glyph.cli_session.render import Renderer\n"
            "from glyph.cli_session.header import HeaderInfo\n"
            "r = Renderer(Console(file=io.StringIO(), force_terminal=True, width=100))\n"
            "r.show_header(HeaderInfo())\n"
            "bad = [m for m in sys.modules if m.startswith(('glyph.server', 'glyph.agent',"
            " 'glyph.model_servers', 'asyncio'))]\n"
            "print(bad)\n")
    env = {**os.environ, "PYTHONPATH": backend}
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env,
                         timeout=60)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "[]"
