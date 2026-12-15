"""Several sub-agents asked for in one turn run at the same time.

A turn's tool calls used to run one after another, so three `research` delegates on a server with
several parallel slots ran three sub-agents back to back while the slots stood empty. Every valid
`delegate` call now starts its sub-agent in the background and answers at once (agent/background.py;
spec docs/superpowers/specs/2026-10-09-background-sub-agents-design.md); its report reaches the model
later as a `[Glyph · subagent_report]` message. These tests hold the rules that path must keep:

* at most the parent run's server `parallel` at once; no server (or one slot) → one at a time;
* every call's result reaches the transcript, and the events, in the order the model asked; the
  reports arrive in the order the sub-agents finished;
* a delegate is taken out of the turn's own concurrency analysis: any other call in the turn
  follows the ordinary rules, and a writer runs beside the rest, told it shares the checkout;
* the same sub-task asked again while it runs starts no second sub-agent;
* a failure in one sub-agent is that sub-agent's report; stop cancels every sub-agent;
* a read-only playbook's sub-agent is read-only in fact (its registry cannot write), and each of
  several concurrent sub-agents' events carries ITS OWN delegation id.
"""
import asyncio
import json
import os
import time

import pytest

from glyph.agent.llm import AssistantTurn, ToolCall
from glyph.agent.loop import run_agent
from glyph.builtin.tools import DelegateArgs, DelegateTool
from glyph.model_servers import ModelServer
from glyph.tools.base import Tool, ToolRegistry
from pydantic import BaseModel


def _server(parallel):
    return ModelServer("test-parallel", "Test", "http://test-parallel.invalid", "", parallel)


class _SeqLLM:
    """Plays the parent's turns in order; `parallel` gives it a server with that many slots."""

    def __init__(self, turns, parallel=None):
        self.turns = list(turns)
        if parallel is not None:
            self.server = _server(parallel)

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None,
                       **kw):
        return self.turns.pop(0) if self.turns else AssistantTurn(content="Done.", tool_calls=[])


def _delegate(cid, task, playbook="research"):
    args = {"task": task}
    if playbook is not None:
        args["playbook"] = playbook
    return ToolCall(cid, "delegate", json.dumps(args))


class _NoteArgs(BaseModel):
    text: str = ""


class _Note(Tool):
    """A tool that is not a read-only delegate — any such call keeps the turn sequential."""
    name = "note"
    description = "note"
    args_model = _NoteArgs

    def __init__(self, probe):
        self.probe = probe

    async def run(self, args):
        async with self.probe.running():
            await asyncio.sleep(0.02)
        return {"ok": True}


class _Probe:
    """Counts how many runner calls are in flight at once."""

    def __init__(self):
        self.now = 0
        self.peak = 0

    def running(self):
        probe = self

        class _Ctx:
            async def __aenter__(self_):
                probe.now += 1
                probe.peak = max(probe.peak, probe.now)

            async def __aexit__(self_, *exc):
                probe.now -= 1
        return _Ctx()


def _registry(runner, *extra):
    d = DelegateTool()
    d.runner = runner
    return ToolRegistry([d, *extra])


def _tool_results(messages):
    """The (tool_call_id, parsed content) of every tool result in the transcript, in order."""
    return [(m["tool_call_id"], json.loads(m["content"])) for m in messages if m.get("role") == "tool"]


TAG = "[Glyph · subagent_report]\n"


def _reports(messages):
    """Every sub-agent report the model was told, in the order it was told them."""
    return [m["content"] for m in messages if m.get("role") == "user"
            and isinstance(m.get("content"), str) and m["content"].startswith(TAG)]


def _report_of(messages, task):
    """The one report about `task` (its `Sub-agent finished:` line names it)."""
    [hit] = [r for r in _reports(messages) if r.splitlines()[1] == f"Sub-agent finished: {task}"]
    return hit


# ── the read-only question ───────────────────────────────────────────────────────────────────


def test_research_is_the_one_read_only_playbook():
    d = DelegateTool()
    assert d.is_read_only(DelegateArgs(task="t", playbook="research"))
    assert d.is_read_only(DelegateArgs(task="t", playbook=" Research "))
    assert not d.is_read_only(DelegateArgs(task="t", playbook="review"))   # it runs the tests
    assert not d.is_read_only(DelegateArgs(task="t", playbook="implement"))
    assert not d.is_read_only(DelegateArgs(task="t", playbook="design"))
    assert not d.is_read_only(DelegateArgs(task="t"))            # a plain sub-agent can write
    assert not d.is_read_only(DelegateArgs(task="t", playbook="nonsense"))


