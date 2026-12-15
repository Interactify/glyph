"""A landing is built in Glyph's own integration worktree; the person's checkout is never half-changed.

C2 final fix, round 2. Two review rounds showed that every piece of recovery code that mutates the
person's checkout (abort, reset, undo) became a new way to lose their work. So nothing is recovered
in the checkout any more, because nothing can be left half-done there:

- the branch's commits are cherry-picked in a fresh Glyph worktree, detached at the checkout's HEAD;
- any failure there (conflict, git error) is thrown away with that worktree;
- only a clean result reaches the checkout, by `git merge --ff-only`, after the checkout is
  re-verified (same branch, same HEAD, no tracked change, nothing untracked or ignored in the way);
- the boot sweep removes Glyph's worktrees and names kept branches. It runs nothing in the checkout.

Real git under tmp_path. Every test that could lose the person's data compares a full snapshot of
the checkout — `git status --porcelain=v2`, HEAD, every ref, the index bytes, and a hash of every
file in the working tree INCLUDING ignored ones — before and after.

The re-review's probes (scratchpad/c2rereview/copy/tests/backend/test_zz_rr_*.py) are ported here,
each under the probe's name; every one that showed data loss now passes with the data intact.
"""
import asyncio
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import glyph
from glyph.agent import worktrees as W
from glyph.agent.worktrees import (
    Blocked,
    Conflict,
    Landed,
    collect,
    describe_not_landed,
    discard,
    land,
    land_branch,
    prepare,
    sweep,
)


# ── helpers ───────────────────────────────────────────────────────────────────────────────────

def _sh(*a, cwd, check=True):
    return subprocess.run(["git", *a], cwd=str(cwd), check=check, capture_output=True,
                          text=True).stdout.strip()


def _repo(p: Path, ignore="data/\nnode_modules/\n.env\ncache/\n") -> Path:
    p.mkdir(parents=True)
    _sh("init", "-q", "-b", "master", cwd=p)
    _sh("config", "user.email", "t@t", cwd=p)
    _sh("config", "user.name", "t", cwd=p)
    _sh("config", "commit.gpgsign", "false", cwd=p)
    (p / ".gitignore").write_text(ignore)
    (p / "a.txt").write_text("a\n")
    _sh("add", "-A", cwd=p)
    _sh("commit", "-qm", "base", cwd=p)
    return p


def _commit(p, name, text, msg):
    (p / name).write_text(text)
    _sh("add", "-A", cwd=p)
    _sh("commit", "-qm", msg, cwd=p)
    return _sh("rev-parse", "HEAD", cwd=p)


def _tree_hash(repo: Path) -> str:
    """Every file under the checkout except .git — tracked, untracked AND ignored — with its mode
    and content (a link: its target), in one hash."""
    h = hashlib.sha256()
    for root, dirs, names in os.walk(repo):
        rel_root = Path(root).relative_to(repo)
        if rel_root.parts[:1] == (".git",):
            continue
        dirs.sort()
        for n in sorted(names + [d for d in dirs if os.path.islink(os.path.join(root, d))]):
            f = Path(root) / n
            rel = str(f.relative_to(repo))
            if rel == ".git" or rel.startswith(".git/"):
                continue
            h.update(rel.encode() + b"\0")
            if f.is_symlink():
                h.update(b"L" + os.readlink(f).encode())
            else:
                h.update(oct(f.stat().st_mode).encode() + f.read_bytes())
            h.update(b"\0")
        for d in dirs:                                    # an empty directory counts too
            h.update(b"D" + str((Path(root) / d).relative_to(repo)).encode())
    return h.hexdigest()


def _snapshot(repo: Path) -> dict:
    """Everything a landing or a sweep could change in the person's checkout."""
    git = repo / ".git"
    return {
        "status": _sh("status", "--porcelain=v2", "--branch", "--untracked-files=all",
                      "--ignored=matching", cwd=repo),
        "head": _sh("rev-parse", "HEAD", cwd=repo),
        "sym": _sh("symbolic-ref", "-q", "HEAD", cwd=repo, check=False),
        "refs": _sh("for-each-ref", "--format=%(refname) %(objectname)", cwd=repo),
        "index": hashlib.sha256((git / "index").read_bytes()).hexdigest(),
        "tree": _tree_hash(repo),
        "ops": {n: (git / n).read_text() if (git / n).is_file() else (git / n).exists()
                for n in ("CHERRY_PICK_HEAD", "MERGE_HEAD", "REVERT_HEAD", "sequencer")},
    }


def _changed(before: dict, after: dict) -> dict:
    return {k: (before[k], after[k]) for k in before if before[k] != after[k]}


def _integration_dirs(data: Path) -> list[Path]:
    root = data / "worktrees"
    return sorted(root.glob("*/land-*")) if root.exists() else []


def _registered(repo) -> int:
    return _sh("worktree", "list", "--porcelain", cwd=repo).count("worktree ")


async def _branch(repo, data, key, edit):
    wt = await prepare(str(repo), key, data)
    edit(Path(wt.path))
    shas = await collect(wt, "work", f"Glyph-Subagent: {key}")
    return wt, shas


# ── the new tests the redesign calls for ──────────────────────────────────────────────────────

