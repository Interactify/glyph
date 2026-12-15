"""The inline CLI's rendering core: server events in, terminal lines out.

Every TTY assertion is on the SCREEN (tests/backend/cli_screen.py replays the raw output the way a
terminal does), not on rich's recorded text — that keeps every Live frame, including the ones the
terminal erased, so "committed once" could not be asserted on it at all.
"""
from __future__ import annotations

import io
import json
from pathlib import Path

from rich.console import Console

from glyph.cli_session.render import FRAME_SECONDS, SPINNER, Renderer
from glyph.cli_session.theme import TOKYO_NIGHT, TOKYO_NIGHT_ANSI, default_themes_dir, load_theme
from tests.backend.cli_screen import Screen

FIXTURES = Path(__file__).parent / "fixtures" / "cli_themes"
TN = TOKYO_NIGHT  # role -> colour of the built-in fallback


class Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def tty(clock=None, theme=None, session_id=None, height=40):
    console = Console(file=io.StringIO(), record=True, width=120, height=height,
                      force_terminal=True, color_system="truecolor")
    r = Renderer(console, theme=theme or load_theme(themes_dir=FIXTURES / "absent"),
                 clock=clock or Clock(), session_id=session_id)
    return console, r


def plain(clock=None):
    console = Console(file=io.StringIO(), width=120, force_terminal=False)
    r = Renderer(console, theme=load_theme(themes_dir=FIXTURES / "absent"), clock=clock or Clock())
    return console, r


def screen(console) -> Screen:
    return Screen(console.file.getvalue())


def feed(r, *events):
    for e in events:
        r.handle(e)


def tool(id_, name, args, ok=True, summary="", **extra):
    return [
        {"type": "tool_call_start", "id": id_, "tool": name, "args_raw": json.dumps(args), **extra},
        {"type": "tool_call_result", "id": id_, "tool": name, "ok": ok, "summary": summary,
         "result": {}, **extra},
    ]


# ---- user echo + tool calls -------------------------------------------------
def test_user_echo_is_a_prompt_line():
    console, r = tty()
    r.user("undersøg hvordan render-noden encoder")
    s = screen(console)
    assert s.lines == ["› undersøg hvordan render-noden encoder"]
    assert s.fg("›") == TN["accent"]


def test_tool_call_is_one_line_then_its_result():
    console, r = tty()
    feed(r, *tool("t1", "shell", {"command": 'rg -n "handbrake" src/'}, summary="14 træf i 3 filer"),
         *tool("t2", "files", {"action": "read", "path": "/repo/src/acme-render.js"},
               summary="41 linjer"))
    r.close()
    s = screen(console)
    assert s.lines == [
        '● shell(rg -n "handbrake" src/)',
        "  ⎿  14 træf i 3 filer",
        "● files(read src/acme-render.js)",
        "  ⎿  41 linjer",
    ]
    assert s.fg('● shell') == TN["ok"]
    assert s.fg("shell(") == TN["tool"]
    assert s.fg("⎿  14") == TN["dim"]


def test_a_failed_tool_call_has_a_red_dot():
    console, r = tty()
    feed(r, *tool("t1", "shell", {"command": "npm test"}, ok=False, summary="exit 1"))
    r.close()
    s = screen(console)
    assert s.lines == ["● shell(npm test)", "  ⎿  exit 1"]
    assert s.fg("● shell") == TN["error"]


def test_args_are_shortened_to_one_line():
    console, r = tty()
    long_cmd = "cd /Users/x/repo && python - <<'EOF'\nimport sys\nprint(sys.argv)\nEOF\n" + "x" * 300
    feed(r, *tool("t1", "shell", {"command": long_cmd}, summary="ok"),
         *tool("t2", "srv__lookup", {"b": 2, "a": "b"}, summary="found"))
    r.close()
    lines = screen(console).lines
    assert lines[0].startswith("● shell(python - <<'EOF' import sys print(sys.argv) EOF xxx")
    assert lines[0].endswith("…)") and len(lines[0]) <= 120
    assert lines[1] == "  ⎿  ok"
    # an MCP tool reads by its method name; unknown args read as key=value
    assert lines[2] == "● lookup(b=2, a=b)"


