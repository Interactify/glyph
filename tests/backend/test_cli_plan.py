"""`/plan`: the task tree in the inline CLI, and blocked tasks answered inline (plan CLI B2, Task 2).

The fake gateway of test_cli_session.py serves a real-shaped blueprint (server.py get_blueprint) and
answers the plan routes the way the server does: the review gate (engine.request_plan_run), a split
(engine.decompose_node), a reset and a blocked card's decision (server._apply_task_decision). What
the person sees is asserted on the replayed screen.
"""
from __future__ import annotations

import asyncio
import io

import pytest
from prompt_toolkit.input import create_pipe_input
from rich.console import Console

from glyph.cli_session import app as session_app
from glyph.cli_session import plan, prompts
from glyph.cli_session.app import COMMANDS, slash_completions
from glyph.cli_session.render import Renderer, plan_lines
from glyph.cli_session.theme import load_theme
from tests.backend.cli_screen import Screen
from tests.backend.test_cli_parity import CLI_COVERED, UI_ONLY
from tests.backend.test_cli_session import (FIXTURES, FakeServer, at_prompt, blueprint_node,
                                            finished_turn, make_app, run_keys, screen_of,
                                            tty_console, until)

SID = "c" * 32
THEME = load_theme(themes_dir=FIXTURES / "absent")
C = THEME.colors
DOWN = "\x1b[B"


@pytest.fixture(autouse=True)
def _fast_poll(monkeypatch):
    monkeypatch.setattr(session_app, "POLL_SECONDS", 0.05)


def tree() -> dict:
    """Two milestones and a task, served in the order list_nodes reads them (by file), which is
    not the order of the tree: the listing is depth first, as the web's flattenTree walks it."""
    n = blueprint_node
    return {"plan": {}, "nodes": [
        n("01-core", "Core", "done", children=["01-parse", "01-emit"]),
        n("02-ui", "Interface", "in_progress", children=["02-layout", "02-keys", "02-theme"]),
        n("03-ship", "Ship it", "todo"),
        n("01-parse", "Parse the input", "done", "01-core"),
        n("01-emit", "Emit the output", "done", "01-core"),
        n("02-layout", "Lay out the screen", "in_progress", "02-ui"),
        n("02-keys", "Read the keys", "blocked", "02-ui"),
        n("02-theme", "Theme it", "todo", "02-ui"),
    ]}


LISTED = ["Core", "Parse the input", "Emit the output", "Interface", "Lay out the screen",
          "Read the keys", "Theme it", "Ship it"]


def plan_server(tmp_path, *, status="idle", bp=None) -> FakeServer:
    server = FakeServer(tmp_path)
    server.sessions["p1"] = [{"id": SID, "project_id": "p1", "title": "Build it",
                              "status": status}]
    server.blueprints[SID] = bp if bp is not None else tree()
    return server


def resumed(server, tmp_path, pipe, **kw):
    return make_app(server, tmp_path, pt_input=pipe,
                    options=session_app.Options(resume=SID), **kw)


def card(bid="bk1", task_id="02-keys", title="Read the keys",
         feedback="check `pytest -q tests/keys` failed: 2 failed, 9 passed") -> dict:
    return {"type": "blocked_task", "id": bid, "task_id": task_id, "title": title,
            "feedback": feedback, "session_id": SID}


def run_with(*events) -> list[dict]:
    """A plan run that raises what it is given, then goes on and ends — a blocked task is not
    awaited (the run records the block and carries on)."""
    return [
        {"type": "session_status", "session_id": SID, "status": "queued"},
        {"type": "session_status", "session_id": SID, "status": "running"},
        {"type": "run_started", "session_id": SID, "task": "Execute the plan."},
        *events,
    ]


def run_end() -> list[dict]:
    return [{"type": "run_finished", "session_id": SID},
            {"type": "session_status", "session_id": SID, "status": "done"}]