async def test_a_conflict_leaves_the_checkout_byte_identical(tmp_path):
    """The conflict happens in Glyph's integration worktree and is thrown away with it. The
    checkout — status v2, HEAD, every ref, the index, every file including ignored ones — is
    byte-identical, and the integration worktree is gone."""
    repo = _repo(tmp_path / "r")
    data = tmp_path / "d"
    (repo / "data").mkdir()
    (repo / "data" / "app.sqlite").write_text("precious")
    (repo / "notes.txt").write_text("untracked notes\n")
    wt1, _ = await _branch(repo, data, "k1", lambda w: (w / "a.txt").write_text("one\n"))
    wt2, _ = await _branch(repo, data, "k2", lambda w: (
        (w / "b.txt").write_text("b\n"), (w / "a.txt").write_text("two\n")))
    assert isinstance(await land(wt1, asyncio.Lock()), Landed)
    before = _snapshot(repo)
    out = await land(wt2, asyncio.Lock())
    assert out == Conflict(files=["a.txt"], branch=wt2.branch)
    assert _changed(before, _snapshot(repo)) == {}
    assert _integration_dirs(data) == []
    assert _registered(repo) == 3                       # the checkout + the two branch worktrees


async def test_a_multi_commit_conflict_never_reaches_the_checkout(tmp_path):
    """I6, in the new shape: the first of two commits picks cleanly and the second conflicts. The
    first was only ever in the integration worktree, so there is nothing to roll back."""
    repo = _repo(tmp_path / "r")
    data = tmp_path / "d"
    wt1, _ = await _branch(repo, data, "k1", lambda w: (w / "a.txt").write_text("wt1\n"))
    wt2 = await prepare(str(repo), "k2", data)
    (Path(wt2.path) / "b.txt").write_text("b\n")
    _sh("add", "-A", cwd=wt2.path)
    _sh("commit", "-qm", "b", cwd=wt2.path)
    (Path(wt2.path) / "a.txt").write_text("wt2\n")
    await collect(wt2, "w2", "t")
    assert isinstance(await land(wt1, asyncio.Lock()), Landed)
    before = _snapshot(repo)
    assert await land(wt2, asyncio.Lock()) == Conflict(files=["a.txt"], branch=wt2.branch)
    assert _changed(before, _snapshot(repo)) == {} and not (repo / "b.txt").exists()


_CRASH = r"""
import asyncio, json, os, sys
from pathlib import Path
from glyph.agent import worktrees as W
args = json.loads(sys.argv[1])
async def crash(*a, **k):
    os._exit(9)                        # the process dies: no finally, no cleanup, nothing after
W._fast_forward = crash
wt = W.Worktree(**args["wt"])
asyncio.run(W.land(wt, asyncio.Lock(), Path(args["data"])))
"""


