"""C2: a fast-forward that does not finish, case-folded and submodule paths, symlinked parents,
hooks, and the removal race.

`git merge --ff-only` is not atomic: git writes the files, then the index, then moves the branch.
A held ref lock, a folder it cannot write, or a kill part-way leaves part of the landing in the
checkout with HEAD at the old commit. Glyph records each landing (an intent, under its landing id)
before the fast-forward and removes the record after. It NEVER repairs a landing cut short: it
explains it, with the exact commands to settle it by hand, refuses every later landing into that
checkout with the same explanation, and forgets it the moment HEAD leaves the old commit or none of
its paths differ from it any more.

Each interrupted scenario runs twice: the fast-forward fails in-process, and the process is killed
in the middle of it (a separate interpreter that dies with os._exit — no finally, no cleanup). The
shown commands are run in a shell and checked byte-exactly against a twin repository where the same
landing went through cleanly.

Real git under tmp_path throughout.
"""
import asyncio
import json
import os
import pathlib
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import glyph
from glyph.agent import worktrees as W
from glyph.agent.worktrees import (
    Blocked,
    Landed,
    collect,
    describe_not_landed,
    discard,
    land,
    land_branch,
    prepare,
    sweep,
)
from tests.backend.test_landing_integration import (
    _branch,
    _changed,
    _integration_dirs,
    _registered,
    _repo,
    _sh,
    _snapshot,
    _tree_hash,
)


# ── the scenario, and its twin ─────────────────────────────────────────────────────────────────

def _base(p: Path) -> Path:
    """A checkout with a file the landing changes, one it deletes, a folder it writes into, an
    untouched tracked file, and the person's ignored data."""
    repo = _repo(p)
    (repo / "gone.txt").write_text("to be deleted\n")
    (repo / "keep.txt").write_text("untouched\n")
    (repo / "ro").mkdir()
    (repo / "ro" / "keep").write_text("k\n")
    _sh("add", "-A", cwd=repo)
    _sh("commit", "-qm", "more", cwd=repo)
    (repo / "data").mkdir()
    (repo / "data" / "app.sqlite").write_text("the person's precious data\n")
    return repo


def _edit(w: Path):
    (w / "a.txt").write_text("from the branch\n")
    (w / "z.txt").write_text("z\n")
    (w / "gone.txt").unlink()
    (w / "d").mkdir()
    (w / "d" / "n.txt").write_text("n\n")
    (w / "ro" / "new.txt").write_text("new in ro\n")


async def _scenario(root: Path, edit=_edit, base=_base):
    repo = base(root / "r")
    data = root / "d"
    wt, shas = await _branch(repo, data, "k1", edit)
    assert len(shas) == 1
    return repo, data, wt


async def _twin(tmp_path: Path) -> tuple[str, str]:
    """The same landing, gone through cleanly: what a finished one must look like."""
    repo, data, wt = await _scenario(tmp_path / "twin")
    assert isinstance(await land(wt, asyncio.Lock(), data), Landed)
    assert _sh("status", "--porcelain", cwd=repo) == ""
    return _tree_hash(repo), _sh("rev-parse", "HEAD^{tree}", cwd=repo)


def _assert_finished_exactly(repo: Path, twin: tuple[str, str], intent_new: str):
    tree, head_tree = twin
    assert _sh("rev-parse", "HEAD", cwd=repo) == intent_new
    assert _sh("rev-parse", "HEAD^{tree}", cwd=repo) == head_tree
    assert _sh("write-tree", cwd=repo) == head_tree              # the index is the landing's
    assert _sh("status", "--porcelain", cwd=repo) == ""
    assert _tree_hash(repo) == tree                               # every file, byte for byte
    assert (repo / "data" / "app.sqlite").read_text() == "the person's precious data\n"


def _intents(data: Path) -> list[dict]:
    return W._read_intents(data)


def _run(lines, where: Path, upto: str | None = None) -> None:
    """Run the shown commands as the person would paste them — one shell, `set -e`, started
    somewhere else (the block's own `cd` must take it there) — up to the line `upto`."""
    lines = list(lines)
    if upto is not None:
        lines = lines[: lines.index(upto)]
    subprocess.run("set -e\n" + "\n".join(lines), shell=True, cwd=where, check=True,
                   capture_output=True)


BACK = "# Then, to land it after all:"


def _write_part(repo: str, new: str, index_lock: bool = False) -> None:
    """What a git killed part-way through its checkout leaves, written by hand: the first half of
    the landing's paths (in git's order) at the new content, the index and HEAD still old — and,
    if asked, the index.lock it was writing."""
    old = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True,
                         text=True).stdout.strip()
    names = subprocess.run(["git", "diff-tree", "-r", "--no-renames", "--name-status", old, new],
                           cwd=repo, capture_output=True, text=True).stdout.splitlines()
    rows = sorted((ln.split("\t", 1)[1], ln[0]) for ln in names if "\t" in ln)
    for path, status in rows[: (len(rows) + 1) // 2]:
        full = Path(repo) / path
        if status == "D":
            full.unlink()
        else:
            if full.is_symlink():                  # git replaces a link; it never writes through it
                full.unlink()
            full.parent.mkdir(parents=True, exist_ok=True)
            full.write_bytes(subprocess.run(["git", "show", f"{new}:{path}"], cwd=repo,
                                            capture_output=True).stdout)
    if index_lock:
        (Path(repo) / ".git" / "index.lock").write_bytes(b"half an index")


_KILL = r"""
import asyncio, json, os, sys
from pathlib import Path
from glyph.agent import worktrees as W
from tests.backend.test_landing_interrupted import _write_part
args = json.loads(sys.argv[1])
real = W._fast_forward

async def ff(repo, sha):
    if args["mode"] == "reflock":
        (Path(repo) / ".git" / "refs" / "heads" / "master.lock").write_text("")
        await real(repo, sha)
    elif args["mode"] == "unwritable":
        await real(repo, sha)
    else:
        _write_part(repo, sha, args.get("index_lock", False))
    os._exit(9)                    # the process dies: no finally, no cleanup, nothing after
W._fast_forward = ff
wt = W.Worktree(**args["wt"])
asyncio.run(W.land(wt, asyncio.Lock(), Path(args["data"]), meta={"session_id": "s1"}))
"""


def _kill_during_ff(wt, data: Path, mode: str, index_lock: bool = False) -> None:
    root = Path(glyph.__file__).parent.parent
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(root), str(root.parent)]))
    proc = subprocess.run(
        [sys.executable, "-c", _KILL, json.dumps({
            "wt": {"path": wt.path, "branch": wt.branch, "base": wt.base, "repo": wt.repo},
            "data": str(data), "mode": mode, "index_lock": index_lock})],
        env=env, capture_output=True, text=True, timeout=60, cwd=str(root.parent))
    assert proc.returncode == 9, proc.stderr


