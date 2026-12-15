"""The board's own controls inline: Scan, Sweep, Clear and the Swept row on `/improve`, and the
autopilot bar as `/autopilot` (plan CLI B3, Task 5).

The fake gateway answers each route the way server.py does (improve_scan, improve_sweep,
improve_sweep_markers, improve_unsweep, improve_autopilot, autopilot_commit_uncommitted,
set_autopilot_delivery, autopilot_diff / merge / open_pr).
"""
from __future__ import annotations

import time

import pytest
from prompt_toolkit.input import create_pipe_input

from glyph.cli_session.improve_actions import scan_message
from glyph.cli_session.theme import load_theme
from tests.backend.test_cli_improve import proposal
from tests.backend.test_cli_improve_card import pick
from tests.backend.test_cli_parity import CLI_COVERED, UI_ONLY
from tests.backend.test_cli_session import (FIXTURES, FakeServer, at_prompt, make_app, run_keys,
                                            screen_of)

THEME = load_theme(themes_dir=FIXTURES / "absent")
C = THEME.colors
IMP = "/api/projects/p1/improve"
VERIFIABLE = ["build", "bugfix", "security", "dependencies", "performance"]


def board_server(tmp_path, rows=None, **autopilot) -> FakeServer:
    server = FakeServer(tmp_path)
    server.proposals["p1"] = rows if rows is not None else [
        proposal("a1", "Unused import", "bugfix", part="render"),
        proposal("a2", "Shadowed name", "bugfix", part="api"),
        proposal("a3", "Weak hash", "security", part="api"),
        proposal("a4", "Old lodash", "dependencies")]
    server.autopilot.update(autopilot)
    return server


async def run(tmp_path, server, *steps):
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        seen: list = []
        resolved = [s(app, pipe, seen) if callable(s) else s for s in steps]
        await run_keys(app, pipe, *resolved, "/exit\r")
    return app, seen


def answers(*texts):
    """A step answering the next pickers in turn, then waiting for the prompt."""
    def make(app, pipe, seen):
        async def go():
            for t in texts:
                await pick(app, pipe, seen, t)()
            await at_prompt(app)
        return go
    return make


# ---- Scan -------------------------------------------------------------------------------------------
async def test_scan_posts_the_verifiable_categories_by_default(tmp_path):
    server = board_server(tmp_path)
    app, _ = await run(tmp_path, server, "/improve scan\r", "/improve scan bugfix security\r")
    assert server.posts(f"{IMP}/scan") == [{"categories": VERIFIABLE},
                                           {"categories": ["bugfix", "security"]}]


@pytest.mark.parametrize("scanned, said", [
    ({"shown": 4, "dropped_severity": 2, "dropped_cap": 1, "dropped_swept": 3},
     "Found 4 proposals (3 hidden — low severity / per-category cap; 3 suppressed by a sweep "
     "marker)"),
    ({"shown": 0, "dropped_severity": 0, "dropped_cap": 0, "dropped_swept": 5},
     "No new proposals (5 suppressed by a sweep marker)"),
    ({"shown": 0, "dropped_severity": 0, "dropped_cap": 0, "dropped_swept": 0},
     "No proposals found"),
    ({"shown": 2, "dropped_severity": 0, "dropped_cap": 0, "dropped_swept": 0},
     "Found 2 proposals"),
])
def test_scan_says_found_none_new_or_none_like_the_web(scanned, said):
    assert scan_message({"ok": True, "scanned": {"total": 9, **scanned}, "proposals": []}) == said


async def test_scan_uses_the_scan_timeout_under_a_spinner_then_lists_the_board(tmp_path):
    server = board_server(tmp_path)
    server.scan_answer["scanned"]["shown"] = 4
    app, _ = await run(tmp_path, server, "/improve scan\r")
    assert server.timeouts[f"{IMP}/scan"] == 600
    lines = screen_of(app).lines
    at = lines.index("✓ Found 4 proposals")
    assert "BUGFIX (2)" in lines[at:]                               # the board again, after it
    assert screen_of(app).fg("✓ Found") == C["ok"]


