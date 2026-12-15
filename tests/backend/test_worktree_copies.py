"""A copy of the project per plan task: one worktree per repository, laid out as in the project,
under Glyph's data dir, landed all or nothing (spec 2026-09-27 §3, plan Task 6).

Real git under `tmp_path`, like `test_worktrees.py`. A crash is stood for the way that file does it:
`worktrees._drop_liveness()` lets go of every lock this process holds, cleaning nothing up — exactly
what this process ending does — so the sweep finds the copy held by no one.
"""
import asyncio
import os
import subprocess
from pathlib import Path

import pytest

import glyph.agent.worktrees as wt


def _sh(*argv, cwd):
    subprocess.run(["git", *argv], cwd=str(cwd), check=True, capture_output=True, text=True)


def _out(*argv, cwd):
    return subprocess.run(["git", *argv], cwd=str(cwd), check=True,
                          capture_output=True, text=True).stdout.strip()


def _repo(path):
    """A git repository at `path` with a local identity and one commit (README.md)."""
    path.mkdir(parents=True, exist_ok=True)
    _sh("init", "-q", "-b", "master", cwd=path)
    _sh("config", "user.email", "t@t", cwd=path)
    _sh("config", "user.name", "t", cwd=path)
    _sh("config", "commit.gpgsign", "false", cwd=path)
    (path / "README.md").write_text("start\n")
    _sh("add", "-A", cwd=path)
    _sh("commit", "-qm", "start", cwd=path)
    return path


def _commit(path, name, text):
    (path / name).write_text(text)
    _sh("add", "-A", cwd=path)
    _sh("commit", "-qm", f"change {name}", cwd=path)


def _head(path):
    return _out("rev-parse", "HEAD", cwd=path)


def _tree(path):
    return _out("rev-parse", "HEAD^{tree}", cwd=path)


def _registered(repo):
    return _out("worktree", "list", "--porcelain", cwd=repo).count("worktree ")


def _branches(repo):
    return _out("branch", "--list", "glyph/sub/*", "--format=%(refname:short)", cwd=repo).split()


# ---------------------------------------------------------------------------
# the brief's tests
# ---------------------------------------------------------------------------

def test_layout_root_is_the_folder_holding_every_repo_and_the_work_dir(tmp_path):
    a, b = _repo(tmp_path / "p" / "a"), _repo(tmp_path / "p" / "b")
    assert wt.layout_root(str(a), [str(a), str(b)]) == str((tmp_path / "p").resolve())
    assert wt.layout_root(str(a / "sub"), [str(a)]) == str(a.resolve())


def test_copy_blocker_reasons(tmp_path):
    p = tmp_path / "p"
    a, b = _repo(p / "a"), _repo(p / "b")
    assert wt.copy_blocker(str(p), [str(a), str(b)]) is None
    (p / "notes.txt").write_text("x")
    assert "notes.txt" in wt.copy_blocker(str(p), [str(a), str(b)])
    (p / "notes.txt").unlink()
    (p / ".DS_Store").write_text("")                         # hidden entries don't count
    assert wt.copy_blocker(str(p), [str(a), str(b)]) is None
    (a / "dirty.txt").write_text("x")
    assert "uncommitted" in wt.copy_blocker(str(p), [str(a), str(b)])
    (a / "dirty.txt").unlink()
    inner = _repo(a / "inner")
    subprocess.run(["git", "-C", str(a), "commit", "-qam", "x", "--allow-empty"], check=True)
    assert "inside" in (wt.copy_blocker(str(p), [str(a), str(b), str(inner)]) or "")
    assert wt.copy_blocker(str(tmp_path / "nowhere"), []) is not None


async def test_prepare_copy_lays_out_every_repo_and_stands_where_the_session_does(tmp_path):
    p = tmp_path / "p"
    a, b = _repo(p / "a"), _repo(p / "b")
    c = await wt.prepare_copy(str(a), [str(a), str(b)], "k1", tmp_path / "data")
    assert Path(c.root) == tmp_path / "data" / "copies" / "k1"
    assert (Path(c.root) / "a" / ".git").exists() and (Path(c.root) / "b" / ".git").exists()
    assert Path(c.cwd) == Path(c.root) / "a"
    assert {Path(t.repo).name for t in c.trees} == {"a", "b"}
    await wt.discard_copy(c, keep_branches=False)
    assert not Path(c.root).exists()
    assert _registered(a) == 1 and _registered(b) == 1
    assert _branches(a) == [] and _branches(b) == []


