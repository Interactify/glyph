"""The rest of an Improve card, inline: its menu, and an initiative's Build / Accept / Reject (plan
CLI B3, Task 3).

`decisions` offers every control the web's card offers (ImprovePanel.tsx:849-990), with its label
and under its condition. Each control sends the web's request and says the web's words. The fake
gateway (test_cli_session.py) answers each route the way server.py does. What the person sees is
asserted on the replayed screen.
"""
from __future__ import annotations

import pytest
from prompt_toolkit.input import create_pipe_input

from glyph.cli_session import improve
from glyph.cli_session.render import diff_lines
from glyph.cli_session.theme import load_theme
from tests.backend.test_cli_improve import proposal
from tests.backend.test_cli_parity import CLI_COVERED, UI_ONLY
from tests.backend.test_cli_session import (FIXTURES, DOWN, FakeServer, at_prompt, make_app,
                                            run_keys, screen_of, until)

THEME = load_theme(themes_dir=FIXTURES / "absent")
C = THEME.colors
BASE = "/api/projects/p1/improve/proposals"
FINDINGS = {"status": "findings", "session_id": "rv1" + "0" * 29,
            "findings": [{"severity": "important", "file": "a.py", "line": 3, "what": "x"}]}


def init(status="proposed", **source) -> dict:
    return proposal("x", "Dark mode", "initiative", status, source=source)


def labels(row, github=False) -> list[str]:
    return [label for _, label in improve.decisions(row, github=github)]


# ---- the conditions -----------------------------------------------------------------------------
@pytest.mark.parametrize("row, github, want", [
    # a finding, by status
    (proposal("x", "t"), False, ["Fix", "Explore", "Not now", "Dismiss"]),
    (proposal("x", "t"), True, ["Fix", "Explore", "File as issue", "Not now", "Dismiss"]),
    (proposal("x", "t", source={"issue_number": 12}), True,
     ["Fix", "Explore", "Not now", "Dismiss"]),
    (proposal("x", "t", "bugfix", "failed"), False,
     ["Retry", "Explore", "Take over", "Queue again", "View diff", "Dismiss"]),
    (proposal("x", "t", "bugfix", "failed", source={"fix_session_id": "f1"}), False,
     ["Retry", "Explore", "Take over", "Queue again", "View diff", "Fix log", "Dismiss"]),
    (proposal("x", "t", "bugfix", "needs_manual"), False,
     ["Retry", "Explore", "Queue again", "View diff", "Dismiss"]),
    (proposal("x", "t", "bugfix", "in_progress"), False, ["Release", "Dismiss"]),
    (proposal("x", "t", "bugfix", "in_progress", source={"fix_session_id": "f1"}), False,
     ["Release", "Dismiss"]),
    (proposal("x", "t", "bugfix", "delivered"), False,
     ["Merge", "Review", "Queue again", "View diff", "Dismiss"]),
    (proposal("x", "t", "bugfix", "delivered"), True,
     ["Open PR", "Review", "Queue again", "View diff", "File as issue", "Dismiss"]),
    (proposal("x", "t", "bugfix", "delivered", source={"review": {"status": "clean",
                                                                  "session_id": "r1"}}), False,
     ["Merge", "Review again", "Queue again", "View diff", "Review log", "Dismiss"]),
    (proposal("x", "t", "bugfix", "delivered", source={"review": FINDINGS}), False,
     ["Fix findings", "Merge", "Review again", "Queue again", "View diff", "Review log",
      "Dismiss"]),
    (proposal("x", "t", "bugfix", "delivered", source={"plan_done": True}), False, ["Dismiss"]),
    (proposal("x", "t", "bugfix", "delivered", path="plan",
              source={"plan_done": True, "plan_session_id": "pl1"}), False,
     ["Open the plan", "Dismiss"]),
    (proposal("x", "t", "bugfix", "merged"), False, ["View diff", "Dismiss"]),
    (proposal("x", "t", "bugfix", "pr_open"), False, ["Queue again", "View diff", "Dismiss"]),
    (proposal("x", "t", "bugfix", "pr_open"), True,
     ["Merge PR", "Queue again", "View diff", "File as issue", "Dismiss"]),
    (proposal("x", "t", "bugfix", "deferred"), False, ["Bring back", "Dismiss"]),
    (proposal("x", "t", "bugfix", "deferred", path="plan"), False,
     ["Plan", "Bring back", "Dismiss"]),
    (proposal("x", "t", "bugfix", "planned", path="plan"), False,
     ["Planned — open the plan", "Dismiss"]),
    (proposal("x", "t", source={"explore": {"status": "reported", "session_id": "e1"}}), False,
     ["Fix", "Explore again", "Investigation log", "Not now", "Dismiss"]),
    (proposal("x", "t", "bugfix", "accepted"), False, ["Dismiss"]),
    # an initiative
    (init(), False, ["Build", "Not now", "Dismiss"]),
    (init(), True, ["Build", "Not now", "Dismiss"]),                   # never filed as an issue
    (init("review"), False, ["Accept", "Reject", "View diff", "Dismiss"]),
    (init("review", fix_session_id="b1"), True,
     ["Accept (PR)", "Reject", "View diff", "Build log", "Dismiss"]),
    (init("improving", fix_session_id="b1"), False,
     ["Accept", "Reject", "View diff", "Build log", "Dismiss"]),
    (init("in_progress", fix_session_id="b1"), False, ["Release", "Build log", "Dismiss"]),
    (init("failed", fix_session_id="b1"), False,
     ["Rebuild", "View diff", "Build log", "Dismiss"]),
    (init("accepted"), False, ["Dismiss"]),
    (init("rejected"), False, ["Dismiss"]),
])
def test_decisions_follow_the_webs_conditions(row, github, want):
    assert labels(row, github) == want