async def test_a_crash_between_the_integration_and_the_fast_forward_leaves_the_checkout_untouched(
        tmp_path):
    """A real crash: a separate Glyph process builds the landing and dies (os._exit) right before
    the fast-forward — no finally runs. The checkout is byte-identical; the integration worktree is
    left behind, and the boot sweep removes it and its registration, touching nothing else."""
    repo = _repo(tmp_path / "r")
    data = tmp_path / "d"
    (repo / "data").mkdir()
    (repo / "data" / "app.sqlite").write_text("precious")
    wt, _ = await _branch(repo, data, "k1", lambda w: (w / "b.txt").write_text("b\n"))
    before = _snapshot(repo)
    env = dict(os.environ, PYTHONPATH=str(Path(glyph.__file__).parent.parent))
    proc = subprocess.run(
        [sys.executable, "-c", _CRASH, json.dumps({
            "wt": {"path": wt.path, "branch": wt.branch, "base": wt.base, "repo": wt.repo},
            "data": str(data)})],
        env=env, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 9, proc.stderr
    assert _changed(before, _snapshot(repo)) == {}
    left = _integration_dirs(data)
    assert len(left) == 1 and _registered(repo) == 3      # checkout, branch worktree, the leftover
    kept = await sweep(data)
    assert _integration_dirs(data) == [] and _registered(repo) == 2
    assert kept == []                                     # the live branch worktree is not swept
    assert Path(wt.path).is_dir()
    assert _changed(before, _snapshot(repo)) == {}
    # and the landing, tried again, lands
    assert isinstance(await land(wt, asyncio.Lock()), Landed)
    assert (repo / "b.txt").read_text() == "b\n"


async def _land_with(tmp_path, meanwhile, *, edit=None):
    """Land a one-commit branch, doing `meanwhile(repo)` in the person's checkout after the
    integration was built and before the fast-forward's checks."""
    repo = _repo(tmp_path / "r")
    data = tmp_path / "d"
    wt, _ = await _branch(repo, data, "k1", edit or (lambda w: (w / "b.txt").write_text("b\n")))
    real = W._integrate

    async def integrate_then(*a, **k):
        out = await real(*a, **k)
        meanwhile(repo)
        return out
    W._integrate = integrate_then
    try:
        out = await land(wt, asyncio.Lock())
    finally:
        W._integrate = real
    return repo, data, wt, out


async def test_head_moved_after_the_integration_began_is_not_landed(tmp_path):
    def person_commits(repo):
        _commit(repo, "mine.txt", "mine\n", "person's own commit")
    repo, data, wt, out = await _land_with(tmp_path, person_commits)
    assert isinstance(out, Blocked) and out.kind == "moved" and out.branch == wt.branch
    assert "moved" in describe_not_landed(out) and "try again" in describe_not_landed(out)
    assert _sh("log", "--format=%s", cwd=repo).splitlines() == ["person's own commit", "base"]
    assert not (repo / "b.txt").exists()
    assert _integration_dirs(data) == []
    assert _sh("branch", "--list", wt.branch, cwd=repo) != ""        # the work is still there
    # try again: it now lands on top of the person's commit
    assert isinstance(await land(wt, asyncio.Lock()), Landed)
    assert _sh("log", "--format=%s", cwd=repo).splitlines()[1:] == ["person's own commit", "base"]


async def test_a_branch_switch_after_the_integration_began_is_not_landed(tmp_path):
    def person_switches(repo):
        _sh("switch", "-q", "-c", "feature", cwd=repo)
    repo, data, wt, out = await _land_with(tmp_path, person_switches)
    assert isinstance(out, Blocked) and out.kind == "switched"
    assert "master" in describe_not_landed(out) and "feature" in describe_not_landed(out)
    assert _sh("rev-parse", "master", cwd=repo) == _sh("rev-parse", "feature", cwd=repo) == wt.base
    assert _integration_dirs(data) == []


async def test_a_tracked_edit_made_during_the_integration_is_not_landed_over(tmp_path):
    def person_edits(repo):
        (repo / "a.txt").write_text("typed meanwhile\n")
    repo, data, wt, out = await _land_with(tmp_path, person_edits)
    assert out == Blocked("dirty", ["a.txt"], wt.branch)
    assert (repo / "a.txt").read_text() == "typed meanwhile\n" and not (repo / "b.txt").exists()


async def test_an_untracked_file_made_during_the_integration_is_not_overwritten(tmp_path):
    def person_creates(repo):
        (repo / "b.txt").write_text("the person's own b\n")
    repo, data, wt, out = await _land_with(tmp_path, person_creates)
    assert out == Blocked("untracked", ["b.txt"], wt.branch)
    assert (repo / "b.txt").read_text() == "the person's own b\n"


async def test_the_integration_worktree_is_removed_whatever_happens(tmp_path, monkeypatch):
    repo = _repo(tmp_path / "r")
    data = tmp_path / "d"
    wt, _ = await _branch(repo, data, "k1", lambda w: (w / "b.txt").write_text("b\n"))

    async def boom(*a, **k):
        raise RuntimeError("git fell over")
    monkeypatch.setattr(W, "_fast_forward", boom)
    before = _snapshot(repo)
    with pytest.raises(RuntimeError):
        await land(wt, asyncio.Lock())
    assert _integration_dirs(data) == [] and _registered(repo) == 2
    assert _changed(before, _snapshot(repo)) == {}


async def test_a_clean_landing_fast_forwards_and_removes_its_integration_worktree(tmp_path):
    repo = _repo(tmp_path / "r")
    data = tmp_path / "d"
    (repo / "data").mkdir()
    (repo / "data" / "app.sqlite").write_text("precious")
    wt, shas = await _branch(repo, data, "k1", lambda w: (w / "b.txt").write_text("b\n"))
    base = _sh("rev-parse", "HEAD", cwd=repo)
    out = await land(wt, asyncio.Lock())
    assert isinstance(out, Landed) and out.onto == "master" and out.shas == shas
    assert _sh("rev-list", "--reverse", f"{base}..HEAD", cwd=repo).split() == out.landed
    assert _sh("status", "--porcelain", cwd=repo) == ""
    assert (repo / "data" / "app.sqlite").read_text() == "precious"
    assert _integration_dirs(data) == [] and _registered(repo) == 2
    assert _sh("reflog", "-1", "--format=%gs", cwd=repo).startswith("merge ")   # a fast-forward


async def test_land_branch_goes_through_the_integration_worktree_too(tmp_path):
    """The card's Retry: the same path, the same checks, the same cleanup."""
    repo = _repo(tmp_path / "r")
    data = tmp_path / "d"
    wt, _ = await _branch(repo, data, "k1", lambda w: (w / "a.txt").write_text("branch\n"))
    await discard(wt, keep_branch=True)
    _commit(repo, "a.txt", "master\n", "master moved")
    before = _snapshot(repo)
    out = await land_branch(wt.repo, wt.branch, wt.base, asyncio.Lock(), data_dir=data)
    assert out == Conflict(files=["a.txt"], branch=wt.branch)
    assert _changed(before, _snapshot(repo)) == {} and _integration_dirs(data) == []
    _sh("revert", "--no-edit", "HEAD", cwd=repo)
    out = await land_branch(wt.repo, wt.branch, wt.base, asyncio.Lock(), data_dir=data)
    assert isinstance(out, Landed) and (repo / "a.txt").read_text() == "branch\n"
    assert _integration_dirs(data) == []


async def test_land_branch_refuses_a_checkout_on_another_branch_than_the_card_named(tmp_path):
    """m7: Retry landed onto whatever branch was checked out by then, and the card never said which.
    The card names the branch it was to land on; a Retry on another branch is refused."""
    repo = _repo(tmp_path / "r")
    data = tmp_path / "d"
    wt, _ = await _branch(repo, data, "k1", lambda w: (w / "b.txt").write_text("b\n"))
    await discard(wt, keep_branch=True)
    _sh("switch", "-q", "-c", "release", cwd=repo)
    before = _snapshot(repo)
    out = await land_branch(wt.repo, wt.branch, wt.base, asyncio.Lock(), data_dir=data,
                            onto="master")
    assert isinstance(out, Blocked) and out.kind == "switched"
    assert "master" in describe_not_landed(out) and "release" in describe_not_landed(out)
    assert _changed(before, _snapshot(repo)) == {}


# ── the person's own work, which each earlier design could lose ───────────────────────────────

async def test_a_landing_during_the_persons_own_cherry_pick_touches_nothing(tmp_path):
    repo = _repo(tmp_path / "r")
    data = tmp_path / "d"
    wt, _ = await _branch(repo, data, "k1", lambda w: (w / "b.txt").write_text("b\n"))
    _sh("switch", "-q", "-c", "side", cwd=repo)
    theirs = _commit(repo, "a.txt", "side\n", "side")
    _sh("switch", "-q", "master", cwd=repo)
    _commit(repo, "a.txt", "master\n", "master")
    subprocess.run(["git", "cherry-pick", theirs], cwd=repo, capture_output=True)
    assert (repo / ".git" / "CHERRY_PICK_HEAD").exists()
    (repo / "a.txt").write_text("the person's careful resolution\n")
    before = _snapshot(repo)
    out = await land(wt, asyncio.Lock())
    assert isinstance(out, Blocked) and out.kind in ("inprogress", "dirty")
    assert _changed(before, _snapshot(repo)) == {}


async def test_a_landing_over_staged_edits_touches_nothing(tmp_path):
    repo = _repo(tmp_path / "r")
    data = tmp_path / "d"
    wt, _ = await _branch(repo, data, "k1", lambda w: (w / "b.txt").write_text("b\n"))
    (repo / "a.txt").write_text("staged by the person\n")
    _sh("add", "a.txt", cwd=repo)
    before = _snapshot(repo)
    assert await land(wt, asyncio.Lock()) == Blocked("dirty", ["a.txt"], wt.branch)
    assert _changed(before, _snapshot(repo)) == {}


async def test_the_persons_commits_during_a_run_stay_and_the_work_lands_on_top(tmp_path):
    repo = _repo(tmp_path / "r")
    data = tmp_path / "d"
    wt, _ = await _branch(repo, data, "k1", lambda w: (w / "b.txt").write_text("b\n"))
    _commit(repo, "mine.txt", "mine\n", "person's own commit")
    out = await land(wt, asyncio.Lock())
    assert isinstance(out, Landed)
    assert _sh("log", "--format=%s", cwd=repo).splitlines() == ["work", "person's own commit",
                                                                "base"]


async def test_a_branch_switch_during_a_run_lands_on_the_branch_checked_out_and_says_so(tmp_path):
    """The plan: a landing goes onto the checkout's CURRENT branch, never switching. master is not
    moved, and the result names the branch it landed on."""
    repo = _repo(tmp_path / "r")
    data = tmp_path / "d"
    wt, _ = await _branch(repo, data, "k1", lambda w: (w / "b.txt").write_text("b\n"))
    master = _sh("rev-parse", "master", cwd=repo)
    _sh("switch", "-q", "-c", "feature", cwd=repo)
    out = await land(wt, asyncio.Lock())
    assert isinstance(out, Landed) and out.onto == "feature"
    assert _sh("rev-parse", "master", cwd=repo) == master
    assert W.describe_landed(out).startswith("Landed on feature:")


# ── the re-review's probes, ported (test_zz_rr_refusals.py) ───────────────────────────────────

async def test_R1_file_over_ignored_data_dir_is_refused_and_untouched(tmp_path):
    repo = _repo(tmp_path / "r")
    (repo / "data").mkdir()
    (repo / "data" / "app.sqlite").write_text("precious")

    def edit(w):
        (w / ".gitignore").write_text("node_modules/\n.env\n")     # the sub-agent drops data/
        (w / "data").write_text("a file now\n")
    wt, _ = await _branch(repo, tmp_path / "d", "k1", edit)
    before = _snapshot(repo)
    out = await land(wt, asyncio.Lock())
    assert out == Blocked("untracked", ["data"], wt.branch)
    assert _changed(before, _snapshot(repo)) == {}


async def test_R2_a_tracked_folder_the_branch_turns_into_a_file_keeps_its_ignored_data(tmp_path):
    """N4. Tracked `d/x` and ignored `d/cache/big`; the branch replaces the folder `d` with a file.
    Git counts ignored files as expendable, so the landing deleted `d/cache/big` and said Landed."""
    repo = _repo(tmp_path / "r")
    (repo / "d").mkdir()
    (repo / "d" / "x").write_text("x\n")
    _sh("add", "-A", cwd=repo)
    _sh("commit", "-qm", "d", cwd=repo)
    (repo / "d" / "cache").mkdir()
    (repo / "d" / "cache" / "big").write_text("ignored precious")

    def edit(w):
        shutil.rmtree(w / "d")
        (w / "d").write_text("now a file\n")
    wt, _ = await _branch(repo, tmp_path / "d", "k2", edit)
    before = _snapshot(repo)
    out = await land(wt, asyncio.Lock())
    assert out == Blocked("untracked", ["d"], wt.branch)
    assert (repo / "d" / "cache" / "big").read_text() == "ignored precious"
    assert _changed(before, _snapshot(repo)) == {}


async def test_R2b_an_untracked_file_under_a_folder_the_branch_deletes_and_replaces(tmp_path):
    """The same, with an untracked (not ignored) file inside the folder."""
    repo = _repo(tmp_path / "r")
    (repo / "e").mkdir()
    (repo / "e" / "x").write_text("x\n")
    _sh("add", "-A", cwd=repo)
    _sh("commit", "-qm", "e", cwd=repo)
    (repo / "e" / "draft.md").write_text("the person's draft")

    def edit(w):
        shutil.rmtree(w / "e")
        (w / "e").write_text("now a file\n")
    wt, _ = await _branch(repo, tmp_path / "d", "k2", edit)
    before = _snapshot(repo)
    assert await land(wt, asyncio.Lock()) == Blocked("untracked", ["e"], wt.branch)
    assert _changed(before, _snapshot(repo)) == {}


async def test_R2c_a_file_the_branch_turns_into_a_folder_over_an_untracked_file(tmp_path):
    """The parent side: the branch adds `n/new.txt` where the checkout has an untracked FILE `n`."""
    repo = _repo(tmp_path / "r")
    wt, _ = await _branch(repo, tmp_path / "d", "k3", lambda w: (
        (w / "n").mkdir(), (w / "n" / "new.txt").write_text("new\n")))
    (repo / "n").write_text("the person's file named n\n")
    before = _snapshot(repo)
    assert await land(wt, asyncio.Lock()) == Blocked("untracked", ["n"], wt.branch)
    assert _changed(before, _snapshot(repo)) == {}


async def test_R3_symlink_refused_untouched(tmp_path):
    repo = _repo(tmp_path / "r")

    def edit(w):
        (w / "b.txt").write_text("b\n")
        os.symlink("a.txt", w / "link")
    wt, _ = await _branch(repo, tmp_path / "d", "k3", edit)
    before = _snapshot(repo)
    assert await land(wt, asyncio.Lock()) == Blocked("symlink", ["link"], wt.branch)
    assert _changed(before, _snapshot(repo)) == {}


async def test_R4_detached_untouched(tmp_path):
    repo = _repo(tmp_path / "r")
    wt, _ = await _branch(repo, tmp_path / "d", "k4", lambda w: (w / "b.txt").write_text("b\n"))
    _sh("checkout", "-q", "--detach", cwd=repo)
    before = _snapshot(repo)
    assert await land(wt, asyncio.Lock()) == Blocked("detached", [], wt.branch)
    assert _changed(before, _snapshot(repo)) == {}


async def test_R5_dirty_untouched(tmp_path):
    repo = _repo(tmp_path / "r")
    wt, _ = await _branch(repo, tmp_path / "d", "k5", lambda w: (w / "b.txt").write_text("b\n"))
    (repo / "a.txt").write_text("person editing\n")
    before = _snapshot(repo)
    assert await land(wt, asyncio.Lock()) == Blocked("dirty", ["a.txt"], wt.branch)
    assert _changed(before, _snapshot(repo)) == {}


async def test_R6_merge_commit_untouched(tmp_path):
    repo = _repo(tmp_path / "r")
    wt = await prepare(str(repo), "k6", tmp_path / "d")
    w = Path(wt.path)
    _sh("checkout", "-q", "-b", "side", cwd=w)
    (w / "s.txt").write_text("s\n")
    _sh("add", "-A", cwd=w)
    _sh("commit", "-qm", "s", cwd=w)
    _sh("checkout", "-q", wt.branch, cwd=w)
    (w / "m.txt").write_text("m\n")
    _sh("add", "-A", cwd=w)
    _sh("commit", "-qm", "m", cwd=w)
    _sh("merge", "-q", "--no-ff", "-m", "merge", "side", cwd=w)
    before = _snapshot(repo)
    out = await land(wt, asyncio.Lock())
    assert isinstance(out, Blocked) and out.kind == "merge"
    assert _changed(before, _snapshot(repo)) == {}


async def test_R7_untracked_in_the_way_untouched(tmp_path):
    repo = _repo(tmp_path / "r")
    wt, _ = await _branch(repo, tmp_path / "d", "k7", lambda w: (w / "n.txt").write_text("agent\n"))
    (repo / "n.txt").write_text("person\n")
    before = _snapshot(repo)
    assert await land(wt, asyncio.Lock()) == Blocked("untracked", ["n.txt"], wt.branch)
    assert _changed(before, _snapshot(repo)) == {}


async def test_R8_ignored_file_inside_ignored_dir(tmp_path):
    """The branch force-adds node_modules/pkg.js; the checkout has node_modules/pkg.js ignored."""
    repo = _repo(tmp_path / "r")
    (repo / "node_modules").mkdir()
    (repo / "node_modules" / "pkg.js").write_text("person dep")

    def edit(w):
        (w / "node_modules").mkdir()
        (w / "node_modules" / "pkg.js").write_text("agent dep")
        _sh("add", "-f", "node_modules/pkg.js", cwd=w)
    wt, _ = await _branch(repo, tmp_path / "d", "k8", edit)
    before = _snapshot(repo)
    assert await land(wt, asyncio.Lock()) == Blocked("untracked", ["node_modules/pkg.js"],
                                                     wt.branch)
    assert _changed(before, _snapshot(repo)) == {}


async def test_R9_new_file_inside_ignored_dir(tmp_path):
    """The branch force-adds node_modules/new.js, a path the checkout lacks: it lands, and the
    person's node_modules/pkg.js is intact."""
    repo = _repo(tmp_path / "r")
    (repo / "node_modules").mkdir()
    (repo / "node_modules" / "pkg.js").write_text("person dep")

    def edit(w):
        (w / "node_modules").mkdir()
        (w / "node_modules" / "new.js").write_text("agent dep")
        _sh("add", "-f", "node_modules/new.js", cwd=w)
    wt, _ = await _branch(repo, tmp_path / "d", "k9", edit)
    assert isinstance(await land(wt, asyncio.Lock()), Landed)
    assert (repo / "node_modules" / "pkg.js").read_text() == "person dep"


# ── the copied ignored files and the preamble's install (m1, m2) ─────────────────────────────

async def test_P1_a_copied_env_is_never_committed_when_the_sub_agent_edits_gitignore(tmp_path):
    """m1: the sub-agent rewrote .gitignore without `.env`; `collect` committed the copied secret."""
    repo = _repo(tmp_path / "r")
    (repo / ".env").write_text("SECRET=hunter2\n")

    def edit(w):
        (w / ".gitignore").write_text("data/\nnode_modules/\n")   # rewrote it, dropped .env
        (w / "b.txt").write_text("b\n")
    wt, shas = await _branch(repo, tmp_path / "d", "p1", edit)
    committed = _sh("show", "--name-only", "--format=", shas[-1], cwd=wt.path).split()
    assert ".env" not in committed and "b.txt" in committed
    assert isinstance(await land(wt, asyncio.Lock()), Landed)
    assert (repo / ".env").read_text() == "SECRET=hunter2\n"
    assert ".env" not in _sh("ls-files", cwd=repo).split()


async def test_P2_the_preambles_virtualenv_is_never_committed(tmp_path):
    """m2: the preamble says `python -m venv .venv`; in a repository that does not ignore `.venv`,
    `collect` committed the virtualenv, its links refused the landing, and the real work stayed."""
    repo = _repo(tmp_path / "r", ignore="__pycache__/\n")

    def edit(w):
        (w / "b.txt").write_text("the real work\n")
        subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(w / ".venv")],
                       check=True)
        (w / "node_modules").mkdir()
        (w / "node_modules" / "dep.js").write_text("x")
    wt, shas = await _branch(repo, tmp_path / "d", "p2", edit)
    committed = _sh("show", "--name-only", "--format=", shas[-1], cwd=wt.path).split()
    assert committed == ["b.txt"]
    assert isinstance(await land(wt, asyncio.Lock()), Landed)


