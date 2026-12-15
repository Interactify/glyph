"""`FilesTool.refuse_write` is the ONE place a write into the project is judged. The files tool's
own writes and the image tool's go through it, so the two cannot drift apart."""
from pathlib import Path

import pytest

from glyph.builtin.tools import FilesArgs, FilesTool


def _tool(tmp_path, asked=None) -> FilesTool:
    t = FilesTool()
    (tmp_path / "proj").mkdir(exist_ok=True)
    t.base_dir = str(tmp_path / "proj")
    if asked is not None:
        async def approver(path, action):
            asked.append((path, action))
            return False
        t.approver = approver
    return t


async def test_a_path_in_the_project_may_be_written(tmp_path):
    t = _tool(tmp_path)
    assert await t.refuse_write(t._resolve("assets/moss.png")) is None


async def test_the_task_tree_is_refused(tmp_path):
    t = _tool(tmp_path)
    msg = await t.refuse_write(t._resolve(".glyph/blueprints/s1/manifest.json"))
    assert msg and "task tree" in msg


async def test_outside_the_project_asks_the_approver_with_the_action(tmp_path):
    asked: list = []
    t = _tool(tmp_path, asked)
    outside = tmp_path / "elsewhere" / "x.png"
    msg = await t.refuse_write(outside, "write")
    assert msg and "outside the project directory" in msg
    assert asked == [(str(outside), "write")]


async def test_read_only_refuses_every_write(tmp_path):
    t = _tool(tmp_path)
    t.read_only = True
    assert "read-only" in await t.refuse_write(t._resolve("a.txt"))


async def test_glyphs_own_code_is_refused(tmp_path):
    import glyph
    t = _tool(tmp_path)
    assert "Glyph's own source code" in await t.refuse_write(Path(glyph.__file__).parent / "server.py")


@pytest.mark.parametrize("case", ["read_only", "task_tree", "outside"])
async def test_run_refuses_a_write_with_exactly_what_refuse_write_says(tmp_path, case):
    t = _tool(tmp_path, [])
    path = "a.txt"
    if case == "read_only":
        t.read_only = True
    elif case == "task_tree":
        path = ".glyph/blueprints/s1/node.json"
    else:
        path = str(tmp_path / "elsewhere" / "a.txt")
    expected = await t.refuse_write(t._resolve(path), "write")
    assert expected is not None
    assert await t.run(FilesArgs(action="write", path=path, content="x")) == {"ok": False, "error": expected}


async def test_reading_outside_the_project_is_still_judged_as_a_read(tmp_path):
    asked: list = []
    t = _tool(tmp_path, asked)
    outside = tmp_path / "elsewhere.txt"
    outside.write_text("hi")
    got = await t.run(FilesArgs(action="read", path=str(outside)))
    assert got["ok"] is False
    assert asked == [(str(outside), "read")]
