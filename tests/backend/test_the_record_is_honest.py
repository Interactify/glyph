"""Three things the record must actually say, which it did not.

A duration nobody measured, a "Recently" block that is really "alphabetically last", and a response
shape two existing readers were never checked against. Each passed every suite while being wrong.
"""
from glyph.persistence.db import Database


async def _session():
    d = await Database.connect(":memory:")
    await d.create_project("p1", "P")
    await d.create_session("s1", "p1", "T")
    return d


async def test_the_duration_is_milliseconds_and_the_suite_would_notice_if_it_were_not():
    # The existing test starts and finishes a delegation in the same second, so it asserts on 0.
    # Losing the *86400000 (days) or using *86400 (seconds) would not have failed anything, and a
    # reopened session would read "2h 15m" as "0s".
    d = await _session()
    await d.conn.execute(
        "INSERT INTO delegation (id, session_id, task, title, status, seq, created_at, finished_at) "
        "VALUES ('d1','s1','t','T','done',1,'2026-09-12 10:00:00','2026-09-12 10:01:34')")
    await d.conn.commit()

    row = next(i for i in await d.get_timeline("s1") if i["kind"] == "delegation")
    assert row["ms"] == 94_000, f"94 seconds must be 94000 ms, got {row['ms']}"


async def test_a_two_hour_verification_does_not_read_as_seconds():
    d = await _session()
    await d.conn.execute(
        "INSERT INTO delegation (id, session_id, task, title, status, seq, created_at, finished_at) "
        "VALUES ('d1','s1','t','Verification','done',1,'2026-09-12 08:00:00','2026-09-12 10:15:30')")
    await d.conn.commit()
    row = next(i for i in await d.get_timeline("s1") if i["kind"] == "delegation")
    assert row["ms"] == 8_130_000


async def test_every_row_of_a_subagents_thread_says_what_kind_it_is():
    # Two existing readers (DelegationTreePane, BlueprintPanel) assumed every row was a tool event.
    # `kind` is the contract that lets them tell the difference; without it one of them printed a
    # bare wrench with no text for every report the sub-agent wrote.
    d = await _session()
    await d.add_delegation("d1", "s1", None, "Opgave", seq=1)
    await d.add_tool_event("t1", "s1", "shell", "{}", "{}", True, delegation_id="d1", seq=2)
    await d.add_message("m1", "s1", "assistant", "rapport", seq=3, delegation_id="d1")

    thread = await d.get_delegation_thread("d1")
    assert [r["kind"] for r in thread] == ["tool", "message"]
    assert all("kind" in r for r in thread)


async def test_a_subagents_reasoning_is_still_readable():
    # messages.reasoning is written for sub-agent turns. The timeline no longer returns those rows,
    # so if the thread does not carry the column, the chain-of-thought is dead data.
    d = await _session()
    await d.add_delegation("d1", "s1", None, "Opgave", seq=1)
    await d.add_message("m1", "s1", "assistant", "rapport", seq=2, delegation_id="d1",
                        reasoning="først tjekkede jeg filen")

    row = next(r for r in await d.get_delegation_thread("d1") if r["kind"] == "message")
    assert row["reasoning"] == "først tjekkede jeg filen"