async def test_a_tracked_node_modules_is_still_collected(tmp_path):
    """The m2 exclusion is only for what the repository does not already track."""
    repo = _repo(tmp_path / "r", ignore="")
    (repo / "node_modules").mkdir()
    (repo / "node_modules" / "vendored.js").write_text("v1")
    _sh("add", "-A", cwd=repo)
    _sh("commit", "-qm", "vendor", cwd=repo)
    wt, shas = await _branch(repo, tmp_path / "d", "p3", lambda w: (
        w / "node_modules" / "vendored.js").write_text("v2"))
    assert _sh("show", "--name-only", "--format=", shas[-1], cwd=wt.path).split() == [
        "node_modules/vendored.js"]


async def test_only_excluded_leftovers_make_no_commit(tmp_path):
    repo = _repo(tmp_path / "r", ignore="")
    wt = await prepare(str(repo), "p4", tmp_path / "d")
    (Path(wt.path) / "node_modules").mkdir()
    (Path(wt.path) / "node_modules" / "dep.js").write_text("x")
    assert await collect(wt, "work", "t") == []


# ── the re-review's sweep probes, ported (test_zz_rr_sweep.py) ────────────────────────────────
#
# Each builds the state the probe built — the person's own cherry-picks, staged resolutions,
# branch switches, merges — and adds what a crash in the NEW design leaves: an integration worktree
# (mid-cherry-pick, conflicted) under Glyph's data dir. A stale marker in the old format is written
# too: the old sweep acted on it; nothing reads it now. The sweep must leave the checkout
# byte-identical and remove the leftover worktree.