# ── concurrency ──────────────────────────────────────────────────────────────────────────────


async def test_three_read_only_delegates_on_three_slots_overlap_and_report_in_order():
    arrived = []
    all_in = asyncio.Event()
    overlapped = []

    async def runner(task, playbook=None):
        arrived.append(task)
        if len(arrived) == 3:
            all_in.set()
        try:
            await asyncio.wait_for(all_in.wait(), timeout=2)   # a barrier: only passes if all 3 run
            overlapped.append(task)
        except asyncio.TimeoutError:
            pass
        # finish in REVERSE order: c before b before a
        await asyncio.sleep({"a": 0.09, "b": 0.05, "c": 0.01}[task])
        return f"found {task}"

    llm = _SeqLLM([AssistantTurn(content="", tool_calls=[
        _delegate("c1", "a"), _delegate("c2", "b"), _delegate("c3", "c")])], parallel=4)
    events = []
    messages = await run_agent("go", llm, _registry(runner), events.append, verify_before_done=False)

    assert sorted(overlapped) == ["a", "b", "c"], "all three sub-agents must be running at once"
    results = _tool_results(messages)
    assert [cid for cid, _ in results] == ["c1", "c2", "c3"]            # the order asked, not finish order
    assert [(r["background"], r["status"]) for _, r in results] == [(True, "started")] * 3
    kinds = [(e.type, e.id) for e in events if e.type in ("tool_call_start", "tool_call_result")]
    assert [k for k in kinds if k[0] == "tool_call_result"] == [
        ("tool_call_result", "c1"), ("tool_call_result", "c2"), ("tool_call_result", "c3")]
    # each sub-agent's own findings reach the model as its report, in the order they FINISHED
    heard = _reports(messages)
    assert [h.splitlines()[1] for h in heard] == [f"Sub-agent finished: {t}" for t in ("c", "b", "a")]
    assert all(f"found {t}" in _report_of(messages, t) for t in "abc")


async def test_concurrency_is_bounded_by_the_servers_slots():
    probe = _Probe()

    async def runner(task, playbook=None):
        async with probe.running():
            await asyncio.sleep(0.03)
        return task

    calls = [_delegate(f"c{i}", f"t{i}") for i in range(5)]
    llm = _SeqLLM([AssistantTurn(content="", tool_calls=calls)], parallel=3)
    messages = await run_agent("go", llm, _registry(runner), lambda e: None, verify_before_done=False)
    assert probe.peak == 2, "three slots: two sub-agents, one kept for the orchestrator"
    assert [cid for cid, _ in _tool_results(messages)] == [f"c{i}" for i in range(5)]


@pytest.mark.parametrize("parallel", [None, 1])
async def test_no_server_or_one_slot_stays_sequential(parallel):
    probe = _Probe()

    async def runner(task, playbook=None):
        async with probe.running():
            await asyncio.sleep(0.02)
        return task

    llm = _SeqLLM([AssistantTurn(content="", tool_calls=[
        _delegate("c1", "a"), _delegate("c2", "b"), _delegate("c3", "c")])], parallel=parallel)
    await run_agent("go", llm, _registry(runner), lambda e: None, verify_before_done=False)
    assert probe.peak == 1


async def test_a_writing_delegate_runs_beside_the_others_and_is_told_it_shares_the_checkout():
    """A writer used to keep its whole turn sequential. Every delegate now starts in the background
    (spec §3, "all at once"): a plain writer runs in the person's checkout beside the others, and
    its started result says so, at the point of use. (A review still waits for it:
    test_background_delegations::test_a_review_waits_for_every_writer_started_before_it.)"""
    all_in = asyncio.Barrier(3)
    overlapped = []

    async def runner(task, playbook=None):
        try:
            async with asyncio.timeout(2):
                await all_in.wait()              # a barrier: only passes if all 3 run at once
            overlapped.append(task)
        except TimeoutError:
            pass
        return task

    llm = _SeqLLM([AssistantTurn(content="", tool_calls=[
        _delegate("c1", "a"), _delegate("c2", "b", "implement"), _delegate("c3", "c")])], parallel=4)
    events = []
    messages = await run_agent("go", llm, _registry(runner), events.append, verify_before_done=False)
    assert sorted(overlapped) == ["a", "b", "c"], "the writer runs at once with the two reads"
    results = _tool_results(messages)
    assert [cid for cid, _ in results] == ["c1", "c2", "c3"]
    assert [r["status"] for _, r in results] == ["started"] * 3
    notes = {cid: r["note"] for cid, r in results}
    assert "same checkout" in notes["c2"]
    assert "same checkout" not in notes["c1"] and "same checkout" not in notes["c3"]
    assert sorted(h.splitlines()[1] for h in _reports(messages)) == [
        f"Sub-agent finished: {t}" for t in "abc"]