def test_file_as_issue_is_not_offered_without_github_or_with_an_issue():
    row = proposal("x", "t", "bugfix", "failed")
    assert "File as issue" not in labels(row, github=False)
    assert "File as issue" in labels(row, github=True)
    row["source"]["issue_number"] = 7
    assert "File as issue" not in labels(row, github=True)
    assert "File as issue" not in labels(init("review"), github=True)


# ---- driving a card --------------------------------------------------------------------------
def card_server(tmp_path, row: dict, *, github=False) -> FakeServer:
    server = FakeServer(tmp_path)
    server.proposals["p1"] = [row]
    server.improve_github = github
    return server


def pick(app, pipe, seen: list, answer):
    """Answer the next picker: `answer` is text to type, or an option's label to move to."""
    async def go():
        await until(lambda: app._picker is not None and app._picker.ready
                    and app._picker not in [p for p, *_ in seen])
        picker = app._picker
        seen.append((picker, list(picker.ask.options), picker.selected))
        if answer in picker.ask.options:
            i = picker.ask.options.index(answer)
            pipe.send_text(DOWN * ((i - picker.selected) % len(picker.ask.options)) + "\r")
        else:
            pipe.send_text(answer)
        await until(lambda: app._picker is not picker)
    return go


async def drive(tmp_path, row, *answers, github=False, server=None, after=()):
    """`/improve all` (a landed or set-aside card is listed there), open the one card, then
    answer each picker in turn."""
    server = server or card_server(tmp_path, row, github=github)
    seen: list = []
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def answering():
            for a in answers:
                await pick(app, pipe, seen, a)()
            await at_prompt(app)

        await run_keys(app, pipe, "/improve all\r", "/improve 1\r", answering, *after, "/exit\r")
    return app, server, seen


