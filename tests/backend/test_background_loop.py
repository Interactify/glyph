"""A delegate starts its sub-agent in the background; reports arrive as messages; the run waits.

The bug (9/10): GLM-5.3-Flash said it was sending four reviews "parallelt", then delegated one per
reply and waited for each. Spec: docs/superpowers/specs/2026-10-09-background-sub-agents-design.md"""
from __future__ import annotations

import asyncio
import json

from glyph.agent.llm import AssistantTurn, ToolCall
from glyph.agent.loop import _summarize, run_agent
from glyph.builtin.tools import DelegateTool
from glyph.model_servers import ModelServer
from glyph.tools.base import Tool, ToolRegistry
from pydantic import BaseModel
from tests.backend.test_parallel_delegates import _Probe, _server

TAG = "[Glyph · subagent_report]\n"


class _Seeing:
    """Plays turns in order and keeps what the model was shown each time; "Done." when out."""

    def __init__(self, turns, parallel=None, think_s=0.0):
        self.turns, self.seen, self.think_s = list(turns), [], think_s
        if parallel is not None:
            self.server = _server(parallel)

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None,
                       **kw):
        self.seen.append([dict(m) for m in messages])
        if self.think_s:
            await asyncio.sleep(self.think_s)    # a real model takes time; started sub-agents run
        return self.turns.pop(0) if self.turns else AssistantTurn(content="Done.", tool_calls=[])


def _delegate(cid, task, playbook="review"):
    return ToolCall(cid, "delegate", json.dumps({"tasks": [task], "playbook": playbook}))


def _reg(runner, *extra):
    d = DelegateTool()
    d.runner = runner
    return ToolRegistry([d, *extra])


def _reports(messages):
    return [m["content"] for m in messages if m.get("role") == "user"
            and isinstance(m.get("content"), str) and m["content"].startswith(TAG)]


async def test_four_delegates_in_four_replies_run_at_once_and_each_report_is_heard():
    probe = _Probe()
    all_in = asyncio.Event()

    async def runner(task, playbook=None):
        # A barrier, not a duration: each holds until all four are inside at once (or 2 s).
        async with probe.running():
            if probe.now == 4:
                all_in.set()
            try:
                await asyncio.wait_for(all_in.wait(), timeout=2)
            except asyncio.TimeoutError:
                pass
        return f"findings for {task}"

    repos = ["api", "render", "socket", "site"]
    llm = _Seeing([AssistantTurn(content="", tool_calls=[_delegate(f"c{i}", f"Review {r}")])
                   for i, r in enumerate(repos)]
                  + [AssistantTurn(content="Jeg venter på de fire reviews.", tool_calls=[])],
                  parallel=5)
    events = []
    messages = await run_agent("review all four", llm, _reg(runner), events.append,
                               verify_before_done=False)
    assert probe.peak == 4, "four sub-agents started one per reply must run at once"
    heard = _reports(messages)
    assert sorted(h.splitlines()[1] for h in heard) == [f"Sub-agent finished: Review {r}"
                                                        for r in sorted(repos)]
    assert all("Status: finished" in h for h in heard)
    # every delegate call was answered at once, in the background
    results = [json.loads(m["content"]) for m in messages if m.get("role") == "tool"]
    assert [r["status"] for r in results] == ["started"] * 4
    said = [e.content for e in events if e.type == "assistant_message_complete"]
    assert said[0] == "Jeg venter på de fire reviews." and said[-1] == "Done."


async def test_the_run_waits_and_waiting_does_not_spend_the_step_budget():
    async def runner(task, playbook=None):
        await asyncio.sleep(0.05)
        return "ok"

    llm = _Seeing([AssistantTurn(content="", tool_calls=[_delegate("c1", "Review api")]),
                   AssistantTurn(content="Waiting.", tool_calls=[])], parallel=2)
    events = []
    await run_agent("go", llm, _reg(runner), events.append, max_steps=2, verify_before_done=False)
    assert not [e for e in events if e.type == "run_error"], "a wait must not count as a step"
    assert [e.content for e in events if e.type == "assistant_message_complete"][-1] == "Done."
    assert len(_reports(llm.seen[-1])) == 1


