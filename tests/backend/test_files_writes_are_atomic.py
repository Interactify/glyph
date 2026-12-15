"""`files` write/append/edit replace a file whole or not at all.

They opened the file for writing (which empties it) and then wrote; a write that raised left the
file empty — the same shape that lost REMEDIATION_PLAN.md on 24/10 through a shell Python edit.
A lone surrogate is how a model's text fails to encode: `"\\ud83d"` in its JSON arguments."""
from __future__ import annotations

import os

from glyph.builtin.tools import FilesArgs, FilesTool

BAD = "status: \ud83d"      # a lone surrogate: UTF-8 cannot encode it


async def test_an_edit_that_cannot_be_written_leaves_the_file_as_it_was(tmp_path):
    p = tmp_path / "plan.md"
    p.write_text("| 6.1 | open | ⬜ |\n", encoding="utf-8")
    out = await FilesTool().run(FilesArgs(action="edit", path=str(p), find="open", replace=BAD))
    assert out["ok"] is False
    assert p.read_text(encoding="utf-8") == "| 6.1 | open | ⬜ |\n"


async def test_a_write_that_cannot_be_written_leaves_the_file_as_it_was(tmp_path):
    p = tmp_path / "plan.md"
    p.write_text("keep me", encoding="utf-8")
    out = await FilesTool().run(FilesArgs(action="write", path=str(p), content=BAD))
    assert out["ok"] is False
    assert p.read_text(encoding="utf-8") == "keep me"


async def test_an_append_that_cannot_be_written_leaves_the_file_as_it_was(tmp_path):
    p = tmp_path / "log.md"
    p.write_text("line 1\n", encoding="utf-8")
    out = await FilesTool().run(FilesArgs(action="append", path=str(p), content=BAD))
    assert out["ok"] is False
    assert p.read_text(encoding="utf-8") == "line 1\n"


async def test_no_temporary_file_is_left_behind(tmp_path):
    d = tmp_path / "project"
    d.mkdir()
    p = d / "plan.md"
    p.write_text("a", encoding="utf-8")
    await FilesTool().run(FilesArgs(action="write", path=str(p), content=BAD))
    await FilesTool().run(FilesArgs(action="write", path=str(p), content="b"))
    assert sorted(os.listdir(d)) == ["plan.md"]


async def test_append_still_appends_and_edit_still_edits(tmp_path):
    p = tmp_path / "log.md"
    p.write_text("line 1\n", encoding="utf-8")
    assert (await FilesTool().run(FilesArgs(action="append", path=str(p), content="line 2\n")))["ok"]
    assert (await FilesTool().run(FilesArgs(action="edit", path=str(p), find="1", replace="one")))["ok"]
    assert p.read_text(encoding="utf-8") == "line one\nline 2\n"


async def test_a_write_keeps_the_files_permissions(tmp_path):
    p = tmp_path / "run.sh"
    p.write_text("echo a\n", encoding="utf-8")
    os.chmod(p, 0o755)
    await FilesTool().run(FilesArgs(action="edit", path=str(p), find="a", replace="b"))
    assert os.stat(p).st_mode & 0o777 == 0o755


async def test_a_write_through_a_symlink_changes_the_target_and_keeps_the_link(tmp_path):
    target = tmp_path / "real.md"
    target.write_text("old", encoding="utf-8")
    link = tmp_path / "link.md"
    link.symlink_to(target)
    out = await FilesTool().run(FilesArgs(action="write", path=str(link), content="new"))
    assert out["ok"] is True
    assert link.is_symlink() and target.read_text(encoding="utf-8") == "new"


async def test_a_new_file_gets_the_usual_permissions_not_a_temporary_files(tmp_path):
    p = tmp_path / "new.html"
    old = os.umask(0o022)
    try:
        await FilesTool().run(FilesArgs(action="write", path=str(p), content="<p>hi</p>"))
    finally:
        os.umask(old)
    assert os.stat(p).st_mode & 0o777 == 0o644


async def test_a_file_that_may_not_be_written_is_still_refused(tmp_path):
    p = tmp_path / "locked.md"
    p.write_text("keep", encoding="utf-8")
    os.chmod(p, 0o444)
    try:
        out = await FilesTool().run(FilesArgs(action="write", path=str(p), content="new"))
    finally:
        os.chmod(p, 0o644)
    assert out["ok"] is False and p.read_text(encoding="utf-8") == "keep"