ACTIONS = [
    # (row, the control, route, the success line, the fallback refusal)
    (proposal("x", "t", "bugfix", "delivered"), "Review", "review",
     None, "✗ Could not start the review"),
    (proposal("x", "t", "bugfix", "delivered", source={"review": FINDINGS}), "Fix findings",
     "fix-findings", None, "✗ Could not start the fix"),
    (proposal("x", "t", "bugfix", "failed"), "Take over", "takeover",
     None, "✗ Could not open a takeover session"),
    (init(), "Build", "build", None, "✗ Could not start the build"),
    (init("failed"), "Rebuild", "build", None, "✗ Could not start the build"),
    (proposal("x", "t", "bugfix", "failed"), "Queue again", "requeue",
     "✓ Back in the queue — the next autopilot shift will take it",
     "✗ Could not put it back in the queue"),
    (proposal("x", "t", "bugfix", "in_progress"), "Release", "requeue",
     "✓ Back in the queue — the next autopilot shift will take it",
     "✗ Could not put it back in the queue"),
    (proposal("x", "t", "bugfix", "deferred"), "Bring back", "requeue",
     "✓ Back on the board, waiting for your decision", "✗ Could not bring it back"),
    (init("review"), "Accept", "accept", "✓ delivered to branch", "✗ Could not accept"),
]


@pytest.mark.parametrize("row, control, route, done, fallback", ACTIONS)
async def test_each_action_posts_the_webs_request_and_says_its_words(tmp_path, row, control,
                                                                     route, done, fallback):
    stay = ("Stay here (recommended)",) if done is None else ()
    confirm = (control,) if route == "accept" else ()           # it lands: confirmed first
    app, server, _ = await drive(tmp_path, dict(row, source=dict(row["source"])), control,
                                 *confirm, *stay)
    assert server.posts(f"/x/{route}") == [None]                     # no body, as the web sends
    lines = screen_of(app).lines
    if done is None:
        prefix = {"review": "Review started", "fix-findings": "Fix started",
                  "takeover": "A session to take this over", "build": "Building"}[route]
        assert any(ln.startswith(f"{prefix} · session i1") for ln in lines), lines
    else:
        assert done in lines
        assert screen_of(app).fg(done) == C["ok"]
    # the server's own refusal, then the web's fallback when it gives none
    for n, (answer, said) in enumerate(((
            {"ok": False, "error": "not now: a shift is running"},
            "✗ not now: a shift is running"), ({"ok": False}, fallback))):
        server = card_server(tmp_path / str(n), dict(row, source=dict(row["source"])))
        server.improve_answers[route] = answer
        app, server, _ = await drive(tmp_path / str(n), row, control, *confirm, server=server)
        assert said in screen_of(app).lines
        assert screen_of(app).fg(said) == C["error"]


async def test_every_post_uses_the_long_timeout_under_a_spinner(tmp_path):
    from glyph.cli_session import improve_actions
    app, server, _ = await drive(tmp_path, proposal("x", "t", "bugfix", "failed"), "Queue again")
    assert server.timeouts[f"{BASE}/x/requeue"] == improve_actions.LONG_SECONDS == 300


async def test_review_and_takeover_offer_the_new_session(tmp_path):
    server = card_server(tmp_path, proposal("x", "t", "bugfix", "failed"))
    seen: list = []
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def take_over_and_open():
            await pick(app, pipe, seen, "Take over")()
            await pick(app, pipe, seen, "Open it")()
            sid = server.proposals["p1"][0]["source"]["fix_session_id"]
            await until(lambda: app.session_id == sid and app.mode == "turn")
            server.push({"type": "run_finished", "session_id": sid},
                        {"type": "session_status", "session_id": sid, "status": "done"})
            await at_prompt(app)

        await run_keys(app, pipe, "/improve\r", "/improve 1\r", take_over_and_open, "/exit\r")
    assert seen[1][1] == ["Open it", "Stay here (recommended)"] and seen[1][2] == 1
    assert server.posts("/x/takeover") == [None]
    lines = screen_of(app).lines
    assert any(ln.startswith("A session to take this over · session i1") for ln in lines)
    assert "Opened · Take over: t" in lines


async def test_queue_again_on_a_delivered_fix_confirms_and_keep_posts_nothing(tmp_path):
    row = proposal("x", "t", "bugfix", "delivered")
    app, server, seen = await drive(tmp_path, row, "Queue again", "Keep (recommended)")
    confirm = seen[1]
    assert confirm[0].ask.label == "Make this fix again?"
    assert confirm[0].ask.plain_question == (
        "Make this fix again?\nThis fix already passed the gate. Putting it back in the queue "
        "discards it and builds it again from the current branch — useful when it was cut before "
        "a sibling fix landed.")
    assert confirm[1] == ["Keep (recommended)", "Make it again"] and confirm[2] == 0
    assert server.posts("/x/requeue") == []
    app, server, _ = await drive(tmp_path / "again", row, "Queue again", "Make it again")
    assert server.posts("/x/requeue") == [None]


