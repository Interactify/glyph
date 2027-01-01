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
