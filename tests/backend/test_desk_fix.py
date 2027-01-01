"""The fix stage (steps 3–5 design §2–4): a reproduced finding on a Fix-on-beta repository is fixed in
Glyph's own copy; code commits, measures and proves it and chooses the track; track 2 waits for a go
from someone GitHub says may write; three rounds, then a person.

GitHub, the engine, the app and git are fakes (tests/backend/desk_fakes.py)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
import pytest_asyncio

from glyph.github.desk import IssueDesk
from glyph.github.desk_policy import DiffStats, Proof
from glyph.github.desk_report import parse_marker, render_status
from glyph.github.desk_suite import SuiteResult
from glyph.persistence.db import Database
from tests.backend.desk_fakes import NOW, FakeEngine, FakeGH, already_set_up, fake_app  # noqa: F401


def _proof(ok=True):
    return Proof(ran=True, check="npm test", failed_before=ok, passed_after=True, detail="")


@pytest_asyncio.fixture
async def env(tmp_path):
    db = await Database.connect(str(tmp_path / "t.db"))
    await db.create_project("p1", "Acme")
    await db.add_github_repo("o__r", "https://github.com/o/r", str(tmp_path / "person"), "main")
    await db.set_desk("o__r", mode="fix", scope="all", branch="beta", project_id="p1")
    gh, engine = FakeGH(), FakeEngine(db)
    copies = []

    async def checkout(mgr, repo, branch, *, home, sub=""):
        p = tmp_path / ("copy-" + sub if sub else "copy")
        p.mkdir(exist_ok=True)
        copies.append((sub, branch))
        if getattr(checkout, "fail", ""):
            from glyph.github.desk_checkout import DeskCheckoutError
            raise DeskCheckoutError(checkout.fail)
        return str(p), "base1"
    desk = IssueDesk(db, engine, {"github_bot_login": "glyph-bot", "execution_model": "srv::coder",
                                  "verification_model": "srv::judge"},
                     lambda: gh, home=str(tmp_path / "home"), start_app=fake_app, checkout=checkout,
                     clock=lambda: NOW, poll_session_s=0)
    outcome = SimpleNamespace(sha="fix1", stats=DiffStats(files=["src/a.js", "tests/a.test.js"], lines=20),
                              proof=_proof(), suite=SuiteResult())

    async def commit(path, message, *, author, files=None):
        return outcome.sha

    async def stats(path, base, head):
        return outcome.stats

    async def prove(path, base, head, check, *, run=None):
        return outcome.proof

    async def suite(path, base, head, *, run=None):
        return outcome.suite
    desk.fix.commit, desk.fix.stats, desk.fix.prove_fn, desk.fix.suite = commit, stats, prove, suite
    tested = []

    async def on_track1(mgr, repo, row, instance, **kw):
        tested.append(row["number"])
        await db.put_desk_issue(repo["slug"], row["number"], state="testing")
    desk.fix.on_track1 = on_track1
    approved = []

    async def approved_copy(mgr, repo, row):
        approved.append(row["fix_sha"])
        p = tmp_path / f"copy-fix-{row['number']}"
        p.mkdir(exist_ok=True)
        return str(p), "base2", row["fix_sha"]
    desk.fix.approved_copy = approved_copy
    desk.fix.origin_ok = lambda path, repo: True
    try:
        yield SimpleNamespace(db=db, gh=gh, engine=engine, desk=desk, outcome=outcome, tested=tested,
                              copies=copies, checkout=checkout, approved=approved)
    finally:
        await db.close()


async def run(env, times=1):
    for _ in range(times):
        await env.desk.tick()
        await env.desk.join()


async def state(env, n=1):
    return (await env.db.get_desk_issue("o__r", n))["state"]


async def stopped_why(env, n=1):
    """Why a stage stopped: in the row for the Issue desk tab, never in the issue (30/11)."""
    assert "No fix yet" in status_body(env, n)
    return (await env.db.get_desk_issue("o__r", n))["stopped_why"]


async def run_kinds(env):
    out = []
    for sid, _p, _t in env.engine.runs:
        out.append((await env.db.get_session(sid))["kind"])
    return out


def status_body(env, n=1):
    return next(c["body"] for c in reversed(env.gh.comments[n]) if parse_marker(c["body"]))


async def test_reproduced_finding_on_fix_repo_queues_a_fix(env):
    env.gh.add_issue(1)
    await run(env)
    assert await state(env) == "queued-fix"


async def test_an_issue_not_reproduced_is_solved_all_the_same(env):
    """30/11: an issue is created to be solved — a feature request goes on to the fix like a bug."""
    env.engine.report = {**env.engine.report, "reproduced": False, "question": "Which page?"}
    env.gh.add_issue(1)
    await run(env)
    assert await state(env) == "queued-fix"
    body = next(c["body"] for c in env.gh.comments[1] if parse_marker(c["body"]))
    assert "Which page?" not in body                      # nobody is asked; the fix goes on


async def test_the_investigation_on_fix_on_beta_is_told_not_to_ask(env):
    env.gh.add_issue(1)
    await run(env)
    text = env.engine.runs[0][2]
    assert "Ask no question" in text and "most reasonable reading" in text


async def test_a_fix_that_breaks_a_passing_check_goes_back_to_the_worker(env):
    env.outcome.suite = SuiteResult(broken="`pytest` fails with the fix: tests/a.py::test_x")
    env.gh.add_issue(1)
    await run(env, 2)
    row = await env.db.get_desk_issue("o__r", 1)
    assert row["state"] == "queued-fix" and "fails with the fix" in row["reason"]
    assert env.gh.pushes == []                            # nothing proposed, nothing pushed


async def test_a_fix_whose_suite_gave_no_result_is_never_merged_by_glyph(env):
    """Not tested is not passed (31/12): the Tester still looks, then a person merges the PR."""
    real_tester(env)
    env.outcome.suite = SuiteResult(untested="`pytest` timed out after 1200s")
    env.gh.add_issue(1)
    await run(env, 2)
    assert await run_kinds(env) == ["investigate", "fix", "test_pr"]
    assert not any(c[0] == "merge" for c in env.gh.calls)
    row = await env.db.get_desk_issue("o__r", 1)
    assert row["state"] == "proposed" and row["pr_number"] and "timed out after 1200s" in row["stopped_why"]
    assert "a person merges" in status_body(env) and "timed out" not in status_body(env)
    body = env.gh.prs[row["pr_number"]]["body"]
    assert "Tested before this PR was opened" not in body and "complete test suite" in body
    await run(env, 2)                                     # and it stays there: no second fix, no merge
    assert await state(env) == "proposed" and not any(c[0] == "merge" for c in env.gh.calls)


async def test_no_proof_is_not_a_wait_the_tester_judges(env):
    env.outcome.proof = _proof(ok=False)
    env.gh.add_issue(1)
    await run(env, 2)
    assert await state(env) == "testing" and "go" not in status_body(env).split("-->", 1)[-1].lower().split()


async def test_waiting_rows_from_before_go_on_to_the_fix(env):
    for n, st in ((1, "answered"), (2, "question"), (3, "proposed"), (4, "queued-request"), (5, "queued-test")):
        env.gh.add_issue(n)
        await env.db.put_desk_issue("o__r", n, state=st, reason="it was asked for with a go")
    # A tested PR already open on the default branch must stay `proposed` for a person to merge.
    env.gh.add_issue(6)
    await env.db.put_desk_issue("o__r", 6, state="proposed", pr_number=42)
    await env.desk._waiting_to_solving(await env.db.get_github_repo("o__r"))
    for n in range(1, 6):
        row = await env.db.get_desk_issue("o__r", n)
        assert row["state"] == "queued-fix" and row["reason"] == "", n
    kept = await env.db.get_desk_issue("o__r", 6)
    assert kept["state"] == "proposed" and kept["pr_number"] == 42


async def test_merge_reuses_existing_open_pr_instead_of_422(env):
    real_tester(env)
    env.gh.default_branch = "master"
    await env.db.set_desk("o__r", mode="fix", scope="all", branch="master", project_id="p1")
    updated = []

    async def pr_for(slug, head, base):
        return {"ok": True, "number": 7, "body": "old"}

    async def update_pr_body(slug, number, body):
        updated.append((slug, number, body))
        return {"ok": True}

    async def fail_create(*a, **kw):
        return {"ok": False, "error": "gh: Validation Failed (HTTP 422)"}

    env.gh.pr_for = pr_for
    env.gh.update_pr_body = update_pr_body
    env.gh.create_pr_rest = fail_create
    env.gh.add_issue(1)
    await run(env, 2)
    row = await env.db.get_desk_issue("o__r", 1)
    assert row["state"] == "proposed" and row["pr_number"] == 7
    assert updated and updated[0][1] == 7


async def test_investigate_mode_never_fixes(env):
    await env.db.set_desk("o__r", mode="investigate", scope="all", branch="beta", project_id="p1")
    env.gh.add_issue(1)
    await run(env, 2)
    assert await state(env) == "answered" and await run_kinds(env) == ["investigate"]


async def test_track1_goes_to_testing(env):
    env.gh.add_issue(1)
    await run(env, 2)
    assert await run_kinds(env) == ["investigate", "fix"]
    assert await state(env) == "testing" and env.tested == [1]
    row = await env.db.get_desk_issue("o__r", 1)
    assert row["fix_round"] == 1 and row["fix_sha"] == "fix1"
    sid = env.engine.runs[1][0]
    s = await env.db.get_session(sid)
    assert s["model"] == "srv::coder" and sid in env.engine.unattended
    assert env.copies[-1] == ("fix-1", "beta")


async def test_no_change_answers(env):
    env.engine.reports["fix"] = {"summary": "s", "outcome": "no_change", "reason": "works as designed",
                                 "proof_check": ""}
    env.gh.add_issue(1)
    await run(env, 2)
    assert await state(env) == "no-change" and env.gh.pushes == []
    assert "works as designed" in status_body(env)
    await run(env)                                        # and it stays there: no loop back to a fix
    assert await state(env) == "no-change"


async def test_empty_diff_stops(env):
    env.outcome.sha = None
    env.gh.add_issue(1)
    await run(env, 2)
    assert await state(env) == "stopped" and "changed nothing" in await stopped_why(env)
    assert "glyph:fixing" not in env.gh.labels[1]


async def test_stale_local_default_branch_never_merges(env):
    """C2: the guard asks GitHub — a stale local default_branch must not let Glyph merge into production."""
    real_tester(env)
    env.gh.default_branch = "master"
    await env.db.set_desk("o__r", mode="fix", scope="all", branch="master", project_id="p1")
    env.gh.add_issue(1)
    await run(env, 2)
    assert not any(c[0] == "merge" for c in env.gh.calls)
    assert await state(env) == "proposed" and "a person merges" in status_body(env)
    assert (await env.db.get_github_repo("o__r"))["default_branch"] == "master"


async def test_unknown_default_branch_refuses_merge(env):
    real_tester(env)
    env.gh.default_fails = True
    env.gh.add_issue(1)
    await run(env, 2)
    assert not any(c[0] == "merge" for c in env.gh.calls)
    assert await state(env) == "stopped" and "could not ask GitHub" in await stopped_why(env)


async def test_the_claim_label_comes_off_at_every_end(env):
    """I1: every stage claims with glyph:investigating; none may leave it behind."""
    real_tester(env)
    env.gh.add_issue(1)
    await run(env, 2)
    assert await state(env) == "shipped"
    assert "glyph:investigating" not in env.gh.labels[1] and "glyph:fixing" not in env.gh.labels[1]
    env.outcome.suite = SuiteResult(broken="`pytest` fails with the fix: tests/a.py::test_x")
    env.gh.add_issue(2, created="2026-11-09")
    await run(env, 2)
    assert await state(env, 2) == "queued-fix" and "glyph:investigating" not in env.gh.labels[2]


async def test_push_refuses_a_rewritten_origin(tmp_path):
    """C4: before Glyph pushes from a Worker's copy, the copy's origin must still be the repository."""
    import subprocess
    from glyph.github.desk_fix import origin_is_repo
    d = tmp_path / "c"
    subprocess.run(["git", "init", "-q", str(d)], check=True)
    subprocess.run(["git", "-C", str(d), "remote", "add", "origin", "https://github.com/o/r"], check=True)
    assert origin_is_repo(str(d), {"url": "https://github.com/o/r"}) is True
    subprocess.run(["git", "-C", str(d), "remote", "set-url", "origin", "https://evil.example/o/r"], check=True)
    assert origin_is_repo(str(d), {"url": "https://github.com/o/r"}) is False


async def test_pr_cap_holds_fourth_fix(env):
    for n in (11, 12, 13):
        env.gh.add_issue(n)
        await env.db.put_desk_issue("o__r", n, state="merging", pr_number=0, fix_sha="x")
    env.desk._recovered = True                            # three merges in flight, not left by a restart
    env.gh.add_issue(1)
    await run(env, 3)
    assert await state(env) == "queued-fix"
    assert await run_kinds(env) == ["investigate"]


async def test_missing_branch_stops_with_reason(env):
    env.gh.add_issue(1)
    await run(env)
    env.checkout.fail = "could not fetch branch 'beta' of o__r: not found"
    await run(env)
    assert await state(env) == "stopped" and "could not fetch branch 'beta'" in await stopped_why(env)
    assert all(b == "beta" for _s, b in env.copies)


async def test_restart_mid_fix_releases(env):
    env.gh.add_issue(1)
    await env.db.create_session("s-old", "p1", "fix", kind="fix")
    await env.db.set_session_status("s-old", "running")
    await env.db.put_desk_issue("o__r", 1, state="fixing", session_id="s-old")
    env.gh.labels[1].add("glyph:fixing")
    stopped = []
    env.engine.request_stop = lambda sid: stopped.append(sid)
    await env.desk.tick()
    assert stopped == ["s-old"]
    assert await state(env) == "stopped" and "glyph:fixing" not in env.gh.labels[1]


def test_marker_round_trips_fix_fields():
    body = render_status(instance="me", round=2, state="proposed", heading="h", lines=["x"],
                         attrs={"fix": 2, "pr": 7, "go": "anna", "cats": "migrations,auth", "sha": "abc"})
    m = parse_marker(body)
    assert (m["state"], m["fix"], m["pr"], m["go"], m["cats"], m["sha"]) == \
        ("proposed", 2, 7, "anna", "migrations,auth", "abc")


# ---- Task 8: the local Tester gates the merge ----------------------------------------------------------
def real_tester(env):
    env.desk.fix.on_track1 = env.desk.fix.test_local


async def test_pass_merges_squash_into_beta(env):
    real_tester(env)
    env.gh.add_issue(1)
    posted = []
    post = env.gh.post_comment

    async def keep(slug, n, body):
        posted.append(body)
        return await post(slug, n, body)
    env.gh.post_comment = keep
    await run(env, 2)
    # Everything said on GitHub is about the issue, never Glyph (30/11) — the marker is an HTML comment.
    # The release PR (beta → main) is the person's own review page and may name Glyph.
    said = [b.split("-->", 1)[-1] for b in posted] + \
        [p["body"] for p in env.gh.prs.values() if p["head"].startswith("glyph/fix-")]
    assert len(said) > 3 and not [s for s in said if "Glyph" in s]
    assert await run_kinds(env) == ["investigate", "fix", "test_pr"]
    (n, pr), = [(c[1], c) for c in env.gh.calls if c[0] == "pr" and c[2] == "glyph/fix-1"]
    assert pr == ("pr", n, "glyph/fix-1", "beta")
    release = [c for c in env.gh.calls if c[0] == "pr" and c[2] == "beta"]
    assert release and release[0][3] == "main"                   # the release PR opened after the merge
    assert ("merge", n, "beta") in env.gh.calls
    assert env.gh.pushes[-1][1] == "HEAD:refs/heads/glyph/fix-1"
    row = await env.db.get_desk_issue("o__r", 1)
    assert row["state"] == "shipped" and row["pr_number"] == n and row["fix_sha"] == f"merge{n}"
    assert env.gh.issues[1]["state"] == "closed"
    assert f"Merged to `beta` in #{n}." in status_body(env) and "Glyph" not in status_body(env)
    assert "glyph:shipped" in env.gh.labels[1] and "glyph:fixing" not in env.gh.labels[1]
    assert "Fixes #1" in env.gh.prs[n]["body"]


async def test_the_local_tester_is_told_its_copy_and_commit(env):
    # 30/11: told nothing, a Tester read the person's checkout (no fix there) and reported the fix missing.
    real_tester(env)
    env.gh.add_issue(1)
    await run(env, 2)
    sid, _p, text = env.engine.runs[2]
    path = (await env.db.get_session(sid))["working_dir"]
    assert f"The fix is committed in your working directory, `{path}`, at fix1." in text


async def test_tester_model_used(env):
    real_tester(env)
    env.gh.add_issue(1)
    await run(env, 2)
    sid = env.engine.runs[2][0]
    assert (await env.db.get_session(sid))["model"] == "srv::judge"
    await env.db.set_project_desk_tester("p1", "srv::other")
    env.gh.add_issue(2, created="2026-11-05")
    await run(env, 2)
    assert (await env.db.get_session(env.engine.runs[-1][0]))["model"] == "srv::other"


async def test_pass_without_evidence_does_not_merge(env):
    real_tester(env)
    env.engine.reports["test_pr"] = {"passed": True, "summary": "fine", "findings": [
        {"claim": "Works", "evidence": [{"kind": "command", "quote": "a quote no tool ever printed"}]}]}
    env.gh.add_issue(1)
    await run(env, 2)
    assert not any(c[0] == "merge" for c in env.gh.calls)
    assert (await run_kinds(env)).count("test_pr") == 2          # inconclusive once → the Tester runs again
    row = await env.db.get_desk_issue("o__r", 1)
    assert row["state"] == "queued-fix"                          # twice → a failed round


async def test_local_fail_goes_back_to_worker(env):
    real_tester(env)
    env.engine.reports["test_pr"] = {"passed": False, "summary": "still broken", "findings": [
        {"claim": "Saving still throws on an empty title", "evidence": [
            {"kind": "command", "quote": "PASS saving works again"}]}]}
    env.gh.add_issue(1)
    await run(env, 2)
    row = await env.db.get_desk_issue("o__r", 1)
    assert row["state"] == "queued-fix" and "Saving still throws on an empty title" in row["reason"]
    assert not any(c[0] == "merge" for c in env.gh.calls)
    await run(env)                                               # round 2: the Worker gets the Tester's words
    fix_text = [t for sid, _p, t in env.engine.runs][-2]
    assert "Saving still throws on an empty title" in fix_text


async def test_round_ceiling_needs_human(env):
    real_tester(env)
    env.engine.reports["test_pr"] = {"passed": False, "summary": "broken", "findings": [
        {"claim": "Still broken", "evidence": [{"kind": "command", "quote": "PASS saving works again"}]}]}
    env.gh.add_issue(1)
    await run(env, 4)                                            # investigate + three fix rounds
    row = await env.db.get_desk_issue("o__r", 1)
    assert row["state"] == "needs-human" and row["fix_round"] == 3
    assert "glyph:needs-human" in env.gh.labels[1]
    await run(env)
    assert (await run_kinds(env)).count("fix") == 3


async def test_default_branch_is_prs_only(env):
    real_tester(env)
    await env.db.set_desk("o__r", mode="fix", scope="all", branch="main", project_id="p1")
    env.gh.add_issue(1)
    await run(env, 2)
    prs = [c for c in env.gh.calls if c[0] == "pr"]
    assert prs and prs[0][3] == "main"
    assert not any(c[0] == "merge" for c in env.gh.calls)
    assert await state(env) == "proposed" and "a person merges" in status_body(env)
    assert len(prs) == 1                                         # and no release PR


async def test_an_untested_fix_on_the_default_branch_says_so_in_the_tab(env):
    real_tester(env)
    await env.db.set_desk("o__r", mode="fix", scope="all", branch="main", project_id="p1")
    env.outcome.suite = SuiteResult(untested="`pytest` did not finish in 1200s")
    env.gh.add_issue(1)
    await run(env, 2)
    row = await env.db.get_desk_issue("o__r", 1)
    assert row["state"] == "proposed" and "did not finish" in row["stopped_why"]
    assert "A tested fix" not in status_body(env)


async def test_unmergeable_pr_is_left_for_a_person(env):
    real_tester(env)
    env.gh.merge_fails = True
    env.gh.add_issue(1)
    await run(env, 2)
    row = await env.db.get_desk_issue("o__r", 1)
    assert row["state"] == "stopped" and row["pr_number"] and "not mergeable" in await stopped_why(env)
    assert f"#{row['pr_number']}" in status_body(env)


# ---- bots are not people (GitHub App design §Identity) -------------------------------------------

async def test_fix_commit_author_is_the_repos_bot(env):
    authors = []

    async def commit(path, message, *, author, files=None):
        authors.append(author)
        return env.outcome.sha
    env.desk.fix.commit = commit
    env.gh.identity = ("glyph-o[bot]", 9)
    env.gh.add_issue(1)
    await run(env, 2)
    assert authors == ["glyph-o[bot] <9+glyph-o[bot]@users.noreply.github.com>"]
    env.gh.identity = None
    env.gh.add_issue(2)
    await run(env, 2)
    assert authors[-1] == "glyph-bot <glyph-bot@users.noreply.github.com>"


async def test_glyphs_own_found_issue_enters_the_desk(env):
    """A finding the hunt filed is authored by the repository's app bot, which GitHub reports as NONE —
    it must still enter the desk; another bot's issue must not."""
    env.gh.identity = ("glyph-o[bot]", 9)
    env.gh.add_issue(1, assoc="NONE", author="glyph-o[bot]")
    env.gh.add_issue(2, assoc="NONE", author="other[bot]")
    await run(env)
    assert await env.db.get_desk_issue("o__r", 1) is not None
    assert await env.db.get_desk_issue("o__r", 2) is None


