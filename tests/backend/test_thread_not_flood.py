"""The main thread carries one line per sub-agent, not the sub-agent's whole transcript.

Measured on the real database behind this change: one session held 7,004 tool events belonging to
sub-agents, against 2,569 from every main run in the file put together. Rehydrating that session
replayed all 7,004 into the conversation, in one undifferentiated stream with no visible owner.
The timeline now hands the UI the delegation itself — what it was asked to do, how it ended and how
long it took — and leaves its steps behind the drill-in that already exists.
"""
from glyph.persistence.db import Database


async def _session():
    d = await Database.connect(":memory:")
    await d.create_project("p1", "P")
    await d.create_session("s1", "p1", "T")
    return d


async def test_a_subagents_steps_do_not_land_in_the_main_thread():
    d = await _session()
    await d.add_delegation("d1", "s1", None, "Byg camera rig")
    await d.add_tool_event("t1", "s1", "shell", "{}", "{}", True, seq=1)
    await d.add_tool_event("t2", "s1", "write_file", "{}", "{}", True, delegation_id="d1", seq=2)

    tl = await d.get_timeline("s1")
    tools = [i["tool"] for i in tl if i["kind"] == "tool"]
    assert tools == ["shell"], "the sub-agent's own steps belong behind its thread, not in it"


async def test_the_subagent_itself_is_on_the_timeline():
    d = await _session()
    await d.add_delegation("d1", "s1", None, "Byg camera rig")
    await d.set_delegation_result("d1", "done", "Scene oprettet.")

    row = next(i for i in await d.get_timeline("s1") if i["kind"] == "delegation")
    assert row["task"] == "Byg camera rig"
    assert row["status"] == "done"
    assert row["result"] == "Scene oprettet."
    assert row["ms"] is not None, "how long it ran is half of what happened"


async def test_a_running_subagent_has_no_duration_yet_and_says_so():
    d = await _session()
    await d.add_delegation("d1", "s1", None, "Stadig i gang")

    row = next(i for i in await d.get_timeline("s1") if i["kind"] == "delegation")
    assert row["status"] == "running"
    assert row["ms"] is None, "an unfinished run must not be given an invented duration"


async def test_a_subagents_own_message_does_not_reappear_as_the_orchestrators():
    # sub_emit forwards a sub-agent's final message to the parent's emit, so it persists on the
    # PARENT session. Replayed unfiltered, the orchestrator appears to have said it.
    d = await _session()
    await d.add_delegation("d1", "s1", None, "Opgave")
    await d.add_message("m1", "s1", "assistant", "orkestratoren taler", seq=1)
    await d.add_message("m2", "s1", "assistant", "subagenten taler", seq=2, delegation_id="d1")

    said = [i["content"] for i in await d.get_timeline("s1") if i["kind"] == "message"]
    assert said == ["orkestratoren taler"]


async def test_the_subagent_row_sits_where_it_happened():
    d = await _session()
    await d.add_message("m1", "s1", "user", "gør det", seq=1)
    await d.add_delegation("d1", "s1", None, "Uddelegeret", seq=2)
    await d.add_message("m2", "s1", "assistant", "færdig", seq=3)

    assert [i["kind"] for i in await d.get_timeline("s1")] == ["message", "delegation", "message"]


async def test_two_subagents_in_a_row_do_not_share_a_position():
    # Nothing else is persisted between two back-to-back delegations, so the shared position
    # counter has to count them or they land in arbitrary order.
    d = await _session()
    a = await d.next_seq("s1")
    await d.add_delegation("d1", "s1", None, "først", seq=a)
    b = await d.next_seq("s1")
    await d.add_delegation("d2", "s1", None, "så", seq=b)

    assert b > a
    assert [i["task"] for i in await d.get_timeline("s1") if i["kind"] == "delegation"] == ["først", "så"]


