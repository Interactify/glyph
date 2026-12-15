# tests/backend/test_dev_env.py
import os
from glyph.agent.dev_env import ensure_git_baseline, commit_task


def _recorder(is_repo: bool):
    calls = []
    async def run_command(cmd):
        calls.append(cmd)
        if "rev-parse" in cmd:
            return (0, "true") if is_repo else (1, "not a repo")
        return (0, "")
    return run_command, calls


async def test_inits_baseline_when_not_a_repo(tmp_path):
    rc, calls = _recorder(is_repo=False)
    res = await ensure_git_baseline(str(tmp_path), run_command=rc)
    assert res["owned"] is True
    assert any("git init" in c for c in calls)
    assert any("commit" in c for c in calls)
    assert os.path.isfile(tmp_path / ".gitignore")
    assert os.path.isfile(tmp_path / ".glyph" / "git-owned")


async def test_existing_repo_without_marker_not_owned(tmp_path):
    rc, calls = _recorder(is_repo=True)
    res = await ensure_git_baseline(str(tmp_path), run_command=rc)
    assert res["owned"] is False
    assert not any("git init" in c for c in calls)   # never re-inits a real repo


async def test_existing_repo_with_marker_is_owned(tmp_path):
    (tmp_path / ".glyph").mkdir(parents=True)
    (tmp_path / ".glyph" / "git-owned").write_text("glyph\n", encoding="utf-8")
    rc, _ = _recorder(is_repo=True)
    res = await ensure_git_baseline(str(tmp_path), run_command=rc)
    assert res["owned"] is True


async def test_empty_work_dir_not_owned(tmp_path):
    rc, calls = _recorder(is_repo=False)
    res = await ensure_git_baseline("", run_command=rc)
    assert res["owned"] is False and calls == []


# --- commit_task tests ---

def _commit_recorder():
    calls = []
    async def run_command(cmd):
        calls.append(cmd)
        return (0, "")
    return run_command, calls


async def test_commit_task_issues_add_then_commit(tmp_path):
    rc, calls = _commit_recorder()
    await commit_task(str(tmp_path), "task-1", "Do the thing", run_command=rc)
    assert calls[0] == "git add -A"
    assert 'commit -m "task-1 Do the thing"' in calls[1]
    assert "--no-verify" in calls[1]


async def test_commit_task_escapes_double_quotes_in_title(tmp_path):
    rc, calls = _commit_recorder()
    await commit_task(str(tmp_path), "task-2", 'Say "hello"', run_command=rc)
    assert "Say 'hello'" in calls[1]
    assert '"' not in calls[1].split('-m "', 1)[1].split('"')[0].replace("task-2 Say 'hello'", "")


async def test_commit_task_empty_work_dir_issues_no_commands():
    rc, calls = _commit_recorder()
    await commit_task("", "task-3", "Noop", run_command=rc)
    assert calls == []


async def test_commit_task_swallows_run_command_errors(tmp_path):
    async def failing_run_command(cmd):
        raise RuntimeError("git exploded")
    # must not raise
    await commit_task(str(tmp_path), "task-4", "Explode", run_command=failing_run_command)


# --- Bucket 1a in-run helper: git_tree_snapshot ----------------------------
from glyph.agent.dev_env import git_tree_snapshot


def _snap_recorder(is_repo: bool, diff_out: str = "", status_out: str = ""):
    calls = []
    async def run_command(cmd):
        calls.append(cmd)
        if "rev-parse" in cmd:
            return (0, "true") if is_repo else (128, "not a repo")
        # the combined status+diff probe
        return (0, status_out + diff_out)
    return run_command, calls


async def test_git_tree_snapshot_returns_probe_output_in_repo(tmp_path):
    rc, calls = _snap_recorder(is_repo=True, status_out="?? game.js\n", diff_out="=DIFF=\n")
    snap = await git_tree_snapshot(str(tmp_path), run_command=rc)
    assert snap == "?? game.js\n=DIFF=\n"
    assert any("status --porcelain" in c for c in calls)