async def test_a_writers_none_comment_reaches_the_fix_prompt(env):
    """30/11: an app token reports a private org member as NONE; the fix run reads them anyway."""
    env.gh.perms["alice"] = "write"
    env.gh.add_issue(1)
    env.gh.add_comment(1, "the link is in queue.blade.php", author="alice", assoc="NONE")
    await run(env, times=2)
    fix_text = next(t for _sid, _p, t in env.engine.runs if t.startswith("Fix GitHub issue"))
    assert "queue.blade.php" in fix_text


async def test_unproven_fix_warns_local_tester(env):
    real_tester(env)
    env.outcome.proof = _proof(ok=False)
    env.gh.add_issue(1)
    await run(env, 2)
    test_text = next(t for _sid, _p, t in env.engine.runs if t.startswith("Test Glyph's fix"))
    assert "Automated fail-before/pass-after proof did not confirm" in test_text


# ---- what the two models are told (31/12) --------------------------------------------------------

def test_the_worker_is_told_to_look_past_the_example():
    from glyph.github.desk_fix import fix_directive
    text = fix_directive({"number": 1}, [], branch="beta", found="", tester="", app_url="", app_reason="", checks=[])
    assert "same mistake" in text and "every caller" in text and "existing helper" in text


@pytest.mark.parametrize("where", ["locally", "on beta"])
def test_the_tester_is_told_to_try_to_break_the_fix(where):
    from glyph.github.desk_test import test_directive as directive
    text = directive({"number": 1}, where=where, found="", diff="", app_url="", app_reason="", checks=[])
    assert ("try to break the fix" in text) is (where == "locally")


