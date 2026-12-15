"""Nothing the user could see before may end up reachable nowhere.

Moving a sub-agent's detail behind a single clickable line only holds if the line exists. Two
kinds of run had no line: the verifier, which stamps its work with a synthetic `verify-<uuid>` id
that deliberately has no row in the `delegation` table, and any delegation id already in a real
database with no row beside it. Measured on ~/.glyph/glyph.db: 2,659 verifier tool events and 62
verdicts across ~60 ids, filtered out of the timeline with nothing to open.

And the one-shot backfill must never claim a row that is not a sub-agent's. Its seq N / N+1
premise breaks at exactly the row that explains a delegation: the orchestrator's thought is flushed
at its `delegate` tool_call_start, and that tool's RESULT is only written after the sub-agent has
finished — so N+1 is the sub-agent's FIRST event, not the orchestrator's.
"""
from glyph.persistence.db import Database


async def _session():
    d = await Database.connect(":memory:")
    await d.create_project("p1", "P")
    await d.create_session("s1", "p1", "T")
    return d


async def test_the_thought_that_explains_a_delegation_stays_the_orchestrators():
    d = await _session()
    await d.add_delegation("d1", "s1", None, "Byg det", seq=None)
    await d.add_tool_event("t0", "s1", "task_status", "{}", "{}", True, seq=203)
    await d.add_message("m1", "s1", "thought", "Nu uddelegerer jeg terrænet.", seq=204)
    await d.add_tool_event("t1", "s1", "write_file", "{}", "{}", True, delegation_id="d1", seq=205)
    await d.add_tool_event("t2", "s1", "shell", "{}", "{}", True, delegation_id="d1", seq=206)

    await d.backfill_delegated_thoughts()

    rows = {r["id"]: r["delegation_id"] for r in await d.get_messages("s1")}
    assert rows["m1"] is None, "205 is d1's FIRST event, so 204 is the orchestrator explaining itself"
    said = [i.get("content") for i in await d.get_timeline("s1") if i["kind"] == "message"]
    assert "Nu uddelegerer jeg terrænet." in said


async def test_a_thought_inside_a_running_subagent_is_still_claimed():
    d = await _session()
    await d.add_delegation("d1", "s1", None, "Byg det", seq=1)
    await d.add_tool_event("t1", "s1", "read_file", "{}", "{}", True, delegation_id="d1", seq=2)
    await d.add_message("m1", "s1", "thought", "filen mangler et felt", seq=3)
    await d.add_tool_event("t2", "s1", "write_file", "{}", "{}", True, delegation_id="d1", seq=4)

    await d.backfill_delegated_thoughts()

    rows = {r["id"]: r["delegation_id"] for r in await d.get_messages("s1")}
    assert rows["m1"] == "d1", "seq 4 continues a delegation already running, so seq 3 is its own"


async def test_a_thought_is_never_claimed_for_a_delegation_with_nothing_to_open():
    # Marking a row whose delegation has no row anywhere moves it from visible to unreachable.
    d = await _session()
    await d.add_tool_event("t1", "s1", "read_file", "{}", "{}", True, delegation_id="ghost", seq=1)
    await d.add_message("m1", "s1", "thought", "tænker", seq=2)
    await d.add_tool_event("t2", "s1", "shell", "{}", "{}", True, delegation_id="ghost", seq=3)

    await d.backfill_delegated_thoughts()          # no orphan repair run first

    rows = {r["id"]: r["delegation_id"] for r in await d.get_messages("s1")}
    assert rows["m1"] is None


async def test_a_run_with_no_delegation_row_is_given_one_so_it_can_be_opened():
    d = await _session()
    await d.add_tool_event("v1", "s1", "shell", "{}", "{}", True, delegation_id="verify-abc", seq=10)
    await d.add_tool_event("v2", "s1", "read_file", "{}", "{}", True, delegation_id="verify-abc", seq=11)
    await d.add_message("v3", "s1", "assistant", "AFVIST — endpointet giver 500", seq=12,
                        delegation_id="verify-abc")

    made = await d.backfill_orphan_delegations()
    assert made == 1

    row = next(i for i in await d.get_timeline("s1") if i["kind"] == "delegation")
    assert row["id"] == "verify-abc"
    assert row["title"] == "Verification", "a verify-… id is the verifier, and says so"
    assert row["seq"] == 10, "and it sits where its first step ran"
    thread = await d.get_delegation_thread("verify-abc")
    assert [i.get("tool") or i.get("content") for i in thread] == [
        "shell", "read_file", "AFVIST — endpointet giver 500"]


