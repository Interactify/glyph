"""The desk works out how a repository is set up, proves it, keeps it (github/desk_setup.py)."""
from __future__ import annotations

import subprocess
from types import SimpleNamespace

import pytest_asyncio

from glyph.github import desk_recipe as dr
from glyph.github.desk import IssueDesk
from glyph.github.desk_recipe import SetupProof
from glyph.persistence.db import Database

from tests.backend.desk_fakes import NOW, FakeEngine, FakeGH, fake_app

GOOD = {"versions": [{"what": "Python 3.11", "file": "README.md", "quote": "python 3.11"}],
        "install": [{"cmd": "mkdir env", "cwd": ""}], "build": [], "path": ["env"], "missing": []}


@pytest_asyncio.fixture
async def env(tmp_path, monkeypatch):
    monkeypatch.setattr(dr, "tools_dir", lambda: str(tmp_path / "tools"))
    db = await Database.connect(str(tmp_path / "t.db"))
    await db.create_project("p1", "Acme")
    await db.add_github_repo("o__r", "https://github.com/o/r", str(tmp_path / "person"), "main")
    await db.set_desk("o__r", mode="fix", scope="all", branch="beta", project_id="p1")
    gh, engine = FakeGH(), FakeEngine(db)
    engine.reports["setup"] = GOOD
    engine.tool_for["setup"] = "report_setup"
    origin = tmp_path / "origin"
    origin.mkdir()
    (origin / "README.md").write_text("use python 3.11\n")
    (origin / "tests").mkdir()
    (origin / "tests" / "test_a.py").write_text("def test_a(): pass\n")
    (origin / "other.txt").write_text("1")

    def commit():
        for args in (["init", "-q"], ["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x"]):
            subprocess.run(["git", *args], cwd=origin, check=True, capture_output=True)
    commit()

    async def checkout(mgr, repo, branch, *, home, sub=""):
        p = tmp_path / f"copy-{sub}"
        subprocess.run(["rm", "-rf", str(p)], check=True)
        subprocess.run(["git", "clone", "-q", str(origin), str(p)], check=True)
        return str(p), "base1"
    now = [NOW]
    desk = IssueDesk(db, engine, {"github_bot_login": "glyph-bot", "execution_model": "srv::coder"}, lambda: gh,
                     home=str(tmp_path / "home"), start_app=fake_app, checkout=checkout, clock=lambda: now[0],
                     poll_session_s=0)
    proofs, proven = [SetupProof(True, passed=5)], []

    async def prove(path, recipe, run=None):
        proven.append(recipe)
        return proofs.pop(0) if len(proofs) > 1 else proofs[0]
    desk.setup.prove_fn = prove

    async def nothing(*a, **k):
        return None
    desk.fix.run = nothing
    gh.add_issue(1)
    try:
        yield SimpleNamespace(db=db, gh=gh, engine=engine, desk=desk, proofs=proofs, proven=proven, origin=origin,
                              commit=commit, now=now, tmp=tmp_path)
    finally:
        await db.close()


async def once(env):
    await env.desk.tick()
    await env.desk.join()


async def kinds(env):
    return [(await env.db.get_session(s))["kind"] for s, _p, _t in env.engine.runs]


async def row(env):
    return await env.db.get_desk_setup("o__r")


async def later(env):
    env.now[0] += 1000
    await once(env)


async def test_a_repository_is_set_up_before_anything_runs_in_it_and_only_once(env):
    await once(env)
    assert await kinds(env) == ["setup"] and (await row(env))["state"] == "ready"
    text = env.engine.runs[0][2]
    assert "READ how the repository says" in text and "`pytest" in text and "not run a large suite to its end" in text
    await later(env)
    assert await kinds(env) == ["setup", "investigate"]
    assert (await env.desk.setup.describe("o__r"))["versions"] == [{"what": "Python 3.11", "file": "README.md"}]


async def test_a_repository_with_nothing_to_do_is_left_alone(env):
    env.gh.issues.clear()
    await once(env)
    assert env.engine.runs == []