async def test_a_report_never_lands_between_a_call_and_its_result():
    class _SlowArgs(BaseModel):
        x: str = ""

    class _Slow(Tool):
        name, description, args_model = "slow", "slow", _SlowArgs

        async def run(self, args):
            await asyncio.sleep(0.1)
            return {"ok": True}

    async def runner(task, playbook=None):
        return "quick"                     # finishes while `slow` still runs, mid-turn

    llm = _Seeing([AssistantTurn(content="", tool_calls=[_delegate("c1", "Review api"),
                                                          ToolCall("c2", "slow", "{}")])],
                  parallel=2)
    messages = await run_agent("go", llm, _reg(runner, _Slow()), lambda e: None,
                               verify_before_done=False)
    roles = [(m.get("role"), m.get("tool_call_id") or (m.get("content") or "")[:26]) for m in messages]
    i_slow = roles.index(("tool", "c2"))
    i_rep = next(i for i, (_, c) in enumerate(roles) if c == TAG[:26])
    assert i_rep > i_slow


async def test_a_report_that_lands_during_the_final_reply_is_heard_before_the_end():
    async def runner(task, playbook=None):
        await asyncio.sleep(0.02)          # ends inside the 0.05 s the next reply takes
        return "late findings"

    class _Late(_Seeing):
        async def complete(self, messages, tools, **kw):
            if len(self.seen) == 1:
                await asyncio.sleep(0.05)   # the sub-agent finishes while this reply is written
            return await super().complete(messages, tools, **kw)

    llm = _Late([AssistantTurn(content="", tool_calls=[_delegate("c1", "Review api")]),
                 AssistantTurn(content="All done.", tool_calls=[])], parallel=2)
    events = []
    await run_agent("go", llm, _reg(runner), events.append, verify_before_done=False)
    assert any("late findings" in r for r in _reports(llm.seen[-1]))
    assert [e.content for e in events if e.type == "assistant_message_complete"][-1] == "Done."


async def test_stop_while_waiting_cancels_every_sub_agent():
    cancelled = []

    async def runner(task, playbook=None):
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            cancelled.append(task)
            raise

    stop = {"now": False}
    llm = _Seeing([AssistantTurn(content="", tool_calls=[_delegate("c1", "a")]),
                   AssistantTurn(content="", tool_calls=[_delegate("c2", "b")]),
                   AssistantTurn(content="Waiting.", tool_calls=[])], parallel=4)
    asyncio.get_running_loop().call_later(0.2, lambda: stop.update(now=True))
    await asyncio.wait_for(run_agent("go", llm, _reg(runner), lambda e: None,
                                     should_stop=lambda: stop["now"], verify_before_done=False),
                           timeout=5)
    assert sorted(cancelled) == ["a", "b"]


async def test_stop_at_the_top_of_a_step_cancels_every_background_sub_agent():
    cancelled = []

    async def runner(task, playbook=None):
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            cancelled.append(task)
            raise

    calls = {"n": 0}

    def should_stop():
        calls["n"] += 1
        return calls["n"] > 3            # after the first delegate is under way

    llm = _Seeing([AssistantTurn(content="", tool_calls=[_delegate(f"c{i}", f"t{i}")])
                   for i in range(5)], parallel=4, think_s=0.01)
    await asyncio.wait_for(run_agent("go", llm, _reg(runner), lambda e: None,
                                     should_stop=should_stop, verify_before_done=False), timeout=5)
    assert cancelled, "a sub-agent of a stopped run must not keep working"


async def test_max_steps_exit_cancels_what_is_left():
    began, cancelled = [], []

    async def runner(task, playbook=None):
        began.append(task)
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            cancelled.append(task)
            raise

    llm = _Seeing([AssistantTurn(content="", tool_calls=[_delegate(f"c{i}", f"t{i}")])
                   for i in range(5)], parallel=4, think_s=0.01)
    events = []
    await asyncio.wait_for(run_agent("go", llm, _reg(runner), events.append, max_steps=2,
                                     verify_before_done=False), timeout=5)
    assert any(e.type == "run_error" for e in events)
    assert began and sorted(cancelled) == sorted(began)   # all that began were stopped
    await asyncio.sleep(0.05)
    assert sorted(began) == sorted(cancelled), "nothing may start after the run has ended"


async def test_the_same_delegate_twice_starts_one_sub_agent():
    started = []

    async def runner(task, playbook=None):
        started.append(task)
        await asyncio.sleep(0.05)          # still running when the same call comes again
        return "ok"

    same = [AssistantTurn(content="", tool_calls=[_delegate(f"c{i}", "Review api")]) for i in range(2)]
    llm = _Seeing(same, parallel=4)
    messages = await run_agent("go", llm, _reg(runner), lambda e: None, verify_before_done=False)
    assert started == ["Review api"]
    # The second is told the truth: it is still running and one report will come — not the repeat
    # guard's "you have already received the same result", which no one had yet.
    results = [json.loads(m["content"]) for m in messages if m.get("role") == "tool"]
    assert [r.get("status") for r in results] == ["started", "already_running"]