async def test_land_all_lands_every_repo(tmp_path):
    p = tmp_path / "p"
    a, b = _repo(p / "a"), _repo(p / "b")
    c = await wt.prepare_copy(str(p), [str(a), str(b)], "k2", tmp_path / "data")
    (Path(c.root) / "a" / "x.txt").write_text("x")
    (Path(c.root) / "b" / "y.txt").write_text("y")
    await wt.collect_copy(c, "work", "Glyph-Subagent: k2")
    out = await wt.land_all(c, asyncio.Lock(), tmp_path / "data")
    assert isinstance(out, wt.Landed)
    assert (a / "x.txt").exists() and (b / "y.txt").exists()
    assert len(out.landed) == 2 and out.onto == "a: master, b: master"
    assert out.landed == [_head(a), _head(b)]
    assert not list((tmp_path / "data" / "worktrees").rglob("land-*"))   # integrations removed


async def test_land_all_lands_nothing_when_one_repo_conflicts(tmp_path):
    p = tmp_path / "p"
    a, b = _repo(p / "a"), _repo(p / "b")
    c = await wt.prepare_copy(str(p), [str(a), str(b)], "k3", tmp_path / "data")
    (Path(c.root) / "a" / "x.txt").write_text("from copy")
    (Path(c.root) / "b" / "README.md").write_text("from copy\n")
    await wt.collect_copy(c, "work", "Glyph-Subagent: k3")
    _commit(b, "README.md", "moved on meanwhile\n")          # b's checkout changed the same file
    a_head = subprocess.run(["git", "-C", str(a), "rev-parse", "HEAD"], capture_output=True,
                            text=True).stdout
    out = await wt.land_all(c, asyncio.Lock(), tmp_path / "data")
    assert isinstance(out, wt.Conflict)
    assert subprocess.run(["git", "-C", str(a), "rev-parse", "HEAD"], capture_output=True,
                          text=True).stdout == a_head          # a untouched: all or nothing
    assert not (a / "x.txt").exists()
    assert wt.describe_not_landed(out) == "in b: it conflicts with earlier work in README.md"
    assert not list((tmp_path / "data" / "worktrees").rglob("land-*"))   # a's integration too


async def test_land_all_with_no_work_is_nothing(tmp_path):
    p = tmp_path / "p"
    a = _repo(p / "a")
    c = await wt.prepare_copy(str(a), [str(a)], "k4", tmp_path / "data")
    assert isinstance(await wt.land_all(c, asyncio.Lock(), tmp_path / "data"), wt.Nothing)


async def test_the_sweep_removes_an_abandoned_copy_and_keeps_its_work(tmp_path):
    p = tmp_path / "p"
    a = _repo(p / "a")
    c = await wt.prepare_copy(str(a), [str(a)], "k5", tmp_path / "data")
    (Path(c.root) / "left.txt").write_text("unsaved")          # a one-repo copy: root IS the tree
    wt._drop_liveness()               # the crash: nobody holds it (as test_worktrees.py does)
    kept = await wt.sweep(tmp_path / "data")
    assert not (tmp_path / "data" / "copies" / "k5").exists()
    assert any(k.branch == "glyph/sub/k5" for k in kept)
    assert [k.key for k in kept] == ["k5"]
    assert "left.txt" in _out("show", "--name-only", "--format=", "glyph/sub/k5", cwd=a)
    assert _registered(a) == 1


# ---------------------------------------------------------------------------
# the open points
# ---------------------------------------------------------------------------