async def test_what_does_not_work_goes_back_to_the_run_and_ends_after_three(env):
    env.proofs[:] = [SetupProof(False, why="No module named x")]
    await once(env)
    assert await kinds(env) == ["setup"] * 3
    assert "No module named x" in env.engine.runs[1][2] and "mkdir env" in env.engine.runs[1][2]
    assert (await row(env))["state"] == "missing" and "No module" in (await row(env))["why"]
    await later(env)
    assert await kinds(env) == ["setup"] * 3 + ["investigate"]          # an investigation goes on without
    assert "not set up" in env.engine.runs[-1][2]
    await env.db.put_desk_issue("o__r", 1, state="queued-fix")
    await env.db.set_desk("o__r", mode="fix", scope="all", branch="beta", project_id="p1", hunt=True)
    for _ in range(3):
        await later(env)
    assert len(env.engine.runs) == 4                                    # no fix, no hunt, no new try
    assert (await env.db.get_github_repo("o__r"))["desk_failures"] in (0, None)
    repo = await env.db.get_github_repo("o__r")
    assert (await env.desk.hunt.describe("o__r", repo, "r"))["state"] == "blocked"


async def test_failures_are_asked_about_once_and_the_better_recipe_is_kept(env):
    env.proofs[:] = [SetupProof(True, passed=100, failed=9, failing=["t.py::test_browser"]),
                     SetupProof(True, passed=90, failed=19)]
    await once(env)
    assert await kinds(env) == ["setup"] * 2
    assert "t.py::test_browser" in env.engine.runs[1][2]
    got = await env.desk.setup.describe("o__r")
    assert (got["state"], got["passed"], got["failed"]) == ("ready", 100, 9)


async def test_a_program_said_to_be_missing_is_looked_for_once_more(env):
    env.engine.reports["setup"] = {**GOOD, "missing": [{"what": "PHP 8.3", "file": "README.md", "quote": "use"}]}
    await once(env)
    assert await kinds(env) == ["setup"] * 2 and env.proven == []
    assert (await row(env))["state"] == "missing" and (await row(env))["why"] == "needs PHP 8.3 (README.md)"


async def test_a_version_nobody_wrote_is_sent_back(env):
    env.engine.reports["setup"] = {**GOOD, "versions": [{"what": "Python 3.15", "file": "README.md", "quote": "3.15"}]}
    await once(env)
    assert env.proven == [] and "does not say" in env.engine.runs[1][2]


async def test_only_a_file_it_rests_on_makes_it_due_and_a_recipe_that_still_works_needs_no_run(env):
    await once(env)
    (env.origin / "other.txt").write_text("2")
    env.commit()
    await later(env)
    assert len(env.proven) == 1
    await env.db.put_desk_issue("o__r", 1, state="queued")
    (env.origin / "README.md").write_text("use python 3.11 or so\n")
    env.commit()
    await later(env)
    assert len(env.proven) == 2 and (await kinds(env)).count("setup") == 1
    assert (await row(env))["state"] == "ready"


async def test_a_missing_setup_is_tried_again_when_the_repository_says_something_new_or_the_person_asks(env):
    env.proofs[:] = [SetupProof(False, why="no")]
    await once(env)
    await later(env)
    n = (await kinds(env)).count("setup")
    await env.db.put_desk_issue("o__r", 1, state="queued")
    (env.origin / "Dockerfile").write_text("FROM python:3.11\n")
    env.commit()
    env.proofs[:] = [SetupProof(True, passed=1)]
    await later(env)
    assert (await kinds(env)).count("setup") == n + 1 and (await row(env))["state"] == "ready"
    await env.db.put_desk_issue("o__r", 1, state="queued")
    await env.desk.setup.retry("o__r")
    await once(env)
    assert len(env.proven) >= 2


async def test_a_run_gets_a_copy_that_is_set_up(env):
    await once(env)
    repo = await env.db.get_github_repo("o__r")
    path, _ = await env.desk.checkout(None, repo, "beta", home="", sub="x")
    note, why = await env.desk.setup.prepare(repo, path)
    assert why == "" and "Python 3.11 (README.md)" in note and (env.tmp / "copy-x" / "env").is_dir()

    async def offline(path, recipe, run=None):
        return "$ npm ci\nnetwork is down"
    env.desk.setup.install_fn = offline
    path, _ = await env.desk.checkout(None, repo, "beta", home="", sub="y")
    assert (await env.desk.setup.prepare(repo, path))[1].endswith("network is down")


async def test_a_setup_cut_off_by_a_restart_starts_over(env):
    await env.db.create_session("s9", "p1", "setup", kind="setup")
    await env.db.put_desk_setup("o__r", state="due", session_id="s9")
    stopped = []
    env.engine.request_stop = stopped.append
    await once(env)
    assert stopped == ["s9"] and (await row(env))["state"] == "ready"


