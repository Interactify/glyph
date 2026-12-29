"""The worktree lifecycle (C2 Task 1) against REAL git.

Every repository here is a throwaway under `tmp_path`. `_repo()` always gives it a local identity
(`user.email`/`user.name`) so a commit never depends on this machine's global git config — except
the one test that specifically exercises the fallback identity, which isolates HOME so there is
provably no identity anywhere.
"""
import asyncio
import os
import subprocess

import pytest

from glyph.agent.worktrees import (
    Blocked,
    Conflict,
    Landed,
    Nothing,
    Worktree,
    branching_blocker,
    collect,
    discard,
    land,
    prepare,
)


def _sh(*argv, cwd):
    subprocess.run(["git", *argv], cwd=str(cwd), check=True, capture_output=True, text=True)


def _sh_out(*argv, cwd):
    return subprocess.run(["git", *argv], cwd=str(cwd), check=True,
                          capture_output=True, text=True).stdout.strip()


def _repo(path):
    path.mkdir(parents=True, exist_ok=True)
    _sh("init", "-q", "-b", "master", cwd=path)
    _sh("config", "user.email", "t@t", cwd=path)
    _sh("config", "user.name", "t", cwd=path)
    _sh("config", "commit.gpgsign", "false", cwd=path)
    return path


def _commit(path, name, content, message):
    (path / name).write_text(content)
    _sh("add", "-A", cwd=path)
    _sh("commit", "-qm", message, cwd=path)


def _head(path):
    return _sh_out("rev-parse", "HEAD", cwd=path)


# ---------------------------------------------------------------------------
# branching_blocker
# ---------------------------------------------------------------------------