async def test_a_subagent_from_before_this_change_still_lands_where_it_ran():
    # 773 delegations already exist with no seq — they predate the column. A row with no position
    # sorts below everything ever said in the session, so an old session would stack every
    # sub-agent at the bottom. Its first step knows where it was.
    d = await _session()
    await d.add_message("m1", "s1", "user", "gør det", seq=1)
    await d.add_delegation("old", "s1", None, "Gammel opgave")          # no seq
    await d.add_tool_event("t1", "s1", "shell", "{}", "{}", True, delegation_id="old", seq=2)
    await d.add_message("m2", "s1", "assistant", "færdig", seq=3)

    assert [i["kind"] for i in await d.get_timeline("s1")] == ["message", "delegation", "message"]


async def test_the_subagents_own_thread_holds_everything_it_said_and_did():
    # The main thread stops carrying a sub-agent's steps and its report — so its own thread has to
    # hold both, or "excluded from the LLM's history, still visible to the user" stops being true.
    d = await _session()
    await d.add_delegation("d1", "s1", None, "Opgave")
    await d.add_tool_event("t1", "s1", "write_file", "{}", "{}", True, delegation_id="d1", seq=1)
    await d.add_message("m1", "s1", "assistant", "SUB-AGENT REPORT", seq=2, delegation_id="d1")
    await d.add_tool_event("t2", "s1", "shell", "{}", "{}", True, seq=3)      # not its business

    thread = await d.get_delegation_thread("d1")
    assert [(i["kind"], i.get("tool") or i.get("content")) for i in thread] == [
        ("tool", "write_file"), ("message", "SUB-AGENT REPORT")]


async def test_the_full_report_is_there_even_when_the_capped_result_is_not():
    # delegation.result is capped before it is handed back to the orchestrator; the message row is
    # not. The drill-in reads the message, so the user sees what the sub-agent actually wrote.
    d = await _session()
    await d.add_delegation("d1", "s1", None, "Opgave")
    await d.set_delegation_result("d1", "done", "kort version…")
    await d.add_message("m1", "s1", "assistant", "x" * 9000, seq=1, delegation_id="d1")

    said = [i["content"] for i in await d.get_delegation_thread("d1") if i["kind"] == "message"]
    assert len(said[0]) == 9000


async def test_the_line_shows_a_title_not_the_whole_prompt():
    # Measured on the real database: delegation.task holds the prompt the sub-agent was given —
    # 2,900 and 4,459 characters in the first two rows, both opening with the same orientation
    # block. Ninety-five rows reading "Components around this task (one level…" is not a thread
    # anybody can follow. The task keeps the prompt; the line gets the leaf's own title.
    d = await _session()
    prompt = "Components around this task:\n  - core…\n\nByg camera rig\n\nAcceptance: …"
    await d.add_delegation("d1", "s1", None, prompt, seq=1, title="Byg camera rig")

    row = next(i for i in await d.get_timeline("s1") if i["kind"] == "delegation")
    assert row["title"] == "Byg camera rig"
    assert row["task"] == prompt, "the full prompt is still there for the drill-in"


async def test_a_delegation_from_before_titles_still_has_something_to_show():
    d = await _session()
    await d.add_delegation("old", "s1", None, "Ryd op i scenen\n\nmere tekst", seq=1)

    row = next(i for i in await d.get_timeline("s1") if i["kind"] == "delegation")
    assert row["title"] == ""       # nothing was recorded; the UI falls back to the prompt


async def test_a_delegation_with_no_steps_at_all_still_lands_in_the_conversation():
    # Six of the 95 on the real session have neither a position nor a single tool event (they
    # failed before running anything). With no fallback they sort below the last thing anybody
    # said, which is the one place they did not happen.
    d = await _session()
    await d.add_message("m1", "s1", "user", "gør det", seq=1)
    await d.conn.execute(
        "INSERT INTO delegation (id, session_id, task, created_at) VALUES (?,?,?,?)",
        ("dead", "s1", "Døde med det samme", "2026-09-12 10:00:05"))
    await d.add_message("m2", "s1", "assistant", "færdig", seq=2)
    await d.conn.execute("UPDATE messages SET created_at='2026-09-12 10:00:00' WHERE id='m1'")
    await d.conn.execute("UPDATE messages SET created_at='2026-09-12 10:00:09' WHERE id='m2'")
    await d.conn.commit()

    assert [i["kind"] for i in await d.get_timeline("s1")] == ["message", "delegation", "message"]