def test_a_pending_tool_call_is_live_and_dim_until_its_result():
    clock = Clock()
    console, r = tty(clock)
    r.handle({"type": "tool_call_start", "id": "t1", "tool": "shell", "args_raw": '{"command": "make"}'})
    s = screen(console)
    assert s.lines == ["● shell(make)"]
    assert s.fg("● shell") == TN["dim"]
    r.handle({"type": "tool_call_result", "id": "t1", "tool": "shell", "ok": True,
              "summary": "built", "result": {}})
    r.close()
    s = screen(console)
    assert s.lines == ["● shell(make)", "  ⎿  built"]
    assert s.fg("● shell") == TN["ok"]
    # drawn twice in all: the pending frame and the commit — the live region never redrew the
    # pending line under its own committed copy, not even for one frame
    assert console.export_text().count("● shell(make)") == 2


def test_the_live_region_is_spaced_like_the_block_it_will_become():
    clock = Clock()
    console, r = tty(clock)
    r.user("hej")
    r.handle({"type": "run_started", "task": "hej"})
    feed(r, *tool("t1", "shell", {"command": "ls"}, summary="2 filer"))
    r.handle({"type": "tool_call_start", "id": "t2", "tool": "shell", "args_raw": '{"command": "pwd"}'})
    s = screen(console)
    assert s.lines == [
        "› hej",
        "",
        "● shell(ls)",
        "  ⎿  2 filer",
        "● shell(pwd)",                 # a pending call sits with the calls before it
        "",
        f"{SPINNER[0]} Thinking    (0:00 · esc to interrupt)",
    ]


def test_the_checklist_is_not_a_tool_line():
    console, r = tty()
    feed(r, *tool("t1", "checklist", {"steps": ["a"]}, summary="1 step"))
    r.close()
    assert screen(console).lines == []


# ---- streaming ----------------------------------------------------------------
def test_streaming_is_live_then_committed_exactly_once():
    clock = Clock()
    console, r = tty(clock)
    r.handle({"type": "run_started", "task": "hej"})
    clock.t = 1.0
    r.handle({"type": "assistant_token", "delta": "Hej "})
    r.handle({"type": "assistant_token", "delta": "**verden**"})   # same instant: throttled
    mid = screen(console)
    assert mid.lines[0] == "Hej"                # the live block shows what has arrived
    assert "Thinking" in mid.lines[-1]            # the working line sits under it
    r.handle({"type": "assistant_message_complete", "content": "Hej **verden**"})
    r.handle({"type": "run_finished"})
    s = screen(console)
    assert s.lines == ["Hej verden"]
    assert s.is_bold("verden")
    # the throttled frame never drew the full text: the only copy anywhere is the commit
    assert console.export_text().count("Hej verden") == 1


def test_streaming_redraws_at_most_thirty_times_a_second():
    clock = Clock()
    console, r = tty(clock)
    r.handle({"type": "run_started", "task": "t"})
    clock.t = 1.0
    for i in range(50):
        r.handle({"type": "assistant_token", "delta": f"x{i} "})
    text = console.export_text()
    assert text.count("x0") == 1          # the first token drew one frame
    assert "x49" not in text              # the next 49 at the same instant drew none
    clock.t = 1.0 + 1 / 30
    r.tick()
    assert "x49" in screen(console).text


