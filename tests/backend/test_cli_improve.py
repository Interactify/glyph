"""`/improve`: the project's Improve board in the inline CLI (plan CLI B2, Task 3).

The fake gateway of test_cli_session.py serves the board the way `server.get_improve` does
(`_board_row`: the ledger's fields plus `path`) and answers the decisions the way dispatch does
(`dispatch_fix_run` / `dispatch_plan_run` / `dispatch_explore_run` start a session in the project;
`defer_proposal`, `dismiss_proposal`). What the person sees is asserted on the replayed screen.
"""
from __future__ import annotations

import io

import pytest
from prompt_toolkit.input import create_pipe_input
from rich.console import Console

from glyph.cli_session import improve
from glyph.cli_session.app import COMMANDS, slash_completions
from tests.backend.test_cli_parity import CLI_COVERED, UI_ONLY
from tests.backend.test_cli_session import (FIXTURES, FakeServer, at_prompt, make_app, run_keys,
                                            screen_of, until)
from glyph.cli_session.theme import load_theme

THEME = load_theme(themes_dir=FIXTURES / "absent")
C = THEME.colors


def proposal(pid: str, title: str, category: str = "bugfix", status: str = "proposed", *,
             path: str = "fix", part: str = "", source: dict | None = None, **kw) -> dict:
    """One row as GET /api/projects/{id}/improve/proposals serves it (server._board_row:
    Proposal.to_dict + path)."""
    row = {"id": pid, "category": category, "area": kw.pop("area", "src/app"), "title": title,
           "rationale": kw.pop("rationale", ""), "planned_change": kw.pop("planned_change", ""),
           "tier": kw.pop("tier", "verifiable"), "source": source or {},
           "est_risk": kw.pop("est_risk", "low"), "status": status, "part": part,
           "found_by": kw.pop("found_by", "scanner"), "sites": kw.pop("sites", []),
           "dismissed_reason": "", "dismissed_at": "", "path": path}
    assert not kw, kw
    return row


def board() -> list[dict]:
    """Served in ledger order, which is not the board's: the board groups by its category list
    (ImprovePanel.tsx:34-35) and hides what landed or was set aside."""
    return [
        proposal("a1", "Tighten the CSP header", "security", part="api"),
        proposal("a2", "Unused import in render.py", "bugfix", "failed", part="render"),
        proposal("a3", "Split the settings page", "ux", "proposed", path="plan",
                 tier="subjective", area=""),
        proposal("a4", "Old lodash", "dependencies", "merged"),               # landed
        proposal("a5", "Remove dead flag", "bugfix", "in_progress", part="render"),
        proposal("a6", "Cache the manifest", "performance", "deferred"),      # set aside
        proposal("a7", "Dismissed idea", "bugfix", "dismissed"),              # never shown
        proposal("a8", "Plan landed", "integration", "delivered", path="plan",
                 source={"plan_done": True}),                                  # landed
        proposal("a9", "Something else", "not-a-board-category"),            # not on the board
        proposal("a10", "Build step is slow", "build", "needs_manual",
                 source={"manual_reason": "no test suite"}),
    ]


def improve_server(tmp_path, rows=None) -> FakeServer:
    server = FakeServer(tmp_path)
    server.proposals["p1"] = board() if rows is None else rows
    return server


# ---- the board's rules ------------------------------------------------------------------------
def test_the_board_groups_by_the_webs_category_order_and_hides_what_landed():
    view = improve.board(board())
    assert [(cat, [p["id"] for p in items]) for cat, items in view.groups] == [
        ("build", ["a10"]), ("bugfix", ["a2", "a5"]), ("security", ["a1"]), ("ux", ["a3"])]
    assert (view.landed, view.deferred) == (2, 1)


def test_all_shows_what_landed_and_what_was_set_aside_but_never_a_dismissed_one():
    view = improve.board(board(), show_all=True)
    ids = [p["id"] for _, items in view.groups for p in items]
    assert ids == ["a10", "a2", "a5", "a1", "a4", "a6", "a3", "a8"]
    assert "a7" not in ids and "a9" not in ids