async def test_a_bad_delegate_call_answers_with_its_error_and_starts_nothing():
    started = []

    async def runner(task, playbook=None):
        started.append(task)
        return "ok"

    llm = _Seeing([AssistantTurn(content="", tool_calls=[ToolCall("c1", "delegate", '{"tasks": 7}')])],
                  parallel=4)
    messages = await run_agent("go", llm, _reg(runner), lambda e: None, verify_before_done=False)
    [res] = [json.loads(m["content"]) for m in messages if m.get("role") == "tool"]
    assert res["ok"] is False and "invalid arguments" in res["error"]
    assert started == [] and _reports(messages) == []



def test_the_cli_line_says_where_a_background_delegate_is():
    tc = _delegate("c1", "Review api")
    assert _summarize({"ok": True, "background": True, "status": "started"}, tc) == "started in the background"
    assert _summarize({"ok": True, "background": True, "status": "queued"}, tc) == "queued — starts when a slot frees"
    assert _summarize({"ok": True, "background": True, "status": "waiting", "waiting_for": 2}, tc) \
        == "waits for 2 writers to finish"


def test_the_model_is_told_delegate_returns_at_once():
    d = DelegateTool().json_schema()["function"]
    assert "background" in d["description"].lower() and "end your reply" in d["description"]
    assert "one after another" not in d["parameters"]["properties"]["tasks"]["description"]


async def test_polling_a_running_delegate_waits_instead_of_killing_it():
    """Review I2: a weak model re-sends the same delegate to "check on it". Each answered at once
    with already_running counted toward the repeat breaker, which aborted the run after six and
    cancelled the working sub-agent. A turn of only already_running is a wait."""
    cancelled = []

    async def runner(task, playbook=None):
        try:
            await asyncio.sleep(0.3)
        except asyncio.CancelledError:
            cancelled.append(task)
            raise
        return "found it"

    polls = [AssistantTurn(content="", tool_calls=[_delegate(f"c{i}", "Review api")]) for i in range(7)]
    llm = _Seeing(polls, parallel=2, think_s=0.01)
    events = []
    await asyncio.wait_for(run_agent("go", llm, _reg(runner), events.append,
                                     verify_before_done=False), timeout=10)
    assert cancelled == [], "a poll must never cancel the sub-agent it polls"
    assert any("found it" in r for msgs in llm.seen for r in _reports(msgs))


async def test_a_tool_row_says_started_only_once_its_sub_agent_has_begun():
    """Review I4: a queued call's row said "Queued" for good when Stop came before it began. Its
    one result now arrives when it begins — or, if it never does, says it stopped before it started."""
    stop = {"now": False}

    async def runner(task, playbook=None):
        await asyncio.sleep(10)

    llm = _Seeing([AssistantTurn(content="", tool_calls=[_delegate("c1", "a"), _delegate("c2", "b")]),
                   AssistantTurn(content="Waiting.", tool_calls=[])], parallel=1, think_s=0.01)
    asyncio.get_running_loop().call_later(0.2, lambda: stop.update(now=True))
    events = []
    await asyncio.wait_for(run_agent("go", llm, _reg(runner), events.append,
                                     should_stop=lambda: stop["now"], verify_before_done=False),
                           timeout=5)
    results = [e for e in events if e.type == "tool_call_result"]
    assert sorted(e.id for e in results) == ["c1", "c2"]          # one result per call, no more
    by_id = {e.id: e for e in results}
    assert by_id["c1"].result["status"] == "started"
    assert by_id["c2"].ok is False and by_id["c2"].summary == "Stopped before it started."


class _HoldsUntilDone(_Seeing):
    """Releases `hold` when it writes its last scripted reply: every delegate has been started by
    then, so the ones that began are still running when the later ones are asked for."""

    def __init__(self, turns, hold, **kw):
        super().__init__(turns, **kw)
        self.hold = hold

    async def complete(self, messages, tools, **kw):
        if len(self.turns) <= 1:
            self.hold.set()
        return await super().complete(messages, tools, **kw)


def _four_then_wait():
    return ([AssistantTurn(content="", tool_calls=[_delegate(f"c{i}", f"Review {r}")])
             for i, r in enumerate(["api", "render", "socket", "site"])]
            + [AssistantTurn(content="Waiting.", tool_calls=[])])