def test_a_long_stream_shows_its_tail_while_live_and_all_of_it_once_committed():
    clock = Clock()
    console, r = tty(clock, height=20)
    body = "\n\n".join(f"line {i}" for i in range(60))
    clock.t = 1.0
    r.handle({"type": "assistant_token", "delta": body})
    live = screen(console)
    assert "line 59" in live.text and "line 0" not in live.lines
    assert len(live.lines) < 20
    r.handle({"type": "assistant_message_complete", "content": body})
    r.close()
    lines = [ln for ln in screen(console).lines if ln]
    assert lines == [f"line {i}" for i in range(60)]


def test_markdown_headings_are_left_aligned_in_the_theme_colour():
    console, r = tty()
    r.handle({"type": "assistant_message_complete",
              "content": "# Sådan fungerer det i dag\n\nHele kæden kører i `aerender`."})
    r.close()
    s = screen(console)
    assert s.lines[0] == "Sådan fungerer det i dag"
    assert s.fg("Sådan") == TN["agent"]
    assert s.fg("aerender") == TN["warn"]


def test_narration_before_a_tool_call_is_committed_and_a_text_tool_call_is_not():
    clock = Clock()
    console, r = tty(clock)
    r.handle({"type": "assistant_token", "delta": "Jeg kigger i src først."})
    feed(r, *tool("t1", "shell", {"command": "ls src"}, summary="3 filer"))
    r.handle({"type": "assistant_token", "delta": '{"name": "shell", "arguments": {"command": "ls"}}'})
    feed(r, *tool("t2", "shell", {"command": "ls"}, summary="2 filer"))
    r.close()
    assert screen(console).lines == [
        "Jeg kigger i src først.",
        "",
        "● shell(ls src)",
        "  ⎿  3 filer",
        "● shell(ls)",
        "  ⎿  2 filer",
    ]


def test_an_internal_message_is_never_shown():
    console, r = tty()
    r.handle({"type": "assistant_token", "delta": "STUCK"})
    r.handle({"type": "assistant_message_complete", "content": "STUCK", "internal": True})
    r.handle({"type": "run_finished"})
    assert screen(console).lines == []


# ---- sub-agents -------------------------------------------------------------
def test_two_concurrent_sub_agents_are_one_spinner_line_each():
    clock = Clock()
    console, r = tty(clock)
    feed(r,
         {"type": "run_started", "task": "t"},
         {"type": "delegation_started", "id": "d1", "role": "research",
          "task": "socket-relay: hvem lytter på 'error'?", "parent_delegation_id": None},
         {"type": "delegation_started", "id": "d2", "role": "review",
          "task": "website: kalder den API'et?", "parent_delegation_id": None},
         # a sub-agent's own steps count on its line — they are never lines of their own
         *tool("s1", "shell", {"command": "rg error"}, summary="x", delegation_id="d1"),
         *tool("s2", "files", {"action": "read", "path": "a.js"}, summary="y", delegation_id="d1"),
         {"type": "assistant_token", "delta": "sub-agent thinks", "delegation_id": "d1"},
         {"type": "notice", "message": "sub-agent notice", "delegation_id": "d1"})
    clock.t = 41.0
    r.tick()
    f = SPINNER[int(41.0 / FRAME_SECONDS) % len(SPINNER)]
    s = screen(console)
    assert s.lines == [
        "◆ 2 sub-agents running in parallel",
        f"  {f}  research   socket-relay: hvem lytter på 'error'?   2 calls · 0:41",
        f"  {f}  review     website: kalder den API'et?   0 calls · 0:41",
        "",
        f"{f} Thinking..  (0:41 · esc to interrupt)",
    ]
    assert s.fg("◆") == TN["agent"]
    assert s.fg("2 calls") == TN["dim"]

    clock.t = 45.0
    r.handle({"type": "delegation_complete", "id": "d2", "ok": True, "status": "done",
              "result": "kun /api/contact\nmore detail"})
    clock.t = 50.0
    r.handle({"type": "delegation_complete", "id": "d1", "ok": True, "status": "done", "result": ""})
    r.handle({"type": "run_finished"})
    s = screen(console)
    assert s.lines == [
        "◆ 2 sub-agents",
        "  ✓  research   socket-relay: hvem lytter på 'error'?   2 calls · 0:50",
        "  ✓  review     website: kalder den API'et?   kun /api/contact · 0:45",
    ]
    assert s.fg("✓  research") == TN["ok"]


