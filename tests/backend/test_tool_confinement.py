"""Two pre-existing escapes, unrelated to component boundaries: the python tool ran with no cwd,
and the vision tool never used its base_dir for confinement."""
import os
import pytest

from glyph.builtin.tools import PythonArgs, PythonTool, VisionArgs, VisionTool


@pytest.mark.asyncio
async def test_python_runs_in_the_project_not_in_glyphs_own_directory(tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    t = PythonTool()
    t.cwd = str(proj)
    res = await t.run(PythonArgs(code="import os; print(os.getcwd())", timeout_sec=20))
    assert res["ok"] and os.path.realpath(res["stdout"].strip()) == os.path.realpath(str(proj))


@pytest.mark.asyncio
async def test_python_relative_write_lands_in_the_project(tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    t = PythonTool()
    t.cwd = str(proj)
    res = await t.run(PythonArgs(code="open('notes.txt','w').write('hi')", timeout_sec=20))
    assert res["ok"] and (proj / "notes.txt").read_text() == "hi"


@pytest.mark.asyncio
async def test_python_without_a_cwd_still_works(tmp_path):
    t = PythonTool()                       # cwd None → process default, as before
    res = await t.run(PythonArgs(code="print(1 + 1)", timeout_sec=20))
    assert res["ok"] and res["stdout"].strip() == "2"


def _img(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)


@pytest.mark.asyncio
async def test_vision_reads_an_image_inside_the_project(tmp_path):
    proj = tmp_path / "proj"
    _img(proj / "shot.png")
    t = VisionTool()
    t.base_dir = str(proj)
    res = await t.run(VisionArgs(path="shot.png"))
    assert res["ok"] and res["screenshot_b64"]


@pytest.mark.asyncio
async def test_vision_asks_before_reading_an_image_outside_the_project(tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    outside = tmp_path / "private" / "secret.png"
    _img(outside)
    t = VisionTool()
    t.base_dir = str(proj)

    res = await t.run(VisionArgs(path=str(outside)))
    assert res["ok"] is False and "was not approved" in res["error"]   # no approver → refuse

    async def deny(_p, _a):
        return False
    t.approver = deny
    assert (await t.run(VisionArgs(path=str(outside))))["ok"] is False

    async def allow(_p, _a):
        return True
    t.approver = allow
    assert (await t.run(VisionArgs(path=str(outside))))["ok"] is True


@pytest.mark.asyncio
async def test_vision_without_a_base_dir_is_unchanged(tmp_path):
    _img(tmp_path / "anywhere.png")
    t = VisionTool()
    assert (await t.run(VisionArgs(path=str(tmp_path / "anywhere.png"))))["ok"] is True