async def test_a_one_repo_copy_is_the_worktree_at_the_copy_root_and_can_be_made_again(tmp_path):
    """Choice: prepare_copy never pre-creates the copy root, only its parent; git makes the root
    when the one repository sits at "." of the layout. A second copy with the same key over one
    left behind (not discarded) is made cleanly: its registration and branch are replaced."""
    a = _repo(tmp_path / "p" / "a")
    data = tmp_path / "data"
    c = await wt.prepare_copy(str(a / "sub"), [str(a)], "same", data)
    assert Path(c.root) == data / "copies" / "same"
    assert (Path(c.root) / ".git").is_file() and (Path(c.root) / "README.md").exists()
    assert Path(c.cwd) == Path(c.root) / "sub"
    assert [t.path for t in c.trees] == [c.root]
    (Path(c.root) / "stale.txt").write_text("left behind")
    wt._drop_liveness()
    again = await wt.prepare_copy(str(a), [str(a)], "same", data)
    assert not (Path(again.root) / "stale.txt").exists()
    assert _registered(a) == 2 and _branches(a) == ["glyph/sub/same"]
    await wt.discard_copy(again, keep_branches=False)
    assert _registered(a) == 1 and _branches(a) == []


async def test_a_copy_whose_folder_vanished_can_be_made_again(tmp_path):
    """The registration a vanished copy folder leaves in the repository held its branch: git
    refused to delete it, and `worktree add -b` refused to make it again."""
    p = tmp_path / "p"
    a, b = _repo(p / "a"), _repo(p / "b")
    data = tmp_path / "data"
    c = await wt.prepare_copy(str(p), [str(a), str(b)], "gone", data)
    wt._drop_liveness()
    import shutil
    shutil.rmtree(c.root)
    again = await wt.prepare_copy(str(p), [str(a), str(b)], "gone", data)
    assert (Path(again.root) / "a" / ".git").is_file()
    assert _registered(a) == 2 and _registered(b) == 2
    await wt.discard_copy(again, keep_branches=False)
    assert _registered(a) == 1 and _registered(b) == 1


async def _same_work_two_ways(tmp_path, conflict: bool, already: bool = False):
    """The same work landed once by `land` (a plain worktree) and once by `land_all` (a one-tree
    copy), in two identical projects."""
    outs = []
    for how in ("land", "land_all"):
        a = _repo(tmp_path / how / "a")
        data = tmp_path / how / "data"
        if how == "land":
            w = await wt.prepare(str(a), "same1", data)
            place = Path(w.path)
        else:
            c = await wt.prepare_copy(str(a), [str(a)], "same1", data)
            place = Path(c.root)
        (place / "README.md").write_text("from the copy\n")
        (place / "new.txt").write_text("new\n")
        if how == "land":
            await wt.collect(w, "work", "Glyph-Subagent: same1")
        else:
            await wt.collect_copy(c, "work", "Glyph-Subagent: same1")
        if conflict:
            _commit(a, "README.md", "moved on\n")
        if already:
            _commit(a, "README.md", "from the copy\n")
            _commit(a, "new.txt", "new\n")
        if how == "land":
            out = await wt.land(w, asyncio.Lock(), data)
        else:
            out = await wt.land_all(c, asyncio.Lock(), data)
        outs.append((out, a))
    return outs


async def test_a_one_tree_copy_lands_exactly_as_land_does(tmp_path):
    (one, a1), (two, a2) = await _same_work_two_ways(tmp_path / "clean", conflict=False)
    assert type(one) is type(two) is wt.Landed
    assert one.onto == two.onto == "master"
    assert len(one.landed) == len(two.landed) == 1 and one.already == two.already == []
    assert _tree(a1) == _tree(a2)
    assert wt.describe_landed(one).split(":")[0] == wt.describe_landed(two).split(":")[0]

    (one, _), (two, _) = await _same_work_two_ways(tmp_path / "conflict", conflict=True)
    assert type(one) is type(two) is wt.Conflict
    assert one == two and one.onto == two.onto == "master"
    assert wt.describe_not_landed(one) == wt.describe_not_landed(two)

    (one, _), (two, _) = await _same_work_two_ways(tmp_path / "already", conflict=False,
                                                   already=True)
    assert type(one) is type(two) is wt.Landed
    assert one.landed == two.landed == [] and one.onto == two.onto == "master"
    assert wt.describe_landed(one) == wt.describe_landed(two)


# ---------------------------------------------------------------------------
# defects in the brief's code, each shown here
# ---------------------------------------------------------------------------