def _glyph_branch(repo, key, files):
    """glyph/sub/<key> off HEAD with one commit per (name, text)."""
    br = f"glyph/sub/{key}"
    _sh("branch", br, _sh("rev-parse", "HEAD", cwd=repo), cwd=repo)
    wt = repo.parent / f"tmpwt-{key}"
    _sh("worktree", "add", "-q", str(wt), br, cwd=repo)
    old = os.environ.get("GIT_COMMITTER_DATE")
    os.environ["GIT_COMMITTER_DATE"] = "2020-01-01T00:00:00"   # a pick is never byte-identical
    try:
        shas = [_commit(wt, n, t, f"glyph {n}") for n, t in files]
    finally:
        if old is None:
            os.environ.pop("GIT_COMMITTER_DATE", None)
        else:
            os.environ["GIT_COMMITTER_DATE"] = old
    _sh("worktree", "remove", "--force", str(wt), cwd=repo)
    return br, shas


def _crash_leftovers(data: Path, repo: Path, branch: str, sha: str, original: str):
    """What a crash in the middle of an integration leaves: Glyph's detached integration worktree,
    mid-cherry-pick — plus an old-format landing marker naming this branch."""
    path = data / "worktrees" / W._repo_key(str(repo.resolve())) / "land-dead"
    path.parent.mkdir(parents=True, exist_ok=True)
    _sh("worktree", "add", "-q", "--detach", str(path), original, cwd=repo)
    subprocess.run(["git", "cherry-pick", sha], cwd=path, capture_output=True)
    mdir = data / "worktrees" / ".landing"
    mdir.mkdir(parents=True, exist_ok=True)
    (mdir / f"{W._repo_key(str(repo))}.json").write_text(
        json.dumps({"repo": str(repo), "branch": branch, "original_head": original}))
    return path