async def test_a_review_runs_beside_reads_and_other_reviews():
    """26/9: a four-repository review ran its sub-agents one after another — `review` kept every
    turn sequential. Its reason (it must see what a writer beside it lands) needs a writer."""
    probe = _Probe()

    async def runner(task, playbook=None):
        async with probe.running():
            await asyncio.sleep(0.05)
        return task

    llm = _SeqLLM([AssistantTurn(content="", tool_calls=[
        _delegate("c1", "a", "review"), _delegate("c2", "b", "review"), _delegate("c3", "c")])], parallel=4)
    await run_agent("go", llm, _registry(runner), lambda e: None, verify_before_done=False)
    assert probe.peak == 3


def test_a_review_beside_a_branch_writer_keeps_the_turn_in_order():
    from glyph.agent.loop import _concurrent_kinds
    d = DelegateTool()
    d.runner = lambda *a: None
    d.branching = lambda: True                 # the tree may branch: implement is a "branch" writer
    reg = ToolRegistry([d])
    calls = [_delegate("c1", "a", "implement"), _delegate("c2", "b", "review")]
    assert _concurrent_kinds(calls, reg, {}, 3) is None
    assert _concurrent_kinds([_delegate("c1", "a", "implement"), _delegate("c2", "b", "implement")],
                             reg, {}, 3) == {"c1": "branch", "c2": "branch"}


async def test_another_tool_in_the_turn_takes_the_ordinary_path_beside_background_delegates():
    """A delegate is taken out of the turn's concurrency analysis (it answers at once); the turn's
    other call follows the ordinary rules — alone, it runs in order, its start then its result."""
    probe = _Probe()

    async def runner(task, playbook=None):
        async with probe.running():
            await asyncio.sleep(0.02)
        return task

    llm = _SeqLLM([AssistantTurn(content="", tool_calls=[
        _delegate("c1", "a"), ToolCall("c2", "note", "{}"), _delegate("c3", "c")])], parallel=3)
    events = []
    messages = await run_agent("go", llm, _registry(runner, _Note(probe)), events.append,
                               verify_before_done=False)
    results = dict(_tool_results(messages))
    assert list(results) == ["c1", "c2", "c3"]
    assert results["c2"] == {"ok": True}
    assert (results["c1"]["status"], results["c3"]["status"]) == ("started", "started")
    kinds = [(e.type, e.id) for e in events if e.type in ("tool_call_start", "tool_call_result")]
    # each call has ONE result, after its own start; a delegate's row gets it when its sub-agent
    # begins — which may be while the ordinary call beside it runs
    assert sorted(cid for t, cid in kinds if t == "tool_call_result") == ["c1", "c2", "c3"]
    for cid in ("c1", "c2", "c3"):
        assert kinds.index(("tool_call_start", cid)) < kinds.index(("tool_call_result", cid))
    assert sorted(h.splitlines()[1] for h in _reports(messages)) == [
        "Sub-agent finished: a", "Sub-agent finished: c"]


async def test_a_repeat_of_a_running_delegation_starts_nothing_and_says_it_is_running():
    """The same delegation again while the first still runs starts no second sub-agent — one run,
    one report — and is told so (`already_running`), not the repeat guard's "you already received
    the same result", which no one had yet."""
    ran = []

    async def runner(task, playbook=None):
        ran.append(task)
        await asyncio.sleep(0.1)                  # still running when the same call comes again
        return task

    llm = _SeqLLM([
        AssistantTurn(content="", tool_calls=[_delegate("c1", "a")]),
        AssistantTurn(content="", tool_calls=[_delegate("c2", "a"), _delegate("c3", "b")]),
    ], parallel=3)
    messages = await run_agent("go", llm, _registry(runner), lambda e: None, verify_before_done=False)
    assert sorted(ran) == ["a", "b"]
    results = dict(_tool_results(messages))
    assert (results["c1"]["status"], results["c3"]["status"]) == ("started", "started")
    assert results["c2"]["ok"] is True and results["c2"]["status"] == "already_running"
    assert sorted(h.splitlines()[1] for h in _reports(messages)) == [
        "Sub-agent finished: a", "Sub-agent finished: b"]