async def _two_repo_copy(tmp_path, key):
    p = tmp_path / "p"
    a, b = _repo(p / "a"), _repo(p / "b")
    c = await wt.prepare_copy(str(p), [str(a), str(b)], key, tmp_path / "data")
    (Path(c.root) / "a" / "x.txt").write_text("x\n")
    (Path(c.root) / "b" / "y.txt").write_text("y\n")
    await wt.collect_copy(c, "work", f"Glyph-Subagent: {key}")
    return a, b, c


async def test_a_refusal_names_its_repository_without_garbling_the_reason(tmp_path):
    """The brief put "in <repo>: " into Blocked.detail, which several kinds read as data: an
    in-progress merge read "in the middle of a in b: merge", and a dirty checkout never said
    which repository it was."""
    a, b, c = await _two_repo_copy(tmp_path, "names")
    (b / ".git" / "MERGE_HEAD").write_text(_head(b) + "\n")
    out = await wt.land_all(c, asyncio.Lock(), tmp_path / "data")
    assert isinstance(out, wt.Blocked) and out.kind == "inprogress" and out.detail == "merge"
    assert wt.describe_not_landed(out) == (
        "in b: your checkout is in the middle of a merge; finish it, then try again")
    (b / ".git" / "MERGE_HEAD").unlink()
    (b / "README.md").write_text("mine\n")
    out = await wt.land_all(c, asyncio.Lock(), tmp_path / "data")
    assert out == wt.Blocked("dirty", ["README.md"], "glyph/sub/names")
    assert wt.describe_not_landed(out).startswith("in b: your checkout has uncommitted changes")
    assert not (a / "x.txt").exists()


async def test_a_fast_forward_failing_part_way_says_what_landed(tmp_path, monkeypatch):
    a, b, c = await _two_repo_copy(tmp_path, "part")
    real = wt._fast_forward

    async def ff(repo, sha):
        if Path(repo).name == "b":
            return 1, "fatal: Unable to create '.git/HEAD.lock': File exists."
        return await real(repo, sha)
    monkeypatch.setattr(wt, "_fast_forward", ff)
    out = await wt.land_all(c, asyncio.Lock(), tmp_path / "data")
    assert isinstance(out, wt.Blocked) and out.kind == "busy"
    assert (a / "x.txt").exists() and not (b / "y.txt").exists()
    line = wt.describe_not_landed(out)
    assert line.startswith("in b: another git process") and line.endswith("(already landed: a)")


async def test_a_stop_during_the_fast_forwards_lands_every_repository(tmp_path, monkeypatch):
    """Once the fast-forwards start, a Stop must not split them: the brief's loop ran each one to
    its end but raised before the next, so a landed and b did not."""
    a, b, c = await _two_repo_copy(tmp_path, "stop")
    real, started = wt._fast_forward, asyncio.Event()

    async def ff(repo, sha):
        started.set()
        await asyncio.sleep(0.2)
        return await real(repo, sha)
    monkeypatch.setattr(wt, "_fast_forward", ff)
    task = asyncio.create_task(wt.land_all(c, asyncio.Lock(), tmp_path / "data"))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert (a / "x.txt").exists() and (b / "y.txt").exists()
    assert not list((tmp_path / "data" / "worktrees").rglob("land-*"))


async def test_a_stop_while_removing_the_integrations_is_passed_on(tmp_path, monkeypatch):
    a, b, c = await _two_repo_copy(tmp_path, "rm")
    real, started = wt._remove_integration, asyncio.Event()

    async def slow(repo, path):
        started.set()
        await asyncio.sleep(0.2)
        return await real(repo, path)
    monkeypatch.setattr(wt, "_remove_integration", slow)
    task = asyncio.create_task(wt.land_all(c, asyncio.Lock(), tmp_path / "data"))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not list((tmp_path / "data" / "worktrees").rglob("land-*"))   # every one still removed