async def test_the_orphan_repair_does_not_touch_a_delegation_that_has_a_row():
    d = await _session()
    await d.add_delegation("d1", "s1", None, "Rigtig opgave", seq=1, title="Rigtig opgave")
    await d.add_tool_event("t1", "s1", "shell", "{}", "{}", True, delegation_id="d1", seq=2)

    assert await d.backfill_orphan_delegations() == 0
    row = next(i for i in await d.get_timeline("s1") if i["kind"] == "delegation")
    assert row["title"] == "Rigtig opgave"


async def test_both_backfills_are_idempotent():
    d = await _session()
    await d.add_tool_event("v1", "s1", "shell", "{}", "{}", True, delegation_id="verify-abc", seq=1)
    await d.add_message("m1", "s1", "thought", "tænker", seq=2)
    await d.add_tool_event("v2", "s1", "shell", "{}", "{}", True, delegation_id="verify-abc", seq=3)

    first = (await d.backfill_orphan_delegations(), await d.backfill_delegated_thoughts())
    second = (await d.backfill_orphan_delegations(), await d.backfill_delegated_thoughts())
    assert first == (1, 1)
    assert second == (0, 0), "running it twice changes nothing"


async def test_the_verifier_gets_a_line_you_can_open(tmp_path, monkeypatch):
    """The verifier IS a sub-agent, and its verdict is the evidence that a task really passed.
    It stamped its rows with a synthetic id and created no row to hang them on, so filtering by
    delegation removed ~3,200 rows of verification work with nothing to click."""
    from glyph.agent import events as ev
    from glyph.agent.engine import Engine
    from glyph.tools.base import ToolRegistry

    d = await _session()
    eng = Engine.__new__(Engine)
    eng.db = d
    eng._llm_settings = {}
    eng._stop_sessions = set()
    eng.registry_factory = lambda store, disabled: ToolRegistry([])
    eng.llm_factory = lambda model: object()
    eng.embedder = None

    current_delegation = {"id": None, "actor": None}
    seen: list = []

    def emit(event):
        if current_delegation["id"] and hasattr(event, "delegation_id") and \
                getattr(event, "delegation_id", "skip") is None:
            object.__setattr__(event, "delegation_id", current_delegation["id"])
        seen.append(event)

    async def fake_run_agent(task, llm, registry, emit_fn, **kwargs):
        emit_fn(ev.ToolCallStart(id="t1", tool="shell", args_raw="{}"))
        emit_fn(ev.AssistantMessageComplete(content="VERDICT: APPROVED — tests pass"))

    monkeypatch.setattr("glyph.agent.loop.run_agent", fake_run_agent)

    verifier = eng._make_verifier("p1", "s1", None, "", set(), 100_000, 5, emit, work_dir="",
                                  current_delegation=current_delegation)
    await verifier([{"role": "user", "content": "byg det"}])

    started = [e for e in seen if getattr(e, "type", None) == "delegation_started"]
    done = [e for e in seen if getattr(e, "type", None) == "delegation_complete"]
    assert started and done, "the conversation needs a line for it, live as well as on reload"
    did = started[0].id
    assert started[0].task == "Verification"
    assert started[0].playbook == "verify"          # what a client labels the sub-agent with

    row = next(i for i in await d.get_timeline("s1") if i["kind"] == "delegation")
    assert row["id"] == did and row["title"] == "Verification"
    assert row["status"] in ("done", "error")
    assert row["ms"] is not None, "how long verification took is part of what happened"


async def test_a_subagent_left_running_by_a_dead_run_is_settled():
    # A killed run, a restart, a dropped socket: delegation.status stays 'running' for ever, the
    # conversation reads "working…" for ever, and an opened row re-polls the server 721 times an
    # hour for a sub-agent that is not running.
    d = await _session()
    await d.add_delegation("d1", "s1", None, "Byg det", seq=1)
    await d.add_delegation("d2", "s1", None, "Færdig", seq=2)
    await d.set_delegation_result("d2", "done", "ok")

    n = await d.settle_running_delegations("s1")

    assert n == 1
    rows = {r["id"]: r["status"] for r in await d.list_delegations("s1")}
    assert rows["d1"] == "stopped", "it did not fail and it did not finish — it stopped"
    assert rows["d2"] == "done", "and one that really finished is left alone"


async def test_a_settled_subagent_that_never_ran_a_step_claims_no_duration():
    """This used to assert a duration existed, and what made it exist was inventing one: `now`
    minus a start that could be weeks ago. A sub-agent with no steps to measure has no duration,
    and saying so is the honest answer — see the 699-hour row below."""
    d = await _session()
    await d.add_delegation("d1", "s1", None, "Byg det", seq=1)
    await d.settle_running_delegations("s1")
    row = next(i for i in await d.get_timeline("s1") if i["kind"] == "delegation")
    assert row["status"] == "stopped"
    assert row["ms"] is None