def test_the_setup_runs_shell_changes_only_its_copy(tmp_path):
    from glyph.agent.desk_kinds import wire_setup
    from glyph.agent.engine import _run_kind_blocked_tools
    from glyph.tools.base import ToolRegistry
    from glyph.tools.shell import ShellTool
    reg = ToolRegistry()
    shell = ShellTool()
    reg.register(shell)
    wire_setup(reg, {"kind": "setup"}, str(tmp_path), )
    assert shell.refuse("brew install php", str(tmp_path)) and not shell.refuse("npm ci", str(tmp_path))
    assert shell.env["PIP_REQUIRE_VIRTUALENV"] == "1" and reg.get("report_setup") is not None
    assert "github" in _run_kind_blocked_tools({"kind": "setup"}) or "delegate" in _run_kind_blocked_tools({"kind": "setup"})


async def test_the_same_recipe_again_is_not_proved_again(env):
    """1/1: the second look ended in the same recipe, and the whole suite ran four minutes more."""
    env.proofs[:] = [SetupProof(True, passed=100, failed=9, failing=["t.py::test_x"])]
    await once(env)
    assert await kinds(env) == ["setup"] * 2 and len(env.proven) == 1
    got = await env.desk.setup.describe("o__r")
    assert (got["state"], got["passed"], got["failed"]) == ("ready", 100, 9)


async def test_a_recipe_that_works_is_kept_before_the_second_look(env):
    """A restart during the second look cost the recipe that was already proved."""
    env.proofs[:] = [SetupProof(True, passed=100, failed=9, failing=["t.py::test_x"])]
    seen, ask = [], env.desk.setup._ask

    async def asked(*a, **k):
        seen.append(dict(await row(env) or {}))
        return await ask(*a, **k)
    env.desk.setup._ask = asked
    await once(env)
    assert [s.get("state") for s in seen] == [None, "ready"] and "mkdir env" in seen[1]["recipe"]
    assert (await row(env))["state"] == "ready"


async def test_a_second_look_cut_off_by_a_restart_is_stopped_and_the_recipe_stays(env):
    await once(env)
    await env.db.create_session("left", "p1", "setup")
    await env.db.set_session_status("left", "running")
    await env.db.put_desk_setup("o__r", session_id="left")
    stopped = []
    env.engine.request_stop = stopped.append
    await env.desk.setup.recover(await env.db.get_github_repo("o__r"))
    assert stopped == ["left"] and (await row(env))["state"] == "ready"


async def test_the_tab_is_told_which_step_it_is_and_since_when(env):
    env.proofs[:] = [SetupProof(True, passed=1100, failed=9, failing=["t.py::test_x"]), SetupProof(True, passed=1109)]
    said, ask, prove = [], env.desk.setup._ask, env.desk.setup.prove_fn

    async def note():
        got = await env.desk.setup.describe("o__r")
        assert got["state"] == "running" and got["at"] == env.now[0]
        said.append(got["why"])

    async def asked(*a, **k):
        got = await ask(*a, **k)
        await note()
        env.now[0] += 60
        if len(said) > 2:
            got = {**got, "install": [{"cmd": "mkdir env more", "cwd": ""}]}
        return got

    async def proved(*a, **k):
        await note()
        env.now[0] += 60
        return await prove(*a, **k)
    env.desk.setup._ask, env.desk.setup.prove_fn = asked, proved
    await once(env)
    assert said == ["Setting up: reading how the repository is set up",
                    "Setting up: running its tests in a fresh copy",
                    "Setting up: it works, 1,100 tests passed; checking whether the 9 that failed lack something",
                    "Setting up: running its tests again with what was missing"]


async def test_an_error_in_the_second_look_does_not_undo_what_works(env):
    env.proofs[:] = [SetupProof(True, passed=100, failed=9, failing=["t.py::test_x"])]
    ask, n = env.desk.setup._ask, []

    async def asked(*a, **k):
        n.append(1)
        if len(n) == 2:
            raise RuntimeError("the model server went away")
        return await ask(*a, **k)
    env.desk.setup._ask = asked
    await once(env)
    assert (await row(env))["state"] == "ready" and (await env.desk.setup.describe("o__r"))["passed"] == 100