_REAL_FF = W._fast_forward


def _fail_during_ff(monkeypatch, mode: str):
    """The fast-forward fails in this process, part-way."""
    real = W._fast_forward

    async def ff(repo, sha):
        if mode == "reflock":
            (Path(repo) / ".git" / "refs" / "heads" / "master.lock").write_text("")
            return await real(repo, sha)
        if mode == "unwritable":
            return await real(repo, sha)
        _write_part(repo, sha)
        return 128, "fatal: killed part-way through its checkout"
    monkeypatch.setattr(W, "_fast_forward", ff)


def _undo_fault(repo: Path, mode: str):
    lock = repo / ".git" / "refs" / "heads" / "master.lock"
    if mode == "reflock" and lock.exists():
        lock.unlink()
    if mode == "unwritable":
        os.chmod(repo / "ro", 0o755)


async def _interrupted(root: Path, monkeypatch, mode="midcheckout", **kw):
    repo, data, wt = await _scenario(root, **kw)
    _fail_during_ff(monkeypatch, mode)
    out = await land(wt, asyncio.Lock(), data)
    monkeypatch.setattr(W, "_fast_forward", _REAL_FF)  # not undo(): conftest
    assert isinstance(out, Blocked) and out.kind == "interrupted", out
    return repo, data, wt, out


# ── a landing cut short: explained with the exact commands, never repaired by Glyph ──────────

@pytest.mark.parametrize("how", ["fails", "killed"])
@pytest.mark.parametrize("mode", ["reflock", "unwritable", "midcheckout"])
async def test_an_interrupted_fast_forward_is_explained_and_the_commands_settle_it_exactly(
        tmp_path, monkeypatch, mode, how):
    twin = await _twin(tmp_path)
    repo, data, wt = await _scenario(tmp_path / "live")
    if mode == "unwritable":
        os.chmod(repo / "ro", 0o555)                     # made writable again below
    if how == "fails":
        _fail_during_ff(monkeypatch, mode)
        out = await land(wt, asyncio.Lock(), data, meta={"session_id": "s1"})
        monkeypatch.setattr(W, "_fast_forward", _REAL_FF)  # not undo(): conftest
    else:
        _kill_during_ff(wt, data, mode)
        found = await W.interrupted_landings(data)         # what a restart raises as the card
        assert len(found) == 1 and found[0][0]["meta"] == {"session_id": "s1"}
        out = found[0][1]
    # The card: this landing was interrupted, and Glyph will not repair it.
    assert isinstance(out, Blocked) and out.kind == "interrupted", out
    assert out.branch == wt.branch and out.onto == "master" and out.files
    reason = describe_not_landed(out)
    assert "interrupted" in reason and "Glyph will not repair" in reason
    assert "commit or stash" not in reason
    [intent] = _intents(data)
    assert out.landing == intent["id"] and intent["branch"] == wt.branch
    assert intent["old"] == wt.base and intent["key"] == W._repo_key(str(repo))
    # The exact commands, with the real shas and paths.
    old, new = intent["old"], intent["new"]
    assert out.commands[1] == f"cd {shlex.quote(str(repo.resolve()))}"
    assert "git rm -q --cached --ignore-unmatch -- d/n.txt ro/new.txt z.txt" in out.commands
    assert "rm -f -- d/n.txt ro/new.txt z.txt" in out.commands
    assert f"git checkout {old} -- a.txt gone.txt" in out.commands
    assert out.commands[-2:] == (BACK, f"git merge --ff-only {new}")
    assert _sh("rev-parse", "HEAD", cwd=repo) == wt.base            # half there, HEAD old
    assert _sh("status", "--porcelain", cwd=repo) != ""
    # Glyph acts on nothing: reading it again, a restart, and a Retry change no byte.
    before = _snapshot(repo)
    assert [b.kind for _, b in await W.interrupted_landings(data)] == ["interrupted"]
    again = await land_branch(str(repo), wt.branch, wt.base, asyncio.Lock(), data, onto="master")
    assert again.kind == "interrupted" and again.landing == intent["id"]
    assert _changed(before, _snapshot(repo)) == {}
    # The person settles it by hand, with exactly the commands shown: finished, byte-exact.
    _undo_fault(repo, mode)
    _run(out.commands, tmp_path)
    _assert_finished_exactly(repo, twin, new)
    # Settled (HEAD left the old commit): forgotten, and the next landing goes as usual.
    assert await W.interrupted_landings(data) == [] and _intents(data) == []
    wt2, _ = await _branch(repo, data, "k2", lambda w: (w / "o.txt").write_text("o\n"))
    assert isinstance(await land(wt2, asyncio.Lock(), data), Landed)


async def test_the_commands_put_its_files_back_and_then_it_is_forgotten(tmp_path, monkeypatch):
    """"Or back out": the commands up to the fast-forward put every path of the landing back as
    it was. None of its paths differ from the old commit any more → settled; a Retry lands it."""
    repo, data, wt, out = await _interrupted(tmp_path, monkeypatch)
    original = _sh("rev-parse", "HEAD^{tree}", cwd=repo)
    _run(out.commands, tmp_path, upto=BACK)
    assert _sh("status", "--porcelain", cwd=repo) == ""
    assert _sh("write-tree", cwd=repo) == original and _sh("rev-parse", "HEAD", cwd=repo) == wt.base
    assert (repo / "data" / "app.sqlite").read_text() == "the person's precious data\n"
    assert await W.interrupted_landings(data) == [] and _intents(data) == []
    again = await land_branch(str(repo), wt.branch, wt.base, asyncio.Lock(), data, onto="master")
    assert isinstance(again, Landed), again
    assert (repo / "z.txt").read_text() == "z\n" and not (repo / "gone.txt").exists()


async def test_a_ref_lock_already_there_is_refused_before_anything_is_written(tmp_path):
    """Another git holds (or left) the branch's lock → busy, nothing written, no intent."""
    repo, data, wt = await _scenario(tmp_path)
    lock = repo / ".git" / "refs" / "heads" / "master.lock"
    lock.write_text("")
    before = _snapshot(repo)
    out = await land(wt, asyncio.Lock(), data)
    assert out == Blocked("busy", [], wt.branch, "refs/heads/master.lock exists")
    assert _changed(before, _snapshot(repo)) == {} and _intents(data) == []
    lock.unlink()
    assert isinstance(await land(wt, asyncio.Lock(), data), Landed)


