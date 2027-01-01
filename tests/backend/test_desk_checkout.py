"""The desk works in a copy Glyph owns: the newest origin/<branch>, fetched fresh each run, never the
person's checkout. Ignored files (node_modules) survive between runs so a run does not reinstall."""
from __future__ import annotations

import asyncio
import subprocess

import pytest

from glyph.github.desk_checkout import DeskCheckoutError, desk_checkout


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


class Mgr:
    """The two RepoManager helpers desk_checkout uses, as plain local git (no network, no auth)."""

    async def _run_git(self, cwd, *args):
        proc = await asyncio.create_subprocess_exec("git", *args, cwd=cwd, stdout=subprocess.PIPE,
                                                    stderr=subprocess.PIPE)
        out, err = await proc.communicate()
        return proc.returncode, out.decode(), err.decode()

    async def _git(self, cwd, *args):
        return await self._run_git(cwd, *args)

    async def _git_auth(self, cwd, *args, url):
        return await self._run_git(cwd, *args)


@pytest.fixture
def origin(tmp_path):
    """A bare 'GitHub' with main and beta, plus a working clone to push from."""
    bare = tmp_path / "origin.git"
    git(tmp_path, "init", "--bare", "-b", "main", str(bare))
    work = tmp_path / "pusher"
    git(tmp_path, "clone", str(bare), str(work))
    git(work, "config", "user.email", "t@t"); git(work, "config", "user.name", "t")
    (work / ".gitignore").write_text("node_modules/\n")
    (work / "app.txt").write_text("one\n")
    git(work, "add", "."); git(work, "commit", "-m", "x")
    git(work, "push", "origin", "main")
    git(work, "checkout", "-b", "beta"); git(work, "push", "origin", "beta")
    return bare, work


def _repo(bare, local_path):
    return {"slug": "o__r", "url": str(bare), "local_path": str(local_path)}


async def test_first_use_clones_and_returns_the_branch_head(origin, tmp_path):
    bare, work = origin
    path, sha = await desk_checkout(Mgr(), _repo(bare, work), "beta", home=str(tmp_path / "home"))
    assert path == str(tmp_path / "home" / "desk" / "o__r")
    assert sha == git(work, "rev-parse", "beta")


async def test_a_later_use_sees_new_commits_and_drops_local_edits(origin, tmp_path):
    bare, work = origin
    home = str(tmp_path / "home")
    path, _ = await desk_checkout(Mgr(), _repo(bare, work), "beta", home=home)
    (work / "app.txt").write_text("two\n"); git(work, "commit", "-am", "y"); git(work, "push", "origin", "beta")
    with open(f"{path}/app.txt", "w") as f:
        f.write("a stray edit\n")
    path2, sha2 = await desk_checkout(Mgr(), _repo(bare, work), "beta", home=home)
    assert sha2 == git(work, "rev-parse", "beta")
    assert open(f"{path2}/app.txt").read() == "two\n"


async def test_ignored_files_survive(origin, tmp_path):
    bare, work = origin
    home = str(tmp_path / "home")
    path, _ = await desk_checkout(Mgr(), _repo(bare, work), "beta", home=home)
    (tmp_path / "home" / "desk" / "o__r" / "node_modules").mkdir()
    (tmp_path / "home" / "desk" / "o__r" / "node_modules" / "x").write_text("kept")
    await desk_checkout(Mgr(), _repo(bare, work), "beta", home=home)
    assert open(f"{path}/node_modules/x").read() == "kept"


async def test_a_missing_branch_is_a_reason(origin, tmp_path):
    bare, work = origin
    with pytest.raises(DeskCheckoutError) as e:
        await desk_checkout(Mgr(), _repo(bare, work), "nope", home=str(tmp_path / "home"))
    assert "nope" in e.value.reason


async def test_the_persons_checkout_is_untouched(origin, tmp_path):
    bare, work = origin
    (work / "wip.txt").write_text("the person's work in progress\n")
    head, status = git(work, "rev-parse", "HEAD"), git(work, "status", "--porcelain")
    await desk_checkout(Mgr(), _repo(bare, work), "beta", home=str(tmp_path / "home"))
    assert git(work, "rev-parse", "HEAD") == head and git(work, "status", "--porcelain") == status


async def test_dependencies_are_installed_once_when_missing(tmp_path):
    """I7: a fresh copy has no node_modules; the repo's own lockfile install runs, and only then."""
    from glyph.github.desk_checkout import prepare_dependencies
    (tmp_path / "package-lock.json").write_text("{}")
    ran = []

    async def runner(cmd, *, cwd):
        ran.append(cmd)
        (tmp_path / "node_modules").mkdir(exist_ok=True)
        return 0, "added 3 packages"
    note = await prepare_dependencies(str(tmp_path), run=runner)
    assert ran == ["npm ci"] and "installed" in note
    note2 = await prepare_dependencies(str(tmp_path), run=runner)
    assert ran == ["npm ci"] and note2 == ""


async def test_a_failed_install_is_said(tmp_path):
    from glyph.github.desk_checkout import prepare_dependencies
    (tmp_path / "composer.lock").write_text("{}")

    async def runner(cmd, *, cwd):
        return 1, "composer: command not found"
    note = await prepare_dependencies(str(tmp_path), run=runner)
    assert "composer install" in note and "failed" in note


