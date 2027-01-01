"""Running a confirmed beta deploy (steps 3–5 design §5): only from honest folders (clean, on the right
branch, not ahead — a folder only behind is fast-forwarded, nothing else is ever touched), with no
terminal, under one lock on GitHub, and with a record. A script failure is not a revert.

The folder checks use real git in tmp_path; GitHub and the deploy command are fakes."""
from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest_asyncio

from glyph.github import desk_deploy
from glyph.github.desk import IssueDesk
from glyph.github.desk_deploy import LOCK_REF, excerpt, honest_folders, run_deploy, take_lock
from glyph.github.desk_report import parse_marker
from glyph.persistence.db import Database
from tests.backend.desk_fakes import NOW, FakeEngine, FakeGH, already_set_up, fake_app  # noqa: F401


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(cwd), *args],
                          capture_output=True, text=True, check=True).stdout.strip()


def _origin_and_clone(tmp_path, name="api", branch="beta") -> tuple[Path, Path]:
    origin = tmp_path / f"{name}.git"
    git(tmp_path, "init", "-q", "--bare", "-b", branch, str(origin))
    work = tmp_path / name
    git(tmp_path, "clone", "-q", str(origin), str(work))
    (work / "a.txt").write_text("one\n")
    (work / ".gitignore").write_text("api.env\n")
    git(work, "add", "-A")
    git(work, "commit", "-qm", "one")
    git(work, "push", "-q", "-u", "origin", branch)
    return origin, work


async def test_dirty_folder_blocks_and_is_untouched(tmp_path):
    _o, work = _origin_and_clone(tmp_path)
    (work / "a.txt").write_text("changed by the person\n")
    head, status = git(work, "rev-parse", "HEAD"), git(work, "status", "--porcelain")
    ok, why, _notes = await honest_folders([(str(work), "beta")])
    assert (ok, why) == (False, "api has 1 uncommitted file(s)")
    assert git(work, "rev-parse", "HEAD") == head and git(work, "status", "--porcelain") == status
    assert (work / "a.txt").read_text() == "changed by the person\n"


async def test_untracked_ignored_file_is_fine(tmp_path):
    _o, work = _origin_and_clone(tmp_path)
    (work / "api.env").write_text("SECRET=1\n")
    assert (await honest_folders([(str(work), "beta")]))[0] is True


async def test_behind_folder_is_fast_forwarded(tmp_path):
    origin, work = _origin_and_clone(tmp_path)
    other = tmp_path / "other"
    git(tmp_path, "clone", "-q", str(origin), str(other))
    (other / "b.txt").write_text("two\n")
    git(other, "add", "-A"); git(other, "commit", "-qm", "two"); git(other, "push", "-q")
    ok, why, _ = await honest_folders([(str(work), "beta")])
    assert ok, why
    assert (work / "b.txt").read_text() == "two\n"


async def test_ahead_folder_blocks(tmp_path):
    _o, work = _origin_and_clone(tmp_path)
    (work / "c.txt").write_text("local\n")
    git(work, "add", "-A"); git(work, "commit", "-qm", "local only")
    ok, why, _ = await honest_folders([(str(work), "beta")])
    assert (ok, why) == (False, "api has 1 commit(s) not on origin/beta")


async def test_wrong_branch_blocks(tmp_path):
    _o, work = _origin_and_clone(tmp_path)
    git(work, "checkout", "-q", "-b", "feature")
    ok, why, _ = await honest_folders([(str(work), "beta")])
    assert (ok, why) == (False, "api is on feature, not beta")


async def test_a_folder_that_is_not_git_is_skipped(tmp_path):
    (tmp_path / "plain").mkdir()
    ok, _why, notes = await honest_folders([(str(tmp_path / "plain"), "")])
    assert ok and "plain is not a git repository" in " ".join(notes)