async def test_a_stale_index_lock_left_by_the_kill_is_never_removed_by_glyph(tmp_path):
    repo, data, wt = await _scenario(tmp_path)
    _kill_during_ff(wt, data, "midcheckout", index_lock=True)
    [(intent, out)] = await W.interrupted_landings(data)
    assert out.kind == "interrupted"
    before = _snapshot(repo)
    again = await land_branch(str(repo), wt.branch, wt.base, asyncio.Lock(), data)
    assert again.kind == "interrupted"
    assert _changed(before, _snapshot(repo)) == {}
    assert (repo / ".git" / "index.lock").read_bytes() == b"half an index"   # not Glyph's to remove


async def test_a_retry_or_another_landing_never_says_commit_or_stash_over_it(tmp_path,
                                                                             monkeypatch):
    repo, data, wt, out = await _interrupted(tmp_path, monkeypatch)
    wt2, _ = await _branch(repo, data, "k2", lambda w: (w / "other.txt").write_text("o\n"))
    before = _snapshot(repo)
    again = await land_branch(str(repo), wt.branch, wt.base, asyncio.Lock(), data, onto="master")
    assert again.kind == "interrupted" and "commit or stash" not in describe_not_landed(again)
    other = await land(wt2, asyncio.Lock(), data)
    assert other.kind == "unfinished" and other.detail == wt.branch
    assert other.landing == out.landing and other.commands == out.commands
    assert "commit or stash" not in describe_not_landed(other)
    assert _changed(before, _snapshot(repo)) == {}
    # settled by hand, the other lands on top as usual
    _run(out.commands, tmp_path)
    assert isinstance(await land(wt2, asyncio.Lock(), data), Landed)
    assert (repo / "other.txt").read_text() == "o\n" and (repo / "z.txt").read_text() == "z\n"


async def test_an_edit_after_the_crash_is_never_touched(tmp_path, monkeypatch):
    """The person edits one of the landing's paths after the crash. Nothing automatic happens:
    the card, a restart and a Retry each only say so — every byte stays."""
    repo, data, wt, out = await _interrupted(tmp_path, monkeypatch)
    (repo / "a.txt").write_text("the person's edit after the crash\n")
    before = _snapshot(repo)
    [(_, card)] = await W.interrupted_landings(data)
    assert card.kind == "interrupted" and "a.txt" in card.files
    assert card.commands[2].startswith("git status")               # look first
    again = await land_branch(str(repo), wt.branch, wt.base, asyncio.Lock(), data)
    assert again.kind == "interrupted"
    assert _changed(before, _snapshot(repo)) == {}
    assert (repo / "a.txt").read_text() == "the person's edit after the crash\n"


async def test_the_person_puts_it_back_then_edits_something_else_it_is_forgotten(tmp_path,
                                                                                  monkeypatch):
    """The review's Leave-then-other-change case (3b): nothing of the landing is left, plus an
    ordinary edit to a tracked file. That is the person's own change, refused as such ("dirty") —
    not the earlier landing, which is forgotten."""
    repo, data, wt, out = await _interrupted(tmp_path, monkeypatch)
    _run(out.commands, tmp_path, upto=BACK)
    (repo / "keep.txt").write_text("the person's own edit\n")
    wt2, _ = await _branch(repo, data, "k2", lambda w: (w / "o.txt").write_text("o\n"))
    other = await land(wt2, asyncio.Lock(), data)
    assert other.kind == "dirty" and other.files == ["keep.txt"], other
    assert _intents(data) == [] and await W.interrupted_landings(data) == []
    assert (repo / "keep.txt").read_text() == "the person's own edit\n"


async def test_a_commit_after_the_crash_settles_it(tmp_path, monkeypatch):
    """HEAD is no longer at the old commit: whatever the person did with it, it is theirs now."""
    repo, data, wt, out = await _interrupted(tmp_path, monkeypatch)
    _sh("add", "-A", cwd=repo)
    _sh("commit", "-qm", "the person commits the half state", cwd=repo)
    assert await W.interrupted_landings(data) == [] and _intents(data) == []
    wt2, _ = await _branch(repo, data, "k2", lambda w: (w / "o.txt").write_text("o\n"))
    assert isinstance(await land(wt2, asyncio.Lock(), data), Landed)


async def test_a_failed_fast_forward_that_wrote_nothing_is_refused_as_before(tmp_path,
                                                                             monkeypatch):
    """git refusing up front (it checks before writing) leaves nothing: the intent goes and the
    refusal is the ordinary one."""
    repo, data, wt = await _scenario(tmp_path)

    async def ff(repo, sha):
        return 128, "error: Your local changes would be overwritten by merge"
    monkeypatch.setattr(W, "_fast_forward", ff)
    before = _snapshot(repo)
    out = await land(wt, asyncio.Lock(), data)
    assert out.kind == "untracked" and _intents(data) == []
    assert _changed(before, _snapshot(repo)) == {}


async def test_a_landing_whose_intent_cannot_be_written_is_not_started(tmp_path, monkeypatch):
    """No record, no way to say later what a cut-short fast-forward left: refused up front."""
    repo, data, wt = await _scenario(tmp_path)

    def cannot(data_dir, intent):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(W, "_write_intent", cannot)
    ran = []

    async def ff(repo, sha):
        ran.append(sha)
        return await _REAL_FF(repo, sha)
    monkeypatch.setattr(W, "_fast_forward", ff)
    before = _snapshot(repo)
    out = await land(wt, asyncio.Lock(), data)
    assert out.kind == "git" and "could not record the landing" in out.detail
    assert ran == [] and _changed(before, _snapshot(repo)) == {}


async def test_the_fast_forward_runs_in_its_own_session(tmp_path, monkeypatch):
    """A Ctrl-C to the server's process group must not reach the fast-forward's git."""
    seen = []
    real = W._git

    async def spy(*a, **k):
        if "merge" in a:
            seen.append(k.get("detach"))
        return await real(*a, **k)
    monkeypatch.setattr(W, "_git", spy)
    repo, data, wt = await _scenario(tmp_path)
    assert isinstance(await land(wt, asyncio.Lock(), data), Landed)
    assert seen == [True]


async def test_m_c_a_stop_during_the_fast_forward_waits_for_git_and_lands(tmp_path, monkeypatch):
    """The shield around the fast-forward: a cancel that arrives while git is checking out is
    passed on only after it finished — and after the intent was settled."""
    repo, data, wt = await _scenario(tmp_path)
    real = W._fast_forward
    started = asyncio.Event()

    async def slow(repo_, sha):
        started.set()
        await asyncio.sleep(0.4)
        return await real(repo_, sha)
    monkeypatch.setattr(W, "_fast_forward", slow)
    task = asyncio.ensure_future(land(wt, asyncio.Lock(), data))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert _sh("status", "--porcelain", cwd=repo) == ""
    assert (repo / "z.txt").read_text() == "z\n" and _sh("rev-parse", "HEAD", cwd=repo) != wt.base
    assert _intents(data) == [] and _integration_dirs(data) == []