async def test_a_duplicate_within_the_turn_starts_one_sub_agent():
    """The same call twice in one reply: the second starts nothing and says the first is running."""
    ran = []

    async def runner(task, playbook=None):
        ran.append(task)
        await asyncio.sleep(0.02)
        return task

    llm = _SeqLLM([AssistantTurn(content="", tool_calls=[
        _delegate("c1", "a"), _delegate("c2", "a"), _delegate("c3", "b")])], parallel=3)
    messages = await run_agent("go", llm, _registry(runner), lambda e: None,
                               verify_before_done=False)
    assert sorted(ran) == ["a", "b"]
    results = _tool_results(messages)
    assert [cid for cid, _ in results] == ["c1", "c2", "c3"]
    assert (results[0][1]["status"], results[2][1]["status"]) == ("started", "started")
    assert results[1][1]["status"] == "already_running"                       # not run again
    assert len(_reports(messages)) == 2


async def test_one_failing_sub_agent_is_its_own_failed_report_and_the_others_succeed():
    async def runner(task, playbook=None):
        await asyncio.sleep(0.01)
        if task == "b":
            raise RuntimeError("boom")
        return f"found {task}"

    llm = _SeqLLM([AssistantTurn(content="", tool_calls=[
        _delegate("c1", "a"), _delegate("c2", "b"), _delegate("c3", "c")])], parallel=4)
    events = []
    messages = await run_agent("go", llm, _registry(runner), events.append,
                               verify_before_done=False)
    assert [r["status"] for _, r in _tool_results(messages)] == ["started"] * 3
    a, b, c = (_report_of(messages, t) for t in "abc")
    assert "Status: finished" in a and "found a" in a
    assert "Status: finished" in c and "found c" in c
    assert "Status: failed" in b and "boom" in b
    assert any(e.type == "assistant_message_complete" and e.content == "Done."
               for e in events)                            # the run went on to its answer


async def test_stop_cancels_every_sub_agent():
    started, cancelled = [], []
    stop = {"now": False}

    async def runner(task, playbook=None):
        started.append(task)
        if len(started) == 3:
            stop["now"] = True
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.append(task)
            raise
        return task

    llm = _SeqLLM([AssistantTurn(content="", tool_calls=[
        _delegate("c1", "a"), _delegate("c2", "b"), _delegate("c3", "c")])], parallel=4)
    events = []
    t0 = time.monotonic()
    messages = await asyncio.wait_for(
        run_agent("go", llm, _registry(runner), events.append, verify_before_done=False,
                  should_stop=lambda: stop["now"]),
        timeout=10)
    assert time.monotonic() - t0 < 5
    assert sorted(started) == ["a", "b", "c"]
    assert sorted(cancelled) == ["a", "b", "c"]                   # each that began was cancelled
    results = _tool_results(messages)
    assert [cid for cid, _ in results] == ["c1", "c2", "c3"]     # every call still has its result
    assert all(r["status"] == "started" for _, r in results)     # true when it was said
    assert _reports(messages) == []                              # nothing finished, nothing told
    assert any(e.type == "assistant_message_complete" and "Stopped" in e.content for e in events)
    await asyncio.sleep(0.05)
    assert sorted(cancelled) == sorted(started), "no sub-agent outlives the run"


async def test_a_cancelled_parent_cancels_its_branches():
    started, cancelled = [], []

    async def runner(task, playbook=None):
        started.append(task)
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.append(task)
            raise
        return task

    llm = _SeqLLM([AssistantTurn(content="", tool_calls=[
        _delegate("c1", "a"), _delegate("c2", "b")])], parallel=3)
    run = asyncio.create_task(run_agent("go", llm, _registry(runner), lambda e: None,
                                        verify_before_done=False))
    for _ in range(100):
        if len(started) == 2:
            break
        await asyncio.sleep(0.01)
    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run
    assert sorted(cancelled) == ["a", "b"]