async def _swept_untouched(repo: Path, data: Path, leftover: Path):
    before = _snapshot(repo)
    await sweep(data)
    assert _changed(before, _snapshot(repo)) == {}
    assert not leftover.exists() and _integration_dirs(data) == []
    assert _registered(repo) == 1


def _log(repo, ref="HEAD"):
    return _sh("log", "--format=%s", ref, cwd=repo).splitlines()


async def test_A_the_person_finishes_the_landing_by_hand(tmp_path):
    repo = _repo(tmp_path / "r")
    original = _sh("rev-parse", "HEAD", cwd=repo)
    br, shas = _glyph_branch(repo, "k", [("b.txt", "b\n"), ("c.txt", "c\n")])
    left = _crash_leftovers(tmp_path / "d", repo, br, shas[0], original)
    _sh("cherry-pick", shas[0], cwd=repo)
    _sh("cherry-pick", shas[1], cwd=repo)              # the PERSON lands it deliberately
    await _swept_untouched(repo, tmp_path / "d", left)
    assert _log(repo) == ["glyph c.txt", "glyph b.txt", "base"]


async def test_B_head_on_another_branch_is_never_reset(tmp_path):
    repo = _repo(tmp_path / "r")
    b0 = _sh("rev-parse", "HEAD", cwd=repo)
    _sh("branch", "release", b0, cwd=repo)
    _commit(repo, "p.txt", "person\n", "person P on master")
    original = _sh("rev-parse", "HEAD", cwd=repo)
    br, shas = _glyph_branch(repo, "k", [("x.txt", "x\n"), ("y.txt", "y\n")])
    left = _crash_leftovers(tmp_path / "d", repo, br, shas[0], original)
    _sh("cherry-pick", shas[0], cwd=repo)
    pick = _sh("rev-parse", "HEAD", cwd=repo)
    _sh("checkout", "-q", "release", cwd=repo)
    _sh("cherry-pick", pick, cwd=repo)                 # the person backports it
    await _swept_untouched(repo, tmp_path / "d", left)


