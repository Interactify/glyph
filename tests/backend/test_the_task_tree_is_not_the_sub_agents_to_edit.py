"""A sub-agent does not edit the plan it is working inside.

On the latest run, a sub-agent finished its work and then spent six turns marking itself done:
`files edit` on the manifest twice (the text had moved), then a python heredoc that rewrote the
node's status to `done` — before its checks had run. It knew the manifest was there because the
brief listed it: Glyph's own task-tree writes ride along in each task's commit, and that commit's
file list is what the next task is told the last one produced.
"""
import subprocess

import pytest

from glyph.agent.dev_env import commit_files
from glyph.builtin.tools import FilesArgs, FilesTool


async def test_writing_into_the_task_tree_is_refused(tmp_path):
    tree = tmp_path / ".glyph" / "blueprints" / "s1"
    tree.mkdir(parents=True)
    (tree / "manifest.json").write_text('{"nodes": [{"id": "a", "status": "in_progress"}]}')
    tool = FilesTool()
    tool.base_dir = str(tmp_path)
    for action, extra in (("edit", {"find": "in_progress", "replace": "done"}),
                          ("write", {"content": "{}"}), ("append", {"content": "x"})):
        res = await tool.run(FilesArgs(action=action, path=".glyph/blueprints/s1/manifest.json", **extra))
        assert res["ok"] is False and "task tree" in res["error"], action
    assert "in_progress" in (tree / "manifest.json").read_text(), "and the file is untouched"


async def test_reading_it_is_still_fine(tmp_path):
    tree = tmp_path / ".glyph" / "blueprints" / "s1"
    tree.mkdir(parents=True)
    (tree / "a.md").write_text("---\nid: a\n---\nbody")
    tool = FilesTool()
    tool.base_dir = str(tmp_path)
    res = await tool.run(FilesArgs(action="read", path=".glyph/blueprints/s1/a.md"))
    assert res["ok"] is True and "body" in res["content"]


async def test_the_rest_of_glyphs_folder_and_the_project_are_not_caught(tmp_path):
    tool = FilesTool()
    tool.base_dir = str(tmp_path)
    for path in ("src/blueprints/x.md", ".glyph/notes.md", "docs/.glyph-blueprints.md"):
        res = await tool.run(FilesArgs(action="write", path=path, content="ok"))
        assert res["ok"] is True, path


def _git(*a, cwd):
    subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True)


@pytest.mark.skipif(subprocess.run(["git", "--version"], capture_output=True).returncode != 0,
                    reason="git not available")
async def test_a_tasks_files_are_what_it_produced_not_glyphs_bookkeeping(tmp_path):
    _git("init", "-q", cwd=tmp_path)
    (tmp_path / "README.md").write_text("x")
    _git("add", "-A", cwd=tmp_path)
    _git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "base", cwd=tmp_path)
    before = subprocess.run(["git", "rev-parse", "HEAD"], cwd=tmp_path, capture_output=True,
                            text=True).stdout.strip()
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "menu.js").write_text("export {}")
    tree = tmp_path / ".glyph" / "blueprints" / "s1"
    tree.mkdir(parents=True)
    (tree / "manifest.json").write_text("{}")
    (tree / "sibling-task.md").write_text("---\nid: b\n---")
    _git("add", "-A", cwd=tmp_path)
    _git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "task", cwd=tmp_path)

    async def rc(cmd):
        p = subprocess.run(cmd, shell=True, cwd=tmp_path, capture_output=True, text=True)
        return p.returncode, p.stdout

    assert await commit_files(str(tmp_path), run_command=rc, since=before) == ["src/menu.js"]
