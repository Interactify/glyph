"""Background sub-agents: the per-run owner (agent/background.py) and the growable landing chain.

Spec: docs/superpowers/specs/2026-10-09-background-sub-agents-design.md"""
from __future__ import annotations

import asyncio
import json

from glyph.agent.background import BackgroundDelegations, Report, subagent_report_text
from glyph.agent.llm import ToolCall
from glyph.agent.worktrees import LandingChain, landing_slot


async def test_a_chain_grows_and_a_later_slot_waits_for_every_earlier_one():
    chain = LandingChain(0)
    first, second, third = chain.next_slot(), chain.next_slot(), chain.next_slot()
    assert (first.index, second.index, third.index) == (0, 1, 2)
    landed = []

    async def land(slot, name):
        await slot.my_turn()
        landed.append(name)
        slot.done()

    t3 = asyncio.create_task(land(third, "c"))
    t2 = asyncio.create_task(land(second, "b"))
    await asyncio.sleep(0.01)
    assert landed == []                       # both wait for slot 0
    first.done()
    await asyncio.gather(t2, t3)
    assert landed == ["b", "c"]



def _tc(cid, task=None, playbook=None):
    # Each call its own task unless a test says otherwise: the same arguments while one runs are
    # one sub-agent (`already_running`).
    args = {"tasks": [task or f"task {cid}"]}
    if playbook:
        args["playbook"] = playbook
    return ToolCall(cid, "delegate", json.dumps(args))


async def _settle(bg):
    """Every report, as the loop takes them: wait, take, until nothing is busy. (wait_any returns at
    once while a finished report is untaken — a caller that never takes would spin.)"""
    reports = []
    while bg.busy():
        await bg.wait_any(None)
        reports += bg.take_finished()
    return reports


class _Probe:
    def __init__(self):
        self.now = self.peak = 0

    async def hold(self, seconds):
        self.now += 1
        self.peak = max(self.peak, self.now)
        try:
            await asyncio.sleep(seconds)
        finally:
            self.now -= 1


async def test_start_returns_at_once_and_the_report_comes_later():
    gate = asyncio.Event()

    async def run(tc):
        await gate.wait()
        return {"ok": True, "result": f"report of {tc.id}"}

    bg = BackgroundDelegations(run, width=4)
    out = bg.start(_tc("c1", "Review the API\nmore detail"), "review")
    assert out["ok"] is True and out["background"] is True and out["status"] == "started"
    assert out["task"] == "Review the API"
    assert bg.pending() == 1 and bg.busy() and bg.take_finished() == []
    gate.set()
    await bg.wait_any(None)
    [rep] = bg.take_finished()
    assert rep == Report(call_id="c1", task="Review the API", status="finished", text="report of c1")
    assert bg.pending() == 0 and not bg.busy()


async def test_four_started_one_by_one_run_at_once():
    probe = _Probe()
    all_in = asyncio.Event()

    async def run(tc):
        # A barrier, not a duration: each waits until all four are inside at once (or 2 s).
        probe.now += 1
        probe.peak = max(probe.peak, probe.now)
        if probe.now == 4:
            all_in.set()
        try:
            await asyncio.wait_for(all_in.wait(), timeout=2)
        except asyncio.TimeoutError:
            pass
        finally:
            probe.now -= 1
        return {"ok": True, "result": tc.id}

    bg = BackgroundDelegations(run, width=4)
    for i in range(4):
        bg.start(_tc(f"c{i}", f"repo {i}"), "review")
        await asyncio.sleep(0)              # a reply apart: each start is its own call
    reports = await _settle(bg)
    assert probe.peak == 4
    assert sorted(r.call_id for r in reports) == ["c0", "c1", "c2", "c3"]


async def test_more_than_the_width_queue_and_all_report():
    probe = _Probe()

    async def run(tc):
        await probe.hold(0.02)
        return {"ok": True, "result": tc.id}

    bg = BackgroundDelegations(run, width=2)
    said = [bg.start(_tc(f"c{i}"), "read")["status"] for i in range(5)]
    assert said[:2] == ["started", "started"] and said[2:] == ["queued"] * 3
    reports = await _settle(bg)
    assert probe.peak == 2 and len(reports) == 5


