"""code_search was called 31 times in a six-day run and returned a match zero times.

Two failure shapes, both from the live database:
  {"ok": false, "error": "grep: res://camera: No such file or directory"}
  {"ok": false, "error": "grep: parentheses not balanced"}
and twelve more calls that returned ok:true with no matches — about a codebase where the code was
right there. That third shape is the worst of the three: a hard error at least tells the model
something is wrong, while "no matches" is a confident, false answer about the project.

The roots come from the component manifest, and this project's manifest holds Godot resource paths
(`res://camera`). They reach ripgrep as filesystem roots, where they do not exist."""
import pytest

from glyph.builtin.tools import CodeSearchTool, CodeSearchArgs


def _tool(tmp_path, *, scope=None):
    (tmp_path / "camera").mkdir()
    (tmp_path / "camera" / "camera_rig.gd").write_text("extends Node3D\nconst OCCLUDER_LAYER := 2\n")
    t = CodeSearchTool()
    t.cwd = str(tmp_path)
    t.component_scope = scope
    return t


def _scope(paths):
    from types import SimpleNamespace
    return {"ids": ["cam"], "components": [SimpleNamespace(id="cam", paths=paths)]}


async def test_a_godot_resource_path_still_finds_the_file(tmp_path):
    """`res://camera` and `camera` are the same directory. The manifest writes the first; the
    filesystem only knows the second."""
    t = _tool(tmp_path, scope=_scope(["res://camera"]))
    out = await t.run(CodeSearchArgs(pattern="OCCLUDER_LAYER"))
    assert out["ok"] is True, out
    assert out.get("matches"), "the file is right there"


async def test_a_root_that_does_not_exist_is_dropped_not_searched(tmp_path):
    """One dead root must not take the whole search down with it."""
    t = _tool(tmp_path, scope=_scope(["res://camera", "res://does-not-exist"]))
    out = await t.run(CodeSearchArgs(pattern="OCCLUDER_LAYER"))
    assert out["ok"] is True and out.get("matches")


async def test_when_every_root_is_dead_it_says_so_instead_of_no_matches(tmp_path):
    """The defect that matters most. Zero matches from a search that never ran is a false answer
    about the codebase, and the model believed it twelve times."""
    t = _tool(tmp_path, scope=_scope(["res://nowhere", "res://also-nowhere"]))
    out = await t.run(CodeSearchArgs(pattern="anything"))
    assert out["ok"] is False
    assert "nowhere" in out["error"], "and it has to name what it could not find"


async def test_a_pattern_grep_cannot_compile_says_the_pattern_was_wrong(tmp_path):
    """`grep: parentheses not balanced` tells the model nothing it can act on — it reads like the
    project is broken rather than the regex."""
    t = _tool(tmp_path)
    out = await t.run(CodeSearchArgs(pattern="far = 500|Vector2\\(34|Vector3\\(24"))
    if out["ok"] is False:
        assert "pattern" in out["error"].lower(), out["error"]


async def test_an_ordinary_search_is_unchanged(tmp_path):
    t = _tool(tmp_path)
    out = await t.run(CodeSearchArgs(pattern="Node3D"))
    assert out["ok"] is True and out.get("matches")