async def test_every_checkout_is_checked_again_right_before_the_fast_forwards(tmp_path,
                                                                               monkeypatch):
    """`_land` checks the checkout immediately before its fast-forward. Checked once per repository
    and then fast-forwarded after the OTHER repositories' landings were built, an ignored file the
    person put in a's way meanwhile was overwritten without a word."""
    p = tmp_path / "p"
    a, b = _repo(p / "a"), _repo(p / "b")
    _commit(a, ".gitignore", "x.txt\n")
    c = await wt.prepare_copy(str(p), [str(a), str(b)], "again", tmp_path / "data")
    (Path(c.root) / "a" / "x.txt").write_text("from the copy\n")
    _sh("add", "-f", "x.txt", cwd=Path(c.root) / "a")
    _sh("commit", "-qm", "x", cwd=Path(c.root) / "a")
    (Path(c.root) / "b" / "y.txt").write_text("y\n")
    await wt.collect_copy(c, "work", "Glyph-Subagent: again")
    real = wt._integrate

    async def meanwhile(repo, path, head, shas, branch):
        if Path(repo).name == "b":
            (a / "x.txt").write_text("the person's own\n")     # ignored in a: git keeps no copy
        return await real(repo, path, head, shas, branch)
    monkeypatch.setattr(wt, "_integrate", meanwhile)
    out = await wt.land_all(c, asyncio.Lock(), tmp_path / "data")
    assert isinstance(out, wt.Blocked) and out.kind == "untracked" and out.files == ["x.txt"]
    assert (a / "x.txt").read_text() == "the person's own\n"
    assert not (b / "y.txt").exists()


async def test_a_one_repo_copy_keeps_its_lock_inside_the_data_dir(tmp_path):
    """The brief's `_lock_path` looked only at a path's parents, so the worktree AT a copy's root
    (a one-repo copy) fell through to the old layout: `<data>/../worktrees.live/copies/<key>.lock`,
    outside the data dir."""
    a = _repo(tmp_path / "p" / "a")
    data = tmp_path / "data"
    c = await wt.prepare_copy(str(a), [str(a)], "lk", data)
    assert not (tmp_path / "worktrees.live").exists()
    assert [x.parent.name for x in (data / "copies.live").rglob("*.lock")] == ["lk"]
    await wt.discard_copy(c, keep_branches=False)
    assert not list((data / "copies.live").rglob("*.lock"))


async def test_a_data_dir_inside_a_folder_named_copies_keeps_the_worktree_layout(tmp_path):
    """The brief's `_lock_path` took ANY ancestor under a folder named `copies` for a copy, so an
    ordinary worktree of a data dir at `…/copies/home` put its lock outside the data dir, where the
    sweep's folder-gone pass never looks."""
    a = _repo(tmp_path / "p" / "a")
    data = tmp_path / "copies" / "home"
    w = await wt.prepare(str(a), "plain1", data)
    assert list((data / "worktrees.live").rglob("*.lock"))
    assert not (tmp_path / "copies.live").exists()
    await wt.discard(w, keep_branch=False)


async def test_the_sweep_never_touches_a_live_copy_or_what_its_leaf_made(tmp_path):
    """The brief's sweep took every `.git` FILE under a copy (a submodule the leaf initialised, a
    nested checkout) for a worktree of its own: held by no one, it was removed from a LIVE copy."""
    p = tmp_path / "p"
    a, b = _repo(p / "a"), _repo(p / "b")
    data = tmp_path / "data"
    c = await wt.prepare_copy(str(p), [str(a), str(b)], "live", data)
    nested = Path(c.root) / "a" / "vendor" / "lib"
    nested.mkdir(parents=True)
    (nested / ".git").write_text("gitdir: /nowhere/.git/modules/lib\n")
    (nested / "code.txt").write_text("the leaf's\n")
    (data / "worktrees").mkdir(exist_ok=True)                  # as after any landing
    await wt.sweep(data)
    assert (nested / "code.txt").exists()
    assert (Path(c.root) / "a" / ".git").exists() and (Path(c.root) / "b" / ".git").exists()
    await wt.discard_copy(c, keep_branches=False)


