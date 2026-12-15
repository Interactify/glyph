"""Reading a slice instead of the whole file, and seeing an edit's result without re-reading.

Why this exists: one real session burned ~220k tokens through a 38.4k window on 76 full-file reads
of only 21 distinct files — a read → edit → re-read churn, because `read` could only return the
WHOLE file and `edit` returned nothing but "ok", so the only way to see a change was to read it all
back. Both halves are fixed here."""
import pytest

from glyph.builtin.tools import FilesTool, FilesArgs

LINES = [f"line {i}" for i in range(1, 101)]


@pytest.fixture
def tool_and_file(tmp_path):
    f = tmp_path / "big.js"
    f.write_text("\n".join(LINES), encoding="utf-8")
    t = FilesTool()
    t.base_dir = str(tmp_path)
    return t, f


async def test_a_ranged_read_returns_only_those_lines(tool_and_file):
    tool, f = tool_and_file
    res = await tool.run(FilesArgs(action="read", path=str(f), start_line=10, end_line=12))
    assert res["ok"]
    assert res["content"] == "line 10\nline 11\nline 12"
    assert res["start_line"] == 10 and res["end_line"] == 12
    assert res["total_lines"] == 100


async def test_a_read_with_no_range_is_unchanged(tool_and_file):
    tool, f = tool_and_file
    res = await tool.run(FilesArgs(action="read", path=str(f)))
    assert res["ok"]
    assert res["content"] == "\n".join(LINES)


async def test_start_line_alone_reads_to_the_end(tool_and_file):
    tool, f = tool_and_file
    res = await tool.run(FilesArgs(action="read", path=str(f), start_line=98))
    assert res["content"] == "line 98\nline 99\nline 100"


async def test_a_range_past_the_end_says_so_instead_of_crashing(tool_and_file):
    tool, f = tool_and_file
    res = await tool.run(FilesArgs(action="read", path=str(f), start_line=500))
    assert res["ok"] is False
    assert "100" in res["error"]


async def test_a_big_whole_file_read_is_told_it_could_have_asked_for_a_range(tmp_path):
    """The nudge is the point: a capability the model is never told about does not get used.
    Sized like the reads that caused the problem — the session's average was 11,703 chars."""
    tool = FilesTool(); tool.base_dir = str(tmp_path)
    big = tmp_path / "lighting.js"
    big.write_text("\n".join(f"const light{i} = makeLight({i});" for i in range(400)), encoding="utf-8")
    res = await tool.run(FilesArgs(action="read", path=str(big)))
    assert "start_line" in (res.get("hint") or "")


async def test_a_small_whole_file_read_carries_no_nudge(tmp_path):
    tool = FilesTool(); tool.base_dir = str(tmp_path)
    small = tmp_path / "s.js"; small.write_text("a\nb\n", encoding="utf-8")
    res = await tool.run(FilesArgs(action="read", path=str(small)))
    assert not res.get("hint")


async def test_edit_shows_the_changed_lines_so_no_re_read_is_needed(tool_and_file):
    tool, f = tool_and_file
    res = await tool.run(FilesArgs(action="edit", path=str(f), find="line 50", replace="line FIFTY"))
    assert res["ok"] and res["action_done"] == "edit"
    ctx = res["changed"]
    assert "line FIFTY" in ctx
    assert "line 48" in ctx and "line 52" in ctx      # a few lines either side
    assert "line 40" not in ctx                        # but not the whole file
    assert res["changed_line"] == 50


async def test_a_failed_edit_still_reports_the_old_way(tool_and_file):
    tool, f = tool_and_file
    res = await tool.run(FilesArgs(action="edit", path=str(f), find="nope", replace="x"))
    assert res["ok"] is False and "find-text" in res["error"]