async def test_git_tree_snapshot_none_when_not_a_repo(tmp_path):
    rc, _ = _snap_recorder(is_repo=False)
    assert await git_tree_snapshot(str(tmp_path), run_command=rc) is None


async def test_git_tree_snapshot_none_without_work_dir():
    rc, calls = _snap_recorder(is_repo=True)
    assert await git_tree_snapshot("", run_command=rc) is None
    assert calls == []


# --- Bucket 1b: run_on_baseline skips the stash when the tree is clean -------
from glyph.agent.dev_env import run_on_baseline


def _baseline_recorder(status_out: str, *, status_code: int = 0, cmd_out=(0, "ran")):
    """Scripted raw runner. status_out is the raw `git status --porcelain` stdout ("" == clean tree;
    any non-empty output, tracked or untracked, means dirty). Records every command it is asked to run."""
    calls = []
    stack: list[str] = []             # what refs/stash points at, as git would report it
    async def run_command(cmd):
        calls.append(cmd)
        if "status --porcelain" in cmd:
            return (status_code, status_out)
        if "rev-parse -q --verify refs/stash" in cmd:
            return (0, stack[-1]) if stack else (1, "")
        if "stash push" in cmd:
            stack.append(f"stash{len(stack)}")
            return (0, "")            # stash succeeds
        if "stash pop" in cmd:
            stack.pop()
            return (0, "")
        return cmd_out                # the actual baseline command
    return run_command, calls


async def test_run_on_baseline_skips_stash_when_clean(tmp_path):
    rc, calls = _baseline_recorder("")                         # nothing to stash
    result = await run_on_baseline(str(tmp_path), "pytest -q", run_command=rc)
    assert result is None                                      # clean → no baseline to compare
    assert not any("stash" in c for c in calls)               # the stash round-trip is skipped


async def test_run_on_baseline_stashes_when_dirty(tmp_path):
    rc, calls = _baseline_recorder(" M tracked.py\n")           # worktree has tracked changes
    result = await run_on_baseline(str(tmp_path), "pytest -q", run_command=rc)
    assert result == (0, "ran")                               # baseline command ran + result returned
    assert any("stash push" in c for c in calls)              # stash taken to reach the baseline
    assert any("stash pop" in c for c in calls)               # and restored afterward


async def test_run_on_baseline_stashes_when_untracked_only(tmp_path):
    # Regression: git diff would report clean here (untracked files are invisible to it), but
    # git status --porcelain sees the new file — the tree must be treated as dirty and stashed.
    rc, calls = _baseline_recorder("?? index.html\n")
    result = await run_on_baseline(str(tmp_path), "pytest -q", run_command=rc)
    assert result == (0, "ran")
    assert any("stash push" in c for c in calls)
    assert any("stash pop" in c for c in calls)


async def test_run_on_baseline_stashes_when_probe_errors(tmp_path):
    # If the status probe itself errors (raises), never skip protection — take the stash.
    calls = []
    stack: list[str] = []
    async def rc(cmd):
        calls.append(cmd)
        if "status --porcelain" in cmd:
            raise RuntimeError("git exploded")
        if "rev-parse -q --verify refs/stash" in cmd:
            return (0, stack[-1]) if stack else (1, "")
        if "stash push" in cmd:
            stack.append("s0")
            return (0, "")
        if "stash pop" in cmd:
            stack.pop()
            return (0, "")
        return (0, "ran")
    result = await run_on_baseline(str(tmp_path), "pytest -q", run_command=rc)
    assert result == (0, "ran")
    assert any("stash push" in c for c in calls)


async def test_run_on_baseline_none_without_work_dir():
    async def rc(cmd): return (0, "")
    assert await run_on_baseline("", "pytest -q", run_command=rc) is None


# --- Real-git integration: untracked file CONTENT must be part of the snapshot ---
# (the scripted tests above mock run_command and so never exercise the real shell probe;
# this is the regression test for "same still-untracked path, different content" — before
# the fix, S1 == S2 here because the porcelain line + tracked diff don't change.)
import asyncio
import shutil
import subprocess