async def test_the_sweep_settles_a_copy_whose_folder_is_gone(tmp_path):
    """A crashed copy whose folder is gone still has its lock notes and its registrations: the
    sweep forgets each registration by path and settles its branch."""
    p = tmp_path / "p"
    a, b = _repo(p / "a"), _repo(p / "b")
    data = tmp_path / "data"
    c = await wt.prepare_copy(str(p), [str(a), str(b)], "vanish", data)
    (Path(c.root) / "a" / "w.txt").write_text("w\n")
    await wt.collect_copy(c, "w", "t")
    wt._drop_liveness()
    import shutil
    shutil.rmtree(c.root)
    kept = await wt.sweep(data)
    assert [(Path(k.repo).name, k.key, k.branch) for k in kept] == [("a", "vanish",
                                                                     "glyph/sub/vanish")]
    assert _registered(a) == 1 and _registered(b) == 1
    assert _branches(a) == ["glyph/sub/vanish"] and _branches(b) == []
    assert not list((data / "copies.live").rglob("*.lock"))


async def test_discard_copy_keeps_only_branches_with_work(tmp_path):
    p = tmp_path / "p"
    a, b = _repo(p / "a"), _repo(p / "b")
    c = await wt.prepare_copy(str(p), [str(a), str(b)], "keep", tmp_path / "data")
    (Path(c.root) / "b" / "y.txt").write_text("y\n")
    await wt.collect_copy(c, "work", "t")
    await wt.discard_copy(c, keep_branches=True)
    assert _branches(a) == [] and _branches(b) == ["glyph/sub/keep"]
    assert not Path(c.root).exists()


async def test_prepare_copy_is_all_or_nothing(tmp_path, monkeypatch):
    p = tmp_path / "p"
    a, b = _repo(p / "a"), _repo(p / "b")
    real = wt._copy_ignored_files

    async def fail_on_b(repo, path):
        if Path(repo).name == "b":
            raise OSError("disk full")
        return await real(repo, path)
    monkeypatch.setattr(wt, "_copy_ignored_files", fail_on_b)
    with pytest.raises(OSError):
        await wt.prepare_copy(str(p), [str(a), str(b)], "half", tmp_path / "data")
    assert not (tmp_path / "data" / "copies" / "half").exists()
    assert _registered(a) == 1 and _registered(b) == 1
    assert _branches(a) == [] and _branches(b) == []


# ---------------------------------------------------------------------------
# review round 1
# ---------------------------------------------------------------------------

async def test_the_sweep_keeps_a_live_copy_whose_repository_sits_five_levels_down(tmp_path):
    """The walk stopped four levels down: a live copy with its repositories deeper was found
    empty, and its folder removed under the running leaf."""
    q = tmp_path / "q"
    a, b = _repo(q / "m" / "n" / "o" / "s" / "a"), _repo(q / "x" / "y" / "z" / "w" / "b")
    data = tmp_path / "data"
    c = await wt.prepare_copy(str(q), [str(a), str(b)], "deep", data)
    await wt.sweep(data)
    assert (Path(c.root) / "m" / "n" / "o" / "s" / "a" / ".git").is_file()
    assert (Path(c.root) / "x" / "y" / "z" / "w" / "b" / ".git").is_file()
    await wt.discard_copy(c, keep_branches=False)


async def test_the_sweep_keeps_the_work_of_a_crashed_copy_five_levels_down(tmp_path):
    p = tmp_path / "p"
    a, b = _repo(p / "a"), _repo(p / "x" / "y" / "z" / "w" / "b")
    data = tmp_path / "data"
    c = await wt.prepare_copy(str(p), [str(a), str(b)], "deep2", data)
    (Path(c.root) / "x" / "y" / "z" / "w" / "b" / "unsaved.txt").write_text("unsaved\n")
    wt._drop_liveness()
    kept = await wt.sweep(data)
    assert [(Path(k.repo).name, k.branch) for k in kept] == [("b", "glyph/sub/deep2")]
    assert "unsaved.txt" in _out("show", "--name-only", "--format=", "glyph/sub/deep2", cwd=b)
    assert not Path(c.root).exists()
    assert _registered(a) == 1 and _registered(b) == 1


async def test_the_sweep_never_removes_a_copy_folder_a_live_process_holds(tmp_path):
    """A copy being made: its folder is there and its lock is held, but git has not written the
    worktree's `.git` yet. The walk finds nothing; the lock says it is live."""
    a = _repo(tmp_path / "p" / "a")
    data = tmp_path / "data"
    place = data / "copies" / "making" / "a"
    place.mkdir(parents=True)
    wt._hold(str(place), {"repo": str(a.resolve()), "rel": "a"})
    try:
        await wt.sweep(data)
        assert place.is_dir()
    finally:
        wt._release(str(place))