def test_blocker_not_a_git_repo(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    assert branching_blocker(str(plain), [str(plain)]) == "not a git repo"


def test_blocker_uncommitted_changes(tmp_path):
    repo = _repo(tmp_path / "repo")
    _commit(repo, "a.txt", "one\n", "first")
    (repo / "a.txt").write_text("dirty\n")
    assert branching_blocker(str(repo), [str(repo)]) == "the working tree has uncommitted changes"


def test_blocker_more_than_one_repository(tmp_path):
    repo = _repo(tmp_path / "repo")
    _commit(repo, "a.txt", "one\n", "first")
    other = tmp_path / "other"
    other.mkdir()
    assert branching_blocker(str(repo), [str(repo), str(other)]) == "more than one repository"


def test_blocker_detached_head(tmp_path):
    repo = _repo(tmp_path / "repo")
    _commit(repo, "a.txt", "one\n", "first")
    sha = _head(repo)
    _sh("checkout", "-q", sha, cwd=repo)
    assert branching_blocker(str(repo), [str(repo)]) == "detached HEAD"


def test_blocker_none_when_clean(tmp_path):
    repo = _repo(tmp_path / "repo")
    _commit(repo, "a.txt", "one\n", "first")
    assert branching_blocker(str(repo), [str(repo)]) is None


# ---------------------------------------------------------------------------
# prepare
# ---------------------------------------------------------------------------

async def test_prepare_copies_small_ignored_files_and_never_an_ignored_directory(tmp_path):
    """C1/I7: an ignored directory is neither linked nor copied (a link named `node_modules` is a
    FILE to git, so a `node_modules/` pattern does not ignore it — it was committed, and landing it
    replaced the person's real directory). Small ignored files are copied; big ones are not."""
    repo = _repo(tmp_path / "repo")
    (repo / ".gitignore").write_text("node_modules/\n.env\nbig.bin\n")
    (repo / "node_modules").mkdir()
    (repo / "node_modules" / "pkg.js").write_text("module.exports = 1;\n")
    (repo / ".env").write_text("SECRET=1\n")
    (repo / "big.bin").write_bytes(b"x" * ((1 << 20) + 1))
    _commit(repo, "a.txt", "one\n", "first")
    base = _head(repo)

    data_dir = tmp_path / "glyph-data"
    wt = await prepare(str(repo), "deleg-1", data_dir)

    assert isinstance(wt, Worktree)
    assert wt.base == base
    assert wt.repo == str(repo.resolve())
    assert wt.branch == "glyph/sub/deleg-1"
    from pathlib import Path
    wt_path = Path(wt.path)
    assert wt_path.is_dir()
    assert _head(wt_path) == base

    assert not os.path.lexists(wt_path / "node_modules")
    assert not os.path.lexists(wt_path / "big.bin")
    env = wt_path / ".env"
    assert env.is_file() and not env.is_symlink()
    assert env.read_text() == "SECRET=1\n"
    assert _sh_out("status", "--porcelain", cwd=wt_path) == ""     # nothing there to commit


# ---------------------------------------------------------------------------
# collect
# ---------------------------------------------------------------------------

async def test_collect_self_committed_work(tmp_path):
    repo = _repo(tmp_path / "repo")
    _commit(repo, "a.txt", "one\n", "first")
    data_dir = tmp_path / "glyph-data"
    wt = await prepare(str(repo), "deleg-2", data_dir)

    from pathlib import Path
    wt_path = Path(wt.path)
    (wt_path / "b.txt").write_text("two\n")
    _sh("add", "-A", cwd=wt_path)
    _sh("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "sub-agent commit", cwd=wt_path)
    sub_sha = _head(wt_path)

    shas = await collect(wt, "message", "Glyph-Subagent: deleg-2")
    assert shas == [sub_sha]


async def test_collect_commits_uncommitted_remainder(tmp_path):
    repo = _repo(tmp_path / "repo")
    _commit(repo, "a.txt", "one\n", "first")
    data_dir = tmp_path / "glyph-data"
    wt = await prepare(str(repo), "deleg-3", data_dir)

    from pathlib import Path
    wt_path = Path(wt.path)
    (wt_path / "c.txt").write_text("three\n")   # left uncommitted

    shas = await collect(wt, "Do the thing", "Glyph-Subagent: deleg-3")
    assert len(shas) == 1
    status = _sh_out("status", "--porcelain", cwd=wt_path)
    assert status == ""
    subject = _sh_out("log", "-1", "--format=%s", cwd=wt_path)
    assert subject == "Do the thing"
    body = _sh_out("log", "-1", "--format=%b", cwd=wt_path)
    assert "Glyph-Subagent: deleg-3" in body


async def test_collect_names_the_bot_account_beside_the_author(tmp_path):
    from glyph.github import coauthor
    repo = _repo(tmp_path / "repo")
    _commit(repo, "a.txt", "one\n", "first")
    wt = await prepare(str(repo), "deleg-co", tmp_path / "glyph-data")
    from pathlib import Path
    (Path(wt.path) / "c.txt").write_text("three\n")
    coauthor.configure("glyphy-bot", 7)
    try:
        await collect(wt, "Do the thing", "Glyph-Subagent: deleg-co")
    finally:
        coauthor.configure(None, None)
    body = _sh_out("log", "-1", "--format=%b", cwd=Path(wt.path))
    # one trailer block: the sub-agent line and the co-author line together
    assert body.strip().splitlines() == [
        "Glyph-Subagent: deleg-co",
        "Co-Authored-By: Glyph <7+glyphy-bot@users.noreply.github.com>"]


async def test_collect_no_work_returns_empty(tmp_path):
    repo = _repo(tmp_path / "repo")
    _commit(repo, "a.txt", "one\n", "first")
    data_dir = tmp_path / "glyph-data"
    wt = await prepare(str(repo), "deleg-4", data_dir)

    shas = await collect(wt, "message", "Glyph-Subagent: deleg-4")
    assert shas == []


async def test_collect_falls_back_to_glyph_identity(tmp_path, monkeypatch):
    """No identity anywhere (HOME isolated to an empty dir, no local repo config) — collect() must
    still succeed, using -c user.name=Glyph -c user.email=glyph@localhost for that one commit."""
    fake_home = tmp_path / "empty-home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", "/dev/null")
    monkeypatch.delenv("GIT_AUTHOR_NAME", raising=False)
    monkeypatch.delenv("GIT_AUTHOR_EMAIL", raising=False)
    monkeypatch.delenv("GIT_COMMITTER_NAME", raising=False)
    monkeypatch.delenv("GIT_COMMITTER_EMAIL", raising=False)

    repo = tmp_path / "repo"
    repo.mkdir()
    _sh("init", "-q", "-b", "master", cwd=repo)
    _sh("config", "commit.gpgsign", "false", cwd=repo)
    # No user.email / user.name configured anywhere for this repo.
    (repo / "a.txt").write_text("one\n")
    _sh("add", "-A", cwd=repo)
    _sh("-c", "user.name=Glyph", "-c", "user.email=glyph@localhost", "commit", "-qm", "first", cwd=repo)

    data_dir = tmp_path / "glyph-data"
    wt = await prepare(str(repo), "deleg-5", data_dir)

    from pathlib import Path
    wt_path = Path(wt.path)
    (wt_path / "b.txt").write_text("two\n")

    shas = await collect(wt, "Fallback identity", "Glyph-Subagent: deleg-5")
    assert len(shas) == 1
    author = _sh_out("log", "-1", "--format=%an <%ae>", cwd=wt_path)
    assert author == "Glyph <glyph@localhost>"


# ---------------------------------------------------------------------------
# land
# ---------------------------------------------------------------------------

async def test_land_two_branches_different_files_in_order(tmp_path):
    repo = _repo(tmp_path / "repo")
    _commit(repo, "a.txt", "one\n", "first")
    data_dir = tmp_path / "glyph-data"
    lock = asyncio.Lock()

    wt1 = await prepare(str(repo), "deleg-6a", data_dir)
    from pathlib import Path
    (Path(wt1.path) / "x.txt").write_text("x\n")
    shas1 = await collect(wt1, "add x", "Glyph-Subagent: deleg-6a")

    wt2 = await prepare(str(repo), "deleg-6b", data_dir)
    (Path(wt2.path) / "y.txt").write_text("y\n")
    shas2 = await collect(wt2, "add y", "Glyph-Subagent: deleg-6b")

    res1 = await land(wt1, lock)
    assert isinstance(res1, Landed)
    assert res1.shas == shas1

    res2 = await land(wt2, lock)
    assert isinstance(res2, Landed)
    assert res2.shas == shas2

    assert (repo / "x.txt").is_file()
    assert (repo / "y.txt").is_file()
    log = _sh_out("log", "--format=%s", cwd=repo).splitlines()
    assert log == ["add y", "add x", "first"]  # newest first


async def test_land_conflict_leaves_checkout_untouched_and_keeps_branch(tmp_path):
    repo = _repo(tmp_path / "repo")
    _commit(repo, "a.txt", "one\n", "first")
    data_dir = tmp_path / "glyph-data"
    lock = asyncio.Lock()

    wt1 = await prepare(str(repo), "deleg-7a", data_dir)
    from pathlib import Path
    (Path(wt1.path) / "a.txt").write_text("wt1 version\n")
    await collect(wt1, "wt1 edits a", "Glyph-Subagent: deleg-7a")

    wt2 = await prepare(str(repo), "deleg-7b", data_dir)
    (Path(wt2.path) / "a.txt").write_text("wt2 version\n")
    await collect(wt2, "wt2 edits a", "Glyph-Subagent: deleg-7b")

    res1 = await land(wt1, lock)
    assert isinstance(res1, Landed)

    head_before = _head(repo)
    res2 = await land(wt2, lock)
    assert isinstance(res2, Conflict)
    assert res2.files == ["a.txt"]
    assert res2.branch == wt2.branch

    assert _sh_out("status", "--porcelain", cwd=repo) == ""
    assert _head(repo) == head_before
    branches = _sh_out("branch", "--list", wt2.branch, cwd=repo)
    assert wt2.branch in branches


async def test_land_nothing_when_no_commits(tmp_path):
    repo = _repo(tmp_path / "repo")
    _commit(repo, "a.txt", "one\n", "first")
    data_dir = tmp_path / "glyph-data"
    lock = asyncio.Lock()

    wt = await prepare(str(repo), "deleg-8", data_dir)
    res = await land(wt, lock)
    assert isinstance(res, Nothing)


async def test_land_holds_the_lock(tmp_path):
    repo = _repo(tmp_path / "repo")
    _commit(repo, "a.txt", "one\n", "first")
    data_dir = tmp_path / "glyph-data"
    lock = asyncio.Lock()

    wt = await prepare(str(repo), "deleg-9", data_dir)
    from pathlib import Path
    (Path(wt.path) / "z.txt").write_text("z\n")
    await collect(wt, "add z", "Glyph-Subagent: deleg-9")

    await lock.acquire()
    try:
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(land(wt, lock), timeout=0.2)
    finally:
        lock.release()

    res = await land(wt, lock)
    assert isinstance(res, Landed)


# ---------------------------------------------------------------------------
# discard
# ---------------------------------------------------------------------------

async def test_discard_removes_worktree_and_branch(tmp_path):
    repo = _repo(tmp_path / "repo")
    _commit(repo, "a.txt", "one\n", "first")
    data_dir = tmp_path / "glyph-data"

    wt = await prepare(str(repo), "deleg-10", data_dir)
    from pathlib import Path
    assert Path(wt.path).is_dir()

    await discard(wt, keep_branch=False)

    assert not Path(wt.path).exists()
    listing = _sh_out("worktree", "list", cwd=repo)
    assert wt.path not in listing
    branches = _sh_out("branch", "--list", wt.branch, cwd=repo)
    assert branches == ""


async def test_discard_keep_branch(tmp_path):
    repo = _repo(tmp_path / "repo")
    _commit(repo, "a.txt", "one\n", "first")
    data_dir = tmp_path / "glyph-data"

    wt = await prepare(str(repo), "deleg-11", data_dir)
    await discard(wt, keep_branch=True)

    from pathlib import Path
    assert not Path(wt.path).exists()
    branches = _sh_out("branch", "--list", wt.branch, cwd=repo)
    assert wt.branch in branches


async def test_discard_is_idempotent(tmp_path):
    repo = _repo(tmp_path / "repo")
    _commit(repo, "a.txt", "one\n", "first")
    data_dir = tmp_path / "glyph-data"

    wt = await prepare(str(repo), "deleg-12", data_dir)
    await discard(wt, keep_branch=False)
    await discard(wt, keep_branch=False)  # must not raise


# ---------------------------------------------------------------------------
# C2 Task 2 additions: key validation, where a landing went, the per-turn landing order
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("key", ["", "../x", "a/b", "a b", "x" * 65, "é", "a.b"])
async def test_prepare_refuses_a_key_that_is_not_a_plain_name(tmp_path, key):
    """The key names a directory and a git ref: nothing that could climb out of either."""
    repo = _repo(tmp_path / "repo")
    _commit(repo, "a.txt", "one\n", "first")
    with pytest.raises(ValueError):
        await prepare(str(repo), key, tmp_path / "data")
    assert not (tmp_path / "data").exists()


async def test_landed_says_the_new_commits_and_the_branch_they_are_on(tmp_path):
    repo = _repo(tmp_path / "repo")
    _commit(repo, "a.txt", "one\n", "first")
    wt = await prepare(str(repo), "k1", tmp_path / "data")
    from pathlib import Path
    (Path(wt.path) / "b.txt").write_text("b\n")
    shas = await collect(wt, "add b", "Glyph-Subagent: k1")
    res = await land(wt, asyncio.Lock())
    assert isinstance(res, Landed) and res.shas == shas
    assert res.onto == "master"
    assert res.landed == [_head(repo)]          # the checkout's own new commit, not the branch's
    await discard(wt, keep_branch=False)


async def test_a_landing_chain_releases_in_order_whatever_order_the_slots_finish():
    from glyph.agent.worktrees import LandingChain
    chain = LandingChain(3)
    order = []

    async def one(i, delay):
        slot = chain.slot(i)
        await asyncio.sleep(delay)
        await slot.my_turn()
        order.append(i)
        slot.done()

    await asyncio.wait_for(asyncio.gather(one(0, 0.05), one(1, 0.0), one(2, 0.02)), timeout=2)
    assert order == [0, 1, 2]


async def test_a_landing_chain_never_waits_on_a_slot_that_died():
    """A branch that failed or was stopped resolves its slot (done() in a finally), and a later
    branch still waits for EVERY earlier one — a dead slot 1 must not let 2 overtake a live 0."""
    from glyph.agent.worktrees import LandingChain
    chain = LandingChain(3)
    order = []
    chain.slot(1).done()                 # died before its turn
    chain.slot(1).done()                 # idempotent

    async def two():
        await chain.slot(2).my_turn()
        order.append(2)

    t = asyncio.create_task(two())
    await asyncio.sleep(0.02)
    assert order == []                   # slot 0 is still working
    order.append(0)
    chain.slot(0).done()
    await asyncio.wait_for(t, timeout=1)
    assert order == [0, 2]


def test_the_landing_slot_travels_by_context_and_is_taken_once():
    from glyph.agent.worktrees import LandingChain, set_landing_slot, take_landing_slot
    assert take_landing_slot() is None
    slot = LandingChain(1).slot(0)
    set_landing_slot(slot)
    assert take_landing_slot() is slot
    assert take_landing_slot() is None   # a nested run below the runner never sees it


# ---------------------------------------------------------------------------
# land_branch — a kept branch landed again later, its worktree long gone (C2 Task 3)
# ---------------------------------------------------------------------------

from glyph.agent.worktrees import land_branch  # noqa: E402


async def _kept_conflict(tmp_path):
    """A checkout whose master holds "first" in a.txt, and a kept branch — its worktree removed —
    that wrote "second" there from the same base: the state a conflict card is raised over."""
    repo = _repo(tmp_path / "repo")
    _commit(repo, "README", "r\n", "base")
    wt = await prepare(str(repo), "k1", tmp_path / "data")
    (type(tmp_path)(wt.path) / "a.txt").write_text("second\n")
    await collect(wt, "second", "Glyph-Subagent: k1")
    await discard(wt, keep_branch=True)
    _commit(repo, "a.txt", "first\n", "first")
    return repo, wt


async def test_land_branch_lands_once_the_conflicting_commit_is_reverted(tmp_path):
    repo, wt = await _kept_conflict(tmp_path)
    lock = asyncio.Lock()
    before = _head(repo)
    out = await land_branch(wt.repo, wt.branch, wt.base, lock)
    assert isinstance(out, Conflict) and out.files == ["a.txt"] and out.branch == wt.branch
    assert _head(repo) == before and _sh_out("status", "--porcelain", cwd=repo) == ""

    _sh("revert", "--no-edit", "HEAD", cwd=repo)
    reverted = _head(repo)
    out = await land_branch(wt.repo, wt.branch, wt.base, lock)
    assert isinstance(out, Landed), out
    assert out.onto == "master" and len(out.landed) == 1
    assert _sh_out("rev-list", f"{reverted}..HEAD", cwd=repo).split() == out.landed
    assert (repo / "a.txt").read_text() == "second\n"
    # it never switched branches, and the branch it landed is left for its caller to decide about
    assert _sh_out("symbolic-ref", "--short", "HEAD", cwd=repo) == "master"
    assert _sh_out("branch", "--list", wt.branch, cwd=repo) != ""


async def test_land_branch_nothing_when_the_branch_is_its_base(tmp_path):
    repo = _repo(tmp_path / "repo")
    _commit(repo, "README", "r\n", "base")
    base = _head(repo)
    _sh("branch", "glyph/sub/k2", cwd=repo)
    assert isinstance(await land_branch(str(repo), "glyph/sub/k2", base, asyncio.Lock()), Nothing)


async def test_land_branch_refuses_a_checkout_with_uncommitted_changes(tmp_path):
    """A checkout with uncommitted tracked edits is not landed on: refused before anything is
    touched, and the edit is still there."""
    repo, wt = await _kept_conflict(tmp_path)
    _sh("revert", "--no-edit", "HEAD", cwd=repo)
    (repo / "README").write_text("my unsaved edit\n")
    before = _head(repo)
    out = await land_branch(wt.repo, wt.branch, wt.base, asyncio.Lock())
    assert out == Blocked("dirty", ["README"], wt.branch)
    assert (repo / "README").read_text() == "my unsaved edit\n" and _head(repo) == before


async def test_land_branch_says_a_branch_that_is_gone_is_gone(tmp_path):
    repo = _repo(tmp_path / "repo")
    _commit(repo, "README", "r\n", "base")
    with pytest.raises(LookupError, match="glyph/sub/nope"):
        await land_branch(str(repo), "glyph/sub/nope", _head(repo), asyncio.Lock())


async def test_land_branch_holds_the_lock(tmp_path):
    repo, wt = await _kept_conflict(tmp_path)
    _sh("revert", "--no-edit", "HEAD", cwd=repo)
    lock = asyncio.Lock()
    await lock.acquire()
    before = _head(repo)
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(land_branch(wt.repo, wt.branch, wt.base, lock), timeout=0.2)
    assert _head(repo) == before
    lock.release()


async def test_land_refuses_a_checkout_whose_tracked_files_have_uncommitted_changes(tmp_path):
    """The same guard on the in-run landing: the person edited a tracked file while the branches
    ran."""
    repo = _repo(tmp_path / "repo")
    _commit(repo, "README", "r\n", "base")
    wt = await prepare(str(repo), "k3", tmp_path / "data")
    (type(tmp_path)(wt.path) / "a.txt").write_text("mine\n")
    await collect(wt, "a", "Glyph-Subagent: k3")
    (repo / "README").write_text("typed while it ran\n")
    (repo / "notes.txt").write_text("untracked is fine\n")
    before = _head(repo)
    assert await land(wt, asyncio.Lock()) == Blocked("dirty", ["README"], wt.branch)
    assert (repo / "README").read_text() == "typed while it ran\n" and _head(repo) == before
    (repo / "README").write_text("r\n")                       # only the untracked file is left
    assert isinstance(await land(wt, asyncio.Lock()), Landed)
    await discard(wt, keep_branch=False)


# ---------------------------------------------------------------------------
# C2 final review — every landing that could hurt the checkout, and every kind of failure
# ---------------------------------------------------------------------------

from pathlib import Path  # noqa: E402

from glyph.agent import worktrees as W  # noqa: E402
from glyph.agent.worktrees import describe_landed, sweep  # noqa: E402


def _probe_repo(p):
    """The reviewer's repository: `node_modules/` ignored with a trailing slash."""
    _repo(p)
    (p / "a.txt").write_text("one\n")
    (p / ".gitignore").write_text("node_modules/\n")
    _sh("add", "-A", cwd=p)
    _sh("commit", "-qm", "base", cwd=p)
    return p


async def test_c1_an_ignored_directory_survives_a_landing_and_is_never_committed(tmp_path):
    """C1 (probe test_zz_probe_symlink): the worktree showed `?? node_modules`, `collect` committed
    it, and the landing replaced the person's real directory with a link to itself."""
    repo = _probe_repo(tmp_path / "r")
    (repo / "node_modules").mkdir()
    (repo / "node_modules" / "pkg.js").write_text("dep")
    wt = await prepare(str(repo), "k1", tmp_path / "d")
    assert _sh_out("status", "--porcelain", cwd=wt.path) == ""
    (Path(wt.path) / "a.txt").write_text("changed\n")
    shas = await collect(wt, "work", "Glyph-Subagent: k1")
    assert _sh_out("show", "--name-only", "--format=", shas[-1], cwd=wt.path) == "a.txt"
    assert isinstance(await land(wt, asyncio.Lock()), Landed)
    await discard(wt, keep_branch=False)
    nm = repo / "node_modules"
    assert nm.is_dir() and not nm.is_symlink() and (nm / "pkg.js").read_text() == "dep"
    assert "node_modules" not in _sh_out("ls-files", cwd=repo).split()


async def test_a_branch_that_commits_a_symlink_is_refused_and_the_checkout_is_untouched(tmp_path):
    """Defence in depth: whatever put it there (the sub-agent's own commit), a link never lands."""
    repo = _probe_repo(tmp_path / "r")
    (repo / "node_modules").mkdir()
    (repo / "node_modules" / "pkg.js").write_text("dep")
    wt = await prepare(str(repo), "k1", tmp_path / "d")
    os.symlink(str(repo / "node_modules"), Path(wt.path) / "node_modules")
    _sh("add", "-f", "node_modules", cwd=wt.path)
    _sh("commit", "-qm", "link", cwd=wt.path)
    before = _head(repo)
    out = await land(wt, asyncio.Lock())
    assert out == Blocked("symlink", ["node_modules"], wt.branch)
    assert _head(repo) == before and (repo / "node_modules" / "pkg.js").read_text() == "dep"
    assert not (repo / "node_modules").is_symlink()


async def test_a_branch_that_would_overwrite_an_ignored_directory_is_refused(tmp_path):
    """A plain FILE named like the person's ignored directory: git would delete the directory."""
    repo = _probe_repo(tmp_path / "r")
    (repo / "node_modules").mkdir()
    (repo / "node_modules" / "pkg.js").write_text("dep")
    wt = await prepare(str(repo), "k1", tmp_path / "d")
    (Path(wt.path) / "node_modules").write_text("not a directory\n")
    _sh("add", "-f", "node_modules", cwd=wt.path)
    _sh("commit", "-qm", "file", cwd=wt.path)
    out = await land(wt, asyncio.Lock())
    assert out == Blocked("untracked", ["node_modules"], wt.branch)
    assert (repo / "node_modules" / "pkg.js").read_text() == "dep"


async def test_i4_an_untracked_file_in_the_way_is_not_a_conflict(tmp_path):
    """I4 (probe test_untracked_collision_reported_as_conflict): it came back Conflict(files=[])."""
    repo = _probe_repo(tmp_path / "r")
    wt = await prepare(str(repo), "k1", tmp_path / "d")
    (Path(wt.path) / "new.txt").write_text("agent\n")
    await collect(wt, "new", "t")
    (repo / "new.txt").write_text("person's own untracked\n")
    out = await land(wt, asyncio.Lock())
    assert out == Blocked("untracked", ["new.txt"], wt.branch)
    assert (repo / "new.txt").read_text() == "person's own untracked\n"
    assert "would overwrite files in your checkout that git does not track: new.txt" in \
        W.describe_not_landed(out)


async def test_i4_an_identical_change_counts_as_landed(tmp_path):
    """I4 (probe test_identical_change_reported_as_conflict): two sub-agents made the same fix; the
    second came back Conflict(files=[]) and "try again" could never succeed."""
    repo = _probe_repo(tmp_path / "r")
    wt1 = await prepare(str(repo), "k1", tmp_path / "d")
    wt2 = await prepare(str(repo), "k2", tmp_path / "d")
    for wt in (wt1, wt2):
        (Path(wt.path) / "a.txt").write_text("same fix\n")
        await collect(wt, "fix", "Glyph-Subagent: x")
    assert isinstance(await land(wt1, asyncio.Lock()), Landed)
    before = _head(repo)
    out = await land(wt2, asyncio.Lock())
    assert isinstance(out, Landed) and out.landed == [] and len(out.already) == 1, out
    assert _head(repo) == before and _sh_out("status", "--porcelain", cwd=repo) == ""
    assert describe_landed(out).startswith("Already on master")


async def test_i4_git_busy_is_retryable_and_touches_nothing(tmp_path):
    repo = _probe_repo(tmp_path / "r")
    wt = await prepare(str(repo), "k1", tmp_path / "d")
    (Path(wt.path) / "a.txt").write_text("mine\n")
    await collect(wt, "fix", "t")
    lock_file = repo / ".git" / "index.lock"
    lock_file.write_text("")
    before = _head(repo)
    out = await land(wt, asyncio.Lock())
    assert isinstance(out, Blocked) and out.kind == "busy" and _head(repo) == before
    lock_file.unlink()
    assert isinstance(await land(wt, asyncio.Lock()), Landed)


async def test_i6_a_multi_commit_branch_that_conflicts_is_rolled_back_whole(tmp_path):
    """I6 (probe test_multi_commit_partial_rollback): the second of two commits conflicts; the
    first, already picked, must never reach the checkout. Both were picked in the integration
    worktree, which is thrown away — the checkout is where it began."""
    repo = _probe_repo(tmp_path / "r")
    wt1 = await prepare(str(repo), "k1", tmp_path / "d")
    wt2 = await prepare(str(repo), "k2", tmp_path / "d")
    (Path(wt1.path) / "a.txt").write_text("wt1\n")
    await collect(wt1, "w1", "t")
    (Path(wt2.path) / "b.txt").write_text("b\n")
    _sh("add", "-A", cwd=wt2.path)
    _sh("commit", "-qm", "b", cwd=wt2.path)
    (Path(wt2.path) / "a.txt").write_text("wt2\n")
    await collect(wt2, "w2", "t")
    assert isinstance(await land(wt1, asyncio.Lock()), Landed)
    before = _head(repo)
    out = await land(wt2, asyncio.Lock())
    assert out == Conflict(files=["a.txt"], branch=wt2.branch)
    assert _head(repo) == before
    assert not (repo / "b.txt").exists()
    assert _sh_out("status", "--porcelain", cwd=repo) == ""


async def test_m3_a_checkout_on_a_detached_head_is_not_landed_on(tmp_path):
    repo = _probe_repo(tmp_path / "r")
    wt = await prepare(str(repo), "k1", tmp_path / "d")
    (Path(wt.path) / "a.txt").write_text("mine\n")
    await collect(wt, "fix", "t")
    _sh("checkout", "-q", _head(repo), cwd=repo)             # the person checked out a sha mid-run
    before = _head(repo)
    assert await land(wt, asyncio.Lock()) == Blocked("detached", [], wt.branch)
    assert _head(repo) == before


async def test_a_branch_with_a_merge_commit_is_refused(tmp_path):
    repo = _probe_repo(tmp_path / "r")
    wt = await prepare(str(repo), "k1", tmp_path / "d")
    _sh("checkout", "-q", "-b", "side", cwd=wt.path)
    (Path(wt.path) / "s.txt").write_text("s\n")
    _sh("add", "-A", cwd=wt.path)
    _sh("commit", "-qm", "side", cwd=wt.path)
    _sh("checkout", "-q", wt.branch, cwd=wt.path)
    (Path(wt.path) / "m.txt").write_text("m\n")
    _sh("add", "-A", cwd=wt.path)
    _sh("commit", "-qm", "main", cwd=wt.path)
    _sh("merge", "-q", "--no-ff", "--no-edit", "side", cwd=wt.path)
    before = _head(repo)
    out = await land(wt, asyncio.Lock())
    assert isinstance(out, Blocked) and out.kind == "merge" and _head(repo) == before


async def test_i1_a_cancel_during_prepare_leaves_no_worktree_and_no_branch(tmp_path, monkeypatch):
    """I1 (probe test_zz_probe_prepare_cancel): Stop while the worktree was being set up left it and
    its branch in the person's repository, named nowhere."""
    repo = _probe_repo(tmp_path / "r")
    real = W._copy_ignored_files
    started = asyncio.Event()

    async def slow(repo_, wt_path):
        started.set()
        await asyncio.sleep(0.5)
        await real(repo_, wt_path)
    monkeypatch.setattr(W, "_copy_ignored_files", slow)
    task = asyncio.create_task(prepare(str(repo), "k1", tmp_path / "d"))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert _sh_out("worktree", "list", "--porcelain", cwd=repo).count("worktree ") == 1
    assert _sh_out("branch", "--list", "glyph/sub/*", cwd=repo) == ""
    assert not (tmp_path / "d" / "worktrees" / W._repo_key(str(repo.resolve())) / "k1").exists()


# ---- I2: the boot sweep --------------------------------------------------------------------------


def _mid_pick(repo):
    """A branch of two commits, the first picked and the second stopped mid-conflict IN THE
    CHECKOUT — which a landing no longer ever does (it is built in Glyph's integration worktree), so
    this is the person's own cherry-pick. Returns (original HEAD, branch)."""
    original = _head(repo)
    _sh("checkout", "-q", "-b", "glyph/sub/kx", cwd=repo)
    (repo / "b.txt").write_text("b\n")
    _sh("add", "-A", cwd=repo)
    _sh("commit", "-qm", "b", cwd=repo)
    (repo / "a.txt").write_text("branch\n")
    _sh("commit", "-qam", "a", cwd=repo)
    c1, c2 = _sh_out("rev-list", "--reverse", f"{original}..HEAD", cwd=repo).split()
    _sh("checkout", "-q", "master", cwd=repo)
    (repo / "a.txt").write_text("master\n")
    _sh("commit", "-qam", "master moved", cwd=repo)
    original = _head(repo)
    _sh("cherry-pick", c1, cwd=repo)
    subprocess.run(["git", "cherry-pick", c2], cwd=str(repo), capture_output=True)
    assert (repo / ".git" / "CHERRY_PICK_HEAD").exists()
    return original, "glyph/sub/kx"


async def test_i2_the_sweep_never_touches_a_cherry_pick_the_person_started(tmp_path):
    repo = _probe_repo(tmp_path / "r")
    original, _ = _mid_pick(repo)
    head = _head(repo)
    (tmp_path / "d" / "worktrees").mkdir(parents=True)
    await sweep(tmp_path / "d")                                          # no marker
    assert (repo / ".git" / "CHERRY_PICK_HEAD").exists() and _head(repo) == head != original


async def test_i2_the_sweep_removes_worktrees_and_keeps_only_branches_with_work(tmp_path):
    repo = _probe_repo(tmp_path / "r")
    data = tmp_path / "d"
    empty = await prepare(str(repo), "empty1", data)
    busy = await prepare(str(repo), "work1", data)
    (Path(busy.path) / "w.txt").write_text("w\n")
    await collect(busy, "w", "t")
    (Path(busy.path) / "half.txt").write_text("uncommitted\n")   # what a crash would leave
    W._drop_liveness()                                       # the crash: nothing holds them now
    kept = await sweep(data)
    assert [(k.key, k.branch) for k in kept] == [("work1", "glyph/sub/work1")]
    # m4: what it left uncommitted is on its branch, not thrown away with the worktree
    assert "half.txt" in _sh_out("show", "--name-only", "--format=", "glyph/sub/work1", cwd=repo)
    assert kept[0].repo == str(repo.resolve()) or Path(kept[0].repo).resolve() == repo.resolve()
    assert _sh_out("worktree", "list", "--porcelain", cwd=repo).count("worktree ") == 1
    assert not Path(empty.path).exists() and not Path(busy.path).exists()
    assert _sh_out("branch", "--list", "glyph/sub/*", "--format=%(refname:short)",
                   cwd=repo).split() == ["glyph/sub/work1"]


async def test_glyph_metadata_never_blocks_branching_or_landing(tmp_path):
    """Updating `.glyph/PLAN.md` mid-run (tracked or untracked) must never block worktrees or
    sub-agent landing (regression from 2026-12-19 td-glm & td-qwen-glm)."""
    repo = _probe_repo(tmp_path / "r")
    glyph_dir = repo / ".glyph"
    glyph_dir.mkdir()
    plan_file = glyph_dir / "PLAN.md"
    plan_file.write_text("# Plan v1\n")
    # Untracked `.glyph/PLAN.md` does not block branching
    assert branching_blocker(str(repo), []) is None

    # Track `.glyph/PLAN.md`, commit it, then modify it while a worker runs on a branch
    _sh("add", ".glyph/PLAN.md", cwd=repo)
    _sh("commit", "-qm", "track plan", cwd=repo)
    assert branching_blocker(str(repo), []) is None

    data = tmp_path / "d"
    wt = await prepare(str(repo), "w1", data)
    (Path(wt.path) / "feature.js").write_text("export const x = 1;\n")
    shas = await collect(wt, "add feature", "t")
    assert len(shas) == 1

    # Orchestrator updates `.glyph/PLAN.md` while worker finishes — checkout is dirty ONLY in `.glyph/`
    plan_file.write_text("# Plan v2 (m1 done)\n")
    assert branching_blocker(str(repo), []) is None

    lock = asyncio.Lock()
    out = await land(wt, lock)
    assert isinstance(out, Landed), out
    assert (repo / "feature.js").read_text() == "export const x = 1;\n"
    assert plan_file.read_text() == "# Plan v2 (m1 done)\n"

    # Real tracked code changes still block branching as before
    (repo / "feature.js").write_text("export const x = 2;\n")
    assert branching_blocker(str(repo), []) == "the working tree has uncommitted changes"