# ── the engine: read-only in fact, and each sub-agent's events carry its own id ───────────────

from glyph.agent.engine import Engine, WorkItem, READ_ONLY_SUB_AGENT_TOOLS   # noqa: E402
from glyph.builtin.tools import FilesTool                                      # noqa: E402
from glyph.persistence.db import Database                                      # noqa: E402


class _NullStore:
    def render_context(self, disabled=None): return ""
    def list_skills(self): return []
    def read_memory(self): return {"global": [], "project": []}
    def context_facts(self, disabled=None): return [], 0


class _Named(Tool):
    """A stand-in for a tool that can write (shell, python) or one with a read-only switch
    (browser) — only its name and that switch matter here."""
    description = "stand-in"
    args_model = _NoteArgs

    def __init__(self, name):
        self.name = name
        self.read_only = False

    async def run(self, args):
        return {"ok": True}


def _first_user(messages) -> str:
    for m in messages:
        if m.get("role") == "user" and isinstance(m.get("content"), str):
            return m["content"]
    return ""


class _RoutingLLM:
    """One client for the orchestrator and every sub-agent (as when no execution model is set).
    The orchestrator asks for `calls` once, then answers; a sub-agent — told apart by the task it
    was handed — waits until all `barrier` sub-agents are inside a model call, then reports."""

    def __init__(self, calls, parallel, barrier=0):
        self.calls = calls
        self.model = "m0"
        self.server = _server(parallel)
        self.barrier = barrier
        self.inside: list[str] = []
        self.all_in = asyncio.Event()
        self.asked = False

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None,
                       **kw):
        first = _first_user(messages)
        if first.startswith("look into "):
            name = first.removeprefix("look into ")
            self.inside.append(name)
            if len(self.inside) >= self.barrier:
                self.all_in.set()
            if self.barrier:
                await asyncio.wait_for(self.all_in.wait(), timeout=5)
            return AssistantTurn(content=f"found {name}", tool_calls=[])
        if not self.asked:
            self.asked = True
            return AssistantTurn(content="", tool_calls=self.calls)
        return AssistantTurn(content="Done.", tool_calls=[])


async def _engine_run(llm, *, tools=("delegate", "files", "shell", "python", "browser"), box=None,
                      context_limit=8192, working_dir=None, made_extra=None):
    d = await Database.connect(":memory:")
    await d.create_project("p1", "P")
    await d.create_session("s1", "p1", "S", kind="execution")
    if working_dir:
        await d.set_session_working_dir("s1", working_dir)
    events, registries = [], []

    def _factory(store, disabled):
        made = {"delegate": DelegateTool, "files": FilesTool, **(made_extra or {})}
        reg = ToolRegistry([made[n]() if n in made else _Named(n) for n in tools
                            if n not in (disabled or set())])
        registries.append(reg)
        return reg

    eng = Engine.__new__(Engine)
    if box is not None:
        box["e"] = eng
    eng.db = d
    eng.broadcast = lambda data: events.append(data)
    eng.store_factory = lambda pid, eid=None: _NullStore()
    eng.registry_factory = _factory
    eng.llm_factory = lambda model: llm
    eng.model_resolver = lambda session: ("m0", "")
    eng.embedder = None
    eng.process_manager = None
    eng.approvals = None
    eng.approval_required = None
    eng.context_limit = context_limit
    eng.context_resolver = None
    eng.prompt_router = None
    eng.step_limit = None
    eng.max_steps = 6
    eng.verify_enabled = None
    eng.reflect_enabled = None

    async def _no_history(*a, **k):
        return []
    eng._build_history = _no_history

    async def _no_persist(*a, **k):
        return None
    eng._persist = _no_persist
    eng._stop_sessions = set()
    eng._global_loaded = True
    eng._global_in = 0
    eng._global_out = 0
    eng._checkpoints = {}
    eng._llm_settings = {}
    await asyncio.wait_for(eng._run(WorkItem("s1", "p1", "Investigate", think=False)), timeout=20)
    return d, events, registries