async def test_B2_a_branch_the_person_made_from_the_partial_state(tmp_path):
    repo = _repo(tmp_path / "r")
    original = _sh("rev-parse", "HEAD", cwd=repo)
    br, shas = _glyph_branch(repo, "k", [("x.txt", "x\n"), ("y.txt", "y\n")])
    left = _crash_leftovers(tmp_path / "d", repo, br, shas[0], original)
    _sh("cherry-pick", shas[0], cwd=repo)
    _sh("switch", "-q", "-c", "mine", cwd=repo)
    await _swept_untouched(repo, tmp_path / "d", left)
    assert _log(repo, "mine")[0] == "glyph x.txt"


async def test_C1_the_person_resolving_a_conflicted_pick_keeps_every_staged_edit(tmp_path):
    """N1: the old sweep aborted this pick and threw away the resolution and a staged edit."""
    repo = _repo(tmp_path / "r")
    (repo / "z.txt").write_text("z\n")
    _sh("add", "-A", cwd=repo)
    _sh("commit", "-qm", "z", cwd=repo)
    br, shas = _glyph_branch(repo, "k", [("a.txt", "glyph\n")])
    _commit(repo, "a.txt", "landed-before\n", "earlier branch landed")
    original = _sh("rev-parse", "HEAD", cwd=repo)
    left = _crash_leftovers(tmp_path / "d", repo, br, shas[0], original)
    subprocess.run(["git", "cherry-pick", shas[0]], cwd=repo, capture_output=True)   # conflicts
    assert (repo / ".git" / "CHERRY_PICK_HEAD").exists()
    (repo / "a.txt").write_text("person's careful resolution\n")
    _sh("add", "a.txt", cwd=repo)
    (repo / "z.txt").write_text("person's staged edit\n")
    _sh("add", "z.txt", cwd=repo)
    await _swept_untouched(repo, tmp_path / "d", left)
    assert (repo / "z.txt").read_text() == "person's staged edit\n"
    assert (repo / "a.txt").read_text() == "person's careful resolution\n"
    assert (repo / ".git" / "CHERRY_PICK_HEAD").exists()


async def test_C2_the_persons_own_backport_is_never_aborted(tmp_path):
    repo = _repo(tmp_path / "r")
    base = _sh("rev-parse", "HEAD", cwd=repo)
    _sh("branch", "release", base, cwd=repo)
    old = _commit(repo, "a.txt", "feature change\n", "feature F")
    original = _sh("rev-parse", "HEAD", cwd=repo)
    br, shas = _glyph_branch(repo, "k", [("g.txt", "g\n")])
    left = _crash_leftovers(tmp_path / "d", repo, br, shas[0], original)
    _sh("checkout", "-q", "release", cwd=repo)
    _commit(repo, "a.txt", "release-only\n", "release R")
    subprocess.run(["git", "cherry-pick", old], cwd=repo, capture_output=True)     # conflicts
    (repo / "a.txt").write_text("person's backport resolution\n")
    _sh("add", "a.txt", cwd=repo)
    await _swept_untouched(repo, tmp_path / "d", left)
    assert (repo / ".git" / "CHERRY_PICK_HEAD").exists()


async def test_D_the_person_merges_the_glyph_branch_by_hand(tmp_path):
    repo = _repo(tmp_path / "r")
    original = _sh("rev-parse", "HEAD", cwd=repo)
    br, shas = _glyph_branch(repo, "k", [("x.txt", "x\n"), ("y.txt", "y\n")])
    left = _crash_leftovers(tmp_path / "d", repo, br, shas[0], original)
    _sh("cherry-pick", shas[0], cwd=repo)
    _sh("merge", "--no-ff", "-q", "-m", "person merges it", br, cwd=repo)
    await _swept_untouched(repo, tmp_path / "d", left)


async def test_E_the_person_makes_an_empty_commit(tmp_path):
    repo = _repo(tmp_path / "r")
    original = _sh("rev-parse", "HEAD", cwd=repo)
    br, shas = _glyph_branch(repo, "k", [("x.txt", "x\n"), ("y.txt", "y\n")])
    left = _crash_leftovers(tmp_path / "d", repo, br, shas[0], original)
    _sh("cherry-pick", shas[0], cwd=repo)
    _sh("commit", "-q", "--allow-empty", "-m", "person: release marker", cwd=repo)
    await _swept_untouched(repo, tmp_path / "d", left)


async def test_F_two_repositories(tmp_path):
    r1, r2 = _repo(tmp_path / "r1"), _repo(tmp_path / "r2")
    o1, o2 = (_sh("rev-parse", "HEAD", cwd=r) for r in (r1, r2))
    b1, s1 = _glyph_branch(r1, "k1", [("x.txt", "x\n"), ("y.txt", "y\n")])
    b2, s2 = _glyph_branch(r2, "k2", [("x.txt", "x\n")])
    data = tmp_path / "d"
    l1 = _crash_leftovers(data, r1, b1, s1[0], o1)
    l2 = _crash_leftovers(data, r2, b2, s2[0], o2)
    _sh("cherry-pick", s1[0], cwd=r1)
    _commit(r2, "p.txt", "person\n", "person in r2")
    before = (_snapshot(r1), _snapshot(r2))
    await sweep(data)
    assert _changed(before[0], _snapshot(r1)) == {} and _changed(before[1], _snapshot(r2)) == {}
    assert not l1.exists() and not l2.exists()


def test_the_sweep_runs_no_git_command_that_can_change_a_checkout():
    """The ruling, read off the code: the sweep's git commands are `worktree remove` / `prune` (the
    admin area and Glyph's own directories), reads, and the deletion of a `glyph/sub/*` branch —
    never reset, abort, checkout, switch, stash, clean or cherry-pick."""
    import inspect
    src = inspect.getsource(W.sweep) + inspect.getsource(W._sweep_worktree)
    for forbidden in ('"reset"', '"--abort"', '"checkout"', '"switch"', '"stash"', '"clean"',
                      '"cherry-pick"', '"merge"', '"restore"', '"rm"'):
        assert forbidden not in src, forbidden
    assert not hasattr(W, "_recover_landing") and not hasattr(W, "_marker_dir")


