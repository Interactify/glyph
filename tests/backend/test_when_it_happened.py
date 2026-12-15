"""Every row says when it happened, not when the run was saved.

tool_events.started_at and messages.created_at are SQL `DEFAULT datetime('now')`, and `_persist`
writes a whole run's events in ONE loop after the run ends — so every step of a run carried the
persist instant. Measured on a real database: 7,063 actions across 63 distinct times, 655 of them
in the same second. Opening a sub-agent showed the same clock on every line, which is the one
question a thread is for: when did this happen, and where were the gaps.

The time is taken where it is known — as each event is emitted — and carried to the row.
"""
import time

from glyph.agent import events as ev
from glyph.agent.engine import Engine, stamp_time
from glyph.persistence.db import Database


def _eng(db):
    e = Engine.__new__(Engine)
    e.db = db
    return e


async def _session():
    d = await Database.connect(":memory:")
    await d.create_project("p1", "P")
    await d.create_session("s1", "p1", "T")
    return d


def test_the_stamp_is_the_shape_the_database_and_the_ui_read():
    s = stamp_time(1789_000_000.0)
    assert len(s) == 19 and s[4] == "-" and s[10] == " " and s[13] == ":", s
    # dbTimeMs parses it as UTC: "YYYY-MM-DDTHH:MM:SSZ"
    assert time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(1789_000_000.0)) == s


async def test_two_steps_seconds_apart_are_recorded_seconds_apart():
    d = await _session()
    t0 = 1789_000_000.0
    await _eng(d)._persist("s1", [
        ev.ToolCallStart(id="t1", tool="shell", args_raw="{}", at=t0),
        ev.ToolCallResult(id="t1", tool="shell", ok=True, summary="", result={}, at=t0 + 2),
        ev.ToolCallStart(id="t2", tool="files", args_raw="{}", at=t0 + 95),
        ev.ToolCallResult(id="t2", tool="files", ok=True, summary="", result={}, at=t0 + 96),
    ])
    rows = {r["id"]: r["started_at"] for r in await d.get_tool_events("s1")}
    assert rows["t1"] == stamp_time(t0 + 2)
    assert rows["t2"] == stamp_time(t0 + 96)
    assert rows["t1"] != rows["t2"], "a run written in one loop must not flatten its own clock"


async def test_a_thought_is_dated_when_it_was_thought():
    d = await _session()
    t0 = 1789_000_000.0
    await _eng(d)._persist("s1", [
        ev.AssistantToken(delta="jeg kigger på filen"),
        ev.ToolCallStart(id="t1", tool="read_file", args_raw="{}", at=t0 + 30),
        ev.ToolCallResult(id="t1", tool="read_file", ok=True, summary="", result={}, at=t0 + 31),
    ])
    row = next(r for r in await d.get_messages("s1") if r["role"] == "thought")
    assert row["created_at"] == stamp_time(t0 + 30)


async def test_what_it_said_and_what_it_noticed_are_dated_too():
    d = await _session()
    t0 = 1789_000_000.0
    await _eng(d)._persist("s1", [
        ev.Notice(message="⚠ Konteksten er ved at være fuld", at=t0 + 10),
        ev.AssistantMessageComplete(content="Færdig.", at=t0 + 400),
    ])
    rows = {r["role"]: r["created_at"] for r in await d.get_messages("s1")}
    assert rows["note"] == stamp_time(t0 + 10)
    assert rows["assistant"] == stamp_time(t0 + 400)


async def test_an_event_with_no_time_still_lands_somewhere_sensible():
    """Events reach _persist from paths that never stamped one; the database default stands."""
    d = await _session()
    await _eng(d)._persist("s1", [ev.Notice(message="uden tid")])
    row = (await d.get_messages("s1"))[0]
    assert row["created_at"], "a row with no stamp must still carry the default, not NULL"


async def test_the_emit_wrapper_stamps_every_event_that_gets_persisted():
    """The stamp has to be taken where the time is KNOWN — as the event is emitted — or this is
    just the persist instant with extra steps."""
    import inspect
    import re
    src = re.sub(r"\s+", " ", inspect.getsource(Engine._run))
    i = src.index("def emit(event)")
    window = src[i:i + 700]
    # emit takes the TIME (a float, where it is known); _persist formats it when it writes the row.
    assert 'object.__setattr__(event, "at", time.time())' in window, \
        "emit must stamp the event with the time it happened"
    assert 'hasattr(event, "at")' in window, "and only the events that can carry one"


async def test_a_step_is_dated_when_it_STARTED_not_when_it_returned():
    """The result event carries the moment it came back. A command that ran for three minutes then
    shows a clock three minutes after it began — and `started_at` is the column the row renders."""
    d = await _session()
    t0 = 1789_000_000.0
    await _eng(d)._persist("s1", [
        ev.ToolCallStart(id="t1", tool="shell", args_raw="{}", at=t0),
        ev.ToolCallResult(id="t1", tool="shell", ok=True, summary="", result={},
                          ms=185_000, at=t0 + 185),
    ])
    row = (await d.get_tool_events("s1"))[0]
    assert row["started_at"] == stamp_time(t0)
    assert row["finished_at"] == stamp_time(t0 + 185)


async def test_a_step_with_no_duration_is_dated_where_it_landed():
    d = await _session()
    t0 = 1789_000_000.0
    await _eng(d)._persist("s1", [
        ev.ToolCallStart(id="t1", tool="files", args_raw="{}", at=t0),
        ev.ToolCallResult(id="t1", tool="files", ok=True, summary="", result={}, at=t0 + 1),
    ])
    row = (await d.get_tool_events("s1"))[0]
    assert row["started_at"] == stamp_time(t0 + 1)