async def test_an_unknown_scan_category_posts_nothing(tmp_path):
    server = board_server(tmp_path)
    app, _ = await run(tmp_path, server, "/improve scan bugfix ux\r")
    assert server.posts(f"{IMP}/scan") == []
    assert ("✗ No category ux — build, bugfix, security, dependencies, performance"
            in screen_of(app).lines)


# ---- Sweep, Clear, the Swept row ------------------------------------------------------------------
async def test_sweep_offers_one_choice_per_category_and_part_on_the_board(tmp_path):
    server = board_server(tmp_path)
    app, seen = await run(tmp_path, server, "/improve\r", "/improve sweep\r", answers("\x1b"))
    assert seen[0][1] == ["Sweep bugfix render", "Sweep bugfix api", "Sweep security api"]
    assert server.posts(f"{IMP}/sweep") == []


async def test_sweep_confirms_with_the_webs_body(tmp_path):
    server = board_server(tmp_path)
    app, seen = await run(tmp_path, server, "/improve\r", "/improve sweep\r",
                          answers("Sweep bugfix api", "Keep (recommended)"))
    confirm = seen[1][0]
    assert confirm.ask.plain_question == (
        "Sweep bugfix in api?\nDeclares every current finding, in a file unchanged since right "
        "now, dealt with — future scans stop reporting them. A file touched again after this "
        "keeps reporting normally, and this never affects dependencies or build findings.")
    assert seen[1][1] == ["Keep (recommended)", "Sweep"] and seen[1][2] == 0
    assert server.posts(f"{IMP}/sweep") == []


async def test_sweep_reports_the_short_commit(tmp_path):
    server = board_server(tmp_path)
    app, seen = await run(tmp_path, server, "/improve sweep security api\r", answers("Sweep"))
    assert server.posts(f"{IMP}/sweep") == [{"category": "security", "part": "api"}]
    assert "✓ Swept security in api as of abc1234" in screen_of(app).lines
    app, seen = await run(tmp_path / "x", board_server(tmp_path / "x"),
                          "/improve sweep dependencies\r")
    assert "✗ /improve sweep [category] [part] — bugfix, security" in screen_of(app).lines


async def test_clear_sends_the_part_as_a_query(tmp_path):
    server = board_server(tmp_path)
    app, _ = await run(tmp_path, server, "/improve clear bugfix render\r",
                       "/improve clear security\r")
    assert server.deletes(f"{IMP}/sweep/bugfix") == 1
    assert server.queries[f"{IMP}/sweep/security"] == "part="
    lines = screen_of(app).lines
    assert "✓ Cleared the bugfix (render) sweep marker" in lines
    assert "✓ Cleared the security sweep marker" in lines
    server = board_server(tmp_path / "q")
    app, _ = await run(tmp_path / "q", server, "/improve clear bugfix my part\r")
    assert server.queries[f"{IMP}/sweep/bugfix"] == "part=my%20part"


async def test_the_swept_row_is_listed(tmp_path):
    server = board_server(tmp_path)
    server.markers = [{"category": "bugfix", "part": "render", "commit": "abc1234ffff",
                       "swept_at": 0},
                      {"category": "security", "part": "", "commit": "9f8e7d6aaaa", "swept_at": 0}]
    app, _ = await run(tmp_path, server, "/improve\r")
    screen = screen_of(app)
    line = ("Swept  bugfix (render) @ abc1234 · security @ 9f8e7d6 — /improve clear <category> "
            "[part]")
    assert line in screen.lines and screen.fg("Swept  bugfix") == C["dim"]
    assert screen.lines.index(line) < screen.lines.index("BUGFIX (2)")


# ---- /autopilot -----------------------------------------------------------------------------------
async def test_autopilot_status_line_is_the_webs(tmp_path):
    server = board_server(tmp_path, state="running", fixed=3, failed=1, branch="improve/autopilot",
                          last_error="ruff is not installed", delivery="ship")
    server.improve_github = True
    app, _ = await run(tmp_path, server, "/autopilot\r")
    lines = screen_of(app).lines
    at = lines.index("Autopilot running · ✓ 3 · ✗ 1 · improve/autopilot")
    assert lines[at + 1] == "! ruff is not installed"
    assert lines[at + 2] == "Open and merge a PR for each fix · on"
    assert screen_of(app).fg("! ruff") == C["warn"]
    server = board_server(tmp_path / "off")
    app, _ = await run(tmp_path / "off", server, "/autopilot\r")
    lines = screen_of(app).lines
    assert "Autopilot off · ✓ 0 · ✗ 0" in lines
    assert not any("Open and merge" in ln for ln in lines)          # not a GitHub project