# ---- the emergency brake: fixes given up in a row ---------------------------------------------------
async def _queue_fix(env, n):
    env.gh.add_issue(n)
    await env.db.put_desk_issue("o__r", n, state="queued-fix")


async def _give_up(env, n):
    """Issue `n` ends as a fix that failed its last round."""
    from glyph.github.desk_fix import MAX_FIX_ROUNDS
    await env.db.put_desk_issue("o__r", n, state="testing", fix_round=MAX_FIX_ROUNDS)
    repo, row = await env.db.get_github_repo("o__r"), await env.db.get_desk_issue("o__r", n)
    await env.desk.tester.failed_round(env.gh, repo, row, "me", what="still broken", where="locally")


async def test_three_given_up_fixes_in_a_row_stop_new_fixes_and_hunts(env):
    from glyph.github.desk_fix import BRAKE_AFTER
    await env.db.set_desk("o__r", mode="fix", scope="all", branch="beta", project_id="p1", hunt=True)
    hunted = []

    async def next_hunt(mgr, repos):
        hunted.append([r["slug"] for r in repos])
    env.desk.hunt.next = next_hunt
    for n in range(1, BRAKE_AFTER + 1):
        env.gh.add_issue(n)
        await _give_up(env, n)
    await _queue_fix(env, 9)
    await run(env, 2)
    assert await state(env, 9) == "queued-fix" and not env.engine.runs      # it waits, nothing is lost
    assert hunted and all(slugs == [] for slugs in hunted)
    assert "9" not in str(env.gh.comments.get(9) or "")                    # and the issue is told nothing


