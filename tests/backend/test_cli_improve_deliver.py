"""Improve delivery inline: Merge, Open PR, Merge PR, and "Your tasks" (plan CLI B3, Task 4).

The fake gateway answers the delivery routes and the session tasks as server.py does
(merge_proposal, open_proposal_pr, merge_proposal_pr, project_session_tasks, deliver_session).
"""
from __future__ import annotations

import pytest
from prompt_toolkit.input import create_pipe_input

from glyph.cli_session import improve
from glyph.cli_session.theme import load_theme
from tests.backend.test_cli_improve import proposal
from tests.backend.test_cli_improve_card import card_server, drive, init, labels, pick
from tests.backend.test_cli_parity import CLI_COVERED
from tests.backend.test_cli_session import (FIXTURES, FakeServer, at_prompt, make_app, run_keys,
                                            screen_of, until)

THEME = load_theme(themes_dir=FIXTURES / "absent")
C = THEME.colors
BASE = "/api/projects/p1/improve/proposals"


def delivered(**source) -> dict:
    return proposal("x", "Unused import", "bugfix", "delivered", source=source)


def pr_open() -> dict:
    return proposal("x", "Unused import", "bugfix", "pr_open",
                    source={"pr_url": "https://github.com/o/r/pull/8"})


# ---- the decisions ---------------------------------------------------------------------------------
@pytest.mark.parametrize("row, github, want", [
    (delivered(), False, ["Merge", "Review", "Queue again", "View diff", "Dismiss"]),
    (delivered(), True, ["Open PR", "Review", "Queue again", "View diff", "File as issue",
                         "Dismiss"]),
    (pr_open(), True, ["Merge PR", "Queue again", "View diff", "File as issue", "Dismiss"]),
    (pr_open(), False, ["Queue again", "View diff", "Dismiss"]),
    (delivered(plan_done=True), True, ["File as issue", "Dismiss"]),   # a finished plan: no branch
    (init("review"), True, ["Accept (PR)", "Reject", "View diff", "Dismiss"]),   # never delivered
    (delivered(review={"status": "findings", "findings": [{"what": "x"}]}), False,
     ["Fix findings", "Merge", "Review again", "Queue again", "View diff", "Dismiss"]),
])
def test_decisions_table_now_includes_delivery(row, github, want):
    assert labels(row, github) == want


# ---- Merge, Open PR, Merge PR ---------------------------------------------------------------------
async def test_merge_says_the_webs_line_and_a_kept_set_aside_error_too(tmp_path):
    app, server, _ = await drive(tmp_path, delivered(), "Merge", "Merge")
    assert server.posts("/x/merge") == [None]
    assert "✓ Merged into your branch" in screen_of(app).lines
    server = card_server(tmp_path / "kept", delivered())
    server.merge_answer = {"ok": True, "status": "merged",
                           "error": "your changes to a.py overlap the fix — they are kept aside",
                           "set_aside_kept": "stash@{0}"}
    app, server, _ = await drive(tmp_path / "kept", None, "Merge", "Merge", server=server)
    screen = screen_of(app)
    lines = screen.lines
    at = lines.index("✓ Merged into your branch")
    assert lines[at + 1] == "! your changes to a.py overlap the fix — they are kept aside"
    assert screen.fg("! your changes") == C["warn"]
    assert lines[at + 2] == "Your uncommitted work was kept aside: stash@{0}"
    assert screen.fg("Your uncommitted work") == C["dim"]
    server = card_server(tmp_path / "no", delivered())
    server.merge_answer = {"ok": False, "status": "delivered", "error": "merge conflict"}
    app, server, _ = await drive(tmp_path / "no", None, "Merge", "Merge", server=server)
    assert "✗ merge conflict" in screen_of(app).lines


async def test_open_pr_shows_the_url(tmp_path):
    app, server, _ = await drive(tmp_path, delivered(), "Open PR", "Open PR", github=True)
    assert server.posts("/x/pr") == [None]
    assert "✓ Pull request opened · https://github.com/o/r/pull/8" in screen_of(app).lines


@pytest.mark.parametrize("work_branch, into", [("glyph/line", "glyph/line"),
                                               ("", "the default branch")])