async def test_three_concurrent_sub_agents_each_stamp_their_own_events():
    calls = [_delegate("c1", "look into a"), _delegate("c2", "look into b"),
             _delegate("c3", "look into c")]
    llm = _RoutingLLM(calls, parallel=4, barrier=3)
    d, events, _ = await _engine_run(llm)

    assert sorted(llm.inside) == ["a", "b", "c"] and llm.all_in.is_set()   # they ran at once
    rows = {r["task"]: r for r in await d.list_delegations("s1")}
    assert set(rows) == {"look into a", "look into b", "look into c"}
    for name in "abc":
        row = rows[f"look into {name}"]
        assert row["status"] == "done" and row["result"] == f"found {name}"
        said = [e for e in events if e.get("type") == "assistant_message_complete"
                and e.get("content") == f"found {name}"]
        assert said and all(e.get("delegation_id") == row["id"] for e in said), \
            f"sub-agent {name}'s answer must carry its own delegation id"
        started = [e for e in events if e.get("type") == "run_started"
                   and e.get("delegation_id") == row["id"]]
        assert len(started) == 1
    # the orchestrator's own steps are its own: never stamped with a sub-agent's id
    parent = [e for e in events if e.get("type") in ("tool_call_start", "tool_call_result")
              and e.get("id") in ("c1", "c2", "c3")]
    assert len(parent) == 6 and all(not e.get("delegation_id") for e in parent)
    for t in ("delegation_started", "delegation_complete"):
        assert all(not e.get("delegation_id") for e in events if e.get("type") == t)
    # the timeline keeps the order they were asked for
    seqs = [rows[f"look into {n}"]["seq"] for n in "abc"]
    assert seqs == sorted(seqs) and len(set(seqs)) == 3


async def test_a_research_sub_agent_cannot_write():
    llm = _RoutingLLM([_delegate("c1", "look into a", "research")], parallel=1)
    _, _, registries = await _engine_run(
        llm, tools=("delegate", "files", "shell", "python", "browser", "preview", "search"))
    sub = [r for r in registries if r.get("delegate") is None]
    assert len(sub) == 1
    names = set(sub[0].names())
    assert names <= READ_ONLY_SUB_AGENT_TOOLS
    assert "shell" not in names and "python" not in names
    assert "preview" not in names                         # starting the app is not reading
    assert sub[0].get("files").read_only is True
    assert sub[0].get("browser").read_only is True       # no download saved into the project


@pytest.mark.parametrize("playbook", ["implement", "design", None])
async def test_every_writing_playbooks_sub_agent_keeps_its_tools(playbook):
    llm = _RoutingLLM([_delegate("c1", "look into a", playbook)], parallel=1)
    _, _, registries = await _engine_run(llm)
    sub = [r for r in registries if r.get("delegate") is None][0]
    assert {"shell", "python", "files", "browser"} <= set(sub.names())
    assert sub.get("files").read_only is False
    assert sub.get("browser").read_only is False


async def test_a_review_sub_agent_runs_commands_but_writes_no_file():
    """A reviewer runs the test suite, so it keeps the shell and python — watched, report-only —
    while `files` refuses every write: a review reports, it does not change the project
    (session 4009c88d, 2026-10-11: "READ-ONLY" in the task text held nothing)."""
    llm = _RoutingLLM([_delegate("c1", "look into a", "review")], parallel=1)
    _, _, registries = await _engine_run(llm)
    sub = [r for r in registries if r.get("delegate") is None][0]
    assert {"shell", "python", "files", "browser"} <= set(sub.names())
    assert sub.get("files").read_only is True
    assert "only reviews" in sub.get("files").read_only_reason
    assert sub.get("browser").read_only is True
    for name in ("shell", "python"):
        watch = sub.get(name).watch
        assert watch is not None and watch.report_only is True


@pytest.mark.parametrize("playbook", ["implement", None])
async def test_every_delegate_and_the_main_run_share_one_ledger(playbook):
    llm = _RoutingLLM([_delegate("c1", "look into a", playbook)], parallel=1)
    _, _, registries = await _engine_run(llm)
    main = [r for r in registries if r.get("delegate") is not None][0]
    sub = [r for r in registries if r.get("delegate") is None][0]
    mw, sw = main.get("shell").watch, sub.get("shell").watch
    assert mw is not None and mw.actor == "main" and mw.report_only is False
    assert sw is not None and sw.actor != "main" and sw.report_only is False
    assert sw.ledger is mw.ledger
    assert main.get("python").watch.ledger is mw.ledger
    assert "look into a" in sw.who


class _CmdArgs(BaseModel):
    command: str = ""