STATUSES = ["proposed", "in_progress", "delivered", "failed", "merged", "pr_open", "needs_manual",
            "review", "improving", "accepted", "rejected", "deferred", "planned"]


@pytest.mark.parametrize("row, labels", [
    (proposal("x", "t"), ["Fix", "Explore", "Not now", "Dismiss"]),
    (proposal("x", "t", path="plan"), ["Plan", "Explore", "Not now", "Dismiss"]),
    # B3 Task 3 added the card's other controls (test_cli_improve_card.py); B2's keep their order
    (proposal("x", "t", status="failed"),
     ["Retry", "Explore", "Take over", "Queue again", "View diff", "Dismiss"]),
    (proposal("x", "t", status="needs_manual"),
     ["Retry", "Explore", "Queue again", "View diff", "Dismiss"]),
    (proposal("x", "t", status="failed", path="plan"),
     ["Plan", "Explore", "Take over", "Queue again", "View diff", "Dismiss"]),
    (proposal("x", "t", status="deferred", path="plan"), ["Plan", "Bring back", "Dismiss"]),
    (proposal("x", "t", status="deferred"), ["Bring back", "Dismiss"]),
    (proposal("x", "t", status="planned", path="plan"), ["Planned — open the plan", "Dismiss"]),
    (proposal("x", "t", status="in_progress"), ["Release", "Dismiss"]),
    (proposal("x", "t", status="delivered"),
     ["Merge", "Review", "Queue again", "View diff", "Dismiss"]),
    (proposal("x", "t", "initiative"), ["Build", "Not now", "Dismiss"]),
    (proposal("x", "t", source={"explore": {"status": "reported"}}),
     ["Fix", "Explore again", "Not now", "Dismiss"]),
])
def test_the_decisions_are_the_webs_for_that_status(row, labels):
    """ImprovePanel.tsx:853-869 (which of Fix/Retry, Plan, Explore), :929 (Not now), :935/:980
    (Dismiss) — in the card's order, and none marked recommended because the web marks none."""
    assert [label for _, label in improve.decisions(row)] == labels


def test_not_now_is_offered_only_on_a_proposed_card():
    for status in STATUSES:
        for path in ("fix", "plan"):
            keys = [k for k, _ in improve.decisions(proposal("x", "t", status=status, path=path))]
            assert ("defer" in keys) == (status == "proposed"), (status, path)