# ---- the listing ------------------------------------------------------------------------------
def test_rows_are_depth_first_with_the_webs_statuses():
    rows = plan.rows(tree()["nodes"])
    assert [n["title"] for n, _, _ in rows] == LISTED
    assert [d for _, d, _ in rows] == [0, 1, 1, 0, 1, 1, 1, 0]
    assert [s for _, _, s in rows] == ["done", "done", "done", "in_progress", "in_progress",
                                       "blocked", "todo", "todo"]


def test_orphans_come_last_at_the_top_level():
    """flattenTree (blueprintTree.ts): a node whose parent is missing is appended at depth 0."""
    n = blueprint_node
    rows = plan.rows([n("a", "A", "todo"), n("x", "Stray", "todo", "gone")])
    assert [(r[0]["title"], r[1]) for r in rows] == [("A", 0), ("Stray", 0)]


def test_a_container_never_reads_done_while_a_task_under_it_is_not():
    n = blueprint_node
    nodes = [n("m", "Milestone", "done", children=["a", "b"]),
             n("a", "A", "done", "m"), n("b", "B", "todo", "m")]
    assert [s for _, _, s in plan.rows(nodes)] == ["todo", "done", "todo"]


def show(nodes, *, console=None) -> Screen:
    console = console or tty_console()
    r = Renderer(console, theme=THEME, session_id=SID)
    r.say(plan_lines(plan.rows(nodes), *plan.progress(nodes), THEME), "info")
    return Screen(console.file.getvalue())


def test_the_listing_counts_tasks_the_way_the_web_does():
    """planProgress.ts: done / total over the LEAVES. Counting every node would read 3/8."""
    screen = show(tree()["nodes"])
    lines = screen.lines
    assert lines[0] == "PLAN · 2/6"
    assert lines[1] == "█" * 8 + "░" * 16                 # 2/6 of 24 cells
    assert lines[2:] == ["1  ■ Core", "2    ■ Parse the input", "3    ■ Emit the output",
                         "4  ■ Interface", "5    ■ Lay out the screen", "6    ! Read the keys",
                         "7    □ Theme it", "8  □ Ship it"]
    assert screen.fg("■ Parse the input") == C["ok"]
    assert screen.fg("■ Lay out the screen") == C["accent"]
    assert screen.fg("! Read the keys") == C["warn"]
    assert screen.fg("□ Theme it") == C["dim"]
    assert screen.fg("█") == C["ok"] and screen.fg("░") == C["border"]


def test_a_plain_listing_has_no_colour_and_the_same_lines():
    console = Console(file=io.StringIO(), width=100, force_terminal=False)
    lines = show(tree()["nodes"], console=console).lines
    assert lines[0] == "PLAN · 2/6" and lines[-1] == "8  □ Ship it"
    assert "\x1b" not in console.file.getvalue()


async def test_slash_plan_shows_the_sessions_tree(tmp_path):
    server = plan_server(tmp_path)
    with create_pipe_input() as pipe:
        app = resumed(server, tmp_path, pipe)
        await run_keys(app, pipe, "/plan\r", "/exit\r")
    lines = screen_of(app).lines
    at = lines.index("PLAN · 2/6")
    assert lines[at + 2:at + 10] == ["1  ■ Core", "2    ■ Parse the input",
                                     "3    ■ Emit the output", "4  ■ Interface",
                                     "5    ■ Lay out the screen", "6    ! Read the keys",
                                     "7    □ Theme it", "8  □ Ship it"]


async def test_no_plan_says_so(tmp_path):
    server = plan_server(tmp_path, bp={"plan": {}, "nodes": []})
    with create_pipe_input() as pipe:
        app = resumed(server, tmp_path, pipe)
        await run_keys(app, pipe, "/plan\r", "/exit\r")
    assert "No plan in this session." in screen_of(app).lines