async def test_a_subagents_thread_carries_its_results_and_its_screenshots():
    # The drill-in is the ONLY place these are reachable now. A column set that drops result_json
    # and has_screenshot makes the screenshot a sub-agent took unreachable anywhere.
    d = await _session()
    await d.add_delegation("d1", "s1", None, "Kig på siden", seq=1)
    await d.add_tool_event("t1", "s1", "browser", "{}", '{"url": "http://x"}', True,
                           delegation_id="d1", seq=2, has_screenshot=True)

    row = (await d.get_delegation_thread("d1"))[0]
    assert row["result_json"] == '{"url": "http://x"}'
    assert row["has_screenshot"] == 1
    assert row["session_id"] == "s1", "the screenshot URL needs the session it belongs to"


async def test_an_invented_verification_row_says_what_the_verdict_actually_was():
    # 24 of the 65 invented on the real database were rejections — 18 AFVIST and 6 stopped by the
    # user. A hardcoded 'done' puts a green tick on work the verifier explicitly refused to pass,
    # once, permanently, on a run the user is relying on to tell them the truth.
    d = await _session()
    for did, verdict in (("verify-a", "Alt kører.\n\nGODKENDT"),
                         ("verify-b", "Kriteriet er slet ikke opfyldt.\n\nAFVIST"),
                         ("verify-c", "⏹ Stopped by user.")):
        await d.add_tool_event(f"t-{did}", "s1", "shell", "{}", "{}", True, delegation_id=did, seq=1)
        await d.add_message(f"m-{did}", "s1", "assistant", verdict, seq=2, delegation_id=did)

    await d.backfill_orphan_delegations()

    st = {r["id"]: r["status"] for r in await d.list_delegations("s1")}
    assert st["verify-a"] == "done"
    assert st["verify-b"] == "error", "a rejection must never read as a green tick"
    assert st["verify-c"] == "stopped", "and one nobody finished is neither done nor failed"


async def test_an_invented_verification_row_reads_the_english_verdict_too():
    # Same heuristic, the current wording: a verifier writing APPROVED/REJECTED must be read the
    # same way as one that still wrote GODKENDT/AFVIST.
    d = await _session()
    for did, verdict in (("verify-a", "Everything runs.\n\nAPPROVED"),
                         ("verify-b", "The criterion is not met at all.\n\nREJECTED"),
                         ("verify-c", "⏹ Stopped by user.")):
        await d.add_tool_event(f"t-{did}", "s1", "shell", "{}", "{}", True, delegation_id=did, seq=1)
        await d.add_message(f"m-{did}", "s1", "assistant", verdict, seq=2, delegation_id=did)

    await d.backfill_orphan_delegations()

    st = {r["id"]: r["status"] for r in await d.list_delegations("s1")}
    assert st["verify-a"] == "done"
    assert st["verify-b"] == "error", "a rejection must never read as a green tick"
    assert st["verify-c"] == "stopped", "and one nobody finished is neither done nor failed"


async def test_an_invented_row_claims_no_duration_rather_than_a_wrong_one():
    """started_at and finished_at on tool_events are both stamped when the run is PERSISTED, in one
    loop, so their span is zero — every invented row read "0ms" for verifications that took
    minutes. Summing the steps is not the fix: a run spends most of its time waiting on the model,
    so 4m 7s of tool time for forty minutes of running is as wrong as 0ms. Nobody recorded when it
    finished, and the line says so by showing nothing."""
    d = await _session()
    await d.add_tool_event("t1", "s1", "shell", "{}", "{}", True, delegation_id="verify-a",
                           seq=1, ms=200_000)
    await d.add_tool_event("t2", "s1", "godot", "{}", "{}", True, delegation_id="verify-a",
                           seq=2, ms=46_668)

    await d.backfill_orphan_delegations()

    row = next(i for i in await d.get_timeline("s1") if i["kind"] == "delegation")
    assert row["ms"] is None, f"0ms was a claim; so is 246000. Got {row['ms']}"
    thread = await d.get_delegation_thread("verify-a")
    assert [r["ms"] for r in thread] == [200_000, 46_668], "each step still says its own time"


async def test_a_delegation_stranded_by_a_dead_process_is_repaired_at_startup():
    # 29 such rows exist. Their sessions are finished, so no future run tail will ever name them —
    # the same reason mark_orphan_processes_exited and mark_orphan_sessions_stopped run on connect.
    d = await _session()
    await d.add_delegation("d1", "s1", None, "Døde i en tidligere proces", seq=1)

    n = await d.settle_orphan_delegations()

    assert n == 1
    assert {r["id"]: r["status"] for r in await d.list_delegations("s1")}["d1"] == "stopped"