async def test_release_and_bring_back_do_not_confirm(tmp_path):
    for status, control in (("in_progress", "Release"), ("deferred", "Bring back")):
        app, server, seen = await drive(tmp_path / status, proposal("x", "t", "bugfix", status),
                                        control)
        assert len(seen) == 1 and server.posts("/x/requeue") == [None]


async def test_a_release_the_server_refuses_says_its_reason(tmp_path):
    server = card_server(tmp_path, proposal("x", "t", "bugfix", "in_progress"))
    server.lease_live = True
    app, server, _ = await drive(tmp_path, None, "Release", server=server)
    assert "✗ this fix is still running — pause it before releasing it" in screen_of(app).lines


async def test_reject_confirms_first(tmp_path):
    app, server, seen = await drive(tmp_path, init("review"), "Reject", "Keep (recommended)")
    assert seen[1][0].ask.plain_question == "Reject this initiative?\nDiscard the feature branch"
    assert seen[1][1] == ["Keep (recommended)", "Reject"] and seen[1][2] == 0
    assert server.posts("/x/reject") == []
    app, server, _ = await drive(tmp_path / "yes", init("review"), "Reject", "Reject")
    assert server.posts("/x/reject") == [None]
    assert "✓ Rejected — branch discarded" in screen_of(app).lines


async def test_accept_on_a_github_project_says_the_pr(tmp_path):
    app, server, seen = await drive(tmp_path, init("review"), "Accept (PR)", "Accept (PR)",
                                    github=True)
    assert "✓ PR opened: https://github.com/o/r/pull/7" in screen_of(app).lines


async def test_file_as_issue_says_filed_or_linked(tmp_path):
    app, server, _ = await drive(tmp_path, proposal("x", "t"), "File as issue", github=True)
    assert server.posts("/x/issue") == [None]
    assert "✓ Filed issue #42" in screen_of(app).lines
    server = card_server(tmp_path / "dup", proposal("x", "t"), github=True)
    server.improve_answers["issue"] = {"ok": True, "issue_number": 9, "deduped": True,
                                       "issue_url": "https://github.com/o/r/issues/9"}
    app, server, _ = await drive(tmp_path / "dup", None, "File as issue", server=server)
    assert "✓ Linked to existing issue #9" in screen_of(app).lines


# ---- the diff -------------------------------------------------------------------------------------
DIFF = "\n".join(["diff --git a/x.py b/x.py", "index 1..2 100644", "--- a/x.py", "+++ b/x.py",
                  "@@ -1,2 +1,2 @@", " keep", "-old", "+new"])


def test_the_diff_is_coloured_and_capped_with_a_truthful_count():
    lines = diff_lines(DIFF, THEME, limit=400, empty="(no diff)", more="… {k} more lines")
    roles = {t.plain: t.style for t in lines}
    assert roles["diff --git a/x.py b/x.py"] == THEME.style("dim")
    assert roles["--- a/x.py"] == THEME.style("dim") and roles["+++ b/x.py"] == THEME.style("dim")
    assert roles["@@ -1,2 +1,2 @@"] == THEME.style("accent")
    assert roles["-old"] == THEME.style("error") and roles["+new"] == THEME.style("ok")
    long = "\n".join(f"+line {i}" for i in range(405))
    capped = diff_lines(long, THEME, limit=400, empty="(no diff)", more="… {k} more lines")
    assert len(capped) == 401 and capped[-1].plain == "… 5 more lines"
    assert [t.plain for t in diff_lines("", THEME, limit=400, empty="(no diff)",
                                        more="")] == ["(no diff)"]