# ── what counts as part of it: added files, ignored ones, and a checkout git cannot read ─────

def _adds_only(w: Path):
    (w / "new1.txt").write_text("1\n")
    (w / "new2.txt").write_text("2\n")


async def test_an_interrupted_landing_that_only_added_files_is_not_read_as_nothing(tmp_path,
                                                                                   monkeypatch):
    """Killed after writing new1.txt, before the index: an untracked file at a path the landing
    adds is part of it."""
    repo, data, wt, out = await _interrupted(tmp_path, monkeypatch, edit=_adds_only, base=_repo)
    assert out.files == ["new1.txt"] and not (repo / "new2.txt").exists()
    _run(out.commands, tmp_path, upto=BACK)
    assert not (repo / "new1.txt").exists()
    assert await W.interrupted_landings(data) == [] and _intents(data) == []


async def test_an_interrupted_landing_that_added_an_ignored_file_is_not_read_as_nothing(
        tmp_path, monkeypatch):
    """The branch force-added conf.local, which the checkout ignores; the cut-short fast-forward
    wrote it. An ignored file at a path the landing adds is part of it too."""
    repo = _repo(tmp_path / "r", ignore="*.local\n")
    data = tmp_path / "d"
    wt = await prepare(str(repo), "k1", data)
    (Path(wt.path) / "conf.local").write_text("tracked on the branch\n")
    _sh("add", "-f", "conf.local", cwd=wt.path)
    await collect(wt, "w", "t")
    _fail_during_ff(monkeypatch, "midcheckout")
    out = await land(wt, asyncio.Lock(), data)
    monkeypatch.setattr(W, "_fast_forward", _REAL_FF)
    assert out.kind == "interrupted" and out.files == ["conf.local"], out
    _run(out.commands, tmp_path, upto=BACK)
    assert not (repo / "conf.local").exists()
    assert await W.interrupted_landings(data) == [] and _intents(data) == []


async def test_a_checkout_git_cannot_read_is_not_read_as_settled(tmp_path, monkeypatch):
    """`git status` fails (here: an index git cannot read). Glyph cannot tell what is there, so
    the landing is not forgotten — and it touches nothing."""
    repo, data, wt, out = await _interrupted(tmp_path, monkeypatch)
    (repo / ".git" / "index").write_bytes(b"not an index")
    [(_, card)] = await W.interrupted_landings(data)
    assert card.kind == "interrupted" and card.landing == out.landing
    assert (repo / ".git" / "index").read_bytes() == b"not an index"


async def test_intents_are_kept_by_landing_id_and_only_an_unsettled_one_refuses(tmp_path,
                                                                                monkeypatch):
    """A settled intent for the same checkout (a record whose landing the person settled) sits
    beside the live one: it is forgotten on the way, and the refusal names the live landing."""
    repo, data, wt, out = await _interrupted(tmp_path, monkeypatch)
    [live] = _intents(data)
    assert (data / "landings" / f"{out.landing}.json").exists() and live["id"] == out.landing
    stale = dict(live, id="000000000000", branch="glyph/sub/old", old="f" * 40)  # read first
    W._write_intent(data, stale)                      # HEAD is not at its old commit: settled
    again = await land_branch(str(repo), wt.branch, wt.base, asyncio.Lock(), data)
    assert again.kind == "interrupted" and again.landing == out.landing
    assert [i["id"] for i in _intents(data)] == [out.landing]


# ── N7: a case-only rename cut short ──────────────────────────────────────────────────────────

def _readme_base(p: Path) -> Path:
    repo = _repo(p)
    (repo / "Readme.md").write_text("read me\n")
    _sh("add", "-A", cwd=repo)
    _sh("commit", "-qm", "r", cwd=repo)
    return repo


def _rename_readme(w: Path):
    _sh("mv", "Readme.md", "README.md", cwd=w)


async def test_N7_a_case_only_rename_cut_short_before_writing_is_forgotten(tmp_path, monkeypatch):
    """N7 (1f): the fast-forward failed before writing anything. On a case-folding filesystem both
    spellings find the one file — which must not read as part of the landing."""
    repo, data, wt = await _scenario(tmp_path, edit=_rename_readme, base=_readme_base)

    async def ff(repo_, sha):
        return 128, "fatal: Unable to create '.git/index.lock': File exists."
    monkeypatch.setattr(W, "_fast_forward", ff)
    out = await land(wt, asyncio.Lock(), data)
    monkeypatch.setattr(W, "_fast_forward", _REAL_FF)
    assert out.kind == "busy" and _intents(data) == []
    assert isinstance(await land(wt, asyncio.Lock(), data), Landed)


@pytest.mark.parametrize("settle", ["back", "finish"])
async def test_N7_a_case_only_rename_cut_short_is_refused_only_until_it_is_settled(
        tmp_path, monkeypatch, settle):
    """N7 (1f4): the fast-forward wrote README.md and the index, then could not move the branch.
    Refused while so — and no longer once the person has settled it with the commands (on a
    case-folding filesystem the added spelling is removed before the old one is written back)."""
    repo, data, wt, out = await _interrupted(tmp_path, monkeypatch, mode="reflock",
                                             edit=_rename_readme, base=_readme_base)
    _undo_fault(repo, "reflock")
    assert sorted(out.files) == ["README.md", "Readme.md"]
    _run(out.commands, tmp_path, upto=BACK if settle == "back" else None)
    assert await W.interrupted_landings(data) == [] and _intents(data) == []
    if settle == "back":
        assert _sh("ls-files", cwd=repo).splitlines() == [".gitignore", "Readme.md", "a.txt"]
        assert "Readme.md" in os.listdir(repo) and _sh("status", "--porcelain", cwd=repo) == ""
        assert isinstance(await land(wt, asyncio.Lock(), data), Landed)   # a Retry lands it
    assert _sh("ls-files", cwd=repo).splitlines() == [".gitignore", "README.md", "a.txt"]
    assert "README.md" in os.listdir(repo) and _sh("status", "--porcelain", cwd=repo) == ""


# ── the exec bit and the link target ──────────────────────────────────────────────────────────

def _exec_base(p: Path) -> Path:
    repo = _repo(p)
    (repo / "run.sh").write_text("echo hi\n")
    _sh("add", "-A", cwd=repo)
    _sh("commit", "-qm", "run", cwd=repo)
    return repo