async def test_four_background_sub_agents_on_four_slots_leave_one_for_the_main_agent():
    """11/10, llm-server.local: parallel = 4 started four background sub-agents while the main agent
    kept calling the same server — five conversations on four slots. The server keeps each one's
    prompt cache in a slot, so they evicted each other and every 70k-token prompt was prefilled
    from scratch (~44 s each). The main agent keeps one slot; the fourth sub-agent queues."""
    hold = asyncio.Event()

    async def runner(task, playbook=None):
        await hold.wait()
        return "ok"

    llm = _HoldsUntilDone(_four_then_wait(), hold, parallel=4, think_s=0.01)
    messages = await asyncio.wait_for(run_agent("go", llm, _reg(runner), lambda e: None,
                                                verify_before_done=False), timeout=5)
    results = [json.loads(m["content"]) for m in messages if m.get("role") == "tool"]
    assert [r["status"] for r in results] == ["started"] * 3 + ["queued"]
    assert len(_reports(messages)) == 4, "the queued one still runs and reports"


async def test_sub_agents_on_another_server_get_all_of_its_slots():
    """The main agent's calls go elsewhere: nothing of the sub-agents' server is its."""
    hold = asyncio.Event()

    async def runner(task, playbook=None):
        await hold.wait()
        return "ok"

    llm = _HoldsUntilDone(_four_then_wait(), hold, parallel=4, think_s=0.01)
    reg = _reg(runner)
    reg.get("delegate").subagent_server = ModelServer("t-exec", "Exec", "http://t-exec.invalid",
                                                      "", 4)
    messages = await asyncio.wait_for(run_agent("go", llm, reg, lambda e: None,
                                                verify_before_done=False), timeout=5)
    results = [json.loads(m["content"]) for m in messages if m.get("role") == "tool"]
    assert [r["status"] for r in results] == ["started"] * 4


# ── session 9d8674e1 (2026-10-11): a four-repo review ───────────────────────────────────────

async def test_a_review_of_another_repository_starts_beside_a_writer_in_the_api():
    """The writer in acme-api held both reviews of other repositories as "waiting". The
    engine tells the delegate tool which repositories a task names (`repos_of`)."""
    release = asyncio.Event()

    async def runner(task, playbook=None):
        if "api" in task:
            await release.wait()
        return "ok"

    reg = _reg(runner)
    reg.get("delegate").repos_of = lambda text: [r for r in ("/r/api", "/r/site") if r in text]
    llm = _Seeing([AssistantTurn(content="", tool_calls=[
        ToolCall("w", "delegate", json.dumps({"tasks": ["Read-only review of /r/api"]})),
        _delegate("r", "Review /r/site")])], parallel=4, think_s=0.01)
    asyncio.get_running_loop().call_later(0.2, release.set)
    messages = await asyncio.wait_for(run_agent("go", llm, reg, lambda e: None,
                                                verify_before_done=False), timeout=5)
    said = {m["tool_call_id"]: json.loads(m["content"])["status"]
            for m in messages if m.get("role") == "tool"}
    assert said == {"w": "started", "r": "started"}


async def test_a_waiting_rows_says_so_until_its_sub_agent_begins():
    release = asyncio.Event()

    async def runner(task, playbook=None):
        if task.startswith("Fix"):
            await release.wait()
        return "ok"

    llm = _Seeing([AssistantTurn(content="", tool_calls=[
        ToolCall("w", "delegate", json.dumps({"tasks": ["Fix the login"]})),
        _delegate("r", "Review the login")])], parallel=4, think_s=0.01)
    asyncio.get_running_loop().call_later(0.2, release.set)
    events = []
    await asyncio.wait_for(run_agent("go", llm, _reg(runner), events.append,
                                     verify_before_done=False), timeout=5)
    r = [e for e in events if getattr(e, "id", None) == "r"
         and e.type in ("tool_call_progress", "tool_call_result")]
    assert [e.type for e in r] == ["tool_call_progress", "tool_call_result"]
    assert r[0].text == "waiting for: Fix the login" and r[0].waiting is True
    assert r[1].result["status"] == "started"


async def test_a_delegate_with_tasks_as_one_string_starts_its_sub_agent():
    ran = []

    async def runner(task, playbook=None):
        ran.append(task)
        return "ok"

    llm = _Seeing([AssistantTurn(content="", tool_calls=[
        ToolCall("c1", "delegate", json.dumps({"tasks": "Review /r/site", "playbook": "review"}))])],
        parallel=4)
    messages = await asyncio.wait_for(run_agent("go", llm, _reg(runner), lambda e: None,
                                                verify_before_done=False), timeout=5)
    assert ran == ["Review /r/site"]
    assert [json.loads(m["content"])["status"] for m in messages if m.get("role") == "tool"] == ["started"]


# ── session 6bacac55 (2026-10-16): three tasks spelled inside one string ─────────────────────