# ---- /improve ---------------------------------------------------------------------------------
async def test_slash_improve_lists_the_board_grouped(tmp_path):
    server = improve_server(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        await run_keys(app, pipe, "/improve\r", "/exit\r")
    screen = screen_of(app)
    lines = screen.lines
    at = lines.index("BUILD (1)")
    assert lines[at:at + 10] == [
        "BUILD (1)",
        "1  ⚠ build · Build step is slow",
        "BUGFIX (2)",
        "2  ✗ bugfix · Unused import in render.py · render",
        "3  ◐ bugfix · Remove dead flag · render",
        "SECURITY (1)",
        "4  ○ security · Tighten the CSP header · api",
        "UX (1)",
        "5  ○ ux · Split the settings page",
        "2 landed · 1 not now — /improve all",
    ]
    assert screen.fg("✗ bugfix") == C["error"]
    assert screen.fg("⚠ build") == C["warn"]
    assert screen.fg("◐ bugfix") == C["accent"]
    assert screen.fg("○ security") == C["dim"]
    assert [p["id"] for p in app._improve_rows] == ["a10", "a2", "a5", "a1", "a3"]


async def test_slash_improve_all_lists_everything(tmp_path):
    server = improve_server(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        await run_keys(app, pipe, "/improve all\r", "/exit\r")
    lines = screen_of(app).lines
    assert "5  ✓ dependencies · Old lodash" in lines
    assert "6  – performance · Cache the manifest" in lines
    assert "8  ✓ integration · Plan landed" in lines
    assert not any("Dismissed idea" in ln or "/improve all" in ln for ln in lines)
    assert len(app._improve_rows) == 8


async def test_a_long_board_shows_thirty_and_points_to_all(tmp_path):
    rows = [proposal(f"b{i}", f"Finding {i}") for i in range(35)] + \
        [proposal("m", "Merged one", status="merged")]
    server = improve_server(tmp_path, rows)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        await run_keys(app, pipe, "/improve\r", "/exit\r")
    lines = screen_of(app).lines
    assert "BUGFIX (35)" in lines
    assert "30  ○ bugfix · Finding 29" in lines and not any("Finding 30" in ln for ln in lines)
    assert "5 more · 1 landed — /improve all" in lines
    assert len(app._improve_rows) == 30


@pytest.mark.parametrize("rows, said", [
    ([], "No proposals yet"),
    ([proposal("m", "Merged", status="merged")],
     "Everything on this board has landed — /improve all"),
    ([proposal("d", "Later", status="deferred"), proposal("m", "Merged", status="merged")],
     "Nothing is waiting for you — 1 set aside — /improve all"),
])
async def test_an_empty_board_says_what_the_web_says(tmp_path, rows, said):
    server = improve_server(tmp_path, rows)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        await run_keys(app, pipe, "/improve\r", "/exit\r")
    assert said in screen_of(app).lines


async def test_a_plain_listing_has_no_colour(tmp_path):
    server = improve_server(tmp_path)
    console = Console(file=io.StringIO(), width=120, force_terminal=False)
    app = make_app(server, tmp_path, console=console, interactive=False,
                   lines=io.StringIO("/improve\n"))
    assert await app.run() == 0
    out = console.file.getvalue()
    assert "2  ✗ bugfix · Unused import in render.py · render" in out
    assert "\x1b" not in out


# ---- /improve <n> -----------------------------------------------------------------------------
async def test_opening_one_shows_its_description_evidence_and_files(tmp_path):
    rows = [proposal("a1", "Tighten the CSP header", "security", part="api", est_risk="med",
                     rationale="The header allows inline scripts.",
                     planned_change="Drop 'unsafe-inline' from script-src.",
                     source={"file": "api/app.py", "line": 41, "rule_id": "B703"},
                     sites=[{"part": "api", "file": "api/csp.py", "line": 12,
                             "text": "script-src 'self' 'unsafe-inline'"}])]
    server = improve_server(tmp_path, rows)
    seen = {}
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def look():
            await until(lambda: app._picker is not None and app._picker.ready)
            seen["options"] = list(app._picker.ask.options)
            seen["selected"] = app._picker.selected
            pipe.send_text("\x1b")
            await until(lambda: not app.choosing)

        await run_keys(app, pipe, "/improve\r", "/improve 1\r", look, "/exit\r")
    text = screen_of(app).text
    for part in ("Tighten the CSP header", "security · api", "src/app · risk med · measured",
                 "The header allows inline scripts.", "Drop 'unsafe-inline' from script-src.",
                 "api/app.py:41", "api/csp.py:12", "script-src 'self' 'unsafe-inline'"):
        assert part in text, part
    assert seen["options"] == ["Fix", "Explore", "Not now", "Dismiss"]
    assert seen["selected"] == 0
    assert not any("recommended" in o for o in seen["options"])
    posted = [p for m, p, _ in server.requests if m == "POST"]
    assert posted == []                       # Esc decided nothing


@pytest.mark.parametrize("row, head", [
    (proposal("x", "t", status="failed", part="render"), "✗ Gate rejected · bugfix · render"),
    (proposal("x", "t", status="in_progress"), "◐ Fixing… · bugfix"),
    (proposal("x", "t", "initiative", "in_progress"), "◐ Building… · initiative"),
    (proposal("x", "t", status="needs_manual", source={"manual_reason": "no tests"}),
     "⚠ Needs you · bugfix"),
    (proposal("x", "t", status="needs_manual"), "⚠ No tests — manual · bugfix"),
    (proposal("x", "t", status="delivered", source={"plan_done": True}), "✓ Plan done · bugfix"),
    (proposal("x", "t", status="deferred"), "– Not now · bugfix"),
    (proposal("x", "t"), "○ proposed · bugfix"),
])
def test_an_opened_proposal_is_headed_by_the_webs_pill(row, head):
    """STATUS_PILL (ImprovePanel.tsx:48-65) and its overrides (:957-959); a pill that carries its
    own glyph is not given a second one."""
    from glyph.cli_session.render import proposal_lines

    lines = [t.plain for t in proposal_lines(row, THEME)]
    assert lines[1] == head


async def test_a_number_before_any_listing_and_one_out_of_range(tmp_path):
    server = improve_server(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        await run_keys(app, pipe, "/improve 2\r", "/improve\r", "/improve 9\r",
                       "/improve two\r", "/exit\r")
    lines = screen_of(app).lines
    assert "✗ /improve first — its numbers pick the proposal" in lines
    assert "✗ No proposal 9 — /improve lists 1–5" in lines
    assert "✗ /improve [n | all | scan [category…] | sweep [category] [part] | clear " \
        "<category> [part]]" in lines


async def test_not_now_sets_it_aside(tmp_path):
    server = improve_server(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def defer():
            await until(lambda: app._picker is not None and app._picker.ready)
            pipe.send_text("3")                                 # Fix, Explore, Not now
            await until(lambda: server.posts("/a1/defer"))
            await at_prompt(app)

        await run_keys(app, pipe, "/improve\r", "/improve 4\r", defer, "/exit\r")
    assert server.posts("/api/projects/p1/improve/proposals/a1/defer") == [None]
    assert "Tighten the CSP header · set aside (not now)" in screen_of(app).lines


async def test_dismiss_asks_why_and_posts_the_reason(tmp_path):
    server = improve_server(tmp_path)
    seen = {}
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def dismiss():
            await until(lambda: app._picker is not None and app._picker.ready)
            pipe.send_text("4")                                 # … Dismiss
            await until(lambda: app._picker is not None and app._picker.ready
                        and app._picker.typing)
            seen["question"] = app._picker.ask.plain_question
            pipe.send_text("we terminate TLS at the proxy\r")
            await until(lambda: server.posts("/a1/dismiss"))
            await at_prompt(app)

        await run_keys(app, pipe, "/improve\r", "/improve 4\r", dismiss, "/exit\r")
    assert seen["question"] == "Why? (optional)"
    assert server.posts("/api/projects/p1/improve/proposals/a1/dismiss") == [
        {"reason": "we terminate TLS at the proxy"}]
    assert server.proposals["p1"][0]["dismissed_reason"] == "we terminate TLS at the proxy"
    assert "Tighten the CSP header · dismissed" in screen_of(app).lines


async def test_dismiss_without_a_reason_posts_no_body_and_esc_dismisses_nothing(tmp_path):
    """api.ts dismissProposal: `reason ? json('POST', {reason}) : {method: 'POST'}`; Escape in the
    web's field cancels (ImprovePanel.tsx:989)."""
    server = improve_server(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        def dismiss(keys):
            async def go():
                await until(lambda: app._picker is not None and app._picker.ready)
                pipe.send_text("4")
                await until(lambda: app._picker is not None and app._picker.ready
                            and app._picker.typing)
                pipe.send_text(keys)
                await until(lambda: not app.choosing)
                await at_prompt(app)
            return go

        await run_keys(app, pipe, "/improve\r", "/improve 4\r", dismiss("\x1b"),
                       "/improve 4\r", dismiss("\r"), "/exit\r")
    assert server.posts("/a1/dismiss") == [None]


async def test_fix_prints_its_session_and_stay_here_is_recommended(tmp_path):
    server = improve_server(tmp_path)
    seen = {}
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def fix():
            await until(lambda: app._picker is not None and app._picker.ready)
            pipe.send_text("1")                                  # Fix
            await until(lambda: app._picker is not None and app._picker.ready
                        and app._picker.ask.options[0] == "Open it")
            seen["options"] = list(app._picker.ask.options)
            seen["selected"] = app._picker.selected
            pipe.send_text("\r")                                 # Enter: Stay here
            await until(lambda: not app.choosing)
            await at_prompt(app)

        await run_keys(app, pipe, "/improve\r", "/improve 4\r", fix, "/exit\r")
    sid = server.sessions["p1"][0]["id"]
    assert server.posts("/api/projects/p1/improve/proposals/a1/fix") == [None]
    assert seen["options"] == ["Open it", "Stay here (recommended)"] and seen["selected"] == 1
    assert f"Fix started · session {sid[:8]} — Fix: Tighten the CSP header" in \
        screen_of(app).lines
    assert app.session_id is None                               # stayed


async def test_fix_then_open_switches_to_its_session_and_follows_the_run(tmp_path):
    server = improve_server(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def fix_and_open():
            await until(lambda: app._picker is not None and app._picker.ready)
            pipe.send_text("1")                                  # Fix
            await until(lambda: app._picker is not None and app._picker.ready
                        and app._picker.ask.options[0] == "Open it")
            pipe.send_text("1")                                  # Open it
            sid = server.sessions["p1"][0]["id"]
            await until(lambda: app.session_id == sid)
            await until(lambda: app.mode == "turn")              # its run is followed
            server.push({"type": "session_status", "session_id": sid, "status": "running"},
                        {"type": "run_started", "session_id": sid, "task": "Fix"},
                        {"type": "assistant_message_complete", "session_id": sid,
                         "content": "Dropped unsafe-inline."},
                        {"type": "run_finished", "session_id": sid},
                        {"type": "session_status", "session_id": sid, "status": "done"})
            await until(lambda: "Dropped unsafe-inline." in screen_of(app).text)
            await at_prompt(app)

        await run_keys(app, pipe, "/improve\r", "/improve 4\r", fix_and_open, "/exit\r")
    sid = server.sessions["p1"][0]["id"]
    assert app.session_id == sid
    assert "Opened · Fix: Tighten the CSP header" in screen_of(app).lines


async def test_plan_and_explore_start_their_runs(tmp_path):
    server = improve_server(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        def pick(key):
            async def go():
                await until(lambda: app._picker is not None and app._picker.ready)
                pipe.send_text(key)
                await until(lambda: app._picker is not None and app._picker.ready
                            and app._picker.ask.options[0] == "Open it")
                pipe.send_text("2")                              # Stay here
                await until(lambda: not app.choosing)
                await at_prompt(app)
            return go

        await run_keys(app, pipe, "/improve\r", "/improve 5\r", pick("1"),      # Plan
                       "/improve 2\r", pick("2"), "/exit\r")                    # Explore
    assert server.posts("/a3/plan") == [None] and server.posts("/a2/explore") == [None]
    lines = screen_of(app).lines
    plan_sid, explore_sid = server.sessions["p1"][1]["id"], server.sessions["p1"][0]["id"]
    assert f"Planning · session {plan_sid[:8]} — Plan: Split the settings page" in lines
    assert f"Investigating · session {explore_sid[:8]} — Explore: Unused import in render.py" \
        in lines


async def test_a_fix_the_server_refuses_is_said(tmp_path):
    server = improve_server(tmp_path)
    server.fix_refusal = {"ok": False, "session_id": None, "status": "busy",
                          "error": "a fix is already running in this repository"}
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def fix():
            await until(lambda: app._picker is not None and app._picker.ready)
            pipe.send_text("1")
            await until(lambda: server.posts("/a1/fix"))
            await at_prompt(app)

        await run_keys(app, pipe, "/improve\r", "/improve 4\r", fix, "/exit\r")
    screen = screen_of(app)
    assert "✗ Fixing failed: a fix is already running in this repository" in screen.lines
    assert not any(ln.startswith("? Open") for ln in screen.lines)


async def test_a_pipe_decides_from_its_next_lines(tmp_path):
    server = improve_server(tmp_path)
    console = Console(file=io.StringIO(), width=120, force_terminal=False)
    app = make_app(server, tmp_path, console=console, interactive=False,
                   lines=io.StringIO("/improve\n/improve 4\n4\nnot for us\n"))
    assert await app.run() == 0
    assert server.posts("/a1/dismiss") == [{"reason": "not for us"}]


# ---- the command, its completion, its routes --------------------------------------------------
def test_improve_is_registered():
    cmd = COMMANDS["/improve"]
    assert cmd.args_help == "[n | all | scan | sweep | clear]"
    assert [v for v, _ in slash_completions("/improve ")] == ["all"]


async def test_improve_completes_the_listings_numbers(tmp_path):
    server = improve_server(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        await run_keys(app, pipe, "/improve\r", "/exit\r")
    got = slash_completions("/improve ", app=app)
    assert got[0][0] == "all" and got[2] == ("2", "Unused import in render.py")
    assert len(got) == 6


def test_the_improve_routes_are_covered_by_the_cli():
    base = "/api/projects/{project_id}/improve/proposals"
    for route in [("GET", base)] + [("POST", f"{base}/{{proposal_id}}/{act}")
                                    for act in ("fix", "plan", "explore", "dismiss", "defer")]:
        assert CLI_COVERED.get(route, "") == "glyph (inline) /improve", route
        assert route not in UI_ONLY
    # the card's menu is the CLI's too since B3 Task 3 (test_cli_improve_card.py)
    for act in ("requeue", "takeover", "review", "fix-findings"):
        assert CLI_COVERED.get(("POST", f"{base}/{{proposal_id}}/{act}")) == "glyph (inline) /improve"


async def test_opening_one_reads_its_status_now_not_from_the_listing(tmp_path):
    """The board moves on without this terminal (autopilot, the app): the decisions are the ones
    the card offers NOW, and a card dismissed meanwhile is said to be gone."""
    server = improve_server(tmp_path)
    seen = {}
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def moved_on():
            await until(lambda: len(app._improve_rows) == 5)
            server.proposals["p1"][0]["status"] = "accepted"         # a1, listed 4th
            server.proposals["p1"][1]["status"] = "dismissed"        # a2, listed 2nd
            await at_prompt(app)

        async def look():
            await until(lambda: app._picker is not None and app._picker.ready)
            seen["options"] = list(app._picker.ask.options)
            pipe.send_text("\x1b")
            await until(lambda: not app.choosing)

        await run_keys(app, pipe, "/improve\r", moved_on, "/improve 4\r", look,
                       "/improve 2\r", "/exit\r")
    assert seen["options"] == ["Keep (recommended)", "Dismiss"]     # Dismiss alone is never Enter
    assert "Unused import in render.py is no longer on the board" in screen_of(app).lines


async def test_a_fix_with_no_way_to_verify_it_says_it_needs_a_human(tmp_path):
    """dispatch_fix_run parks it as needs_manual — a judgement, not a failure (the web answers it
    with an info toast, ImprovePanel.tsx:205-206)."""
    server = improve_server(tmp_path)
    server.fix_refusal = {"ok": False, "session_id": None, "status": "needs_manual",
                          "error": "no way to verify a fix here — add a test or build/lint "
                                   "script, or set a preview URL"}
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def fix():
            await until(lambda: app._picker is not None and app._picker.ready)
            pipe.send_text("1")
            await until(lambda: server.posts("/a1/fix"))
            await at_prompt(app)

        await run_keys(app, pipe, "/improve\r", "/improve 4\r", fix, "/exit\r")
    screen = screen_of(app)
    line = "Needs a human: no way to verify a fix here — add a test or build/lint script, " \
           "or set a preview URL"
    assert line in screen.lines and screen.fg("Needs a human:") == C["dim"]