def test_excerpt_drops_secret_lines():
    out = "\n".join([f"line {i}" for i in range(50)] + ["API_KEY=abc", "token: xyz", "done"])
    got = excerpt(out)
    assert "API_KEY" not in got and "token:" not in got and got.endswith("done")
    assert len(got.splitlines()) <= 40


async def test_run_deploy_no_terminal_env():
    seen = {}

    async def run(cmd, cwd=None, env=None):
        seen.update(cmd=cmd, cwd=cwd, env=env)
        return 0, "deployed"
    got = await run_deploy({"folder": "/srv/deploy-beta", "command": "./deploy.sh"}, run=run)
    assert got["ok"] and seen["cwd"] == "/srv/deploy-beta" and seen["cmd"] == "./deploy.sh"
    assert seen["env"]["GIT_TERMINAL_PROMPT"] == "0" and "BatchMode=yes" in seen["env"]["GIT_SSH_COMMAND"]


async def test_run_deploy_times_out():
    import asyncio

    async def run(cmd, cwd=None, env=None):
        await asyncio.sleep(5)
        return 0, ""
    got = await run_deploy({"folder": "/x", "command": "./deploy.sh"}, run=run, timeout_s=0.05)
    assert got == {"ok": False, "exit": -1, "tail": "timed out after 30 minutes"}


async def test_lock_is_exclusive_and_stale_lock_is_taken():
    gh = FakeGH()
    assert await take_lock(gh, "o__r", clock=lambda: NOW) is True
    assert await take_lock(gh, "o__r", clock=lambda: NOW) is False          # held, fresh
    gh.refs[LOCK_REF]["date"] = NOW - 41 * 60
    assert await take_lock(gh, "o__r", clock=lambda: NOW) is True           # stale: taken over
    gh.refs[LOCK_REF]["date"] = NOW - 5 * 60
    assert await take_lock(gh, "o__r", clock=lambda: NOW) is False


async def test_a_branch_without_upstream_is_compared_with_origins_branch_of_that_name(tmp_path):
    """30/11: the person's `beta` branches track nothing although origin/beta exists."""
    origin, work = _origin_and_clone(tmp_path)
    git(work, "branch", "--unset-upstream")
    other = tmp_path / "other"
    git(tmp_path, "clone", "-q", str(origin), str(other))
    (other / "b.txt").write_text("two\n")
    git(other, "add", "-A"); git(other, "commit", "-qm", "two"); git(other, "push", "-q")
    ok, why, notes = await honest_folders([(str(work), "beta")])
    assert ok, why
    assert (work / "b.txt").read_text() == "two\n" and "origin/beta" in notes[0]
    (work / "c.txt").write_text("mine\n")
    git(work, "add", "-A"); git(work, "commit", "-qm", "mine")
    ok, why, _ = await honest_folders([(str(work), "beta")])
    assert not ok and "not on origin/beta" in why


async def test_a_branch_origin_does_not_have_still_blocks(tmp_path):
    _o, work = _origin_and_clone(tmp_path)
    git(work, "checkout", "-q", "-b", "local-only")
    ok, why, _ = await honest_folders([(str(work), "")])
    assert not ok and "origin has no local-only" in why


