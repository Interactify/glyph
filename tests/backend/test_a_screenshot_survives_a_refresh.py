"""A screenshot is written when it is taken, not when the task ends.

A task can run for two hours — one real one ran 112 minutes — and its events are written at its
boundary. So a screenshot taken in the middle exists only in the browser: refresh and it is gone,
and the gallery says 22 when there are 25. Not lost (it arrives when the task flushes), but a
person watching a run sees evidence vanish, and evidence taken mid-task is exactly what you want
when something is going wrong.

The flush goes AFTER the tool result, never between the screenshot and its result: `_persist`
carries `pending_shot` as a local, so a flush that split the pair would drop the image entirely.
"""
from glyph.agent import events as ev
from glyph.agent.engine import Engine, should_flush_now
from glyph.persistence.db import Database
import glyph.persistence.screenshots as shots


def _eng(db):
    e = Engine.__new__(Engine)
    e.db = db
    return e


async def _session(tmp_path, monkeypatch):
    monkeypatch.setattr(shots, "_ROOT", tmp_path / "shots")
    d = await Database.connect(":memory:")
    await d.create_project("p1", "P")
    await d.create_session("s1", "p1", "T")
    return d


def test_a_step_that_took_a_screenshot_is_written_at_once():
    assert should_flush_now("tool_call_result", shot_seen=True) is True


def test_an_ordinary_step_still_waits_for_the_task_boundary():
    """Flushing every step is a different decision, with its own cost over a six-day run."""
    assert should_flush_now("tool_call_result", shot_seen=False) is False
    assert should_flush_now("assistant_token", shot_seen=True) is False


def test_the_screenshot_event_itself_is_never_the_moment_to_flush():
    """`_persist` holds `pending_shot` as a local and attaches it to the NEXT tool result. A flush
    between the two would end one call with the image held and start the next without it."""
    assert should_flush_now("screenshot", shot_seen=True) is False


async def test_splitting_the_pair_really_does_lose_the_image(tmp_path, monkeypatch):
    """The reason for the rule above, proved rather than asserted."""
    d = await _session(tmp_path, monkeypatch)
    e = _eng(d)
    await e._persist("s1", [ev.Screenshot(b64="aGk=", caption="forsiden")])
    await e._persist("s1", [ev.ToolCallResult(id="t1", tool="browser", ok=True, summary="",
                                              result={})])
    assert (await d.get_tool_events("s1"))[0]["has_screenshot"] == 0, (
        "split across two flushes, the image is dropped — hence flushing after the result")


async def test_kept_together_the_image_is_stored(tmp_path, monkeypatch):
    d = await _session(tmp_path, monkeypatch)
    await _eng(d)._persist("s1", [
        ev.Screenshot(b64="aGk=", caption="forsiden"),
        ev.ToolCallResult(id="t1", tool="browser", ok=True, summary="", result={}),
    ])
    row = (await d.get_tool_events("s1"))[0]
    assert row["has_screenshot"] == 1
    assert (tmp_path / "shots" / "s1" / "t1.png").exists()


def test_the_run_actually_asks_for_the_flush():
    """Three features this week were built and never wired. This is the wire."""
    import inspect
    import re
    src = re.sub(r"\s+", " ", inspect.getsource(Engine._run))
    i = src.find("should_flush_now(")
    assert i > 0, "emit must consult it"
    assert "create_task(flush_persist())" in src[i:i + 300], \
        "and the answer must actually start a flush"
    # And the flush must serialise: it is scheduled, not awaited, so two can overlap — and
    # _persist reads next_seq from the database, which two interleaved calls would share.
    assert "async with _flush_lock" in src, "concurrent flushes would hand out the same position"