async def test_autopilot_log_shows_the_last_ten_lines(tmp_path):
    server = board_server(tmp_path)
    t0 = time.mktime((2026, 9, 25, 14, 3, 0, 0, 0, -1))
    server.autopilot_log = [{"t": t0 + i, "text": f"line {i}", "session_id": None,
                             "kind": "info"} for i in range(12)]
    server.autopilot_log[-1] = {"t": t0 + 11, "text": "✗ Gate rejected", "kind": "error",
                                "session_id": "abcdef0123456789"}
    server.autopilot_log[-2]["kind"] = "success"
    app, _ = await run(tmp_path, server, "/autopilot\r")
    screen = screen_of(app)
    lines = screen.lines
    at = lines.index("IMPROVE ACTIVITY")
    assert lines[at + 1] == "14:03:02  line 2"
    assert lines[at + 10] == "14:03:11  ✗ Gate rejected  /resume abcdef01"
    assert "14:03:01  line 1" not in lines
    assert screen.fg("✗ Gate rejected") == C["error"] and screen.fg("line 10") == C["ok"]


UNCOMMITTED = {"ok": False, "error": "working tree not clean",
               "uncommitted": {"part": "render", "root": "/r/render",
                               "files": [{"code": "M", "path": "package-lock.json"},
                                         {"code": "??", "path": "notes.txt"}],
                               "message": "chore: commit what blocks the shift\n\n- package-lock.json"}}


async def test_start_refused_for_uncommitted_offers_commit_and_start(tmp_path):
    server = board_server(tmp_path)
    server.play_refusal = UNCOMMITTED
    app, seen = await run(tmp_path, server, "/autopilot start\r", answers("\x1b"))
    assert server.posts(f"{IMP}/autopilot") == [{"action": "play"}]
    lines = screen_of(app).lines
    at = lines.index("✗ working tree not clean")
    assert lines[at + 1] == ""                          # the card is its own block
    assert lines[at + 2:at + 9] == [
        "render has uncommitted changes, so the shift won’t start — every fix would be built on "
        "top of them. Commit them?",
        "  M package-lock.json", "  ?? notes.txt",
        "  chore: commit what blocks the shift", "", "  - package-lock.json",
        "Commits on your own branch, with your git identity and your hooks."]
    screen = screen_of(app)
    assert screen.fg("render has uncommitted") == C["warn"]
    assert screen.fg("  chore: commit") == C["dim"]
    assert seen[0][1] == ["Commit and start", "Edit the message…", "Not now"] and seen[0][2] == 0
    assert server.posts(f"{IMP}/autopilot/commit") == []


async def test_commit_posts_part_root_message_and_the_cards_paths_then_starts(tmp_path):
    server = board_server(tmp_path)
    server.play_refusal = UNCOMMITTED
    app, seen = await run(tmp_path, server, "/autopilot start\r", answers("Commit and start"))
    assert server.posts(f"{IMP}/autopilot/commit") == [{
        "part": "render", "root": "/r/render",
        "message": "chore: commit what blocks the shift\n\n- package-lock.json",
        "paths": ["package-lock.json", "notes.txt"]}]
    assert server.posts(f"{IMP}/autopilot") == [{"action": "play"}, {"action": "play"}]
    lines = screen_of(app).lines
    assert "✓ Committed 1a2b3c4" in lines and "✓ Autopilot running" in lines


async def test_a_refused_commit_keeps_the_edited_message(tmp_path):
    server = board_server(tmp_path)
    server.play_refusal = UNCOMMITTED
    server.commit_answers = [{"ok": False, "error": "pre-commit hook failed: trailing space"}]
    app, seen = await run(tmp_path, server, "/autopilot start\r",
                          answers("Edit the message…", "fix: lock file\r", "Commit and start",
                                  "Commit and start"))
    commits = server.posts(f"{IMP}/autopilot/commit")
    assert [c["message"] for c in commits] == ["fix: lock file", "fix: lock file"]
    assert "✗ pre-commit hook failed: trailing space" in screen_of(app).lines
    assert "✓ Autopilot running" in screen_of(app).lines