async def test_settling_never_invents_a_duration_for_something_that_died_days_ago():
    d = await _session()
    await d.conn.execute(
        "INSERT INTO delegation (id, session_id, task, status, seq, created_at) "
        "VALUES ('d1','s1','gammel','running',1,'2026-08-14 10:00:00')")
    await d.conn.commit()

    await d.settle_running_delegations("s1")

    row = next(i for i in await d.get_timeline("s1") if i["kind"] == "delegation")
    assert row["status"] == "stopped"
    assert row["ms"] is None, "we do not know how long it ran; 699 hours is not an answer"


async def test_a_settled_run_claims_no_duration_either_but_keeps_its_steps():
    d = await _session()
    await d.add_delegation("d1", "s1", None, "Kørte lidt", seq=1)
    await d.add_tool_event("t1", "s1", "shell", "{}", "{}", True, delegation_id="d1", seq=2, ms=94_000)

    await d.settle_running_delegations("s1")

    row = next(i for i in await d.get_timeline("s1") if i["kind"] == "delegation")
    assert row["ms"] is None, "nobody recorded when it stopped"
    assert (await d.get_delegation_thread("d1"))[0]["ms"] == 94_000


async def test_every_screenshot_in_a_session_is_listed_whoever_took_it():
    # The gallery was rebuilt from the timeline's tool rows, and the timeline stopped carrying a
    # sub-agent's. On the worst real session that is 228 of 228 screenshots — all taken by
    # sub-agents, none by the main run — so the card simply did not render any more.
    d = await _session()
    await d.add_tool_event("t1", "s1", "browser", "{}", "{}", True, seq=1, has_screenshot=True,
                           summary="forsiden")
    await d.add_tool_event("t2", "s1", "browser", "{}", "{}", True, seq=2, has_screenshot=True,
                           delegation_id="d1", summary="subagentens skud")
    await d.add_tool_event("t3", "s1", "shell", "{}", "{}", True, seq=3)
    await d.add_tool_event("t4", "s2", "browser", "{}", "{}", True, seq=1, has_screenshot=True)

    shots = await d.list_screenshots("s1")

    assert [r["id"] for r in shots] == ["t1", "t2"], "whoever took it, it is this session's"
    assert shots[1]["summary"] == "subagentens skud"


async def test_a_warning_raised_inside_a_subagent_still_reaches_the_conversation():
    """A notice is the run-health signal a person watches for — context filling up, a loop caught,
    a retry. Filtering it by delegation hid exactly the thing that tells you to look. There were
    134 notices across a session with 7,004 delegated tool events, so this is not the flood."""
    d = await _session()
    await d.add_delegation("d1", "s1", None, "Byg", seq=1)
    await d.add_message("n1", "s1", "note", "⚠ Konteksten er ved at være fuld", seq=2,
                        delegation_id="d1")
    await d.add_message("n2", "s1", "note", "🔍 Verificerer…", seq=3)
    await d.add_message("m1", "s1", "assistant", "subagentens rapport", seq=4, delegation_id="d1")

    said = [i.get("content") for i in await d.get_timeline("s1") if i["kind"] == "message"]
    assert "⚠ Konteksten er ved at være fuld" in said
    assert "🔍 Verificerer…" in said
    assert "subagentens rapport" not in said, "its REPORT is still its own"
    assert any(r.get("content") == "⚠ Konteksten er ved at være fuld"
               for r in await d.get_delegation_thread("d1")), "and the thread keeps its copy"


async def test_a_subagents_line_sits_after_the_sentence_that_explains_it():
    """The row is created before the run starts, so its seq comes from next_seq at that moment —
    while the orchestrator's thought explaining the delegation is only persisted when the run ends,
    with a higher seq. The line then sorted ABOVE the sentence that explains it."""
    d = await _session()
    await d.add_message("u1", "s1", "user", "gør det", seq=1)
    await d.add_delegation("d1", "s1", None, "Byg", seq=2)          # created up front
    await d.add_message("t1", "s1", "thought", "Jeg uddelegerer terrænet.", seq=3)
    await d.add_tool_event("e1", "s1", "write_file", "{}", "{}", True, delegation_id="d1", seq=4)

    order = [(i["kind"], i.get("content") or i.get("task")) for i in await d.get_timeline("s1")]
    assert order == [("message", "gør det"), ("message", "Jeg uddelegerer terrænet."),
                     ("delegation", "Byg")]