async def test_a_review_waits_for_every_writer_started_before_it():
    order = []
    release = asyncio.Event()

    async def run(tc):
        if tc.id == "w":
            await release.wait()
        order.append(tc.id)
        return {"ok": True, "result": ""}

    bg = BackgroundDelegations(run, width=4)
    bg.start(_tc("w", playbook="implement"), None)          # a writer in the checkout
    out = bg.start(_tc("r", playbook="review"), "review")
    assert out["status"] == "waiting" and out["waiting_for"] == 1
    bg.start(_tc("x", playbook="research"), "read")          # a read does not wait
    await asyncio.sleep(0.02)
    assert order == ["x"]
    release.set()
    await _settle(bg)
    assert order == ["x", "w", "r"]


async def test_a_review_started_after_the_writers_finished_does_not_wait():
    async def run(tc):
        return {"ok": True, "result": ""}

    bg = BackgroundDelegations(run, width=4)
    bg.start(_tc("w"), None)
    await _settle(bg)
    assert bg.start(_tc("r"), "review")["status"] == "started"


async def test_branch_writers_land_in_the_order_they_were_started():
    landed = []

    async def run(tc):
        await asyncio.sleep(0.05 if tc.id == "first" else 0.0)   # the second finishes first
        slot = landing_slot()
        await slot.my_turn()
        landed.append(tc.id)
        slot.done()
        return {"ok": True, "result": ""}

    bg = BackgroundDelegations(run, width=4)
    bg.start(_tc("first", playbook="implement"), "branch")
    bg.start(_tc("second", playbook="implement"), "branch")
    await _settle(bg)
    assert landed == ["first", "second"]


async def test_a_plain_writer_is_told_it_shares_the_checkout():
    async def run(tc):
        return {"ok": True, "result": ""}

    bg = BackgroundDelegations(run, width=4)
    assert "same checkout" in bg.start(_tc("w"), None)["note"]
    assert "same checkout" not in bg.start(_tc("b"), "branch")["note"]
    await bg.cancel_all()


async def test_a_failed_call_and_a_raising_one_report_failed():
    async def run(tc):
        if tc.id == "boom":
            raise RuntimeError("kaput")
        return {"ok": False, "error": "no runner"}

    bg = BackgroundDelegations(run, width=4)
    bg.start(_tc("bad"), "read")
    bg.start(_tc("boom"), "read")
    reps = {r.call_id: r for r in await _settle(bg)}
    assert reps["bad"].status == "failed" and reps["bad"].text == "no runner"
    assert reps["boom"].status == "failed" and "kaput" in reps["boom"].text


async def test_cancel_all_stops_every_task_and_reports_them_stopped():
    cancelled = []

    async def run(tc):
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            cancelled.append(tc.id)
            raise
        return {"ok": True}

    bg = BackgroundDelegations(run, width=4)
    bg.start(_tc("a"), "read")
    bg.start(_tc("b"), "review")
    await asyncio.sleep(0)
    await bg.cancel_all()
    await bg.cancel_all()                     # idempotent
    assert sorted(cancelled) == ["a", "b"] and bg.pending() == 0
    assert {r.status for r in bg.take_finished()} == {"stopped"}


async def test_wait_any_returns_when_stop_is_asked():
    async def run(tc):
        await asyncio.sleep(10)

    bg = BackgroundDelegations(run, width=1)
    bg.start(_tc("a"), "read")
    stop = {"now": False}
    asyncio.get_running_loop().call_later(0.05, lambda: stop.update(now=True))
    await asyncio.wait_for(bg.wait_any(lambda: stop["now"]), timeout=2)
    assert bg.pending() == 1
    await bg.cancel_all()


async def test_the_same_sub_task_while_it_runs_starts_once():
    started = []

    async def run(tc):
        started.append(tc.id)
        await asyncio.sleep(0.05)
        return {"ok": True, "result": ""}

    bg = BackgroundDelegations(run, width=4)
    bg.start(_tc("c1", "Review api"), "review")
    again = bg.start(_tc("c2", "Review api"), "review")
    assert again["status"] == "already_running"
    reports = await _settle(bg)
    assert started == ["c1"] and len(reports) == 1
    assert bg.start(_tc("c3", "Review api"), "review")["status"] == "started"   # a re-run after it ended
    await bg.cancel_all()


def test_the_report_text_names_the_task_status_report_and_who_is_still_running():
    text = subagent_report_text(Report("c1", "Review the API", "finished", "Three findings."),
                                ["Review render-v2", "Review the site"])
    assert text.splitlines()[:3] == ["Sub-agent finished: Review the API", "Status: finished",
                                     "Three findings."]
    tail = text.splitlines()[-1]
    assert tail.startswith("Still running: 2 — Review render-v2; Review the site.")
    assert "Hold your final answer" in tail
    last = subagent_report_text(Report("c2", "x", "stopped", ""), [])
    assert last.splitlines()[-1] == "Still running: none"


