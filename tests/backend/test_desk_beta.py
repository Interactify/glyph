"""After a deploy, the Tester tests the fix ON beta as Glyph's own user (admin only for an admin issue,
replay only); a pass closes the issue, a failure reverts Glyph's own merge, deploys again and hands the
Tester's findings to the Worker (steps 3–5 design §6–8)."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest_asyncio

from glyph.github.desk import IssueDesk
from glyph.github.desk_report import parse_marker
from glyph.knowledge.surfaces import Account, dump
from glyph.persistence.db import Database
from tests.backend.desk_fakes import NOW, FakeEngine, FakeGH, already_set_up, fake_app  # noqa: F401

FAIL = {"passed": False, "summary": "still broken on beta", "findings": [
    {"claim": "Saving still fails on beta", "evidence": [{"kind": "command", "quote": "PASS saving works again"}]}]}


@pytest_asyncio.fixture
async def env(tmp_path):
    db = await Database.connect(str(tmp_path / "t.db"))
    await db.create_project("p1", "Acme")
    await db.add_github_repo("o__r", "https://github.com/o/r", str(tmp_path / "api"), "main")
    await db.set_desk("o__r", mode="fix", scope="all", branch="beta", project_id="p1")
    await db.create_part("p1", "api", str(tmp_path / "api"), repo_slug="o__r")
    await db.put_desk_deploy(id="d1", project_id="p1", folder=str(tmp_path / "deploy-beta"), command="./deploy.sh",
                             beta_url="https://beta.example.com", fingerprint="fp", parts=["api"], confirmed_at=1.0)
    await db.set_project_surfaces("p1", dump([], [
        Account(name="glyph-user", username="u@b", password="pw1", sign_in_url="https://beta.example.com/login"),
        Account(name="glyph-admin", username="a@b", password="pw2", sign_in_url="https://beta.example.com/login")]))
    gh, engine = FakeGH(), FakeEngine(db)
    gh.add_issue(3)
    await db.put_desk_issue("o__r", 3, state="beta-testing", pr_number=103, fix_sha="m3", fix_round=1)

    async def checkout(mgr, repo, branch, *, home, sub=""):
        p = tmp_path / ("copy-" + sub)
        p.mkdir(exist_ok=True)
        return str(p), "head1"
    desk = IssueDesk(db, engine, {"github_bot_login": "glyph-bot", "verification_model": "srv::judge"},
                     lambda: gh, home=str(tmp_path / "home"), start_app=fake_app, checkout=checkout,
                     clock=lambda: NOW, poll_session_s=0)
    reverted = []

    async def revert_commit(path, sha, *, author):
        reverted.append(sha)
        return getattr(revert_commit, "ok", True)
    desk.beta.revert_commit = revert_commit

    async def honest(folders):
        return True, "", []

    async def run(cmd, cwd=None, env=None):
        return 0, "deployed"
    desk.deploy.honest, desk.deploy.run = honest, run
    desk.deploy.fingerprint = lambda folder, command: "fp"
    desk.deploy.lock_slug = lambda dep, parts: "o__r"
    signs = SimpleNamespace(ok=True, tried=[])

    async def sign_in(acc):
        signs.tried.append(acc.name)
        return signs.ok
    desk.sign_in = sign_in
    desk.fix.origin_ok = lambda path, repo: True
    try:
        yield SimpleNamespace(db=db, gh=gh, engine=engine, desk=desk, reverted=reverted, revert_commit=revert_commit,
                              signs=signs)
    finally:
        await db.close()


async def run(env, times=1):
    for _ in range(times):
        await env.desk.tick()
        await env.desk.join()
        await env.desk.deploy.join()


async def state(env):
    return (await env.db.get_desk_issue("o__r", 3))["state"]


def status(env):
    return next(c["body"] for c in reversed(env.gh.comments[3]) if parse_marker(c["body"]))


async def test_beta_pass_closes_shipped(env):
    await run(env)
    sid = env.engine.runs[0][0]
    s = await env.db.get_session(sid)
    assert s["kind"] == "test_pr" and s["model"] == "srv::judge"
    assert env.engine.origins[sid] == {"https://beta.example.com"}
    assert [a.name for a in env.engine.accounts[sid]] == ["glyph-user"]
    assert await state(env) == "shipped" and env.gh.issues[3]["state"] == "closed"
    assert "Fixed on `beta` in #103, deployed and tested on beta." in status(env)
    assert "glyph:shipped" in env.gh.labels[3]


async def test_beta_fail_reverts_and_redeploys(env):
    env.engine.reports["test_pr"] = FAIL
    await run(env)
    assert env.reverted == ["m3"]
    assert env.gh.pushes[-1][1] == "HEAD:refs/heads/glyph/revert-3"
    rev = [c for c in env.gh.calls if c[0] == "pr" and c[2] == "glyph/revert-3"]
    assert rev and rev[0][3] == "beta" and ("merge", rev[0][1], "beta") in env.gh.calls
    assert await state(env) == "revert-wait"
    await run(env)                                 # the revert is deployed; the Worker gets the findings
    row = await env.db.get_desk_issue("o__r", 3)
    assert row["state"] in ("queued-fix", "fixing") and "Saving still fails on beta" in (row["reason"] or "")


async def test_revert_conflict_needs_human(env):
    env.engine.reports["test_pr"] = FAIL
    env.revert_commit.ok = False
    await run(env)
    assert await state(env) == "needs-human" and "the revert does not apply cleanly" in status(env)
    assert not any(c[0] == "merge" for c in env.gh.calls)


async def test_admin_used_only_for_admin_issue(env):
    env.gh.issues[3]["title"] = "The admin page for companies crashes"
    await run(env)
    sid, _p, text = env.engine.runs[0]
    assert [a.name for a in env.engine.accounts[sid]] == ["glyph-admin"]
    assert "replay ONLY the issue's steps" in text


async def test_no_account_skips_beta_test(env):
    await env.db.set_project_surfaces("p1", dump([], []))
    await run(env)
    assert env.engine.runs == [] and await state(env) == "shipped"
    assert "not tested on beta yet" in status(env) and "Glyph" not in status(env)
    assert (await env.db.get_desk_issue("o__r", 3))["stopped_why"] == "Glyph has no beta account yet"
    assert env.gh.issues[3]["state"] != "closed"          # done is tested on beta (30/11)


async def test_revert_never_merges_into_the_default_branch(env):
    env.engine.reports["test_pr"] = FAIL
    await env.db.set_desk("o__r", mode="fix", scope="all", branch="main", project_id="p1")
    await run(env)
    assert not any(c[0] == "merge" for c in env.gh.calls)
    assert await state(env) == "needs-human"



async def test_a_dead_account_ships_untested_and_is_dropped(env):
    """I5: beta refreshed from production wipes Glyph's users — that is not the fix failing."""
    env.signs.ok = False
    await run(env)
    assert env.engine.runs == [] and env.reverted == []
    assert await state(env) == "shipped" and "not tested on beta yet" in status(env)
    assert "account" not in status(env)                   # the issue holds only the issue (30/11)
    assert "no longer signs in" in (await env.db.get_desk_issue("o__r", 3))["stopped_why"]
    from glyph.knowledge.surfaces import parse
    _s, accounts = parse((await env.db.get_project("p1"))["surfaces"])
    assert "glyph-user" not in [a.name for a in accounts]