def test_a_sub_agent_that_finished_but_has_not_landed_waits_to_land_then_settles():
    # parallel C3: a plan leaf on its own branch finishes, then waits its turn to land. It is not
    # running any more — a spinner would lie — and not done either: the web says "waiting to land".
    clock = Clock()
    console, r = tty(clock)
    feed(r,
         {"type": "run_started", "task": "t"},
         {"type": "delegation_started", "id": "d1", "role": "build", "task": "the login page"},
         {"type": "delegation_started", "id": "d2", "role": "build", "task": "the signup page"})
    clock.t = 30.0
    r.handle({"type": "delegation_landing", "id": "d1", "result": "login page built"})
    clock.t = 41.0
    r.tick()
    f = SPINNER[int(41.0 / FRAME_SECONDS) % len(SPINNER)]
    s = screen(console)
    assert s.lines[:3] == [
        "◆ 2 sub-agents",
        "  ▪  build      the login page   waiting to land",
        f"  {f}  build      the signup page   0 calls · 0:41",
    ]
    assert s.fg("▪") == TN["tool"]
    # the frame moves on; the landing line does not spin with it
    clock.t = 41.0 + FRAME_SECONDS
    r.tick()
    assert "  ▪  build      the login page   waiting to land" in screen(console).lines

    # delegation_complete settles it, with what it reported
    clock.t = 50.0
    feed(r,
         {"type": "delegation_complete", "id": "d1", "ok": True, "status": "done", "result": ""},
         {"type": "delegation_complete", "id": "d2", "ok": True, "status": "done", "result": "ok"},
         {"type": "run_finished"})
    s = screen(console)
    assert s.lines == [
        "◆ 2 sub-agents",
        "  ✓  build      the login page   login page built · 0:50",
        "  ✓  build      the signup page   ok · 0:50",
    ]


def test_plain_mode_says_a_sub_agent_waits_to_land():
    console, r = plain()
    feed(r,
         {"type": "delegation_started", "id": "d1", "role": "build", "task": "the login page"},
         {"type": "delegation_landing", "id": "d1", "result": "built"},
         {"type": "delegation_complete", "id": "d1", "ok": True, "status": "done", "result": ""})
    out = console.file.getvalue().splitlines()
    assert out == [
        "  ◆  build      the login page",
        "  ▪  build      the login page   waiting to land",
        "  ✓  build      the login page   built · 0:00",
    ]


def test_a_failed_and_a_stopped_sub_agent_say_so():
    clock = Clock()
    console, r = tty(clock)
    feed(r,
         {"type": "delegation_started", "id": "d1", "role": "", "employee": "", "task": "bygger"},
         {"type": "delegation_complete", "id": "d1", "ok": False, "status": "error", "result": "boom"},
         {"type": "delegation_started", "id": "d2", "task": "venter"},
         {"type": "delegation_complete", "id": "d2", "ok": False, "status": "stopped", "result": ""})
    r.close()
    s = screen(console)
    assert s.lines == [
        "  ✗  agent      bygger   boom · 0:00",
        "  ■  agent      venter   stopped · 0:00",
    ]
    assert s.fg("✗") == TN["error"]
    assert s.fg("■") == TN["warn"]


# ---- notices, behaviours, the end of a run ----------------------------------
def test_a_notice_is_dim_and_a_behaviour_is_hidden():
    console, r = tty()
    feed(r, {"type": "behaviour_spoke", "name": "orientation", "tokens": 120},
         {"type": "notice", "message": "vision slået fra: lille kontekst"})
    r.close()
    s = screen(console)
    assert s.lines == ["vision slået fra: lille kontekst"]
    assert s.fg("vision") == TN["dim"]