# ---- the stage ----------------------------------------------------------------------------------------
@pytest_asyncio.fixture
async def env(tmp_path):
    db = await Database.connect(str(tmp_path / "t.db"))
    await db.create_project("p1", "Acme")
    await db.add_github_repo("o__r", "https://github.com/o/r", str(tmp_path / "api"), "main")
    await db.set_desk("o__r", mode="fix", scope="all", branch="beta", project_id="p1")
    (tmp_path / "api").mkdir()
    (tmp_path / "deploy-beta").mkdir()
    await db.create_part("p1", "api", str(tmp_path / "api"), repo_slug="o__r")
    gh, engine = FakeGH(), FakeEngine(db)
    for n in (3, 4):
        gh.add_issue(n)
        await db.put_desk_issue("o__r", n, state="deploy-wait", pr_number=100 + n, fix_sha=f"m{n}", fix_round=1)
    await db.put_desk_deploy(id="d1", project_id="p1", folder=str(tmp_path / "deploy-beta"), command="./deploy.sh",
                             beta_url="https://beta.example.com", fingerprint="fp", parts=["api"], confirmed_at=1.0)
    desk = IssueDesk(db, engine, {"github_bot_login": "glyph-bot"}, lambda: gh, home=str(tmp_path / "home"),
                     start_app=fake_app, clock=lambda: NOW, poll_session_s=0)
    calls = SimpleNamespace(runs=[], honest=[], result=(0, "deploy ok"), honest_answer=(True, "", []))

    async def honest(folders):
        calls.honest.append(folders)
        return calls.honest_answer

    async def run(cmd, cwd=None, env=None):
        calls.runs.append((cmd, cwd))
        return calls.result
    desk.deploy.honest, desk.deploy.run = honest, run
    desk.deploy.fingerprint = lambda folder, command: "fp"
    desk.deploy.lock_slug = lambda dep, parts: "o__r"
    try:
        yield SimpleNamespace(db=db, gh=gh, desk=desk, calls=calls, tmp=tmp_path)
    finally:
        await db.close()


async def deploy(env):
    await env.desk.deploy.tick(env.gh, await env.db.list_desk_repos(), "me")
    await env.desk.deploy.join()


def status(env, n):
    return next(c["body"] for c in reversed(env.gh.comments[n]) if parse_marker(c["body"]))


async def test_deploy_ok_moves_rows_to_beta_testing_with_together_line(env):
    await deploy(env)
    assert env.calls.runs == [("./deploy.sh", str(env.tmp / "deploy-beta"))]
    for n in (3, 4):
        assert (await env.db.get_desk_issue("o__r", n))["state"] == "beta-testing"
    assert "together with #4" in status(env, 3) and "together with #3" in status(env, 4)
    assert "Deployed to beta at" in status(env, 3)
    run, = await env.db.list_deploy_runs("d1")
    assert run["state"] == "ok" and run["issues"] == [["o__r", 3], ["o__r", 4]]
    assert LOCK_REF not in env.gh.refs                            # released


async def test_honest_folders_include_parts_and_the_deploy_folder(env):
    await deploy(env)
    folders = env.calls.honest[0]
    assert (str(env.tmp / "api"), "beta") in folders and (str(env.tmp / "deploy-beta"), "") in folders


async def test_only_the_parts_the_deploy_sends_are_checked(env):
    """30/11: a part the deploy does not cover stopped it."""
    (env.tmp / "site").mkdir()
    await env.db.create_part("p1", "site", str(env.tmp / "site"), repo_slug="o__site")
    await deploy(env)
    assert str(env.tmp / "site") not in [f for f, _b in env.calls.honest[0]]


async def test_blocked_folder_says_why_once_and_waits(env):
    env.calls.honest_answer = (False, "api has 2 uncommitted file(s)", [])
    await deploy(env)
    await deploy(env)
    assert env.calls.runs == []
    assert (await env.db.get_desk_issue("o__r", 3))["state"] == "deploy-wait"
    # Why it waits is Glyph's business: the Issue desk tab shows it, the issue never does (30/11).
    assert (await env.db.get_desk_issue("o__r", 3))["stopped_why"] == "not deployed: api has 2 uncommitted file(s)"
    assert not any("uncommitted" in c["body"] for c in env.gh.comments.get(3, []))
    assert LOCK_REF not in env.gh.refs


async def test_changed_script_refuses(env):
    env.desk.deploy.fingerprint = lambda folder, command: "different"
    await deploy(env)
    assert env.calls.runs == []
    assert (await env.db.list_desk_deploys("p1"))[0]["state"] == "failed"
    assert "the deploy script changed" in (await env.db.get_desk_issue("o__r", 3))["stopped_why"]
    assert not any("deploy script" in c["body"] for c in env.gh.comments.get(3, []))