import pytest


def _git_available() -> bool:
    return shutil.which("git") is not None


async def _raw_run(cmd: str, cwd: str):
    """Mirrors engine.py's `_raw_run`: real subprocess, no mocking."""
    from glyph.tools.captured import run_shell_captured
    try:
        return await run_shell_captured(cmd, cwd=cwd or None)
    except Exception as e:
        return 1, str(e)


def _init_real_repo(path):
    subprocess.run(["git", "init", "-q"], cwd=path, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=path, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=path, check=True)
    (path / "README.md").write_text("hello\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "initial"], cwd=path, check=True)


@pytest.mark.skipif(not _git_available(), reason="git not available")
async def test_git_tree_snapshot_real_untracked_content_rewrite_changes_fingerprint(tmp_path):
    _init_real_repo(tmp_path)
    work_dir = str(tmp_path)

    async def rc(cmd):
        return await _raw_run(cmd, work_dir)

    (tmp_path / "foo.txt").write_text("A", encoding="utf-8")
    s1 = await git_tree_snapshot(work_dir, run_command=rc)
    assert s1 is not None

    # Rewrite the SAME still-untracked path with DIFFERENT content.
    (tmp_path / "foo.txt").write_text("B", encoding="utf-8")
    s2 = await git_tree_snapshot(work_dir, run_command=rc)
    assert s2 is not None

    # The regression this fix closes: path-only fingerprinting made these equal.
    assert s1 != s2


@pytest.mark.skipif(not _git_available(), reason="git not available")
async def test_git_tree_snapshot_real_clean_repo_is_stable_and_not_none(tmp_path):
    _init_real_repo(tmp_path)
    work_dir = str(tmp_path)

    async def rc(cmd):
        return await _raw_run(cmd, work_dir)

    s1 = await git_tree_snapshot(work_dir, run_command=rc)
    s2 = await git_tree_snapshot(work_dir, run_command=rc)
    assert s1 is not None
    assert s2 is not None
    assert s1 == s2


@pytest.mark.skipif(not _git_available(), reason="git not available")
@pytest.mark.skipif(not hasattr(os, "geteuid"), reason="POSIX perms unavailable on this platform")
@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root ignores chmod 000 (still readable)")
async def test_git_tree_snapshot_real_unreadable_untracked_file_does_not_null_snapshot(tmp_path):
    # Regression: one unreadable untracked file (chmod 000, dangling symlink, socket, ...) made
    # `git hash-object` fail for that file, which used to fail the whole xargs pipeline and null
    # the entire snapshot — silently weakening the always-on guard. It must not anymore: the good
    # file's content should still be reflected, and the bad file's presence must not abort the probe.
    _init_real_repo(tmp_path)
    work_dir = str(tmp_path)

    async def rc(cmd):
        return await _raw_run(cmd, work_dir)

    good = tmp_path / "good.txt"
    bad = tmp_path / "bad.txt"
    good.write_text("A", encoding="utf-8")
    bad.write_text("secret", encoding="utf-8")
    os.chmod(bad, 0)
    try:
        s1 = await git_tree_snapshot(work_dir, run_command=rc)
        assert s1 is not None  # the unreadable neighbour did NOT null the probe

        # Rewriting the READABLE file must still flip the fingerprint despite the bad neighbour.
        good.write_text("B", encoding="utf-8")
        s2 = await git_tree_snapshot(work_dir, run_command=rc)
        assert s2 is not None
        assert s1 != s2
    finally:
        os.chmod(bad, 0o644)  # restore so tmp_path cleanup can remove it


# --- Orientation brief: commit_files (files changed by HEAD) ----------------
from glyph.agent.dev_env import commit_files


async def test_commit_files_empty_work_dir():
    async def rc(cmd): return (0, "")
    assert await commit_files("", run_command=rc) == []


async def test_commit_files_non_git_dir_returns_empty(tmp_path):
    async def rc(cmd):
        if "rev-parse --is-inside-work-tree" in cmd:
            return (128, "not a repo")
        return (0, "")
    assert await commit_files(str(tmp_path), run_command=rc) == []


@pytest.mark.skipif(not _git_available(), reason="git not available")
async def test_commit_files_lists_files_changed_by_head(tmp_path):
    _init_real_repo(tmp_path)                 # base commit with README.md
    work_dir = str(tmp_path)

    async def rc(cmd):
        return await _raw_run(cmd, work_dir)

    code, before = await rc("git rev-parse HEAD")
    before = before.strip()

    (tmp_path / "a.py").write_text("print('hi')\n", encoding="utf-8")
    (tmp_path / "b.txt").write_text("data\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "task a"], cwd=tmp_path, check=True)

    files = await commit_files(work_dir, run_command=rc, since=before)
    assert set(files) == {"a.py", "b.txt"}     # only THIS commit's files


@pytest.mark.skipif(not _git_available(), reason="git not available")
async def test_commit_files_no_new_commit_returns_empty(tmp_path):
    _init_real_repo(tmp_path)
    work_dir = str(tmp_path)

    async def rc(cmd):
        return await _raw_run(cmd, work_dir)

    code, head = await rc("git rev-parse HEAD")
    head = head.strip()
    # since == current HEAD → no new commit was made → nothing to attribute
    assert await commit_files(work_dir, run_command=rc, since=head) == []


# --- The baseline stash leaves `.glyph/` alone and never loses the work ---------------------------
# A real repo tracked its plan's task files under .glyph/blueprints. `git stash push -u` took them
# along: for as long as the baseline command ran, the task tree was the committed one, and a run
# cancelled mid-command left the task tree AND the work in a stash nobody knew about.

def _repo_with_work(tmp_path):
    import subprocess as sp
    w = tmp_path / "repo"
    (w / ".glyph/blueprints").mkdir(parents=True)
    (w / "src").mkdir()
    sp.run(["git", "init", "-q"], cwd=w, check=True)
    sp.run(["git", "config", "user.email", "t@t"], cwd=w, check=True)
    sp.run(["git", "config", "user.name", "t"], cwd=w, check=True)
    (w / ".glyph/blueprints/t.md").write_text("status: todo\n")
    (w / "src/a.txt").write_text("committed\n")
    sp.run(["git", "add", "-A"], cwd=w, check=True)
    sp.run(["git", "commit", "-qm", "init"], cwd=w, check=True)
    (w / ".glyph/blueprints/t.md").write_text("status: in_progress\n")
    (w / "src/a.txt").write_text("the work\n")
    return w


def _stashes(w) -> str:
    return subprocess.run(["git", "stash", "list"], cwd=w, capture_output=True, text=True).stdout


@pytest.mark.skipif(not _git_available(), reason="git not installed")
async def test_the_baseline_does_not_take_the_task_tree_with_it(tmp_path):
    w = _repo_with_work(tmp_path)
    res = await run_on_baseline(str(w), "cat src/a.txt .glyph/blueprints/t.md",
                                run_command=lambda c: _raw_run(c, str(w)))
    assert res is not None and "committed" in res[1]        # the work was stashed for the baseline
    assert "status: in_progress" in res[1]                  # the task tree was not
    assert (w / "src/a.txt").read_text() == "the work\n" and _stashes(w) == ""


@pytest.mark.skipif(not _git_available(), reason="git not installed")
async def test_a_change_only_to_the_task_tree_has_no_baseline_and_pops_nothing_of_the_users(tmp_path):
    w = _repo_with_work(tmp_path)
    (w / "src/a.txt").write_text("mine, stashed by hand\n")
    subprocess.run(["git", "stash", "push", "-q", "-m", "users own", "--", "src"], cwd=w, check=True)
    res = await run_on_baseline(str(w), "true", run_command=lambda c: _raw_run(c, str(w)))
    assert res is None
    assert "users own" in _stashes(w) and (w / "src/a.txt").read_text() == "committed\n"


@pytest.mark.skipif(not _git_available(), reason="git not installed")
async def test_a_run_cancelled_during_the_baseline_gets_its_work_back(tmp_path):
    w = _repo_with_work(tmp_path)
    task = asyncio.ensure_future(run_on_baseline(str(w), "sleep 5", run_command=lambda c: _raw_run(c, str(w))))
    for _ in range(100):
        await asyncio.sleep(0.05)
        if "glyph-verify-before" in _stashes(w):
            break
    assert "glyph-verify-before" in _stashes(w)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert (w / "src/a.txt").read_text() == "the work\n"
    assert _stashes(w) == ""


@pytest.mark.skipif(not _git_available(), reason="git not installed")
async def test_a_run_cancelled_while_git_is_still_stashing_gets_its_work_back(tmp_path):
    """A cancelled await does not stop the `git stash push` it was waiting on. Restoring at once
    found no stash yet; the push then finished and the tree was left reset, the work in a stash."""
    w = _repo_with_work(tmp_path)

    async def slow_push(c):
        return await _raw_run(("sleep 1; " + c) if "stash push" in c else c, str(w))
    task = asyncio.ensure_future(run_on_baseline(str(w), "true", run_command=slow_push))
    await asyncio.sleep(0.3)                  # inside the push
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(2.5)                  # a push that outlived the cancel would have finished by now
    assert (w / "src/a.txt").read_text() == "the work\n"
    assert _stashes(w) == ""


@pytest.mark.skipif(not _git_available(), reason="git not installed")
async def test_a_pop_the_baseline_command_made_impossible_still_puts_the_work_back(tmp_path):
    """The baseline command rewrote a tracked file the work also changed (a `--fix` linter, a build
    writing tracked output). `git stash pop` refuses and keeps the stash; the work must come back."""
    w = _repo_with_work(tmp_path)
    res = await run_on_baseline(str(w), "echo rewritten-by-the-baseline > src/a.txt",
                                run_command=lambda c: _raw_run(c, str(w)))
    assert (w / "src/a.txt").read_text() == "the work\n"
    assert "glyph-verify-before" not in _stashes(w)
    assert res is not None


async def test_a_change_under_docs_atlas_counts_as_this_task_s_work(tmp_path):
    """`_is_work` excluded `docs/atlas/` while Glyph generated it, so `worktree_fingerprint` — the
    "did this task do anything" reading — was blind to a task whose only output landed there. The
    atlas is deleted, and that directory is the person's own docs."""
    import subprocess
    from glyph.agent.dev_env import worktree_fingerprint

    def g(*a):
        subprocess.run(["git", *a], cwd=tmp_path, check=True, capture_output=True)
    g("init", "-q", "-b", "main"); g("config", "user.email", "t@t"); g("config", "user.name", "t")
    (tmp_path / "a.py").write_text("x = 1\n")
    g("add", "-A"); g("commit", "-qm", "base")

    (tmp_path / "docs" / "atlas").mkdir(parents=True)
    (tmp_path / "docs" / "atlas" / "_project.md").write_text("# the map\n")
    (tmp_path / ".glyph").mkdir()
    (tmp_path / ".glyph" / "note.md").write_text("bookkeeping\n")   # still not work

    prints = await worktree_fingerprint([str(tmp_path)], str(tmp_path))
    assert prints is not None
    assert "docs/atlas/_project.md" in prints
    assert not any(p.startswith(".glyph/") for p in prints)


async def test_commit_task_names_the_bot_account(tmp_path):
    from glyph.github import coauthor
    rc, calls = _commit_recorder()
    coauthor.configure("glyphy-bot", 7)
    try:
        await commit_task(str(tmp_path), "task-1", "Do the thing", run_command=rc)
    finally:
        coauthor.configure(None, None)
    assert '-m "Co-Authored-By: Glyph <7+glyphy-bot@users.noreply.github.com>"' in calls[1]
    rc2, calls2 = _commit_recorder()
    await commit_task(str(tmp_path), "task-1", "Do the thing", run_command=rc2)
    assert "Co-Authored-By" not in calls2[1]          # no bot account, no line