class _WritingShell(Tool):
    """A shell stand-in that changes a real repository: `write <file>` or `restore <file>`."""
    name = "shell"
    description = "stand-in"
    args_model = _CmdArgs

    def __init__(self):
        self.watch = None
        self.cwd = None
        self.read_only = False

    async def run(self, args):
        import subprocess as sp

        async def go():
            verb, _, path = args.command.partition(" ")
            if verb == "write":
                with open(os.path.join(self.cwd, path), "w") as f:
                    f.write("changed\n")
            elif verb == "restore":
                sp.run(["git", "checkout", "--", path], cwd=self.cwd, check=True)
            return {"ok": True, "exit_code": 0, "stdout": "", "stderr": ""}
        if self.watch is None:
            return await go()
        return await self.watch.around(self.cwd, args.command, go)


class _ScriptedSubLLM:
    """The parent delegates one review; the sub-agent runs `script`'s shell commands, then reports."""

    def __init__(self, script):
        self.model = "m0"
        self.server = _server(1)
        self.script = list(script)
        self.asked = False
        self.seen: list[str] = []

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None,
                       **kw):
        if _first_user(messages).startswith("review "):
            done = sum(1 for m in messages if m.get("role") == "tool")
            self.seen += [m["content"] for m in messages if m.get("role") == "tool"][len(self.seen):]
            if done < len(self.script):
                return AssistantTurn(content="", tool_calls=[
                    ToolCall(f"s{done}", "shell", json.dumps({"command": self.script[done]}))])
            return AssistantTurn(content="reviewed: fine", tool_calls=[])
        if not self.asked:
            self.asked = True
            return AssistantTurn(content="", tool_calls=[_delegate("c1", "review site", "review")])
        return AssistantTurn(content="Done.", tool_calls=[])


def _git_repo(path):
    import subprocess as sp
    path.mkdir(parents=True, exist_ok=True)
    for args in (["init", "-q", "-b", "main"], ["config", "user.email", "t@example.com"],
                 ["config", "user.name", "T"]):
        sp.run(["git", *args], cwd=path, check=True)
    (path / "package.json").write_text("{}\n")
    sp.run(["git", "add", "package.json"], cwd=path, check=True)
    sp.run(["git", "commit", "-qm", "first"], cwd=path, check=True)
    return path


async def test_a_review_that_changed_and_restored_a_file_says_so_in_its_report(tmp_path):
    """The incident's shape end to end: change, restore, report. git reads clean at the end; the
    report still names the change, and the reviewer was told at the command that made it."""
    site = _git_repo(tmp_path / "site")
    llm = _ScriptedSubLLM(["write package.json", "restore package.json"])
    d, _, _ = await _engine_run(llm, working_dir=str(site),
                                made_extra={"shell": _WritingShell})
    row = (await d.list_delegations("s1"))[0]
    assert row["result"].startswith("reviewed: fine")
    assert "package.json" in row["result"] and "put back before it finished" in row["result"]
    assert any("changed_checkout" in c and "package.json" in c for c in llm.seen)


async def test_a_read_only_browser_refuses_a_download_before_it_starts():
    from glyph.tools.browser import BrowserArgs, BrowserTool
    b = BrowserTool()
    b.read_only = True

    async def _never(*a, **k):
        raise AssertionError("a refused download must not start a browser")
    b._ensure_page = _never
    out = await b.run(BrowserArgs(action="download", url="http://example.invalid/a.png"))
    assert out["ok"] is False and "read-only" in out["error"]


@pytest.mark.parametrize("playbook,label", [("research", "research"), ("Review", "review"),
                                            ("implement", "implement"), (None, ""),
                                            ("nonsense", "")])
async def test_a_delegations_start_names_its_playbook(playbook, label):
    """A client (the CLI, the web thread line) labels a sub-agent by what kind it is."""
    llm = _RoutingLLM([_delegate("c1", "look into a", playbook)], parallel=1)
    _, events, _ = await _engine_run(llm)
    started = [e for e in events if e.get("type") == "delegation_started"]
    assert [e.get("playbook") for e in started] == [label]