async def test_an_interrupted_exec_bit_change_is_not_read_as_nothing(tmp_path, monkeypatch):
    """The landing only makes run.sh executable (same blob). Cut short after git set the bit on
    disk, with the index and HEAD still old: that IS part of the landing, until the commands put
    it back."""
    repo, data, wt = await _scenario(tmp_path, edit=lambda w: os.chmod(w / "run.sh", 0o755),
                                     base=_exec_base)

    async def ff(repo_, sha):
        os.chmod(Path(repo_) / "run.sh", 0o755)
        return 128, "fatal: killed part-way through its checkout"
    monkeypatch.setattr(W, "_fast_forward", ff)
    out = await land(wt, asyncio.Lock(), data)
    monkeypatch.setattr(W, "_fast_forward", _REAL_FF)
    assert out.kind == "interrupted" and out.files == ["run.sh"], out
    assert [b.kind for _, b in await W.interrupted_landings(data)] == ["interrupted"]
    _run(out.commands, tmp_path, upto=BACK)
    assert not os.stat(repo / "run.sh").st_mode & 0o100
    assert await W.interrupted_landings(data) == [] and _intents(data) == []


def _link_base(p: Path) -> Path:
    repo = _repo(p)
    os.symlink("a.txt", repo / "ln")
    _sh("add", "-A", cwd=repo)
    _sh("commit", "-qm", "link", cwd=repo)
    return repo


def _link_to_file(w: Path):
    (w / "ln").unlink()
    (w / "ln").write_text("now a file\n")


async def test_an_interrupted_link_replaced_by_a_file_is_not_read_as_nothing(tmp_path,
                                                                             monkeypatch):
    repo, data, wt, out = await _interrupted(tmp_path, monkeypatch, edit=_link_to_file,
                                             base=_link_base)
    assert not os.path.islink(repo / "ln") and out.files == ["ln"]
    _run(out.commands, tmp_path, upto=BACK)
    assert os.readlink(repo / "ln") == "a.txt" and _sh("status", "--porcelain", cwd=repo) == ""
    assert await W.interrupted_landings(data) == [] and _intents(data) == []


@pytest.mark.parametrize("change", ["retarget", "file-to-link"])
async def test_a_link_the_branch_retargets_or_makes_is_never_landed(tmp_path, change):
    """The link target: a branch may not point an existing link elsewhere, nor turn a file into a
    link — the fast-forward would put a way out of the checkout there."""
    repo = _link_base(tmp_path / "r")
    data = tmp_path / "d"

    def e(w):
        if change == "retarget":
            (w / "ln").unlink()
            os.symlink("/etc/hosts", w / "ln")
        else:
            (w / "a.txt").unlink()
            os.symlink("/etc/hosts", w / "a.txt")
    wt, _ = await _branch(repo, data, "k1", e)
    before = _snapshot(repo)
    out = await land(wt, asyncio.Lock(), data)
    assert out == Blocked("symlink", ["ln" if change == "retarget" else "a.txt"], wt.branch)
    assert _changed(before, _snapshot(repo)) == {}


# ── N8 and the parent-path check: every folder above a path, deletions included ──────────────

def _symlinked_parent(tmp_path: Path) -> tuple[Path, Path]:
    """N8's setup: the landing deletes dir/x.txt; the person moved `dir` to another disk and
    linked it back."""
    repo = _repo(tmp_path / "r")
    (repo / "dir").mkdir()
    (repo / "dir" / "x.txt").write_text("x\n")
    _sh("add", "-A", cwd=repo)
    _sh("commit", "-qm", "dir", cwd=repo)
    return repo, tmp_path / "other-disk"


def _move_and_link(repo: Path, other: Path):
    other.mkdir()
    shutil.move(str(repo / "dir"), str(other / "dir"))
    (repo / "dir").symlink_to(other / "dir")


async def test_N8_a_symlinked_parent_of_a_deleted_path_refuses_before_anything_is_written(
        tmp_path):
    repo, other = _symlinked_parent(tmp_path)
    data = tmp_path / "d"
    wt, _ = await _branch(repo, data, "k1", lambda w: (
        (w / "dir" / "x.txt").unlink(), (w / "a.txt").write_text("a2\n")))
    _move_and_link(repo, other)
    before = _snapshot(repo)
    out = await land(wt, asyncio.Lock(), data)
    assert isinstance(out, Blocked) and out.kind in ("dirty", "untracked"), out
    assert (other / "dir" / "x.txt").read_text() == "x\n"            # nothing outside deleted
    assert _changed(before, _snapshot(repo)) == {} and _intents(data) == []


async def test_N8_the_parent_check_covers_deletions_where_status_is_silent(tmp_path):
    """The same link, with the deleted path flagged skip-worktree: `git status` says clean, and
    only the parent check — run for a path the landing DELETES — sees the link."""
    repo, other = _symlinked_parent(tmp_path)
    data = tmp_path / "d"
    wt, _ = await _branch(repo, data, "k1", lambda w: (w / "dir" / "x.txt").unlink())
    _move_and_link(repo, other)
    _sh("update-index", "--skip-worktree", "dir/x.txt", cwd=repo)
    before = _snapshot(repo)
    out = await land(wt, asyncio.Lock(), data)
    assert out == Blocked("untracked", ["dir"], wt.branch)
    assert (other / "dir" / "x.txt").read_text() == "x\n"
    assert _changed(before, _snapshot(repo)) == {}


async def test_N8_after_an_interruption_glyph_deletes_nothing_through_a_symlinked_parent(
        tmp_path, monkeypatch):
    repo, data, wt, out = await _interrupted(tmp_path, monkeypatch)
    other = tmp_path / "other-disk"
    other.mkdir()
    shutil.move(str(repo / "ro"), str(other / "ro"))
    (repo / "ro").symlink_to(other / "ro")
    before = _snapshot(repo)
    assert [b.kind for _, b in await W.interrupted_landings(data)] == ["interrupted"]
    again = await land_branch(str(repo), wt.branch, wt.base, asyncio.Lock(), data)
    assert again.kind == "interrupted"
    assert os.listdir(other / "ro") == ["keep"] and (other / "ro" / "keep").read_text() == "k\n"
    assert _changed(before, _snapshot(repo)) == {}


async def test_an_ignored_file_where_the_landing_needs_a_folder_is_not_replaced(tmp_path):
    """The parent check for a path the landing ADDS: an ignored FILE `newdir` stands where the
    landing needs a folder for newdir/f. Git counts it expendable and would replace it."""
    repo = _repo(tmp_path / "r", ignore="newdir\n")
    data = tmp_path / "d"
    wt = await prepare(str(repo), "k1", data)
    (Path(wt.path) / "newdir").mkdir()
    (Path(wt.path) / "newdir" / "f").write_text("f\n")
    _sh("add", "-f", "newdir/f", cwd=wt.path)
    await collect(wt, "w", "t")
    (repo / "newdir").write_text("the person's ignored file\n")
    before = _snapshot(repo)
    out = await land(wt, asyncio.Lock(), data)
    assert out == Blocked("untracked", ["newdir"], wt.branch)
    assert (repo / "newdir").read_text() == "the person's ignored file\n"
    assert _changed(before, _snapshot(repo)) == {}