async def test_merge_pr_confirms_with_the_work_branch_or_the_default_branch(tmp_path, work_branch,
                                                                            into):
    server = card_server(tmp_path, pr_open(), github=True)
    server.autopilot = {**server.autopilot, "work_branch": work_branch}
    app, server, seen = await drive(tmp_path, None, "Merge PR", "Keep (recommended)",
                                    server=server)
    confirm = seen[1][0]
    assert confirm.ask.plain_question == (
        f"Merge this pull request?\nSquash-merges the PR into {into} on GitHub and deletes the fix "
        "branch. Glyph verified this commit locally before opening the PR.")
    assert seen[1][1] == ["Keep (recommended)", "Merge"] and seen[1][2] == 0


async def test_keep_in_the_merge_pr_confirm_posts_nothing(tmp_path):
    app, server, _ = await drive(tmp_path, pr_open(), "Merge PR", "\x1b", github=True)
    assert server.posts("/x/merge-pr") == []
    app, server, _ = await drive(tmp_path / "k", pr_open(), "Merge PR", "Keep (recommended)",
                                 github=True)
    assert server.posts("/x/merge-pr") == []


async def test_merge_pr_posts_squash_and_says_synced_or_not(tmp_path):
    app, server, _ = await drive(tmp_path, pr_open(), "Merge PR", "Merge", github=True)
    assert server.posts("/x/merge-pr") == [{"strategy": "squash"}]
    assert "✓ Merged — your clone is up to date" in screen_of(app).lines
    server = card_server(tmp_path / "ns", pr_open(), github=True)
    server.merge_pr_synced = False
    app, server, _ = await drive(tmp_path / "ns", None, "Merge PR", "Merge", server=server)
    screen = screen_of(app)
    assert "! Merged (could not refresh your clone)" in screen.lines
    assert screen.fg("! Merged") == C["warn"]


@pytest.mark.parametrize("row, control, route, extra", [
    (delivered(), "Merge", "merge", ("Merge",)),
    (delivered(), "Open PR", "pr", ("Open PR",)),
    (pr_open(), "Merge PR", "merge-pr", ("Merge",)),
])
async def test_delivery_uses_the_long_timeout(tmp_path, row, control, route, extra):
    app, server, _ = await drive(tmp_path, row, control, *extra, github=control != "Merge")
    assert server.timeouts[f"{BASE}/x/{route}"] == 300


# ---- Your tasks ------------------------------------------------------------------------------------
def task(sid: str, title: str, *, part: str = "render", pr: dict | None = None) -> dict:
    """A row as server.project_session_tasks serves it."""
    return {"session_id": sid, "title": title, "part": part, "root_dir": "/r/" + part,
            "branch": f"glyph/{sid}", "default_branch": "main",
            "pr": pr or {"exists": False, "url": None}}


def tasks_server(tmp_path, tasks: list[dict], *, truncated=False, rows=None) -> FakeServer:
    server = FakeServer(tmp_path)
    server.proposals["p1"] = rows if rows is not None else [
        proposal("a1", "Tighten the CSP header", "security"),
        proposal("a2", "Unused import", "bugfix", "failed")]
    server.session_tasks["p1"] = {"ok": True, "tasks": tasks, "examined": 25 if truncated else 3,
                                  "total_sessions": 40 if truncated else 3,
                                  "truncated": truncated}
    return server


async def test_your_tasks_are_listed_first_and_numbered_before_the_board(tmp_path):
    server = tasks_server(tmp_path, [
        task("s1", "Add dark mode"),
        task("s2", "", part="", pr={"exists": True, "url": "https://github.com/o/r/pull/3"})])
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        await run_keys(app, pipe, "/improve\r", "/exit\r")
    screen = screen_of(app)
    lines = screen.lines
    at = lines.index("YOUR TASKS — ASKED FOR IN A SESSION (2)")
    assert lines[at + 1:at + 3] == ["1  ◆ Add dark mode · glyph/s1 · render",
                                    "2  ◆ (untitled session) · glyph/s2 · PR opened"]
    assert any(ln.startswith("3  ✗ bugfix · Unused import") for ln in lines)
    assert any(ln.startswith("4  ○ security · Tighten the CSP header") for ln in lines)
    assert screen.fg("YOUR TASKS") == C["dim"]
    assert [r.get("_kind") for r in app._improve_rows] == ["task", "task", None, None]