# ── the sweep's own minors (m4, m6) ───────────────────────────────────────────────────────────

async def test_m4_the_sweep_commits_a_crashed_sub_agents_uncommitted_work_before_removing_it(
        tmp_path):
    repo = _repo(tmp_path / "r")
    (repo / ".env").write_text("SECRET=1\n")
    data = tmp_path / "d"
    wt = await prepare(str(repo), "half1", data)
    (Path(wt.path) / "half.txt").write_text("uncommitted\n")
    (Path(wt.path) / ".gitignore").write_text("")          # .env would now be committable
    W._drop_liveness()                                      # what the process dying does
    kept = await sweep(data)
    assert [(k.key, k.branch) for k in kept] == [("half1", "glyph/sub/half1")]
    assert not Path(wt.path).exists()
    names = _sh("show", "--name-only", "--format=", "glyph/sub/half1", cwd=repo).split()
    assert "half.txt" in names and ".env" not in names
    assert "Glyph-Subagent: half1" in _sh("log", "-1", "--format=%B", "glyph/sub/half1", cwd=repo)


async def test_m4_a_branch_whose_work_already_landed_is_not_named_as_kept(tmp_path):
    """A crash after the landing, before the branch was deleted: its commits are on the checkout
    (as the fast-forward put them, or as copies), so it holds nothing that did not land."""
    repo = _repo(tmp_path / "r")
    data = tmp_path / "d"
    wt, _ = await _branch(repo, data, "done1", lambda w: (w / "b.txt").write_text("b\n"))
    assert isinstance(await land(wt, asyncio.Lock()), Landed)
    W._drop_liveness()
    assert await sweep(data) == []
    assert _sh("branch", "--list", "glyph/sub/*", cwd=repo) == ""


async def test_m6_the_sweep_never_removes_a_worktree_a_live_run_holds(tmp_path):
    """m6: a second Glyph on the same data directory swept a live run's worktrees. A worktree is
    live while a process holds its lock; the sweep leaves it."""
    repo = _repo(tmp_path / "r")
    data = tmp_path / "d"
    wt = await prepare(str(repo), "live1", data)
    (Path(wt.path) / "w.txt").write_text("in progress\n")
    assert await sweep(data) == []
    assert Path(wt.path).is_dir() and (Path(wt.path) / "w.txt").exists()
    assert _registered(repo) == 2
    await discard(wt, keep_branch=False)
    assert not (data / "worktrees.live").exists() or list((data / "worktrees.live").rglob("*.lock")) == []


async def test_a_landing_during_an_operation_with_a_clean_tree_touches_nothing(tmp_path):
    """An operation in progress with nothing staged (a bisect just started, HEAD still on the
    branch): only the operation check stands between it and a fast-forward under it."""
    repo = _repo(tmp_path / "r")
    wt, _ = await _branch(repo, tmp_path / "d", "k1", lambda w: (w / "b.txt").write_text("b\n"))
    _sh("bisect", "start", cwd=repo)
    before = _snapshot(repo)
    out = await land(wt, asyncio.Lock())
    assert out == Blocked("inprogress", [], wt.branch, "bisect")
    assert "in the middle of a bisect" in describe_not_landed(out)
    assert _changed(before, _snapshot(repo)) == {}


# ── round 3: Glyph forgets only its own worktrees ─────────────────────────────────────────────

async def test_a_persons_worktree_whose_folder_is_missing_survives_everything_glyph_does(tmp_path):
    """`git worktree prune` forgets EVERY worktree whose folder is missing — the person's too (one on
    an unmounted drive). Glyph never runs it: it removes its own worktrees by path. Prepare, collect,
    a landing, a conflict, a discard and the boot sweep (over a crashed Glyph worktree whose folder
    is gone) all leave the person's registration where it was."""
    repo = _repo(tmp_path / "r")
    data = tmp_path / "d"
    theirs = tmp_path / "usb" / "their-wt"
    _sh("worktree", "add", "-q", "-b", "theirs", str(theirs), cwd=repo)
    shutil.rmtree(tmp_path / "usb")                                 # the drive is unmounted
    admin = repo / ".git" / "worktrees" / "their-wt"
    assert admin.is_dir()

    wt1, _ = await _branch(repo, data, "k1", lambda w: (w / "a.txt").write_text("one\n"))
    wt2, _ = await _branch(repo, data, "k2", lambda w: (w / "a.txt").write_text("two\n"))
    assert isinstance(await land(wt1, asyncio.Lock()), Landed)
    assert isinstance(await land(wt2, asyncio.Lock()), Conflict)
    await discard(wt1, keep_branch=False)
    # a crashed Glyph worktree whose folder is gone, and one whose folder is still there
    crashed = await prepare(str(repo), "k3", data)
    shutil.rmtree(crashed.path)
    W._drop_liveness()
    await sweep(data)

    assert admin.is_dir(), "the person's worktree registration was forgotten"
    listed = _sh("worktree", "list", "--porcelain", cwd=repo)
    assert str(theirs) in listed or os.path.realpath(theirs) in listed
    assert "glyph" not in listed.replace(str(repo), "")              # every Glyph worktree gone
    assert not (repo / ".git" / "worktrees" / "k3").exists()
    assert _sh("branch", "--list", "glyph/sub/k3", cwd=repo) == ""   # its registration let it go
    assert _sh("branch", "--list", "theirs", cwd=repo) != ""


def test_glyph_never_runs_git_worktree_prune():
    import inspect
    assert '"prune"' not in inspect.getsource(W)