async def test_a_stop_after_a_part_way_failure_carries_what_landed(tmp_path, monkeypatch):
    """A Stop in the fast-forwards, when a landed and b refused: the cancel still goes on, and it
    carries the named result, so the caller can say a landed and b did not."""
    a, b, c = await _two_repo_copy(tmp_path, "stop2")
    real, started = wt._fast_forward, asyncio.Event()

    async def ff(repo, sha):
        started.set()
        await asyncio.sleep(0.2)
        if Path(repo).name == "b":
            return 1, "fatal: Unable to create '.git/HEAD.lock': File exists."
        return await real(repo, sha)
    monkeypatch.setattr(wt, "_fast_forward", ff)
    task = asyncio.create_task(wt.land_all(c, asyncio.Lock(), tmp_path / "data"))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError) as stopped:
        await task
    out = stopped.value.landing
    assert isinstance(out, wt.Blocked) and out.in_repo == "b" and out.landed_before == "a"
    assert (a / "x.txt").exists() and not (b / "y.txt").exists()


async def test_a_stop_after_every_repository_landed_carries_the_landing(tmp_path, monkeypatch):
    a, b, c = await _two_repo_copy(tmp_path, "stop3")
    real, started = wt._fast_forward, asyncio.Event()

    async def ff(repo, sha):
        started.set()
        await asyncio.sleep(0.1)
        return await real(repo, sha)
    monkeypatch.setattr(wt, "_fast_forward", ff)
    task = asyncio.create_task(wt.land_all(c, asyncio.Lock(), tmp_path / "data"))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError) as stopped:
        await task
    out = stopped.value.landing
    assert isinstance(out, wt.Landed) and out.onto == "a: master, b: master"
    assert out.landed == [_head(a), _head(b)]


async def test_a_fast_forward_that_raises_names_what_landed_before_it(tmp_path, monkeypatch):
    a, b, c = await _two_repo_copy(tmp_path, "raise")
    real = wt._fast_forward

    async def ff(repo, sha):
        if Path(repo).name == "b":
            raise OSError("no space left on device")
        return await real(repo, sha)
    monkeypatch.setattr(wt, "_fast_forward", ff)
    out = await wt.land_all(c, asyncio.Lock(), tmp_path / "data")
    assert isinstance(out, wt.Blocked) and out.kind == "git"
    assert out.in_repo == "b" and out.landed_before == "a"
    assert "no space left on device" in wt.describe_not_landed(out)
    assert (a / "x.txt").exists() and not (b / "y.txt").exists()
    assert not list((tmp_path / "data" / "landings").glob("*.json"))    # nothing left part-way


async def test_the_recheck_runs_when_another_repository_was_already_there(tmp_path, monkeypatch):
    """a is checked, then b's landing is built and found already there: a's fast-forward must
    still be checked again after b's build."""
    p = tmp_path / "p"
    a, b = _repo(p / "a"), _repo(p / "b")
    _commit(a, ".gitignore", "x.txt\n")
    c = await wt.prepare_copy(str(p), [str(a), str(b)], "there", tmp_path / "data")
    (Path(c.root) / "a" / "x.txt").write_text("from the copy\n")
    _sh("add", "-f", "x.txt", cwd=Path(c.root) / "a")
    _sh("commit", "-qm", "x", cwd=Path(c.root) / "a")
    (Path(c.root) / "b" / "y.txt").write_text("y\n")
    await wt.collect_copy(c, "work", "Glyph-Subagent: there")
    _commit(b, "y.txt", "y\n")                                 # b's change is already there
    real = wt._integrate

    async def meanwhile(repo, path, head, shas, branch):
        if Path(repo).name == "b":
            (a / "x.txt").write_text("the person's own\n")
        return await real(repo, path, head, shas, branch)
    monkeypatch.setattr(wt, "_integrate", meanwhile)
    out = await wt.land_all(c, asyncio.Lock(), tmp_path / "data")
    assert isinstance(out, wt.Blocked) and out.kind == "untracked" and out.in_repo == "a"
    assert (a / "x.txt").read_text() == "the person's own\n"
