import subprocess

from glyph.agent.engine import Engine


def _init_repo(repo):
    for cmd in (["git", "init", "-q"], ["git", "config", "user.email", "t@t"],
                ["git", "config", "user.name", "t"]):
        subprocess.run(cmd, cwd=repo, check=True)


def _commit_all(repo, msg="c"):
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", msg], cwd=repo, check=True)


async def test_undo_restores_clean_start(tmp_path):
    repo = tmp_path
    _init_repo(repo)
    (repo / "a.txt").write_text("original\n")
    _commit_all(repo)
    eng = Engine.__new__(Engine)
    eng._checkpoints = {}
    await eng._capture_checkpoint("s1", str(repo))
    assert eng._checkpoints["s1"]["clean"] is True

    # simulate a task: edit a tracked file + create a new file
    (repo / "a.txt").write_text("changed by task\n")
    (repo / "new.txt").write_text("task created\n")

    out = await eng.undo_changes("s1")
    assert out["ok"] is True
    assert (repo / "a.txt").read_text() == "original\n"   # tracked edit reverted
    assert not (repo / "new.txt").exists()                # untracked task file removed


async def test_undo_refused_when_dirty_at_start(tmp_path):
    repo = tmp_path
    _init_repo(repo)
    (repo / "a.txt").write_text("x\n")
    _commit_all(repo)
    (repo / "a.txt").write_text("uncommitted edit before task\n")  # dirty start
    eng = Engine.__new__(Engine)
    eng._checkpoints = {}
    await eng._capture_checkpoint("s1", str(repo))
    assert eng._checkpoints["s1"]["clean"] is False
    out = await eng.undo_changes("s1")
    assert out["ok"] is False and "clean" in out["error"]
    assert (repo / "a.txt").read_text() == "uncommitted edit before task\n"  # untouched


async def test_undo_preserves_gitignored_files(tmp_path):
    repo = tmp_path
    _init_repo(repo)
    (repo / ".gitignore").write_text("node_modules/\n")
    (repo / "a.txt").write_text("base\n")
    _commit_all(repo)
    # an ignored dependency dir exists (must survive undo's `git clean`)
    (repo / "node_modules").mkdir()
    (repo / "node_modules" / "dep.js").write_text("keep me")

    eng = Engine.__new__(Engine)
    eng._checkpoints = {}
    await eng._capture_checkpoint("s1", str(repo))
    assert eng._checkpoints["s1"]["clean"] is True  # ignored files don't make it dirty

    (repo / "new.txt").write_text("task created\n")
    out = await eng.undo_changes("s1")
    assert out["ok"] is True
    assert not (repo / "new.txt").exists()                      # task file removed
    assert (repo / "node_modules" / "dep.js").read_text() == "keep me"  # ignored dir preserved