async def test_a_review_done_waiting_counts_against_the_width():
    release = asyncio.Event()

    async def run(tc):
        if tc.id == "w":
            await release.wait()
        elif tc.id == "r":
            await asyncio.sleep(10)
        return {"ok": True, "result": ""}

    bg = BackgroundDelegations(run, width=1)
    bg.start(_tc("w"), None)
    assert bg.start(_tc("r", playbook="review"), "review")["status"] == "waiting"
    release.set()
    await asyncio.sleep(0.02)                 # the writer ended; the review now holds the slot
    assert bg.start(_tc("x"), "read")["status"] == "queued"
    await bg.cancel_all()


async def test_a_report_never_names_a_branch_the_runner_did_not():
    """The runner's own landing line says where the work is ("Landed …", "No changes", "Did not land
    — … on branch X"). A branch appended from the result would name one already deleted after a
    landing or a no-op — a sentence the model reads, and false."""
    async def run(tc):
        return {"ok": True, "result": "nothing needed\n\nNo changes", "branch": "glyph/sub/x"}

    bg = BackgroundDelegations(run, width=1)
    bg.start(_tc("w", playbook="implement"), "branch")
    [rep] = await _settle(bg)
    assert rep.text == "nothing needed\n\nNo changes"


async def test_a_report_is_busy_the_moment_its_task_is_done():
    """Review I1: busy() leaned on the done-callback, which asyncio runs a tick after the task is
    done; an orchestrator resuming in that tick saw nothing busy, ended, and the report was lost."""
    async def run(tc):
        return {"ok": True, "result": "r"}

    bg = BackgroundDelegations(run, width=1)
    bg.start(_tc("a"), "read")
    task = bg._jobs[0].task
    while not task.done():
        await asyncio.sleep(0)
    assert bg.busy()                          # before the done-callback has run
    assert [r.call_id for r in bg.take_finished()] == ["a"]
    await asyncio.sleep(0)
    assert bg.take_finished() == [] and not bg.busy()      # never said twice


async def test_a_branch_writer_tells_the_orchestrator_not_to_edit_until_it_lands():
    """Review I3: landing refuses a dirty checkout, and the orchestrator is told to keep working."""
    async def run(tc):
        return {"ok": True, "result": ""}

    bg = BackgroundDelegations(run, width=2)
    assert "cannot land" in bg.start(_tc("b", playbook="implement"), "branch")["note"]
    assert "cannot land" not in bg.start(_tc("r", playbook="research"), "read")["note"]
    await bg.cancel_all()


# ── a review waits only for writers in its own repository (2026-10-11, session 9d8674e1) ────
# The main run delegated a plain writer in acme-api, then a review of render-v2 and one of
# acme.example. Both reviews sat "waiting" behind the api writer, though nothing it could change
# was anything they read.

def _by_path(tc_text: str) -> list[str]:
    return [r for r in ("/r/api", "/r/site", "/r/render") if r in tc_text]


async def test_a_review_does_not_wait_for_a_writer_in_another_repository():
    release = asyncio.Event()

    async def run(tc):
        if tc.id == "w":
            await release.wait()
        return {"ok": True, "result": ""}

    bg = BackgroundDelegations(run, width=4, scope=_by_path)
    bg.start(_tc("w", "Read-only deep review of /r/api"), None)
    out = bg.start(_tc("r", "Review /r/site", playbook="review"), "review")
    assert out["status"] == "started" and "waiting_for" not in out
    release.set()
    await _settle(bg)


async def test_a_review_waits_for_a_writer_in_its_own_repository():
    release = asyncio.Event()

    async def run(tc):
        if tc.id == "w":
            await release.wait()
        return {"ok": True, "result": ""}

    bg = BackgroundDelegations(run, width=4, scope=_by_path)
    bg.start(_tc("w", "Fix the login in /r/api"), None)
    bg.start(_tc("w2", "Fix the header in /r/site"), None)
    out = bg.start(_tc("r", "Review /r/api", playbook="review"), "review")
    assert out["status"] == "waiting" and out["waiting_for"] == 1
    release.set()
    await _settle(bg)