async def test_stop_records_each_concurrent_sub_agent_as_stopped():
    """Stop cancels a concurrent turn's sub-agents; each row says it was stopped — not `running`
    for ever, and not a failure."""
    calls = [_delegate("c1", "look into a"), _delegate("c2", "look into b")]

    class _Hangs(_RoutingLLM):
        async def complete(self, messages, tools, **kw):
            if _first_user(messages).startswith("look into "):
                self.inside.append(_first_user(messages))
                if len(self.inside) == 2:
                    eng_box["e"]._stop_sessions.add("s1")
                await asyncio.sleep(30)
            return await super().complete(messages, tools, **kw)

    eng_box = {}
    d, events, _ = await _engine_run(_Hangs(calls, parallel=3), box=eng_box)
    rows = await d.list_delegations("s1")
    assert len(rows) == 2 and all(r["status"] == "stopped" for r in rows), rows
    done = [e for e in events if e.get("type") == "delegation_complete"]
    assert len(done) == 2 and all(e.get("status") == "stopped" for e in done)


async def test_interleaved_sub_agents_keep_their_own_thoughts_and_reasoning_when_saved():
    """Two sub-agents streaming at once interleave their tokens in one event stream. Saving it
    must give each its own thought and reasoning — not one row holding both, under whichever
    delegation happened to finish first."""
    from glyph.agent import events as ev
    d = await Database.connect(":memory:")
    await d.create_project("p1", "P")
    await d.create_session("s1", "p1", "S", kind="execution")
    e = Engine.__new__(Engine)
    e.db = d

    def tok(text, did):
        return ev.AssistantToken(delta=text, delegation_id=did)

    def why(text, did):
        return ev.ReasoningToken(delta=text, delegation_id=did)

    await e._persist("s1", [
        tok("thinking ", "A"), tok("thinking ", "B"), tok("about a", "A"), tok("about b", "B"),
        why("because a", "A"), why("because b", "B"),
        ev.ToolCallStart(id="tb", tool="search", args_raw="{}", delegation_id="B"),
        ev.ToolCallStart(id="ta", tool="search", args_raw="{}", delegation_id="A"),
        why(" more a", "A"),
        ev.AssistantMessageComplete(content="found b", delegation_id="B"),
        ev.AssistantMessageComplete(content="found a", delegation_id="A"),
    ])
    rows = await d.get_messages("s1")
    thoughts = {r["delegation_id"]: r["content"] for r in rows if r["role"] == "thought"}
    assert thoughts == {"A": "thinking about a", "B": "thinking about b"}
    answers = {r["delegation_id"]: (r["content"], r["reasoning"]) for r in rows
               if r["role"] == "assistant"}
    assert answers == {"A": ("found a", "because a more a"), "B": ("found b", "because b")}
    await d.close()


async def test_concurrent_sub_agents_meter_their_own_context_and_tokens():
    """A context reading or a token count from a sub-agent is that sub-agent's. Unmarked, every
    client read two concurrent sub-agents' windows as the main run's, one after the other."""
    from glyph.agent.llm import AssistantTurn as _T

    class _Metered(_RoutingLLM):
        async def complete(self, messages, tools, **kw):
            turn = await super().complete(messages, tools, **kw)
            return _T(content=turn.content, tool_calls=turn.tool_calls,
                      usage={"prompt": 100, "completion": 5})

    calls = [_delegate("c1", "look into a"), _delegate("c2", "look into b")]
    llm = _Metered(calls, parallel=3, barrier=2)
    d, events, _ = await _engine_run(llm)
    assert llm.all_in.is_set()                                   # both ran at once
    ids = {r["id"] for r in await d.list_delegations("s1")}
    assert len(ids) == 2
    for kind in ("context_usage", "token_usage"):
        seen = [e for e in events if e.get("type") == kind]
        mine = {e.get("delegation_id") for e in seen if e.get("delegation_id")}
        assert mine == ids, f"each sub-agent's {kind} carries its own id"
        # and the orchestrator's own stay unmarked
        assert any(e.get("delegation_id") is None for e in seen)


async def test_the_delegate_tool_is_told_which_repositories_a_task_names(tmp_path):
    """A background review waits only for writers in a repository it reads (agent/background.py);
    the engine says which ones a task is about from the run's ledger — by the paths it names, never
    by where the run started (session 9d8674e1 started in acme-api)."""
    api = tmp_path / "api"
    api.mkdir()
    llm = _RoutingLLM([_delegate("c1", "look into a", "review")], parallel=1)
    _, _, registries = await _engine_run(llm, working_dir=str(api))
    main = [r for r in registries if r.get("delegate") is not None][0]
    repos_of = main.get("delegate").repos_of
    assert repos_of(f"Review {api} (read only)") == [os.path.realpath(str(api))]
    assert repos_of("Review the code") == []
