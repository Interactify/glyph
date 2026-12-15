"""One line per sub-agent means that line has to be true.

`ok = not errored` called every run that did not raise a success. A run the user STOPPED writes the
'⏹ Stopped by user.' sentinel as its last message and raises nothing, so it was recorded done — 28
such rows exist on a real database, five of them in a session that still exists, all rendering the
same teal tick as work that finished. A run that hit its context budget writes the SPLIT sentinel
and was recorded done too.

It mattered less when the conversation carried the sub-agent's whole transcript: the sentinel line
was right there to read. The transcript is behind a click now, so the tick IS the claim.
"""
from glyph import config
from glyph.agent.engine import delegation_outcome


def test_a_run_that_finished_is_done():
    assert delegation_outcome(captured=["Scenen er bygget."], errored=[]) == ("done", "Scenen er bygget.")


def test_a_run_that_failed_says_so():
    status, result = delegation_outcome(captured=[], errored=["boom"])
    assert status == "error" and result == "boom"


def test_a_run_the_user_stopped_is_neither():
    status, _ = delegation_outcome(captured=["⏹ Stopped by user."], errored=[])
    assert status == "stopped", "you stopped it; it did not finish and it did not fail"


def test_a_run_that_ran_out_of_context_is_neither():
    status, _ = delegation_outcome(
        captured=[f"{config.SPLIT_SENTINEL} context budget reached — decompose the remaining work."],
        errored=[])
    assert status == "stopped"


def test_a_run_that_got_stuck_is_a_failure_not_a_finish():
    status, _ = delegation_outcome(captured=[f"{config.STUCK_SENTINEL} nothing worked"], errored=[])
    assert status == "error"


def test_a_run_that_said_nothing_at_all_did_not_finish():
    assert delegation_outcome(captured=[], errored=[])[0] == "stopped"


def test_both_delegation_paths_use_it():
    """delegate and the plan-leaf runner are two copies of the same tail; the defect was in both."""
    import inspect
    import re
    from glyph.agent.engine import Engine
    src = re.sub(r"\s+", " ", inspect.getsource(Engine._run))
    assert len(re.findall(r"delegation_outcome\(", src)) >= 2
    assert "ok = not errored" not in src


async def test_the_28_rows_already_written_as_done_are_corrected():
    """They are in the database already: status='done', result='⏹ Stopped by user.' — 28 of them,
    five in a session that still exists. The tick is the only thing on screen for each."""
    from glyph.persistence.db import Database

    d = await Database.connect(":memory:")
    await d.create_project("p1", "P")
    await d.create_session("s1", "p1", "T")
    await d.add_delegation("a", "s1", None, "stoppet", seq=1)
    await d.add_delegation("b", "s1", None, "færdig", seq=2)
    await d.add_delegation("c", "s1", None, "løb tør", seq=3)
    await d.set_delegation_result("a", "done", "⏹ Stopped by user.")
    await d.set_delegation_result("b", "done", "Scenen er bygget.")
    await d.set_delegation_result("c", "done", f"{config.SPLIT_SENTINEL} context budget reached")

    n = await d.correct_outcomes_that_were_never_finished()

    rows = {r["id"]: r["status"] for r in await d.list_delegations("s1")}
    assert n == 2
    assert rows["a"] == "stopped"
    assert rows["c"] == "stopped"
    assert rows["b"] == "done", "and real work keeps its tick"
    assert await d.correct_outcomes_that_were_never_finished() == 0, "idempotent"


async def test_a_verification_the_user_stopped_is_not_a_rejection():
    """parse_verdict is fail-safe, so anything that is not APPROVED (or the retired GODKENDT
    spelling) reads as not approved — which turns a verification you stopped into a verdict of
    REJECTED against your own work."""
    from glyph.agent.engine import verification_outcome
    assert verification_outcome("Everything runs.\n\nAPPROVED")[0] == "done"
    assert verification_outcome("The criterion is not met.\n\nREJECTED")[0] == "error"
    assert verification_outcome("⏹ Stopped by user.")[0] == "stopped"
    assert verification_outcome("")[0] == "stopped"
    # the retired Danish spellings must keep working too
    assert verification_outcome("Alt kører.\n\nGODKENDT")[0] == "done"
    assert verification_outcome("Kriteriet er ikke opfyldt.\n\nAFVIST")[0] == "error"


async def test_the_repair_does_not_overrule_a_verdict_it_just_read():
    """The orphan repair derives a status from the run's own verdict but stores no `result`. A
    later pass that reads an empty result as 'never finished' then overrode exactly the answer it
    had just worked out — 41 verifications that passed came out 'stopped'."""
    from glyph.persistence.db import Database

    d = await Database.connect(":memory:")
    await d.create_project("p1", "P")
    await d.create_session("s1", "p1", "T")
    await d.add_tool_event("t1", "s1", "shell", "{}", "{}", True, delegation_id="verify-a", seq=1)
    await d.add_message("m1", "s1", "assistant", "Alt kører.\n\nGODKENDT", seq=2,
                        delegation_id="verify-a")

    await d.backfill_orphan_delegations()
    await d.correct_outcomes_that_were_never_finished()

    row = (await d.list_delegations("s1"))[0]
    assert row["status"] == "done"
    assert "GODKENDT" in (row["result"] or ""), "and the verdict is ON the row, where the panel reads it"


async def test_the_stored_verdict_is_not_cut_off_before_the_word_that_matters():
    """A verification's verdict is the LAST line of its report — APPROVED or REJECTED (or the
    retired GODKENDT/AFVIST spellings) after the reasoning. Capping the copy stored on the row cut
    off the one word that says what it decided, so anything reading that copy back disagreed with
    the row's own status."""
    from glyph.persistence.db import Database
    from glyph.agent.verification import parse_verdict

    d = await Database.connect(":memory:")
    await d.create_project("p1", "P")
    await d.create_session("s1", "p1", "T")
    long_report = ("Jeg gennemgik hver fil.\n" * 400) + "\nGODKENDT"
    await d.add_tool_event("t1", "s1", "shell", "{}", "{}", True, delegation_id="verify-a", seq=1)
    await d.add_message("m1", "s1", "assistant", long_report, seq=2, delegation_id="verify-a")

    await d.backfill_orphan_delegations()

    row = (await d.list_delegations("s1"))[0]
    assert row["status"] == "done"
    assert parse_verdict(row["result"])[0] is True, "the stored copy must still say what it decided"
