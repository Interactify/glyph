import json

from glyph.builtin.tools import RecallTool, RecallArgs


async def test_recall_returns_the_stored_output():
    t = RecallTool()
    t.store = {"abc": {"summary": "read foo.py", "result": {"ok": True, "content": "FULL"}}}
    out = await t.run(RecallArgs(id="abc"))
    assert out["ok"] is True and out["id"] == "abc"
    assert "FULL" in out["content"]
    assert "next_offset" not in out            # it all fitted in one chunk


async def test_recall_missing_id_is_error():
    out = await RecallTool().run(RecallArgs(id="nope"))
    assert out["ok"] is False and "nope" in out["error"]


class _FakeDB:
    def __init__(self, row):
        self._row = row

    async def get_tool_event(self, id):
        return self._row if self._row and self._row["id"] == id else None


async def test_recall_cross_run_fallback_when_session_matches():
    t = RecallTool()
    t.db = _FakeDB({"id": "x1", "session_id": "s1",
                    "result_json": json.dumps({"ok": True, "content": "OLD"})})
    t.session_id = "s1"
    out = await t.run(RecallArgs(id="x1"))
    assert out["ok"] is True and "OLD" in out["content"]


async def test_recall_cross_run_rejects_other_session():
    t = RecallTool()
    t.db = _FakeDB({"id": "x1", "session_id": "OTHER",
                    "result_json": json.dumps({"ok": True})})
    t.session_id = "s1"
    out = await t.run(RecallArgs(id="x1"))
    assert out["ok"] is False  # can't recall another session's result by guessing the id


# --- pagination: recall must not undo the trim that saved the run ---------------------------------
# A trimmed 38k-character read told the model to recall it; recall returned the WHOLE thing, so the
# context then held both the trimmed copy AND the full one. Observed in a real overflow.

def test_a_chunk_is_about_what_claude_codes_read_returns():
    """6,000 characters a call made a 200k result 33 recalls long. ~6k tokens a call is near what
    Claude Code's Read hands back, and still far from undoing a trim."""
    assert RecallTool.CHUNK == 24_000


async def test_a_large_result_comes_back_in_chunks():
    t = RecallTool()
    big = RecallTool.CHUNK * 3 + 500
    t.store = {"big": {"summary": "read world.ts", "result": "A" * big}}
    out = await t.run(RecallArgs(id="big"))
    assert len(out["content"]) == RecallTool.CHUNK      # bounded, not the whole result
    assert out["total_chars"] == big
    assert out["next_offset"] == RecallTool.CHUNK
    assert "for more" in out["note"]


async def test_the_offset_reads_on_from_where_it_stopped():
    t = RecallTool()
    payload = "HEAD" + "." * 20_000 + "TAIL"
    t.store = {"big": {"summary": "s", "result": payload}}
    first = await t.run(RecallArgs(id="big"))
    assert first["content"].startswith("HEAD")
    last = await t.run(RecallArgs(id="big", offset=len(payload) - 10))
    assert last["content"].endswith("TAIL")          # the offset really reaches the end
    assert "next_offset" not in last


async def test_the_last_chunk_reports_no_more():
    t = RecallTool()
    t.store = {"small": {"summary": "s", "result": "x" * 100}}
    out = await t.run(RecallArgs(id="small"))
    assert out["content"] == "x" * 100 and "next_offset" not in out


async def test_an_offset_past_the_end_is_empty_not_an_error():
    t = RecallTool()
    t.store = {"s": {"summary": "s", "result": "hello"}}
    out = await t.run(RecallArgs(id="s", offset=9999))
    assert out["ok"] is True and out["content"] == ""