ERESOLVE = """npm error code ERESOLVE
npm error ERESOLVE could not resolve
npm error
npm error While resolving: @vitejs/plugin-react@1.3.2
npm error Found: vite@5.4.0
npm error Fix the upstream dependency conflict, or retry
npm error this command with --force or --legacy-peer-deps
npm error
npm error A complete log of this run can be found in: /Users/x/.npm/_logs/2026-11-30T07_32_10_000Z-debug-0.log
"""


async def test_a_peer_conflict_is_retried_the_way_npm_advises(tmp_path):
    from glyph.github.desk_checkout import prepare_dependencies
    (tmp_path / "package-lock.json").write_text("{}")
    ran = []

    async def runner(cmd, *, cwd):
        ran.append(cmd)
        if "--legacy-peer-deps" not in cmd:
            return 1, ERESOLVE
        (tmp_path / "node_modules").mkdir(exist_ok=True)
        return 0, "added 3 packages"
    note = await prepare_dependencies(str(tmp_path), run=runner)
    assert ran == ["npm ci", "npm ci --legacy-peer-deps"]
    assert "installed with `npm ci --legacy-peer-deps`" in note and "peer" in note


async def test_a_failed_install_names_the_error_not_the_log_file_and_is_tried_again(tmp_path):
    from glyph.github.desk_checkout import prepare_dependencies
    (tmp_path / "package-lock.json").write_text("{}")
    ran = []

    async def runner(cmd, *, cwd):
        ran.append(cmd)
        (tmp_path / "node_modules").mkdir(exist_ok=True)       # npm can leave a half-filled folder
        return 1, "npm error code E404\nnpm error 404 Not Found - GET https://registry/x - Not found\n" \
                  "npm error A complete log of this run can be found in: /u/.npm/_logs/a-debug-0.log\n"
    note = await prepare_dependencies(str(tmp_path), run=runner)
    assert ran == ["npm ci"]                                   # not a peer conflict: no retry
    assert "404 Not Found" in note and "_logs" not in note
    assert not (tmp_path / "node_modules").exists()
    await prepare_dependencies(str(tmp_path), run=runner)
    assert ran == ["npm ci", "npm ci"]                         # the next run tries again


def test_the_failure_line_falls_back_to_the_last_line_that_is_not_a_log_pointer():
    from glyph.github.desk_checkout import failure_line
    assert failure_line("something\nbroke here\n") == "broke here"
    assert failure_line("") == ""


# ---- Python: a copy without an environment ran no test at all (31/12) ------------------------------

def _py_repo(tmp_path, extra="[project.optional-dependencies]\ndev = ['pytest>=8']\ndocs = ['mkdocs']\n"):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_a.py").write_text("def test_a(): pass\n")
    (tmp_path / "backend").mkdir()
    (tmp_path / "backend" / "pyproject.toml").write_text("[project]\nname = 'x'\n" + extra)
    return tmp_path


async def test_a_python_copy_gets_its_own_environment_once(tmp_path):
    from glyph.github.desk_checkout import prepare_dependencies
    path, ran = _py_repo(tmp_path), []

    async def run(cmd, cwd=None):
        ran.append((cmd, cwd))
        (path / "backend" / ".venv").mkdir(exist_ok=True)
        return 0, ""
    note = await prepare_dependencies(str(path), run=run)
    (cmd, cwd), = ran
    assert cwd == str(path / "backend") and ".venv" in cmd and ".[dev]" in cmd and "docs" not in cmd
    assert "environment" in note
    assert (path / "backend" / ".venv" / ".gitignore").read_text() == "*\n"   # `clean -fd` keeps it
    await prepare_dependencies(str(path), run=run)
    assert len(ran) == 1


async def test_a_failed_python_install_leaves_nothing_and_says_so(tmp_path):
    from glyph.github.desk_checkout import prepare_dependencies
    path = _py_repo(tmp_path, extra="")

    async def run(cmd, cwd=None):
        (path / "backend" / ".venv").mkdir()
        return 1, "error: no matching distribution"
    assert "failed" in await prepare_dependencies(str(path), run=run)
    assert not (path / "backend" / ".venv").exists()


async def test_a_repository_without_python_tests_gets_no_environment(tmp_path):
    from glyph.github.desk_checkout import prepare_dependencies
    (tmp_path / "requirements.txt").write_text("requests\n")

    async def run(cmd, cwd=None):
        raise AssertionError(cmd)
    assert await prepare_dependencies(str(tmp_path), run=run) == ""


async def test_the_install_goes_on_to_a_python_the_packages_exist_for(tmp_path):
    """1/1: the newest Python on the machine was 3.15, and a dependency had no build for it yet."""
    from glyph.github.desk_checkout import prepare_dependencies
    path, tried = _py_repo(tmp_path), []

    async def run(cmd, cwd=None):
        assert not (path / "backend" / ".venv").exists()          # nothing left of the try before
        tried.append(cmd)
        (path / "backend" / ".venv").mkdir()
        return (0, "") if len(tried) == 2 else (1, "you require CPython 3.15, but we only found wheels for cp311")
    assert "environment is in" in await prepare_dependencies(str(path), run=run)
    assert len(tried) == 2 and tried[0] != tried[1]
    assert "3.15" not in " ".join(tried)


async def test_a_repository_that_pins_its_python_is_asked_first(tmp_path):
    from glyph.github.desk_checkout import prepare_dependencies
    path, tried = _py_repo(tmp_path), []
    (path / ".python-version").write_text("3.10.4\n")

    async def run(cmd, cwd=None):
        tried.append(cmd)
        return 0, ""
    await prepare_dependencies(str(path), run=run)
    assert "3.10" in tried[0]