async def test_choosing_the_setting_again_releases_the_brake(env):
    for n in (1, 2, 3):
        env.gh.add_issue(n)
        await _give_up(env, n)
    await env.db.set_desk("o__r", mode="fix", scope="all", branch="beta", project_id="p1")
    await _queue_fix(env, 9)
    await run(env)
    assert await run_kinds(env) == ["fix"]


async def test_a_fix_that_makes_it_starts_the_count_again(env):
    for n in (1, 2):
        env.gh.add_issue(n)
        await _give_up(env, n)
    real_tester(env)
    await _queue_fix(env, 5)
    await run(env)
    assert await state(env, 5) in ("shipped", "closed")
    assert (await env.db.get_github_repo("o__r"))["desk_failures"] == 0


async def test_a_fix_nobody_could_test_leaves_the_count_alone(env):
    env.gh.add_issue(1)
    await _give_up(env, 1)
    real_tester(env)
    env.outcome.suite = SuiteResult(untested="no result")
    await _queue_fix(env, 5)
    await run(env)
    assert await state(env, 5) == "proposed"
    assert (await env.db.get_github_repo("o__r"))["desk_failures"] == 1


async def test_what_the_tester_only_noticed_is_told_in_the_pr_and_does_not_stop_it(env):
    real_tester(env)
    ev = [{"kind": "command", "quote": "PASS saving works again"}]
    env.engine.reports["test_pr"] = {"passed": False, "summary": "gone", "findings": [
        {"claim": "Saving works", "kind": "works", "evidence": ev},
        {"claim": "An unused helper ignores empty titles", "kind": "note", "evidence": ev}]}
    env.gh.add_issue(1)
    await run(env, 2)
    assert await state(env) in ("shipped", "closed")
    body = next(p["body"] for p in env.gh.prs.values() if p["head"] == "glyph/fix-1")
    assert "An unused helper ignores empty titles" in body and "Saving works" not in body