def _observed_args():
    from pathlib import Path
    return json.loads((Path(__file__).parent / "fixtures" / "delegate_tasks_one_json_string.json")
                      .read_text())


async def test_three_tasks_spelled_in_one_string_start_three_and_the_result_names_them():
    """One sub-agent started, its result said `"task": "["`, and the model waited for three."""
    ran = []

    async def runner(task, playbook=None):
        ran.append(task)
        return "ok"

    args = _observed_args()
    spelled = json.loads(args["tasks"][0], strict=False)
    llm = _Seeing([AssistantTurn(content="", tool_calls=[
        ToolCall("c1", "delegate", json.dumps(args))])], parallel=4)
    messages = await asyncio.wait_for(run_agent("go", llm, _reg(runner), lambda e: None,
                                                verify_before_done=False), timeout=5)
    assert sorted(ran) == sorted(spelled)
    results = [json.loads(m["content"]) for m in messages if m.get("role") == "tool"]
    assert [r["status"] for r in results] == ["started"] * 3
    assert [r["task"] for r in results] == [t.splitlines()[0] for t in spelled]
    said = results[-1]["sub_agents"]
    assert said.startswith("3 sub-agents started: ")
    at = [said.index(t[:60]) for t in spelled]
    assert at == sorted(at), "each started task's title, in the order started"


async def test_a_normal_list_starts_each_and_the_last_result_counts_them():
    async def runner(task, playbook=None):
        return "ok"

    llm = _Seeing([AssistantTurn(content="", tool_calls=[ToolCall("c1", "delegate", json.dumps(
        {"tasks": ["Review /r/api", "Review /r/site"], "playbook": "review"}))])], parallel=4)
    messages = await asyncio.wait_for(run_agent("go", llm, _reg(runner), lambda e: None,
                                                verify_before_done=False), timeout=5)
    results = [json.loads(m["content"]) for m in messages if m.get("role") == "tool"]
    assert [(r["status"], r["task"]) for r in results] == [("started", "Review /r/api"),
                                                            ("started", "Review /r/site")]
    assert results[-1]["sub_agents"] == "2 sub-agents started: Review /r/api; Review /r/site"


async def test_three_task_objects_start_three_with_their_playbook():
    """Session 6bacac55 (2026-10-15 15:51:26): a list of `{"playbook", "tasks"}` objects was refused."""
    from pathlib import Path
    args = json.loads((Path(__file__).parent / "fixtures" / "delegate_tasks_list_of_objects.json")
                      .read_text())
    ran = []

    async def runner(task, playbook=None):
        ran.append((task, playbook))
        return "ok"

    llm = _Seeing([AssistantTurn(content="", tool_calls=[
        ToolCall("c1", "delegate", json.dumps(args))])], parallel=4)
    messages = await asyncio.wait_for(run_agent("go", llm, _reg(runner), lambda e: None,
                                                verify_before_done=False), timeout=5)
    want = [item["tasks"][0] for item in args["tasks"]]
    assert sorted(ran) == sorted((t, "review") for t in want)
    results = [json.loads(m["content"]) for m in messages if m.get("role") == "tool"]
    assert [r["status"] for r in results] == ["started"] * 3
    assert results[-1]["sub_agents"].startswith("3 sub-agents started: ")


async def test_the_count_is_said_when_the_replys_last_delegate_is_skipped_as_a_repeat():
    """The line went on the reply's last background call only when that call ran. One skipped as a
    repeat (its third time) started nothing and said nothing about the ones before it."""
    async def runner(task, playbook=None):
        return "ok"

    def one(cid, *tasks):
        return AssistantTurn(content="", tool_calls=[ToolCall(cid, "delegate", json.dumps(
            {"tasks": list(tasks), "playbook": "review"}))])

    llm = _Seeing([one("c1", "Review /r/api"), one("c2", "Review /r/site"),
                   one("c3", "Review /r/api"), one("c4", "Review /r/docs", "Review /r/api")],
                  parallel=4, think_s=0.05)
    messages = await asyncio.wait_for(run_agent("go", llm, _reg(runner), lambda e: None,
                                                verify_before_done=False), timeout=5)
    last = {m["tool_call_id"]: json.loads(m["content"]) for m in messages if m.get("role") == "tool"}
    assert last["c4_1"]["status"] == "started"
    assert last["c4_2"].get("repeated") is True, "the precondition: the third time is skipped"
    assert last["c4_2"]["sub_agents"] == ("2 sub-agents asked for: Review /r/docs (started); "
                                          "Review /r/api (not started: a repeat)")