async def test_view_diff_prints_the_branchs_diff(tmp_path):
    server = card_server(tmp_path, proposal("x", "t", "bugfix", "merged"))
    server.diffs["x"] = DIFF
    app, server, _ = await drive(tmp_path, None, "View diff", server=server)
    screen = screen_of(app)
    assert "+new" in screen.lines and screen.fg("+new") == C["ok"]
    assert screen.fg("-old") == C["error"]
    assert ("GET", f"{BASE}/x/diff", None) in server.requests
    server = card_server(tmp_path / "e", proposal("x", "t", "bugfix", "merged"))
    app, server, _ = await drive(tmp_path / "e", None, "View diff", server=server)
    assert "(no diff)" in screen_of(app).lines


# ---- a log --------------------------------------------------------------------------------------
async def test_a_log_switches_to_that_session_and_follows_a_running_one(tmp_path):
    server = card_server(tmp_path, proposal("x", "t", "bugfix", "failed",
                                            source={"fix_session_id": "f" + "0" * 31}))
    server.sessions["p1"] = [{"id": "f" + "0" * 31, "project_id": "p1", "title": "Fix: t",
                              "status": "running"}]
    seen: list = []
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def following():
            await pick(app, pipe, seen, "Fix log")()
            await until(lambda: app.mode == "turn")          # a running session is followed
            server.push({"type": "run_finished", "session_id": "f" + "0" * 31},
                        {"type": "session_status", "session_id": "f" + "0" * 31,
                         "status": "done"})
            await at_prompt(app)

        await run_keys(app, pipe, "/improve\r", "/improve 1\r", following, "/exit\r")
    assert app.session_id == "f" + "0" * 31
    assert "Opened · Fix: t" in screen_of(app).lines


# ---- what the card prints -------------------------------------------------------------------------
def test_initiative_detail_shows_why_built_and_screenshot_count():
    from glyph.cli_session.render import proposal_lines
    row = init("review", summary="Added a theme toggle", review_shots=["home", "settings"])
    row["rationale"] = "People asked for it"
    text = [t.plain for t in proposal_lines(row, THEME)]
    assert "Why:  People asked for it" in text and "Built:  Added a theme toggle" in text
    assert "2 screenshots — in the app" in text
    assert text[-1] == ("View diff to see the change · Accept to merge/PR · Reject to discard "
                        "the branch")
    assert "Why  People asked for it" not in text                   # said once
    none = [t.plain for t in proposal_lines(init("review"), THEME)]
    assert "No screenshots yet" in none


def test_pr_and_issue_links_are_printed_not_offered():
    from glyph.cli_session.render import proposal_lines
    row = proposal("x", "t", "bugfix", "pr_open",
                   source={"pr_url": "https://github.com/o/r/pull/3", "issue_number": 5,
                           "issue_url": "https://github.com/o/r/issues/5"})
    text = [t.plain for t in proposal_lines(row, THEME, github=True)]
    assert "PR  https://github.com/o/r/pull/3" in text
    assert "Issue #5  https://github.com/o/r/issues/5" in text
    assert not any("Open the PR" in label or label.startswith("Issue")
                   for label in labels(row, github=True))
    assert "Issue #5  https://github.com/o/r/issues/5" not in [
        t.plain for t in proposal_lines(row, THEME, github=False)]


async def test_a_card_with_dismiss_alone_opens_on_keep(tmp_path):
    app, server, seen = await drive(tmp_path, proposal("x", "t", "bugfix", "accepted"), "\x1b")
    assert seen[0][1] == ["Keep (recommended)", "Dismiss"] and seen[0][2] == 0


def test_the_card_routes_are_covered_by_the_cli():
    base = "/api/projects/{project_id}/improve/proposals/{proposal_id}"
    for method, act in (("POST", "review"), ("POST", "fix-findings"), ("POST", "takeover"),
                        ("POST", "requeue"), ("POST", "issue"), ("GET", "diff"),
                        ("POST", "build"), ("POST", "accept"), ("POST", "reject")):
        assert CLI_COVERED.get((method, f"{base}/{act}")) == "glyph (inline) /improve", act
        assert (method, f"{base}/{act}") not in UI_ONLY
    for method, act in (("POST", "preview"), ("GET", "shot/{label}.png")):
        assert (method, f"{base}/{act}") in UI_ONLY