async def test_script_failure_does_not_revert(env):
    env.calls.result = (2, "\n".join(["step"] * 10 + ["ERROR: ssh: connect refused"]))
    await deploy(env)
    assert not any(c[0] == "pr" for c in env.gh.calls)                     # no revert PR
    assert (await env.db.list_desk_deploys("p1"))[0]["state"] == "failed"
    why = (await env.db.get_desk_issue("o__r", 3))["stopped_why"]
    assert why.startswith("the deploy script failed (exit 2)") and "connect refused" in why
    assert not any("connect refused" in c["body"] for c in env.gh.comments.get(3, []))
    assert (await env.db.get_desk_issue("o__r", 3))["state"] == "deploy-wait"


async def test_another_glyph_holds_the_lock(env):
    env.gh.refs[LOCK_REF] = {"sha": "x", "date": NOW - 60}
    await deploy(env)
    assert env.calls.runs == [] and (await env.db.get_desk_issue("o__r", 3))["state"] == "deploy-wait"


async def test_restart_mid_deploy_releases_lock(env):
    await env.db.add_deploy_run(id="r0", deploy_id="d1", started_at=NOW - 100, commits={}, issues=[["o__r", 3]])
    await env.db.put_desk_issue("o__r", 3, state="deploying")
    env.gh.refs[LOCK_REF] = {"sha": "x", "date": NOW - 100}
    await env.desk.deploy.recover(env.gh, await env.db.list_desk_repos(), "me")
    assert (await env.db.list_deploy_runs("d1"))[0]["state"] == "unknown"
    assert LOCK_REF not in env.gh.refs
    assert (await env.db.get_desk_issue("o__r", 3))["state"] == "deploy-wait"
    assert "Glyph restarted during a deploy" in (await env.db.get_desk_issue("o__r", 3))["stopped_why"]
    assert not any("restarted" in c["body"] for c in env.gh.comments.get(3, []))


def test_lock_slug_reads_an_ssh_origin(tmp_path):
    folder = tmp_path / "deploy-beta"
    folder.mkdir()
    git(tmp_path, "init", "-q", str(folder))
    git(folder, "remote", "add", "origin", "git@github.com:example/acme-api.git")
    parts = [{"name": "hive", "repo_slug": "example__acme-hive"},
             {"name": "api", "repo_slug": "example__acme-api"}]
    dep = {"folder": str(folder), "parts": ["hive", "api"]}
    assert desk_deploy.default_lock_slug(dep, parts) == "example__acme-api"
    git(folder, "remote", "set-url", "origin", "git@github.com:example/acme-hive.git")
    assert desk_deploy.default_lock_slug(dep, parts) == "example__acme-hive"  # its own origin
    git(folder, "remote", "set-url", "origin", "git@github.com:Other/thing.git")
    assert desk_deploy.default_lock_slug(dep, parts) == "example__acme-api"   # first covered



async def test_a_fast_forward_that_changes_the_script_does_not_deploy(env):
    """C3: the folders are fast-forwarded before the run — the script that runs must be the confirmed one."""
    prints = iter(["fp", "changed by the fast-forward"])
    env.desk.deploy.fingerprint = lambda folder, command: next(prints)
    await deploy(env)
    assert env.calls.honest and env.calls.runs == []
    assert (await env.db.list_desk_deploys("p1"))[0]["state"] == "failed"
    assert "the deploy script changed" in (await env.db.get_desk_issue("o__r", 3))["stopped_why"]
    assert not any("deploy script" in c["body"] for c in env.gh.comments.get(3, []))


async def test_rows_without_a_covering_deploy_close_as_not_deployed(env):
    """I6: a removed deploy (or an unticked part) must not leave merged fixes waiting for ever."""
    await env.db.delete_desk_deploy("d1")
    await deploy(env)
    for n in (3, 4):
        assert (await env.db.get_desk_issue("o__r", n))["state"] == "shipped"
        assert env.gh.issues[n]["state"] == "closed"
    assert "Merged to `beta` in #" in status(env, 3) and "Glyph" not in status(env, 3)