# ── hooks: none of the person's run in Glyph's worktrees, collect's commit included ───────────

async def test_m5_a_failing_prepare_commit_msg_hook_does_not_fail_collect(tmp_path):
    repo = _repo(tmp_path / "r")
    marker = tmp_path / "hook-ran"
    hooks = repo / ".git" / "hooks"
    hooks.mkdir(exist_ok=True)
    for name in ("prepare-commit-msg", "post-commit"):
        h = hooks / name
        h.write_text(f"#!/bin/sh\necho {name} >> {marker}\necho 'ticket id required' >&2\nexit 1\n")
        h.chmod(0o755)
    data = tmp_path / "d"
    wt = await prepare(str(repo), "k1", data)
    (Path(wt.path) / "b.txt").write_text("b\n")
    shas = await collect(wt, "work", "Glyph-Subagent: k1")
    assert len(shas) == 1 and not marker.exists()
    assert isinstance(await land(wt, asyncio.Lock(), data), Landed)
    assert (repo / "b.txt").read_text() == "b\n"


# ── N9: another removal empties .git/worktrees under `_forget` ────────────────────────────────

def _race_the_other_removal(monkeypatch, repo: Path, other: str):
    """The reviewer's probe, made a test: the other sub-agent's `git worktree remove` (a separate
    process) finishes exactly between `_forget` finding `.git/worktrees` and reading it — and git
    deletes that folder with its last entry."""
    real = pathlib.Path.iterdir
    fired = []

    def iterdir(self):
        if self.name == "worktrees" and self.parent.name == ".git" and not fired:
            fired.append(True)
            subprocess.run(["git", "worktree", "remove", "--force", "--force", other], cwd=repo,
                           check=True, capture_output=True)
        return real(self)
    monkeypatch.setattr(pathlib.Path, "iterdir", iterdir)
    return fired


@pytest.mark.parametrize("keep", [True, False])
async def test_N9_discard_survives_the_other_removal_and_reaches_the_branch(tmp_path, monkeypatch,
                                                                           keep):
    repo = _repo(tmp_path / "r")
    data = tmp_path / "d"
    a = await prepare(str(repo), "ka", data)
    b = await prepare(str(repo), "kb", data)
    (Path(a.path) / "x.txt").write_text("x\n")
    await collect(a, "w", "t")
    fired = _race_the_other_removal(monkeypatch, repo, b.path)
    await discard(a, keep_branch=keep)                       # raised FileNotFoundError before
    assert fired and not (repo / ".git" / "worktrees").exists()
    assert not Path(a.path).exists() and _registered(repo) == 1
    assert bool(_sh("branch", "--list", a.branch, cwd=repo)) is keep
    assert a.path not in W._live
    W._release(b.path)


@pytest.mark.parametrize("folds", [True, False])
async def test_N9_discard_after_the_checkout_itself_is_gone_raises_nothing(tmp_path, monkeypatch,
                                                                          folds):
    """Every step of a removal whose checkout vanished meanwhile: git cannot even start there.
    Run as on a case-folding filesystem and as on a case-sensitive one — only on the second does
    the gone checkout still get its old key, so `_forget` goes as far as starting git there."""
    if not folds:
        monkeypatch.setattr(W, "_folds_case", lambda repo: False)
    repo = _repo(tmp_path / "r")
    data = tmp_path / "d"
    wt = await prepare(str(repo), "k1", data)
    shutil.rmtree(repo)
    await discard(wt, keep_branch=False)
    assert not Path(wt.path).exists() and wt.path not in W._live


# ── N6: case-folded names and submodules ──────────────────────────────────────────────────────

def _case_insensitive(p: Path) -> bool:
    probe = p / "CaseProbe"
    probe.write_text("")
    try:
        return (p / "caseprobe").exists()
    finally:
        probe.unlink()


#: Where the filesystem is case-sensitive, `build` and `Build` are two files, and git writing one
#: never touches the other: there is nothing to protect.
_CASE_SENSITIVE = "a case-sensitive filesystem: two spellings are two files there"


async def test_m3_two_spellings_of_one_checkout_are_one_key(tmp_path, monkeypatch):
    """A link to the checkout, and on a case-folding filesystem another case of its path, are the
    same checkout: an interrupted landing through one refuses a landing through the other as that
    landing — never "commit or stash" over it."""
    repo, data, wt, out = await _interrupted(tmp_path, monkeypatch)
    link = tmp_path / "via-link"
    link.symlink_to(repo)
    spellings = [str(link)]
    if _case_insensitive(tmp_path):
        spellings.append(str(repo.parent / repo.name.upper()))
    for other in spellings:
        assert W._repo_key(other) == W._repo_key(str(repo)), other
        again = await land_branch(other, wt.branch, wt.base, asyncio.Lock(), data)
        assert again.kind == "interrupted" and again.landing == out.landing, again


async def test_N6_X3_an_ignored_folder_differing_only_in_case_is_not_replaced(tmp_path):
    repo = _repo(tmp_path / "r", ignore="Build/\n")
    if not _case_insensitive(repo):
        pytest.skip(_CASE_SENSITIVE)
    data = tmp_path / "d"
    wt, _ = await _branch(repo, data, "k1", lambda w: (w / "build").write_text("a file\n"))
    (repo / "Build").mkdir()
    (repo / "Build" / "cache.db").write_text("precious\n")
    before = _snapshot(repo)
    out = await land(wt, asyncio.Lock(), data)
    assert out == Blocked("untracked", ["build"], wt.branch)
    assert (repo / "Build" / "cache.db").read_text() == "precious\n"
    assert _changed(before, _snapshot(repo)) == {}


async def test_N6_an_untracked_file_differing_only_in_case_is_not_overwritten(tmp_path):
    repo = _repo(tmp_path / "r")
    if not _case_insensitive(repo):
        pytest.skip(_CASE_SENSITIVE)
    data = tmp_path / "d"
    wt, _ = await _branch(repo, data, "k1", lambda w: (w / "notes.md").write_text("glyph\n"))
    (repo / "Notes.md").write_text("the person's notes\n")
    out = await land(wt, asyncio.Lock(), data)
    assert isinstance(out, Blocked) and out.kind == "untracked" and out.files == ["notes.md"]
    assert (repo / "Notes.md").read_text() == "the person's notes\n"