def test_the_runs_are_told_to_keep_to_the_issue_and_leave_the_whole_suite_to_glyph():
    from glyph.github.desk_fix import fix_directive
    from glyph.github.desk_test import test_directive as directive
    issue = {"number": 1, "title": "t", "body": "b"}
    test = directive(issue, where="locally", found="", diff="", app_url="", app_reason="", checks=[])
    fix = fix_directive(issue, [], branch="beta", found="", tester="", app_url="", app_reason="", checks=[])
    assert "`note`" in test and "a call nobody makes" in test
    assert "smallest change" in fix
    assert all("complete test suite" in t for t in (test, fix))


async def test_a_fix_handed_back_still_knows_what_the_tester_found(env):
    """1/1: #45 was given up with five findings, handed back, and started over without one of them."""
    env.gh.add_issue(1)
    await env.db.put_desk_issue("o__r", 1, state="needs-human", round=1, fix_round=3,
                                reason="- An unreadable mapping removes the container")
    await run(env)
    text = env.engine.runs[-1][2]
    assert await run_kinds(env) == ["fix"] and "An unreadable mapping removes the container" in text
    assert (await env.db.get_desk_issue("o__r", 1))["fix_round"] == 1


async def test_a_handed_back_fix_waits_when_the_desk_only_investigates(env):
    await env.db.set_desk("o__r", mode="investigate", scope="all", branch="beta", project_id="p1")
    env.gh.add_issue(1)
    await env.db.put_desk_issue("o__r", 1, state="needs-human", round=1, fix_round=3, reason="- x")
    await run(env)
    assert await state(env) == "answered" and env.engine.runs == []


async def test_the_next_round_is_shown_the_change_the_findings_are_about(tmp_path):
    import subprocess

    from glyph.github.desk_fix import previous_change

    def git(*a):
        return subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@t", *a], check=True,
                              capture_output=True, text=True).stdout.strip()
    git("init", "-q")
    (tmp_path / "a").write_text("1")
    git("add", "a")
    git("commit", "-qm", "base")
    base = git("rev-parse", "HEAD")
    (tmp_path / "a").write_text("2")
    git("commit", "-qam", "fix")
    sha = git("rev-parse", "HEAD")
    assert await previous_change(str(tmp_path), sha) == ""               # it is in the branch: nothing to look up
    git("checkout", "-q", "--detach", base)
    assert f"git show {sha}" in await previous_change(str(tmp_path), sha)
    gone = await previous_change(str(tmp_path), "1" * 40)
    assert "not in this copy" in gone and "git show" not in gone
    assert await previous_change(str(tmp_path), "") == ""
