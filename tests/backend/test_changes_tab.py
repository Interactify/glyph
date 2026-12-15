"""The Changes tab: what an uncommitted file's change IS, and a commit message written from it.
Before it, the bar said "5 files changed" and the person had to open another program to see what
changed and whether it was fine to commit (26/9)."""
import subprocess
from types import SimpleNamespace

import pytest

from glyph.improve import sourcecontrol as sc


def _git(root, *args):
    subprocess.run(["git", "-c", "user.email=a@b", "-c", "user.name=a", *args], cwd=root,
                   check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    (root / "app.py").write_text("a = 1\nb = 2\n")
    (root / "old.txt").write_text("gone soon\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "one")
    (root / "app.py").write_text("a = 1\nb = 3\n")          # modified
    (root / "old.txt").unlink()                             # deleted
    (root / "new.md").write_text("# hello\nworld\n")        # untracked
    (root / "logo.png").write_bytes(b"\x89PNG\0\0binary")   # untracked, binary
    return root


async def _run(argv, cwd):
    from glyph.server import _run_command
    return await _run_command(argv, cwd)


async def test_a_modified_file_shows_its_diff_against_head(repo):
    d = await sc.file_diff(str(repo), "app.py", run_command=_run)
    assert d["ok"] and not d["binary"]
    assert "-b = 2" in d["diff"] and "+b = 3" in d["diff"]


async def test_a_new_file_is_shown_whole_as_added(repo):
    d = await sc.file_diff(str(repo), "new.md", run_command=_run)
    assert d["ok"] and "+# hello" in d["diff"] and "+world" in d["diff"]


async def test_a_deleted_file_shows_what_went(repo):
    d = await sc.file_diff(str(repo), "old.txt", run_command=_run)
    assert d["ok"] and "-gone soon" in d["diff"]


async def test_a_binary_file_says_so_instead_of_bytes(repo):
    d = await sc.file_diff(str(repo), "logo.png", run_command=_run)
    assert d["ok"] and d["binary"] is True and d["diff"] == ""


async def test_only_a_file_waiting_to_be_committed_is_answered(repo):
    (repo / ".env").write_text("SECRET=1\n")
    _git(repo, "add", ".env")
    _git(repo, "commit", "-qm", "env")                       # committed: nothing waiting
    for path in (".env", "../outside.txt", "/etc/hosts"):
        d = await sc.file_diff(str(repo), path, run_command=_run)
        assert d["ok"] is False, path


async def test_a_suggestion_is_written_from_the_picked_files_changes(repo):
    seen = {}

    class _LLM:
        async def complete(self, messages, tools, **kw):
            seen["prompt"] = messages[-1]["content"]
            return SimpleNamespace(content="<think>hm</think>```\nfix(app): set b to 3\n\nb was 2.\n```")
    res = await sc.suggest_commit_message(str(repo), ["app.py", "new.md"], _LLM(), run_command=_run)
    assert res == {"ok": True, "message": "fix(app): set b to 3\n\nb was 2."}
    assert "+b = 3" in seen["prompt"] and "+# hello" in seen["prompt"]
    assert "old.txt" not in seen["prompt"]                   # only what was picked


async def test_the_endpoints_refuse_a_folder_that_is_not_the_projects(tmp_path):
    from tests.backend.test_source_control_api import _setup
    server, _db, _roots = await _setup(tmp_path)
    res = await server.source_control_diff("p1", root=str(tmp_path / "elsewhere"), path="a")
    assert res["ok"] is False and "this project" in res["error"]
    res = await server.source_control_suggest("p1", server.SuggestCommitBody(root=str(tmp_path / "x"), paths=["a"]))
    assert res["ok"] is False