async def test_another_refusal_says_the_servers_error(tmp_path):
    server = board_server(tmp_path)
    server.play_refusal = {"ok": False, "error": "could not sync o/r with GitHub first: offline"}
    app, _ = await run(tmp_path, server, "/autopilot start\r")
    assert "✗ could not sync o/r with GitHub first: offline" in screen_of(app).lines
    server = board_server(tmp_path / "b")
    server.play_refusal = {"ok": False}
    app, _ = await run(tmp_path / "b", server, "/autopilot start\r", "/autopilot pause\r")
    assert "✗ Autopilot failed" in screen_of(app).lines
    assert server.posts(f"{IMP}/autopilot")[-1] == {"action": "pause"}
    assert "Autopilot paused" in screen_of(app).lines


async def test_ship_needs_github_and_lists_blocked_repos(tmp_path):
    server = board_server(tmp_path)
    app, _ = await run(tmp_path, server, "/autopilot ship on\r")
    assert "✗ Only a GitHub project can ship per fix" in screen_of(app).lines
    assert server.posts(f"{IMP}/autopilot/delivery") == []
    server = board_server(tmp_path / "gh")
    server.improve_github = True
    server.ship_blocked = ["render: its autonomy level is 'propose' — set it to 'auto'"]
    app, _ = await run(tmp_path / "gh", server, "/autopilot ship on\r", "/autopilot ship off\r")
    assert server.posts(f"{IMP}/autopilot/delivery") == [{"delivery": "ship"},
                                                        {"delivery": "branch"}]
    screen = screen_of(app)
    lines = screen.lines
    at = lines.index("! These repositories will still be delivered to a branch until they are "
                     "set to “auto”:")
    assert lines[at + 1] == "! render: its autonomy level is 'propose' — set it to 'auto'"
    assert screen.fg("! These") == C["warn"]
    assert "Open and merge a PR for each fix · off" in lines


async def test_branch_merge_or_pr_follows_github_and_refuses_while_running(tmp_path):
    server = board_server(tmp_path, branch="improve/autopilot", state="running")
    app, _ = await run(tmp_path, server, "/autopilot merge\r", "/autopilot pr\r")
    lines = screen_of(app).lines
    assert "✗ pause autopilot first" in lines
    assert "✗ This is not a GitHub project — /autopilot merge merges its branch" in lines
    assert server.posts(f"{IMP}/autopilot/merge") == [] and server.posts(f"{IMP}/autopilot/pr") == []
    server = board_server(tmp_path / "p", branch="improve/autopilot", state="paused")
    app, _ = await run(tmp_path / "p", server, "/autopilot merge\r", answers("Merge branch"))
    assert server.posts(f"{IMP}/autopilot/merge") == [None]
    assert "✓ merged into 'main'" in screen_of(app).lines
    assert server.timeouts[f"{IMP}/autopilot/merge"] == 300
    server = board_server(tmp_path / "g", branch="improve/autopilot", state="paused")
    server.improve_github = True
    app, _ = await run(tmp_path / "g", server, "/autopilot merge\r", "/autopilot pr\r",
                       answers("Open PR"))
    lines = screen_of(app).lines
    assert "✗ This is a GitHub project — /autopilot pr opens its branch as a PR" in lines
    assert "✓ PR opened: https://github.com/o/r/pull/99" in lines
    assert server.posts(f"{IMP}/autopilot/merge") == []


async def test_branch_diff_prints_it_or_says_there_is_none(tmp_path):
    server = board_server(tmp_path, branch="improve/autopilot")
    server.ap_diff = "diff --git a/x b/x\n@@ -1 +1 @@\n-a\n+b"
    app, _ = await run(tmp_path, server, "/autopilot diff\r")
    assert "+b" in screen_of(app).lines and screen_of(app).fg("+b") == C["ok"]
    server = board_server(tmp_path / "e")
    app, _ = await run(tmp_path / "e", server, "/autopilot diff\r")
    assert "(no changes on the autopilot branch)" in screen_of(app).lines