def _with_submodule(tmp_path: Path) -> Path:
    src = tmp_path / "subsrc"
    src.mkdir()
    for a in (("init", "-q", "-b", "master"), ("config", "user.email", "t@t"),
              ("config", "user.name", "t")):
        _sh(*a, cwd=src)
    (src / "s.txt").write_text("s\n")
    _sh("add", "-A", cwd=src)
    _sh("commit", "-qm", "s", cwd=src)
    repo = _repo(tmp_path / "r")
    _sh("-c", "protocol.file.allow=always", "submodule", "add", "-q", str(src), "sub", cwd=repo)
    _sh("commit", "-qm", "addsub", cwd=repo)
    return repo


async def test_N6_X4_a_submodule_the_branch_replaces_with_a_file_is_refused(tmp_path):
    repo = _with_submodule(tmp_path)
    data = tmp_path / "d"

    def e(w):
        _sh("rm", "-q", "--cached", "sub", cwd=w)
        shutil.rmtree(w / "sub", ignore_errors=True)
        (w / "sub").write_text("now a file\n")
    wt, _ = await _branch(repo, data, "k1", e)
    (repo / "sub" / "notes.txt").write_text("the person's untracked notes in the submodule\n")
    before = _snapshot(repo)
    out = await land(wt, asyncio.Lock(), data)
    assert out == Blocked("submodule", ["sub"], wt.branch)
    assert "submodule" in describe_not_landed(out)
    assert (repo / "sub" / "notes.txt").exists() and (repo / "sub").is_dir()
    assert _changed(before, _snapshot(repo)) == {}


async def test_N6_a_submodule_the_branch_deletes_is_refused(tmp_path):
    repo = _with_submodule(tmp_path)
    data = tmp_path / "d"

    def e(w):
        _sh("rm", "-q", "--cached", "sub", cwd=w)
        shutil.rmtree(w / "sub", ignore_errors=True)
    wt, _ = await _branch(repo, data, "k1", e)
    out = await land(wt, asyncio.Lock(), data)
    assert isinstance(out, Blocked) and out.kind == "submodule" and "sub" in out.files
    assert (repo / "sub" / "s.txt").exists()


# ── the minors ────────────────────────────────────────────────────────────────────────────────

async def test_m_a_X5_a_case_only_rename_lands(tmp_path):
    repo = _repo(tmp_path / "r")
    (repo / "Readme.md").write_text("read me\n")
    _sh("add", "-A", cwd=repo)
    _sh("commit", "-qm", "r", cwd=repo)
    data = tmp_path / "d"
    wt, _ = await _branch(repo, data, "k1", lambda w: _sh("mv", "Readme.md", "README.md", cwd=w))
    out = await land(wt, asyncio.Lock(), data)
    assert isinstance(out, Landed), out
    assert _sh("ls-files", cwd=repo).splitlines() == [".gitignore", "README.md", "a.txt"]
    assert "README.md" in os.listdir(repo) and (repo / "README.md").read_text() == "read me\n"
    assert _sh("status", "--porcelain", cwd=repo) == ""


async def test_the_rename_probe_no_renames_is_load_bearing(tmp_path):
    """With rename detection the path a rename moves ONTO was never checked, and the landing
    overwrote the person's ignored secret with the tracked file (re-review probe)."""
    repo = _repo(tmp_path / "r", ignore="*.local\n")
    (repo / "conf.txt").write_text("c\n" * 50)
    _sh("add", "-A", cwd=repo)
    _sh("commit", "-qm", "c", cwd=repo)
    data = tmp_path / "d"
    wt = await prepare(str(repo), "k1", data)
    _sh("mv", "conf.txt", "settings.local", cwd=wt.path)
    _sh("add", "-f", "settings.local", cwd=wt.path)
    await collect(wt, "w", "t")
    (repo / "settings.local").write_text("the person's secret\n")
    out = await land(wt, asyncio.Lock(), data)
    assert out == Blocked("untracked", ["settings.local"], wt.branch)
    assert (repo / "settings.local").read_text() == "the person's secret\n"


async def _sparse(tmp_path):
    repo = _repo(tmp_path / "r")
    for d in ("src", "docs"):
        (repo / d).mkdir()
        (repo / d / "x").write_text(d + "\n")
    _sh("add", "-A", cwd=repo)
    _sh("commit", "-qm", "dirs", cwd=repo)
    _sh("sparse-checkout", "set", "--cone", "src", cwd=repo)
    data = tmp_path / "d"
    wt = await prepare(str(repo), "k1", data)
    p = Path(wt.path)
    (p / "docs").mkdir(exist_ok=True)
    (p / "docs" / "new").write_text("new doc\n")
    (p / "src" / "x").write_text("src changed\n")
    shas = await collect(wt, "w", "t")
    return repo, data, wt, shas


async def test_m_b_a_sparse_worktree_commits_the_work_outside_its_cone(tmp_path):
    repo, data, wt, shas = await _sparse(tmp_path)
    names = _sh("show", "--name-status", "--format=", shas[-1], cwd=repo).splitlines()
    assert sorted(names) == ["A\tdocs/new", "M\tsrc/x"]            # docs/x is NOT deleted
    out = await land(wt, asyncio.Lock(), data)
    assert isinstance(out, Landed)
    assert _sh("show", "HEAD:docs/new", cwd=repo) == "new doc"
    assert _sh("show", "HEAD:docs/x", cwd=repo) == "docs"
    assert (repo / "src" / "x").read_text() == "src changed\n"


async def test_m_b_X6_the_persons_scratch_outside_the_cone_is_never_overwritten(tmp_path):
    repo, data, wt, _ = await _sparse(tmp_path)
    (repo / "docs").mkdir()
    (repo / "docs" / "new").write_text("person's scratch\n")
    before = _snapshot(repo)
    out = await land(wt, asyncio.Lock(), data)
    assert out == Blocked("untracked", ["docs/new"], wt.branch)
    assert (repo / "docs" / "new").read_text() == "person's scratch\n"
    assert _changed(before, _snapshot(repo)) == {}


async def test_m_c_forget_never_drops_a_persons_worktree_with_glyphs_shape(tmp_path):
    """Probe PERSON: a person's worktree whose grandparent is merely named `worktrees`, folder
    missing, handed to `_forget` by path — it stays registered."""
    repo = _repo(tmp_path / "r")
    mine = tmp_path / "work" / "worktrees" / "proj" / "mine"
    mine.parent.mkdir(parents=True)
    _sh("worktree", "add", "-q", "-b", "mine", str(mine), cwd=repo)
    shutil.rmtree(mine)
    await W._forget(str(repo), str(mine))
    assert os.listdir(repo / ".git" / "worktrees") == ["mine"]