async def test_no_session_is_no_plan_and_asks_the_server_nothing(tmp_path):
    server = FakeServer(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        await run_keys(app, pipe, "/plan\r", "/plan run\r", "/exit\r")
    assert screen_of(app).lines.count("No plan in this session.") == 2
    assert not [p for m, p, _ in server.requests if "blueprint" in p or "run-plan" in p]


# ---- /plan run and /plan review ---------------------------------------------------------------
PROBLEMS = {"ok": False, "problems": [
    {"code": "component-uncovered", "severity": "error",
     "message": "No task covers the component 'relay'", "task_id": None, "component_id": "relay",
     "requirement_id": None},
    {"code": "vague-acceptance", "severity": "warning",
     "message": "'Theme it' has no machine check", "task_id": "02-theme", "component_id": None,
     "requirement_id": None},
]}


#: What the web's Continue sends (BlueprintPanel.tsx handleContinueBuild → api.enqueueTask).
CONTINUE_BODY = {"text": "Continue the project build.", "reasoning_effort": "",
                 "deep_research": False, "depth": "grundig", "verify": True,
                 "force_skill": "project-build", "attachments": []}


async def test_run_with_a_failing_review_offers_the_webs_two_buttons_and_marks_neither(tmp_path):
    """BlueprintPanel.tsx:877-890: Continue, then Run anyway — neither marked recommended."""
    server = plan_server(tmp_path)
    server.review = PROBLEMS
    server.on_task = lambda sid, text: finished_turn(sid, "Planning again.")
    seen = {}
    with create_pipe_input() as pipe:
        app = resumed(server, tmp_path, pipe)

        async def go_on():
            await until(lambda: app._picker is not None and app._picker.ready)
            seen["options"] = list(app._picker.ask.options)
            seen["selected"] = app._picker.selected
            pipe.send_text("\r")                          # Enter takes the first: Continue
            await until(lambda: "Planning again." in screen_of(app).text)
            await at_prompt(app)

        await run_keys(app, pipe, "/plan run\r", go_on, "/exit\r")
    assert seen["options"] == ["Continue", "Run anyway"]
    assert seen["selected"] == 0
    assert server.posts("/run-plan") == [{"text": "Execute the plan.", "override": False}]
    assert server.posts(f"/api/sessions/{SID}/tasks") == [CONTINUE_BODY]
    screen = screen_of(app)
    assert "Continuing the build" in screen.lines
    assert "✕ No task covers the component 'relay'" in screen.lines
    assert "⚠ 'Theme it' has no machine check" in screen.lines
    assert screen.fg("✕ No task covers") == C["error"]
    assert screen.fg("⚠ 'Theme it'") == C["warn"]


async def test_esc_on_the_gate_does_neither(tmp_path):
    server = plan_server(tmp_path)
    server.review = PROBLEMS
    with create_pipe_input() as pipe:
        app = resumed(server, tmp_path, pipe)

        async def neither():
            await until(lambda: app._picker is not None and app._picker.ready)
            pipe.send_text("\x1b")
            await until(lambda: not app.choosing)

        await run_keys(app, pipe, "/plan run\r", neither, "/exit\r")
    assert len(server.posts("/run-plan")) == 1 and not server.posts("/tasks")


async def test_run_anyway_posts_the_override_and_follows_the_run(tmp_path):
    server = plan_server(tmp_path)
    server.review = PROBLEMS
    with create_pipe_input() as pipe:
        app = resumed(server, tmp_path, pipe)

        async def anyway():
            await until(lambda: app._picker is not None and app._picker.ready)
            pipe.send_text("2")
            await until(lambda: len(server.posts("/run-plan")) == 2)
            await until(lambda: "Plan ran." in screen_of(app).text)
            await at_prompt(app)

        await run_keys(app, pipe, "/plan run\r", anyway, "/exit\r")
    assert server.posts("/run-plan") == [{"text": "Execute the plan.", "override": False},
                                         {"text": "Execute the plan.", "override": True}]
    assert "Plan started" in screen_of(app).text
    assert not server.posts("/tasks")


async def test_a_clean_run_starts_and_an_already_queued_one_says_so(tmp_path):
    server = plan_server(tmp_path)
    with create_pipe_input() as pipe:
        app = resumed(server, tmp_path, pipe)

        async def ran():
            await until(lambda: "Plan ran." in screen_of(app).text)
            await at_prompt(app)

        await run_keys(app, pipe, "/plan run\r", ran, "/plan run\r", "/exit\r")
    assert len(server.posts("/run-plan")) == 2
    text = screen_of(app).text
    assert "Plan started" in text and "This plan is already queued to run" in text


async def test_review_prints_the_gates_verdict(tmp_path):
    server = plan_server(tmp_path)
    server.review = PROBLEMS
    with create_pipe_input() as pipe:
        app = resumed(server, tmp_path, pipe)
        await run_keys(app, pipe, "/plan review\r", "/exit\r")
    lines = screen_of(app).lines
    assert "✕ No task covers the component 'relay'" in lines
    assert "⚠ 'Theme it' has no machine check" in lines
    assert not server.posts("/run-plan")


async def test_a_listing_stands_apart_from_what_comes_before_and_after(tmp_path):
    server = plan_server(tmp_path)
    server.review = PROBLEMS
    with create_pipe_input() as pipe:
        app = resumed(server, tmp_path, pipe)
        await run_keys(app, pipe, "/plan\r", "/plan\r", "/plan review\r", "/exit\r")
    lines = screen_of(app).lines
    first, second = [i for i, ln in enumerate(lines) if ln == "PLAN · 2/6"]
    assert lines[first - 1] == "" and lines[second - 1] == ""
    assert lines[lines.index("✕ No task covers the component 'relay'") - 1] == ""


async def test_a_clean_review_says_so(tmp_path):
    server = plan_server(tmp_path)
    with create_pipe_input() as pipe:
        app = resumed(server, tmp_path, pipe)
        await run_keys(app, pipe, "/plan review\r", "/exit\r")
    assert "Plan review · no problems" in screen_of(app).lines


# ---- reset and split --------------------------------------------------------------------------
async def test_reset_and_split_take_the_number_from_the_last_listing(tmp_path):
    server = plan_server(tmp_path)
    with create_pipe_input() as pipe:
        app = resumed(server, tmp_path, pipe)

        async def split_lands():
            await until(lambda: server.posts("/tasks/02-theme/decompose"))
            await until(lambda: "Theme it broken down into 2 tasks" in screen_of(app).text)

        await run_keys(app, pipe, "/plan\r", "/plan reset 6\r", "/plan split 7\r", split_lands,
                       "/exit\r")
    assert server.posts("/api/sessions/" + SID + "/tasks/02-keys/reset") == [None]
    assert server.posts("/api/sessions/" + SID + "/tasks/02-theme/decompose") == [None]
    text = screen_of(app).text
    assert "Read the keys is back in line" in text
    assert "Breaking down Theme it…" in text


async def test_a_split_is_given_the_time_a_model_call_takes(tmp_path):
    """engine.decompose_node runs the planning model inside the POST: the client's 15 s default
    would cut it off and call a split that is still going a failure."""
    server = plan_server(tmp_path)
    server.pending = [card()]
    with create_pipe_input() as pipe:
        app = resumed(server, tmp_path, pipe)

        async def card_split():
            await until(lambda: app._chooser is not None and app._chooser.ready)
            pipe.send_text("2")
            await until(lambda: server.posts("/api/blocked-tasks/bk1"))

        await run_keys(app, pipe, "/plan\r", "/plan split 8\r", "/plan blocked\r", card_split,
                       "/exit\r")
    assert server.timeouts["/api/sessions/" + SID + "/tasks/03-ship/decompose"] >= 600
    assert server.timeouts["/api/blocked-tasks/bk1"] >= 600
    assert server.timeouts["/api/sessions/" + SID + "/blueprint"] == 15.0


async def test_reset_and_split_refuse_what_the_web_does_not_offer(tmp_path):
    """Reset: blocked, done or in progress (BlueprintPanel's Reset). Split: a task — no subtasks —
    that is todo or blocked (its Break down)."""
    server = plan_server(tmp_path)
    with create_pipe_input() as pipe:
        app = resumed(server, tmp_path, pipe)
        await run_keys(app, pipe, "/plan\r", "/plan reset 7\r", "/plan split 4\r",
                       "/plan split 9\r", "/exit\r")
    assert not server.posts("/reset") and not server.posts("/decompose")
    lines = screen_of(app).lines
    assert any("Theme it cannot be reset" in ln for ln in lines)
    assert any("Interface cannot be broken down" in ln for ln in lines)
    assert "✗ No task 9 — /plan lists 1–8" in lines


async def test_a_number_before_any_listing_asks_for_the_listing(tmp_path):
    server = plan_server(tmp_path)
    with create_pipe_input() as pipe:
        app = resumed(server, tmp_path, pipe)
        await run_keys(app, pipe, "/plan reset 6\r", "/exit\r")
    assert not server.posts("/reset")
    assert any("/plan first" in ln for ln in screen_of(app).lines)


async def test_reset_without_a_number_offers_the_tasks_it_can_reset(tmp_path):
    server = plan_server(tmp_path)
    seen = {}
    with create_pipe_input() as pipe:
        app = resumed(server, tmp_path, pipe)

        async def pick():
            await until(lambda: app._picker is not None and app._picker.ready)
            seen["options"] = list(app._picker.ask.options)
            pipe.send_text("6")
            await until(lambda: server.posts("/reset"))

        await run_keys(app, pipe, "/plan reset\r", pick, "/exit\r")
    assert seen["options"] == ["Core · done", "Parse the input · done", "Emit the output · done",
                               "Interface · in progress", "Lay out the screen · in progress",
                               "Read the keys · blocked"]
    assert server.posts("/api/sessions/" + SID + "/tasks/02-keys/reset") == [None]


async def test_split_without_a_number_offers_the_tasks_it_can_split(tmp_path):
    server = plan_server(tmp_path)
    seen = {}
    with create_pipe_input() as pipe:
        app = resumed(server, tmp_path, pipe)

        async def pick():
            await until(lambda: app._picker is not None and app._picker.ready)
            seen["options"] = list(app._picker.ask.options)
            pipe.send_text("3")
            await until(lambda: server.posts("/decompose"))

        await run_keys(app, pipe, "/plan split\r", pick, "/exit\r")
    assert seen["options"] == ["Read the keys · blocked", "Theme it · todo", "Ship it · todo"]
    assert server.posts("/api/sessions/" + SID + "/tasks/03-ship/decompose") == [None]


async def test_a_split_that_splits_nothing_is_said(tmp_path):
    server = plan_server(tmp_path)
    server.split_into = 0
    with create_pipe_input() as pipe:
        app = resumed(server, tmp_path, pipe)

        async def said():
            await until(lambda: "nothing was split out" in screen_of(app).text)

        # engine.decompose_node answers ok:false when nothing was split out
        orig = server._plan_route

        def route(method, parts, body):
            if parts[-1:] == ["decompose"]:
                return {"ok": False, "children": 0,
                        "error": "it could not be broken down — nothing was split out"}
            return orig(method, parts, body)
        server._plan_route = route
        await run_keys(app, pipe, "/plan\r", "/plan split 8\r", said, "/exit\r")
    assert screen_of(app).fg("✗ Breaking down") == C["error"]


# ---- blocked tasks ----------------------------------------------------------------------------
# Nothing awaits a blocked card: the engine records the block and the run goes on
# (server._apply_task_decision: "A blocked task is no longer awaited"). So a live card never takes
# the screen from the run: it is one warn line, and `/plan blocked` opens the card(s).
NOTICE = "! Read the keys is blocked — /plan blocked to answer"


def noticed(app, line=NOTICE) -> int:
    return screen_of(app).lines.count(line)


async def test_a_live_blocked_card_is_one_line_and_the_run_streams_on(tmp_path):
    server = plan_server(tmp_path)
    server.on_run_plan = lambda sid: run_with(
        card(), {"type": "assistant_message_complete", "session_id": SID,
                 "content": "Moved on to Theme it."}, *run_end())
    modes = []
    with create_pipe_input() as pipe:
        app = resumed(server, tmp_path, pipe)

        async def ran():
            while "Moved on to Theme it." not in screen_of(app).text:
                modes.append(app.mode)
                await asyncio.sleep(0.005)
            await at_prompt(app)

        await run_keys(app, pipe, "/plan run\r", ran, "/exit\r")
    assert "asking" not in modes and app._chooser is None
    lines = screen_of(app).lines
    assert noticed(app) == 1
    assert lines.index(NOTICE) < lines.index("Moved on to Theme it.")
    assert screen_of(app).fg("! Read the keys is blocked") == C["warn"]
    assert not server.posts("/api/blocked-tasks/bk1") and not server.posts("/stop")
    assert [p["id"] for p in server.pending] == ["bk1"]          # still open on the server


@pytest.mark.parametrize("keys, action", [("1", "retry"), ("2", "decompose"), ("3", "skip"),
                                          ("4", "fix")])
async def test_slash_plan_blocked_opens_the_card_the_run_left(tmp_path, keys, action):
    server = plan_server(tmp_path)
    server.on_run_plan = lambda sid: run_with(card(), *run_end())
    seen = {}
    with create_pipe_input() as pipe:
        app = resumed(server, tmp_path, pipe)

        async def ran():
            await until(lambda: noticed(app) == 1)
            await until(lambda: server.sessions["p1"][0]["status"] == "done")
            await at_prompt(app)

        async def answer():
            await until(lambda: app._chooser is not None and app._chooser.ready)
            seen["ask"] = app._chooser.ask
            pipe.send_text(keys)
            await until(lambda: server.posts("/api/blocked-tasks/bk1"))

        await run_keys(app, pipe, "/plan run\r", ran, "/plan blocked\r", answer, "/exit\r")
    assert server.posts("/api/blocked-tasks/bk1") == [{"action": action, "details": ""}]
    ask = seen["ask"]
    assert len(ask.options) == 4
    # the web's card marks none of its four (BlueprintPanel.tsx), so neither does this one
    assert not any("recommended" in o for o in ask.options) and ask.default == 0
    assert "Read the keys" in ask.plain_question and "2 failed" in ask.plain_question
    word = ask.options[int(keys) - 1]
    assert f"? Blocked: Read the keys  {word}" in screen_of(app).lines


async def test_esc_on_a_blocked_card_leaves_it_open(tmp_path):
    server = plan_server(tmp_path)
    server.pending = [card()]
    with create_pipe_input() as pipe:
        app = resumed(server, tmp_path, pipe)

        async def later():
            await until(lambda: app._chooser is not None and app._chooser.ready)
            pipe.send_text("\x1b")
            await until(lambda: app._chooser is None)

        await run_keys(app, pipe, "/plan blocked\r", later, "/exit\r")
    assert not server.posts("/stop") and not server.posts("/api/blocked-tasks/bk1")
    assert "? Blocked: Read the keys · still open — /plan blocked" in screen_of(app).lines


async def test_a_card_the_server_withdraws_closes(tmp_path):
    server = plan_server(tmp_path)
    server.pending = [card()]
    with create_pipe_input() as pipe:
        app = resumed(server, tmp_path, pipe)

        async def withdrawn():
            await until(lambda: app._chooser is not None and app._chooser.ready)
            server.push({"type": "blocked_task_resolved", "id": "bk1", "task_id": "02-keys",
                         "session_id": SID})
            await until(lambda: app._chooser is None)

        await run_keys(app, pipe, "/plan blocked\r", withdrawn, "/exit\r")
    assert not server.posts("/api/blocked-tasks/bk1")
    assert "? Blocked: Read the keys · no longer asked" in screen_of(app).lines


async def test_a_card_decided_in_the_app_closes(tmp_path):
    server = plan_server(tmp_path)
    server.pending = [card()]
    with create_pipe_input() as pipe:
        app = resumed(server, tmp_path, pipe)

        async def elsewhere():
            await until(lambda: app._chooser is not None and app._chooser.ready)
            server.pending.clear()                            # answered in the web app
            await until(lambda: app._chooser is None)

        await run_keys(app, pipe, "/plan blocked\r", elsewhere, "/exit\r")
    assert "? Blocked: Read the keys · answered elsewhere" in screen_of(app).lines


async def test_slash_plan_blocked_asks_the_open_cards_from_the_servers_list(tmp_path):
    server = plan_server(tmp_path)
    server.pending = [card("bk1"),
                      card("bk2", "02-theme", "Theme it", "no theme file")]
    with create_pipe_input() as pipe:
        app = resumed(server, tmp_path, pipe)

        async def both():
            await until(lambda: app._chooser is not None and app._chooser.ready
                        and "Read the keys" in app._chooser.ask.plain_question)
            pipe.send_text("4")
            await until(lambda: app._chooser is not None and app._chooser.ready
                        and "Theme it" in app._chooser.ask.plain_question)
            pipe.send_text("3")
            await until(lambda: server.posts("/api/blocked-tasks/bk2"))

        await run_keys(app, pipe, "/plan blocked\r", both, "/exit\r")
    assert server.posts("/api/blocked-tasks/bk1") == [{"action": "fix", "details": ""}]
    assert server.posts("/api/blocked-tasks/bk2") == [{"action": "skip", "details": ""}]


async def test_slash_plan_blocked_with_nothing_open_says_so(tmp_path):
    server = plan_server(tmp_path)
    with create_pipe_input() as pipe:
        app = resumed(server, tmp_path, pipe)
        await run_keys(app, pipe, "/plan blocked\r", "/exit\r")
    assert "No task is waiting for a decision." in screen_of(app).lines


async def test_two_cards_in_one_run_are_two_lines_and_neither_is_asked(tmp_path):
    server = plan_server(tmp_path)
    server.on_run_plan = lambda sid: run_with(card("bk1"),
                                              card("bk2", "02-theme", "Theme it", "no theme"),
                                              *run_end())
    with create_pipe_input() as pipe:
        app = resumed(server, tmp_path, pipe)

        async def ran():
            await until(lambda: server.sessions["p1"][0]["status"] == "done")
            await until(lambda: noticed(app, "! Theme it is blocked — /plan blocked to answer"))
            await at_prompt(app)

        await run_keys(app, pipe, "/plan run\r", ran, "/exit\r")
    assert noticed(app) == 1
    assert noticed(app, "! Theme it is blocked — /plan blocked to answer") == 1
    assert not server.posts("/api/blocked-tasks/")


async def test_the_same_card_is_said_once_until_it_is_resolved(tmp_path):
    """The stream and the pending list re-read on a reconnect bring the same card: one line. A
    task that blocks again after its card was withdrawn keeps its id (engine: "shown again under
    the id it already has") and is said again."""
    server = plan_server(tmp_path)
    server.pending = [card()]
    with create_pipe_input() as pipe:
        app = resumed(server, tmp_path, pipe)

        async def again():
            await until(lambda: noticed(app) == 1)
            await at_prompt(app)
            server.push(card())                                  # the same card, live
            server.drop()                                        # and a reconnect re-reads it
            await until(lambda: server.connects == 2 and len(
                [p for m, p, _ in server.requests if p.endswith("/pending")]) >= 2)
            await asyncio.sleep(0.1)
            assert noticed(app) == 1 and app.mode == "prompt"   # nothing took the screen
            server.push({"type": "blocked_task_resolved", "id": "bk1", "task_id": "02-keys",
                         "session_id": SID}, card())
            await until(lambda: noticed(app) == 2)
            await at_prompt(app)

        await run_keys(app, pipe, again, "/exit\r")
    assert noticed(app) == 2


async def test_a_blocked_resolution_missed_while_the_stream_was_down_lets_the_card_be_said_again(
        tmp_path):
    """C B3 Minor 7, as branch cards had it fixed: resolved while this terminal did not see it (the
    `blocked_task_resolved` event never arrived); the next re-read of the pending list says so, and
    the same id raised again is said again."""
    server = plan_server(tmp_path)
    server.pending = [card()]
    with create_pipe_input() as pipe:
        app = resumed(server, tmp_path, pipe)

        async def missed():
            await until(lambda: noticed(app) == 1)
            await at_prompt(app)
            server.pending.clear()                   # resolved in the app, event never seen
            server.drop()
            await until(lambda: server.connects == 2 and "bk1" not in app._blocked_said)
            server.push(card())                      # the same task blocks again, same id
            await until(lambda: noticed(app) == 2)
            await at_prompt(app)

        await run_keys(app, pipe, missed, "/exit\r")
    assert noticed(app) == 2


async def test_a_blocked_card_on_an_idle_session_is_pointed_to_not_forced(tmp_path):
    """On resume there is no run to ask it in: it is said once, with where to decide it."""
    server = plan_server(tmp_path)
    server.pending = [card()]
    with create_pipe_input() as pipe:
        app = resumed(server, tmp_path, pipe)

        async def said():
            await until(lambda: noticed(app) == 1)
            await at_prompt(app)

        await run_keys(app, pipe, said, "/exit\r")
    assert not server.posts("/api/blocked-tasks/bk1")
    assert screen_of(app).fg("! Read the keys is blocked") == C["warn"]


async def test_a_pipe_answers_slash_plan_blocked_from_the_next_line(tmp_path):
    server = plan_server(tmp_path)
    server.pending = [card()]
    console = Console(file=io.StringIO(), width=120, force_terminal=False)
    app = make_app(server, tmp_path, console=console, interactive=False,
                   options=session_app.Options(resume=SID),
                   lines=io.StringIO("/plan blocked\n2\n"))
    assert await app.run() == 0
    assert server.posts("/api/blocked-tasks/bk1") == [{"action": "decompose", "details": ""}]


# ---- the command, its completion, its routes --------------------------------------------------
def test_plan_is_registered_with_its_subcommands():
    cmd = COMMANDS["/plan"]
    assert cmd.args_help == "[run | review | blocked | reset [n] | split [n]]"
    assert [v for v, _ in slash_completions("/plan ")] == ["run", "review", "blocked", "reset",
                                                            "split"]
    assert [v for v, _ in slash_completions("/plan re")] == ["review", "reset"]


async def test_reset_completes_the_listings_numbers(tmp_path):
    server = plan_server(tmp_path)
    with create_pipe_input() as pipe:
        app = resumed(server, tmp_path, pipe)
        await run_keys(app, pipe, "/plan\r", "/exit\r")
    got = slash_completions("/plan reset ", app=app)
    assert got[5] == ("6", "Read the keys") and len(got) == 8
    assert slash_completions("/plan split 1", app=app)[0] == ("1", "Core")


def test_the_plan_routes_are_covered_by_the_cli():
    for route in [("GET", "/api/sessions/{session_id}/blueprint"),
                  ("GET", "/api/sessions/{session_id}/plan-review"),
                  ("POST", "/api/sessions/{session_id}/run-plan"),
                  ("POST", "/api/sessions/{session_id}/tasks/{node_id}/decompose"),
                  ("POST", "/api/sessions/{session_id}/tasks/{node_id}/reset"),
                  ("POST", "/api/blocked-tasks/{blocked_id}"),
                  ("GET", "/api/sessions/{session_id}/pending")]:
        assert CLI_COVERED.get(route, "").startswith("glyph (inline) /plan"), route
        assert route not in UI_ONLY


def test_the_blocked_card_is_what_the_web_card_offers():
    """The web card's four buttons, in its order and words (BlueprintPanel.tsx:753-791)."""
    ask = prompts.blocked_ask(card())
    assert ask.options == ["Retry", "Break down", "Skip", "I'll fix it myself"]
    assert prompts.BLOCKED_ACTIONS == ("retry", "decompose", "skip", "fix")
    assert ask.label == "Blocked: Read the keys"