async def test_a_writer_or_a_review_whose_repository_is_unknown_still_waits():
    release = asyncio.Event()

    async def run(tc):
        if tc.id.startswith("w"):
            await release.wait()
        return {"ok": True, "result": ""}

    bg = BackgroundDelegations(run, width=8, scope=_by_path)
    bg.start(_tc("w", "Fix whatever is broken"), None)          # names no repository
    assert bg.start(_tc("r1", "Review /r/site"), "review")["waiting_for"] == 1
    assert bg.start(_tc("r2", "Review everything"), "review")["waiting_for"] == 1
    bg2 = BackgroundDelegations(run, width=8, scope=_by_path)
    bg2.start(_tc("w3", "Fix /r/api"), None)
    assert bg2.start(_tc("r3", "Review everything"), "review")["waiting_for"] == 1
    release.set()
    await _settle(bg)
    await _settle(bg2)


async def test_a_scope_that_raises_is_unknown_never_the_runs_end():
    async def run(tc):
        await asyncio.sleep(0.01)
        return {"ok": True, "result": ""}

    def boom(text):
        raise OSError("git is gone")

    bg = BackgroundDelegations(run, width=4, scope=boom)
    bg.start(_tc("w", "Fix /r/api"), None)
    assert bg.start(_tc("r", "Review /r/site"), "review")["status"] == "waiting"
    await _settle(bg)


# ── a call that has not begun says so on its row, until it begins ───────────────────────────

async def test_a_waiting_review_says_what_it_waits_for_until_it_begins():
    release = asyncio.Event()
    seen = []

    async def run(tc):
        if tc.id == "w":
            await release.wait()
        return {"ok": True, "result": ""}

    bg = BackgroundDelegations(run, width=4,
                               on_wait=lambda tc, text: seen.append(("wait", tc.id, text)),
                               on_begin=lambda tc, res: seen.append(("begin", tc.id, res["status"])))
    bg.start(_tc("w", "Fix the login\nin detail"), None)
    bg.start(_tc("r", "Review it"), "review")
    assert ("wait", "r", "waiting for: Fix the login") in seen
    assert not [s for s in seen if s[0] == "begin" and s[1] == "r"]
    release.set()
    await _settle(bg)
    # the row's one result comes after every wait line, and no wait line after it
    r_events = [s for s in seen if s[1] == "r"]
    assert r_events[-1] == ("begin", "r", "started")


async def test_a_queued_call_says_it_waits_for_a_free_slot():
    release = asyncio.Event()
    seen = []

    async def run(tc):
        await release.wait()
        return {"ok": True, "result": ""}

    bg = BackgroundDelegations(run, width=1, on_wait=lambda tc, text: seen.append((tc.id, text)))
    bg.start(_tc("a"), "read")
    bg.start(_tc("b"), "read")
    assert seen == [("b", "queued: starts when a slot frees")]
    release.set()
    await _settle(bg)


async def test_a_review_whose_writers_ended_but_the_slots_are_full_then_says_queued():
    first, rest = asyncio.Event(), asyncio.Event()
    seen = []

    async def run(tc):
        await (first if tc.id == "w" else rest).wait()
        return {"ok": True, "result": ""}

    bg = BackgroundDelegations(run, width=2, on_wait=lambda tc, text: seen.append((tc.id, text)))
    bg.start(_tc("w", "Fix api"), None)
    bg.start(_tc("r", "Review api"), "review")
    bg.start(_tc("x"), "read")                  # takes the second slot
    bg.start(_tc("y"), "read")                  # queued: both slots are taken
    first.set()                                 # w ends; y takes its slot before r reaches the gate
    await asyncio.sleep(0.05)
    assert [t for i, t in seen if i == "r"] == ["waiting for: Fix api",
                                                "queued: starts when a slot frees"]
    rest.set()
    await _settle(bg)


def test_a_task_whose_first_line_is_a_lone_bracket_is_titled_by_its_first_words():
    """Session 6bacac55: a list that could not be read was titled "[" — a title that says nothing."""
    from glyph.agent.background import task_title as _first_line
    tc = ToolCall("c1", "delegate", json.dumps({"tasks": ['[\n"Work in /r/api on the beta branch, '
                                                         'then run the tests"\n']}))
    assert _first_line(tc) == "Work in /r/api on the beta branch, then run the tests"
    assert _first_line(ToolCall("c2", "delegate", json.dumps({"tasks": ["Review /r/site\nmore"]}))) \
        == "Review /r/site"
    assert _first_line(ToolCall("c3", "delegate", json.dumps({"tasks": ['Rename "foo"']}))) \
        == 'Rename "foo"'