def _needs_relative_worktrees(repo):
    """`worktree.useRelativePaths` exists from git 2.48; an older git ignores it and writes an
    absolute gitdir, so the precondition these tests are about cannot be built (2026-09-27: the
    working git after macOS 27 was Homebrew's 2.43). Skip rather than fail the product."""
    import subprocess as _sp
    out = _sp.run(["git", "--version"], capture_output=True, text=True).stdout
    try:
        major, minor = (int(x) for x in out.split()[2].split(".")[:2])
    except (IndexError, ValueError):
        return
    if (major, minor) < (2, 48):
        pytest.skip(f"git {major}.{minor} has no worktree.useRelativePaths (needs 2.48)")


async def test_m_d_forget_reads_relative_gitdirs(tmp_path):
    repo = _repo(tmp_path / "r")
    _needs_relative_worktrees(repo)
    _sh("config", "worktree.useRelativePaths", "true", cwd=repo)
    data = tmp_path / "d"
    wt = await prepare(str(repo), "k1", data)
    assert not os.path.isabs((repo / ".git" / "worktrees" / "k1" / "gitdir").read_text().strip())
    shutil.rmtree(wt.path)
    await W._forget(str(repo), wt.path)
    assert not (repo / ".git" / "worktrees" / "k1").exists()
    W._release(wt.path)


async def test_forget_absolute_probe(tmp_path):
    repo = _repo(tmp_path / "r")
    data = tmp_path / "d"
    wt = await prepare(str(repo), "k1", data)
    shutil.rmtree(wt.path)
    await W._forget(str(repo), wt.path)
    assert not (repo / ".git" / "worktrees" / "k1").exists()
    W._release(wt.path)


async def test_X7_relative_worktree_paths_are_swept(tmp_path):
    repo = _repo(tmp_path / "r")
    _needs_relative_worktrees(repo)
    _sh("config", "worktree.useRelativePaths", "true", cwd=repo)
    data = tmp_path / "d"
    wt = await prepare(str(repo), "k1", data)
    shutil.rmtree(wt.path)                        # folder gone, as after a crash that lost it
    W._drop_liveness()
    assert await sweep(data) == []
    assert _registered(repo) == 1 and _sh("branch", "--list", "glyph/*", cwd=repo) == ""


async def test_X8_a_symlinked_data_dir_is_forgotten(tmp_path):
    repo = _repo(tmp_path / "r")
    real = tmp_path / "realdata"
    real.mkdir()
    link = tmp_path / "linkdata"
    link.symlink_to(real)
    wt = await prepare(str(repo), "k1", link)
    shutil.rmtree(wt.path)
    await discard(wt, keep_branch=False)
    assert _registered(repo) == 1


def _hook(repo: Path, marker: Path):
    hooks = repo / ".git" / "hooks"
    hooks.mkdir(exist_ok=True)
    h = hooks / "post-checkout"
    h.write_text(f"#!/bin/sh\necho ran >> {marker}\necho 'git-lfs not found' >&2\nexit 2\n")
    h.chmod(0o755)


async def test_m_f_a_failing_post_checkout_hook_fails_no_prepare_and_no_landing(tmp_path):
    """Glyph's own worktrees run none of the person's hooks: an LFS hook without git-lfs made
    every prepare and every landing "git refused"."""
    repo = _repo(tmp_path / "r")
    marker = tmp_path / "hook-ran"
    _hook(repo, marker)
    data = tmp_path / "d"
    wt, _ = await _branch(repo, data, "k1", lambda w: (w / "b.txt").write_text("b\n"))
    out = await land(wt, asyncio.Lock(), data)
    assert isinstance(out, Landed), out
    assert (repo / "b.txt").read_text() == "b\n"
    assert not marker.exists()


@pytest.mark.parametrize("flag", ["--assume-unchanged", "--skip-worktree"])
async def test_m_g_hidden_local_edits_are_named_as_what_they_are(tmp_path, flag):
    repo = _repo(tmp_path / "r")
    data = tmp_path / "d"
    wt, _ = await _branch(repo, data, "k1", lambda w: (w / "a.txt").write_text("branch\n"))
    _sh("update-index", flag, "a.txt", cwd=repo)
    (repo / "a.txt").write_text("the person's hidden local edit\n")
    before = _snapshot(repo)
    out = await land(wt, asyncio.Lock(), data)
    assert out == Blocked("hidden", ["a.txt"], wt.branch)
    reason = describe_not_landed(out)
    assert "skip-worktree" in reason and "does not track" not in reason
    assert (repo / "a.txt").read_text() == "the person's hidden local edit\n"
    assert _changed(before, _snapshot(repo)) == {}


async def test_m_g_a_flagged_file_without_an_edit_lands(tmp_path):
    repo = _repo(tmp_path / "r")
    data = tmp_path / "d"
    wt, _ = await _branch(repo, data, "k1", lambda w: (w / "a.txt").write_text("branch\n"))
    _sh("update-index", "--assume-unchanged", "a.txt", cwd=repo)
    assert isinstance(await land(wt, asyncio.Lock(), data), Landed)


async def test_m_h_a_worktree_made_from_a_linked_checkout_is_settled_against_that_checkout(
        tmp_path):
    """The person works in a linked worktree on `feat`. Glyph's branch from there crashes; the
    person lands its change on `feat` by hand. The sweep must look at `feat` (where the note says
    the worktree came from), not at the main checkout's master — which held nothing of it."""
    main = _repo(tmp_path / "main")
    linked = tmp_path / "linked"
    _sh("worktree", "add", "-q", "-b", "feat", str(linked), cwd=main)
    data = tmp_path / "d"
    wt, shas = await _branch(linked, data, "k1", lambda w: (w / "b.txt").write_text("b\n"))
    W._drop_liveness()                                   # the crash
    _sh("cherry-pick", shas[0], cwd=linked)              # the person lands it on feat by hand
    assert await sweep(data) == []                       # nothing left to name: it is on feat
    assert _sh("branch", "--list", wt.branch, cwd=main) == ""


async def test_m_h_a_linked_checkouts_kept_branch_names_that_checkout(tmp_path):
    main = _repo(tmp_path / "main")
    linked = tmp_path / "linked"
    _sh("worktree", "add", "-q", "-b", "feat", str(linked), cwd=main)
    data = tmp_path / "d"
    wt, _ = await _branch(linked, data, "k1", lambda w: (w / "b.txt").write_text("b\n"))
    W._drop_liveness()
    kept = await sweep(data)
    assert [(k.branch, k.repo) for k in kept] == [(wt.branch, str(linked.resolve()))]