async def test_a_truncated_task_list_says_so(tmp_path):
    server = tasks_server(tmp_path, [task("s1", "Add dark mode")], truncated=True)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        await run_keys(app, pipe, "/improve all\r", "/exit\r")
    lines = screen_of(app).lines
    at = lines.index("YOUR TASKS — ASKED FOR IN A SESSION (1)")
    assert lines[at + 1] == ("checked the 25 most recently active sessions of 40 — older sessions "
                             "were not examined")
    assert screen_of(app).fg("checked the 25") == C["dim"]


async def test_board_and_tasks_are_read_concurrently(tmp_path):
    server = tasks_server(tmp_path, [task("s1", "Add dark mode")])
    server.improve_delay = 0.2
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        await run_keys(app, pipe, "/improve\r", "/exit\r")
    assert server.improve_peak == 3                   # the board, the tasks, the sweep markers
    assert server.timeouts["/api/projects/p1/improve/session-tasks"] == 300


async def test_open_pr_on_a_task_posts_its_part_verbatim_even_empty(tmp_path):
    for part, n in (("render", 1), ("", 1)):
        server = tasks_server(tmp_path / (part or "none"), [task("s1", "Add dark mode", part=part)])
        seen: list = []
        with create_pipe_input() as pipe:
            app = make_app(server, tmp_path / (part or "none"), pt_input=pipe)
            await run_keys(app, pipe, "/improve\r", "/improve 1\r",
                           pick(app, pipe, seen, "Open PR"), pick(app, pipe, seen, "Open PR"),
                           at_prompt_(app), "/exit\r")
        assert seen[0][1] == ["Open PR", "Open session"]
        assert server.posts("/api/sessions/s1/deliver") == [{"part": part, "open_issue": False}]
        assert server.timeouts["/api/sessions/s1/deliver"] == 300
        assert "✓ PR opened: https://github.com/o/r/pull/11" in screen_of(app).lines
    server = tasks_server(tmp_path / "d", [task("s1", "Add dark mode")])
    server.deliver_answer = {"ok": True}
    seen = []
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path / "d", pt_input=pipe)
        await run_keys(app, pipe, "/improve\r", "/improve 1\r",
                       pick(app, pipe, seen, "Open PR"), pick(app, pipe, seen, "Open PR"),
                           at_prompt_(app), "/exit\r")
    assert "✓ Delivered" in screen_of(app).lines
    server = tasks_server(tmp_path / "e", [task("s1", "Add dark mode")])
    server.deliver_answer = {"ok": False, "error": "'render' has uncommitted changes — commit them"}
    seen = []
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path / "e", pt_input=pipe)
        await run_keys(app, pipe, "/improve\r", "/improve 1\r",
                       pick(app, pipe, seen, "Open PR"), pick(app, pipe, seen, "Open PR"),
                           at_prompt_(app), "/exit\r")
    assert "✗ 'render' has uncommitted changes — commit them" in screen_of(app).lines


def at_prompt_(app):
    async def go():
        await at_prompt(app)
    return go


async def test_a_task_with_a_pr_offers_only_open_session(tmp_path):
    url = "https://github.com/o/r/pull/3"
    server = tasks_server(tmp_path, [task("s1", "Add dark mode", pr={"exists": True, "url": url})])
    server.sessions["p1"] = [{"id": "s1", "project_id": "p1", "title": "Add dark mode",
                              "status": "done"}]
    seen: list = []
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        await run_keys(app, pipe, "/improve\r", "/improve 1\r",
                       pick(app, pipe, seen, "Open session"), at_prompt_(app), "/exit\r")
    assert seen[0][1] == ["Open session"]
    assert f"PR  {url}" in screen_of(app).lines
    assert app.session_id == "s1" and "Opened · Add dark mode" in screen_of(app).lines
    assert server.posts("/deliver") == []