async def test_autopilot_completion_follows_github(tmp_path):
    from glyph.cli_session.app import slash_completions
    server = board_server(tmp_path)
    app, _ = await run(tmp_path, server, "/improve\r")
    assert [v for v, _ in slash_completions("/autopilot ", app=app)] == [
        "start", "pause", "ship", "diff", "merge"]
    assert [v for v, _ in slash_completions("/autopilot ship ", app=app)] == ["on", "off"]
    app._improve_github = True
    assert slash_completions("/autopilot ", app=app)[-1][0] == "pr"
    assert [v for v, _ in slash_completions("/improve s", app=app)] == ["scan", "sweep"]
    assert [v for v, _ in slash_completions("/improve sweep ", app=app)] == ["bugfix", "security"]


async def test_a_board_with_no_markers_and_no_tasks_lists_as_before(tmp_path):
    server = board_server(tmp_path)
    app, _ = await run(tmp_path, server, "/improve\r")
    lines = screen_of(app).lines
    assert not any(ln.startswith("Swept") or "YOUR TASKS" in ln for ln in lines)
    at = lines.index("BUGFIX (2)")
    assert lines[at + 1].startswith("1  ○ bugfix · Unused import")


def test_the_board_controls_are_covered_and_the_rest_named():
    base = "/api/projects/{project_id}/improve"
    for route in [("POST", f"{base}/scan"), ("POST", f"{base}/sweep"), ("GET", f"{base}/sweep"),
                  ("DELETE", f"{base}/sweep/{{category}}")]:
        assert CLI_COVERED.get(route) == "glyph (inline) /improve", route
    for route in [("POST", f"{base}/autopilot"), ("POST", f"{base}/autopilot/commit"),
                  ("POST", f"{base}/autopilot/delivery"), ("GET", f"{base}/autopilot/diff"),
                  ("POST", f"{base}/autopilot/merge"), ("POST", f"{base}/autopilot/pr")]:
        assert CLI_COVERED.get(route) == "glyph (inline) /autopilot", route
    for route in [("POST", f"{base}/fix-all"), ("POST", f"{base}/reset"),
                  ("PATCH", f"{base}/config"), ("POST", f"{base}/autopilot/categories"),
                  ("GET", f"{base}/autopilot/work-branch"), ("POST", f"{base}/autopilot/work-branch"),
                  ("POST", f"{base}/autopilot/work-branch/release"), ("POST", f"{base}/review"),
                  ("POST", f"{base}/research"), ("POST", f"{base}/design-review"),
                  ("POST", f"{base}/initiatives"), ("POST", f"{base}/audit"),
                  ("POST", f"{base}/uxwalk"), ("POST", f"{base}/usertest")]:
        assert route in UI_ONLY, route


@pytest.mark.parametrize("github, word, route, question, label", [
    (False, "merge", "merge", "Merge the autopilot branch?", "Merge branch"),
    (True, "pr", "pr", "Open a PR for the autopilot branch?", "Open PR"),
])
async def test_the_autopilot_branch_confirms_before_it_lands_or_pushes(tmp_path, github, word,
                                                                       route, question, label):
    """Review I3: `/autopilot merge` and `/autopilot pr` confirm, Keep first; Enter sends nothing."""
    server = board_server(tmp_path, branch="improve/autopilot", state="paused")
    server.improve_github = github
    app, seen = await run(tmp_path, server, f"/autopilot {word}\r", answers("\r"))
    assert seen[0][0].ask.label == question
    assert seen[0][1] == ["Keep (recommended)", label] and seen[0][2] == 0
    assert server.posts(f"{IMP}/autopilot/{route}") == []


async def test_sweep_offers_every_part_on_the_board_not_just_the_listed_rows(tmp_path):
    """Review Minor 4: /improve lists at most 30 rows; a part whose only bugfix rows fall past
    them still gets its Sweep choice, as the web draws one per part among all the items."""
    rows = [proposal(f"b{i}", f"Finding {i}", "bugfix", part="render") for i in range(35)]
    rows.append(proposal("z", "Late finding", "bugfix", part="api"))
    server = board_server(tmp_path, rows=rows)
    app, seen = await run(tmp_path, server, "/improve\r", "/improve sweep\r", answers("\x1b"))
    assert seen[0][1] == ["Sweep bugfix render", "Sweep bugfix api"]
    assert len([r for r in app._improve_rows if r.get("_kind") != "task"]) == 30