async def _pending():
    gate = asyncio.Event()
    return gate, asyncio.create_task(gate.wait())


async def test_no_beta_test_starts_while_a_deploy_runs(env):
    # 30/11: a beta test began while the next fix deployed, met a 502 and judged a beta that changed under it.
    gate, env.desk.deploy._task = await _pending()
    await env.desk.tick()
    assert env.desk._running is None
    assert env.engine.runs == [] and await state(env) == "beta-testing"
    gate.set()
    await env.desk.deploy.join()
    await run(env)
    assert len(env.engine.runs) == 1


async def test_no_deploy_starts_while_a_run_looks_at_beta(env):
    env.gh.add_issue(4)
    await env.db.put_desk_issue("o__r", 4, state="deploy-wait", pr_number=104, fix_sha="m4", fix_round=1)
    gate, env.desk._running = await _pending()
    await env.desk.deploy.tick(env.gh, await env.db.list_desk_repos(), "me")
    assert env.desk.deploy._task is None
    assert (await env.db.get_desk_issue("o__r", 4))["state"] == "deploy-wait"
    gate.set()
    await env.desk.join()
    await env.desk.deploy.tick(env.gh, await env.db.list_desk_repos(), "me")
    await env.desk.deploy.join()
    assert (await env.db.get_desk_issue("o__r", 4))["state"] == "beta-testing"


async def test_a_desk_run_skips_the_generic_verifier(env):
    # 30/11: the verifier, built without the desk's limits, judged a Tester through the website's `preview`.
    await run(env)
    sid = env.engine.runs[0][0]
    assert env.engine.enqueued[sid].get("verify") is False


async def test_beta_sets_its_copy_up_and_tells_tester_its_copy(env):
    prepared = []

    async def prep(repo, path):
        prepared.append(path)
        return "this copy is set up: Node 22 (.nvmrc)", ""
    env.desk.setup.prepare = prep
    await run(env)
    assert len(prepared) == 1 and prepared[0].endswith("copy-beta-3")
    text = env.engine.runs[0][2]
    assert f"Your copy of the deployed branch is `{prepared[0]}`, at m3." in text
    assert "Setup of the copy: this copy is set up: Node 22 (.nvmrc)." in text
    assert "Checks you may run with `repo_check`:" in text
    assert "create one through the app UI" in text and "Change no code." in text


async def test_transient_sign_in_failure_retries_before_dropping(env):
    outcomes = iter([False, True])

    async def flaky_sign_in(acc):
        env.signs.tried.append(acc.name)
        return next(outcomes)
    env.desk.sign_in = flaky_sign_in
    await run(env)
    assert env.signs.tried == ["glyph-user", "glyph-user"]
    assert await state(env) == "shipped" and env.gh.issues[3]["state"] == "closed"
    from glyph.knowledge.surfaces import parse
    _s, accounts = parse((await env.db.get_project("p1"))["surfaces"])
    assert "glyph-user" in [a.name for a in accounts]