async def test_a_task_delivered_meanwhile_is_said_to_be_gone(tmp_path):
    server = tasks_server(tmp_path, [task("s1", "Add dark mode")])
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def delivered_elsewhere():
            await until(lambda: len(app._improve_rows) == 3)
            server.session_tasks["p1"]["tasks"] = []
            await at_prompt(app)

        await run_keys(app, pipe, "/improve\r", delivered_elsewhere, "/improve 1\r", "/exit\r")
    assert "Add dark mode is no longer waiting" in screen_of(app).lines


async def test_completion_lists_the_tasks_titles(tmp_path):
    from glyph.cli_session.app import slash_completions
    server = tasks_server(tmp_path, [task("s1", "Add dark mode"), task("s2", "")])
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        await run_keys(app, pipe, "/improve\r", "/exit\r")
    got = slash_completions("/improve ", app=app)
    assert got[1:3] == [("1", "Add dark mode"), ("2", "(untitled session)")]


async def test_a_board_with_no_tasks_lists_as_before(tmp_path):
    """No tasks: `/improve` prints exactly B2's listing — no heading, the numbers from 1."""
    server = tasks_server(tmp_path, [])
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        await run_keys(app, pipe, "/improve\r", "/exit\r")
    lines = screen_of(app).lines
    assert "YOUR TASKS" not in "\n".join(lines)
    assert any(ln.startswith("1  ✗ bugfix · Unused import") for ln in lines)


def test_the_delivery_routes_are_covered_by_the_cli():
    base = "/api/projects/{project_id}/improve/proposals/{proposal_id}"
    for act in ("merge", "pr", "merge-pr"):
        assert CLI_COVERED[("POST", f"{base}/{act}")] == "glyph (inline) /improve"
    assert CLI_COVERED[("GET", "/api/projects/{project_id}/improve/session-tasks")] == \
        "glyph (inline) /improve"
    assert CLI_COVERED[("POST", "/api/sessions/{session_id}/deliver")] == \
        "glyph deliver <session> PART; glyph (inline) /improve"


def test_improve_module_exposes_the_long_bound():
    assert improve.LONG_SECONDS == 300


# ---- the final fix round: nothing lands or pushes on one Enter -----------------------------------
@pytest.mark.parametrize("row, github, control, route, question, body", [
    (delivered(), False, "Merge", "merge", "Merge this fix?",
     "Merges its verified branch into your current branch."),
    (delivered(), True, "Open PR", "pr", "Open a pull request for this fix?",
     "Pushes its verified branch to GitHub and opens a PR."),
    (init("review"), False, "Accept", "accept", "Accept this initiative?",
     "Merge the branch into your current branch"),
    (init("review"), True, "Accept (PR)", "accept", "Accept this initiative?",
     "Push the branch and open a PR"),
    (pr_open(), True, "Merge PR", "merge-pr", "Merge this pull request?", None),
])
async def test_every_landing_or_push_confirms_and_enter_posts_nothing(tmp_path, row, github,
                                                                      control, route, question,
                                                                      body):
    """Review I3: a landing decision can be the highlighted first one on a card; one Enter must
    never merge or push. Each confirms with Keep (recommended) first and highlighted."""
    app, server, seen = await drive(tmp_path, row, control, "\r", github=github)
    confirm, options, selected = seen[1]
    assert options[0] == "Keep (recommended)" and selected == 0 and options[1] == \
        ("Merge" if route == "merge-pr" else control)
    assert confirm.ask.label == question
    if body:
        assert confirm.ask.plain_question == f"{question}\n{body}"
    assert server.posts(f"/x/{route}") == []


async def test_a_session_tasks_open_pr_confirms_first(tmp_path):
    server = tasks_server(tmp_path, [task("s1", "Add dark mode")])
    seen: list = []
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        await run_keys(app, pipe, "/improve\r", "/improve 1\r",
                       pick(app, pipe, seen, "Open PR"), pick(app, pipe, seen, "\r"),
                       at_prompt_(app), "/exit\r")
    confirm, options, selected = seen[1]
    assert confirm.ask.plain_question == ("Open a pull request for this session's work?\n"
                                          "Pushes glyph/s1 to GitHub and opens a PR.")
    assert options == ["Keep (recommended)", "Open PR"] and selected == 0
    assert server.posts("/api/sessions/s1/deliver") == []