def test_run_finished_ends_the_working_line():
    clock = Clock()
    console, r = tty(clock)
    r.handle({"type": "run_started", "task": "t"})
    clock.t = 72.0
    r.tick()
    assert screen(console).lines[-1].endswith("Thinking    (1:12 · esc to interrupt)")
    r.handle({"type": "run_finished"})
    assert screen(console).lines == []
    assert not r.working


def test_a_sub_agents_run_finished_does_not_end_the_working_line():
    clock = Clock()
    console, r = tty(clock)
    feed(r, {"type": "run_started", "task": "t"},
         {"type": "run_finished", "delegation_id": "d1"})
    assert r.working
    assert "Thinking" in screen(console).text


def test_run_error_is_red_and_ends_the_run():
    clock = Clock()
    console, r = tty(clock)
    feed(r, {"type": "run_started", "task": "t"},
         {"type": "run_error", "message": "model server unreachable"})
    s = screen(console)
    assert s.lines == ["✗ model server unreachable"]
    assert s.fg("model server") == TN["error"]
    assert not r.working


def test_events_of_another_session_are_ignored():
    console, r = tty(session_id="s1")
    feed(r, {"type": "notice", "message": "other", "session_id": "s2"},
         {"type": "notice", "message": "mine", "session_id": "s1"},
         {"type": "notice", "message": "unscoped"})
    r.close()
    assert screen(console).lines == ["mine", "unscoped"]


# ---- plain mode (not a terminal) --------------------------------------------
def test_plain_mode_prints_lines_without_ansi_or_live():
    clock = Clock()
    console, r = plain(clock)
    r.user("undersøg render-noden")
    feed(r,
         {"type": "run_started", "task": "t"},
         *tool("t1", "shell", {"command": 'rg -n "handbrake" src/'}, summary="14 træf i 3 filer"),
         *tool("t2", "shell", {"command": "npm test"}, ok=False, summary="exit 1"),
         {"type": "delegation_started", "id": "d1", "role": "research", "task": "hvem lytter?"},
         *tool("s1", "shell", {"command": "rg"}, summary="x", delegation_id="d1"))
    clock.t = 19.0
    feed(r,
         {"type": "delegation_complete", "id": "d1", "ok": True, "status": "done", "result": "relayet"},
         {"type": "assistant_token", "delta": "## Sådan"},
         {"type": "assistant_message_complete", "content": "## Sådan\n\nHele **kæden**."},
         {"type": "notice", "message": "bemærk"},
         {"type": "behaviour_spoke", "name": "x", "tokens": 1},
         {"type": "run_error", "message": "boom"})
    r.tick()
    r.close()
    out = console.file.getvalue()
    assert "\x1b" not in out
    assert out.splitlines() == [
        "› undersøg render-noden",
        "",
        '● shell(rg -n "handbrake" src/)',
        "  ⎿  14 træf i 3 filer",
        "✗ shell(npm test)",
        "  ⎿  exit 1",
        "",
        "  ◆  research   hvem lytter?",
        "  ✓  research   hvem lytter?   relayet · 0:19",
        "",
        "## Sådan",
        "",
        "Hele **kæden**.",
        "",
        "bemærk",
        "",
        "✗ boom",
    ]


# ---- themes ---------------------------------------------------------------
def test_the_fallback_theme_is_tokyo_night():
    t = load_theme("does-not-exist", themes_dir=FIXTURES / "absent")
    assert t.id == "tokyo-night"
    assert t.colors["ok"] == "#9ece6a" and t.colors["accent"] == "#7aa2f7"
    assert t.colors["agent"] == "#bb9af7" and t.colors["dim"] == "#8188b1"
    assert t.colors["error"] == "#dba1c3"          # --danger, lifted for contrast
    assert t.ansi["red"] == "#f7768e"              # the raw palette, for code only


