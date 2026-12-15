"""`read` and `edit` are what the model called; `files` is what it meant.

On the latest plan run a sub-agent called `read` (with path, start_line, end_line) and, later,
`edit` (with path, find, replace). Both came back "unknown tool: read" — a turn each, with nothing in
the reply to act on. The arguments were exactly `files`' arguments.
"""
import json

from glyph.agent.llm import ToolCall
from glyph.agent.loop import _dispatch
from glyph.builtin.tools import FilesTool
from glyph.tools.base import ToolRegistry


def _registry(base):
    t = FilesTool()
    t.base_dir = str(base)
    return ToolRegistry([t])


async def test_read_with_a_line_window_is_a_files_read(tmp_path):
    (tmp_path / "menu.js").write_text("\n".join(f"line {i}" for i in range(1, 30)))
    res = await _dispatch(_registry(tmp_path), ToolCall(id="1", name="read", arguments=json.dumps(
        {"path": "menu.js", "start_line": "20", "end_line": "22"})))
    assert res["ok"] is True
    assert res["content"] == "line 20\nline 21\nline 22"


async def test_edit_is_a_files_edit(tmp_path):
    (tmp_path / "verify.mjs").write_text("check(a);\n")
    res = await _dispatch(_registry(tmp_path), ToolCall(id="2", name="edit", arguments=json.dumps(
        {"path": "verify.mjs", "find": "check(a)", "replace": "check(b)"})))
    assert res["ok"] is True
    assert (tmp_path / "verify.mjs").read_text() == "check(b);\n"


async def test_without_a_files_tool_it_is_still_unknown(tmp_path):
    res = await _dispatch(ToolRegistry([]), ToolCall(id="3", name="read", arguments="{}"))
    assert res["ok"] is False and "unknown tool: read" in res["error"]


async def test_a_near_miss_names_the_tool_it_meant(tmp_path):
    res = await _dispatch(_registry(tmp_path), ToolCall(id="4", name="file", arguments="{}"))
    assert res["ok"] is False and "`files`" in res["error"]


async def test_a_name_with_no_near_miss_says_only_that_it_is_unknown(tmp_path):
    res = await _dispatch(_registry(tmp_path), ToolCall(id="5", name="teleport", arguments="{}"))
    assert res["error"] == "unknown tool: teleport."