def test_the_fallback_table_is_the_web_themes_tokens():
    """The built-in Tokyo Night must be what the web's theme file says (a copy of
    frontend/src/themes/tokyo-night.json from feat/redesign) — and, once that file is in this
    checkout, the file itself."""
    files = [FIXTURES / "tokyo-night.json", default_themes_dir() / "tokyo-night.json"]
    for f in [f for f in files if f.exists()]:
        t = load_theme("tokyo-night", themes_dir=f.parent)
        assert t.colors == TOKYO_NIGHT, f
        assert t.ansi == TOKYO_NIGHT_ANSI, f


def test_semantic_colours_come_from_tokens_and_the_ansi_block_only_colours_code():
    t = load_theme("test-contrast", themes_dir=FIXTURES)
    assert (t.id, t.name, t.dark) == ("test-contrast", "Test Contrast", False)
    assert t.colors["ok"] == "#00aa00"        # tokens win
    assert t.colors["tool"] == "#008888"      # accent-2
    assert t.colors["error"] == "#cc0000"     # --danger, never the ansi red (#cd0000)
    # no --purple token: the built-in value, NOT the theme's ansi magenta — the ansi block is the
    # raw palette, and the web lifted its semantic tokens away from it for contrast
    assert t.colors["agent"] == TN["agent"]
    console, r = tty(theme=t)
    feed(r, *tool("t1", "shell", {"command": "ls"}, summary="ok"))
    r.close()
    assert screen(console).fg("● shell") == "#00aa00"
    # code blocks are coloured from the ansi block
    from pygments.token import Keyword, String
    syntax = t.syntax_theme
    assert syntax.get_style_for_token(Keyword).color.triplet.hex == "#cd00cd"
    assert syntax.get_style_for_token(String).color.triplet.hex == "#00cd00"


def test_token_keys_without_dashes_and_a_broken_file(tmp_path):
    (tmp_path / "bare.json").write_text(json.dumps(
        {"id": "bare", "name": "Bare", "dark": True, "tokens": {"success": "#123456", "danger": "nope"}}))
    (tmp_path / "broken.json").write_text("{not json")
    t = load_theme("bare", themes_dir=tmp_path)
    assert t.colors["ok"] == "#123456"
    assert t.colors["error"] == TN["error"]   # an invalid colour is never used
    assert load_theme("broken", themes_dir=tmp_path).id == "tokyo-night"


def test_a_second_opinions_note_is_printed_and_other_sub_agents_notices_are_not():
    """The second opinion's text and its citation warning reach the terminal as its own note,
    stamped with its row (engine `_second_opinion`). Every other sub-agent's notice stays in its
    thread, as before."""
    review = ("Second opinion (same model, fresh context):\n\nAll five claims hold.\n\n"
              "The review's 2 file references could not be checked against the code.")
    console, r = tty()
    feed(r,
         {"type": "run_started", "task": "t"},
         {"type": "delegation_started", "id": "d2", "playbook": "research", "task": "look",
          "parent_delegation_id": None},
         {"type": "notice", "message": "a research sub-agent's notice", "delegation_id": "d2"},
         {"type": "delegation_complete", "id": "d2", "ok": True, "status": "done", "result": ""},
         {"type": "delegation_started", "id": "second-opinion-1", "playbook": "second-opinion",
          "task": "Second opinion (same model, fresh context)", "parent_delegation_id": None},
         {"type": "delegation_complete", "id": "second-opinion-1", "ok": True, "status": "done",
          "result": review},
         # after its row closed — the engine says it last
         {"type": "notice", "message": review, "delegation_id": "second-opinion-1"},
         {"type": "run_finished"})
    r.close()
    out = console.export_text()
    assert "All five claims hold." in out
    assert "The review's 2 file references could not be checked against the code." in out
    assert "a research sub-agent's notice" not in out
    assert "VERDICT" not in out
