"""The parallel track's final-review fixes (plan C1, read-only work at once).

* deep research's researchers run concurrently, so they are read-only in fact — the same allow-list
  as a research delegate (`lock_read_only`);
* each researcher is its own delegation: a row, a start and an end, and its events stamped with its
  own id — so two at once never share the orchestrator's stream buffer or its timeline;
* a flush in the middle of a sibling's stream keeps that sibling's thought whole;
* a delegation's timeline position and a flush's never collide;
* a run left mid-way gives every call a result and cancels every background sub-agent; a stopped
  sub-agent is not a failed attempt; a sub-agent's cancellation record survives a second cancel;
* a read-only run's refusal says why; its browser uploads nothing; duplicate call ids stay
  sequential; a cancel in setup never announces an end with no start; the research watchdog lets
  its researcher clean up before it returns.
"""
import asyncio
import json
import time
from pathlib import Path

import pytest

from glyph.agent import events as ev
from glyph.agent import engine as _engine_mod
from glyph.agent.engine import Engine, WorkItem, READ_ONLY_SUB_AGENT_TOOLS
from glyph.agent.llm import AssistantTurn, ToolCall
from glyph.agent.loop import _runs_concurrently, run_agent
from glyph.builtin.tools import DelegateTool, FilesTool
from glyph.persistence.db import Database
from glyph.tools.base import ToolRegistry
from tests.backend.test_parallel_delegates import (
    _NullStore, _Named, _RoutingLLM, _SeqLLM, _delegate, _first_user, _registry, _server,
)


class _Store(_NullStore):
    def __init__(self, root):
        self.project_dir = Path(root)


async def _engine(llm, tmp_path, *, tools=("delegate", "files", "shell", "python", "browser"),
                  deep_research=False, persist=True, setup=None, delegate_cls=DelegateTool):
    """An engine run on an in-memory database — with the REAL `_persist` unless told otherwise."""
    d = await Database.connect(":memory:")
    await d.create_project("p1", "P")
    await d.create_session("s1", "p1", "S", kind="execution")
    events, registries = [], []

    def _factory(store, disabled):
        made = {"delegate": delegate_cls, "files": FilesTool}
        reg = ToolRegistry([made[n]() if n in made else _Named(n) for n in tools
                            if n not in (disabled or set())])
        registries.append(reg)
        return reg

    eng = Engine.__new__(Engine)
    eng.db = d
    eng.broadcast = lambda data: events.append(data)
    eng.store_factory = lambda pid, eid=None: _Store(tmp_path)
    eng.registry_factory = _factory
    eng.llm_factory = lambda model: llm
    eng.model_resolver = lambda session: ("m0", "")
    eng.embedder = None
    eng.process_manager = None
    eng.approvals = None
    eng.approval_required = None
    eng.context_limit = 8192
    eng.context_resolver = None
    eng.prompt_router = None
    eng.step_limit = None
    eng.max_steps = 6
    eng.verify_enabled = None
    eng.reflect_enabled = None

    async def _no_history(*a, **k):
        return []
    eng._build_history = _no_history
    if not persist:
        async def _no_persist(*a, **k):
            return None
        eng._persist = _no_persist
    eng._stop_sessions = set()
    eng._global_loaded = True
    eng._global_in = 0
    eng._global_out = 0
    eng._checkpoints = {}
    eng._llm_settings = {}
    if setup is not None:
        setup(eng)
    await asyncio.wait_for(eng._run(WorkItem("s1", "p1", "Investigate", think=False,
                                             deep_research=deep_research, depth="hurtig")),
                           timeout=20)
    return d, events, registries


class _ResearchLLM:
    """Deep research's model: decomposes into `alpha?` and `beta?`, and each researcher streams its
    thinking and reasoning in pieces — both at once, past a barrier — calls `search`, then reports."""

    def __init__(self, parallel):
        self.model = "m0"
        self.server = _server(parallel)
        self.inside: list[str] = []
        self.all_in = asyncio.Event()

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None,
                       **kw):
        system = messages[0]["content"] if messages and messages[0].get("role") == "system" else ""
        if "Break the research topic" in system:
            return AssistantTurn(content="alpha?\nbeta?", tool_calls=[])
        if "Write a thorough research report" in system:
            return AssistantTurn(content="## Summary\nthe report", tool_calls=[])
        if "UNANSWERED" in system:
            return AssistantTurn(content="", tool_calls=[])
        first = _first_user(messages)
        name = "alpha" if "alpha?" in first else "beta"
        answered = any(m.get("role") == "tool" or "<tool_response" in str(m.get("content"))
                       for m in messages)
        if not answered:
            self.inside.append(name)
            if len(self.inside) >= 2:
                self.all_in.set()
            await asyncio.wait_for(self.all_in.wait(), timeout=5)
            for piece in ("thinking ", f"about {name}"):
                on_token(piece)
                on_reasoning(f"why-{name} ")
                await asyncio.sleep(0.01)          # the other researcher streams in between
            return AssistantTurn(content="", tool_calls=[
                ToolCall(f"t-{name}", "search", json.dumps({"text": name}))])
        return AssistantTurn(content=f"found {name} http://x.invalid/{name}", tool_calls=[])


# ── 1. deep research's researchers are read-only in fact ───────────────────────────────────


async def test_a_deep_research_researcher_cannot_write(tmp_path):
    llm = _ResearchLLM(parallel=2)
    _, _, registries = await _engine(
        llm, tmp_path, deep_research=True, persist=False,
        tools=("delegate", "files", "shell", "python", "preview", "browser", "search", "mcp_call",
               "image"))
    subs = [r for r in registries if r.get("delegate") is None]
    assert len(subs) == 2                                  # one per sub-question
    for sub in subs:
        names = set(sub.names())
        assert names <= READ_ONLY_SUB_AGENT_TOOLS, names
        assert not ({"shell", "python", "preview", "mcp_call"} & names)
        assert sub.get("files").read_only is True
        assert sub.get("browser").read_only is True


# ── 3. each researcher is its own delegation ───────────────────────────────────────────────


async def test_concurrent_researchers_are_each_their_own_delegation(tmp_path):
    llm = _ResearchLLM(parallel=2)
    d, events, _ = await _engine(llm, tmp_path, deep_research=True,
                                 tools=("delegate", "files", "browser", "search"))
    assert llm.all_in.is_set()                             # the two ran at once
    rows = {r["task"]: r for r in await d.list_delegations("s1")}
    assert set(rows) == {"alpha?", "beta?"}, rows
    started = [e for e in events if e.get("type") == "delegation_started"]
    assert {e["id"] for e in started} == {r["id"] for r in rows.values()}
    assert all(e.get("playbook") == "research" for e in started)
    # …and the stored row says the same, so a reload labels each researcher as it ran (M5)
    assert all(r["playbook"] == "research" for r in rows.values()), rows
    for name in ("alpha", "beta"):
        row = rows[f"{name}?"]
        assert row["status"] == "done" and f"found {name}" in row["result"]
    # no researcher's tokens are unmarked — unmarked they are the orchestrator's stream
    toks = [e for e in events if e.get("type") in ("assistant_token", "reasoning_token")]
    assert toks and all(e.get("delegation_id") for e in toks)
    msgs = await d.get_messages("s1")
    thoughts = {m["delegation_id"]: m["content"] for m in msgs if m["role"] == "thought"}
    assert thoughts == {rows["alpha?"]["id"]: "thinking about alpha",
                        rows["beta?"]["id"]: "thinking about beta"}, thoughts
    steps = {t["id"]: t["delegation_id"] for t in await d.get_tool_events("s1")}
    assert steps["t-alpha"] == rows["alpha?"]["id"]
    assert steps["t-beta"] == rows["beta?"]["id"]


# ── 2. a flush mid-stream keeps a sibling's thought whole ──────────────────────────────────


async def test_a_flush_in_the_middle_of_a_siblings_stream_keeps_it_whole():
    """A delegation ending schedules a flush; it takes whatever has been collected, which may end
    halfway through another sub-agent's thinking. The rest arrives in the next batch."""
    d = await Database.connect(":memory:")
    await d.create_project("p1", "P")
    await d.create_session("s1", "p1", "S", kind="execution")
    e = Engine.__new__(Engine)
    e.db = d

    def tok(t, did):
        return ev.AssistantToken(delta=t, delegation_id=did)

    def why(t, did):
        return ev.ReasoningToken(delta=t, delegation_id=did)

    start_args, streams = {}, {"draft": {}, "reasoning": {}}
    await e._persist("s1", [tok("thinking ", "B"), why("because ", "B"),
                            ev.DelegationComplete(id="A", ok=True, result="a", status="done")],
                     start_args=start_args, streams=streams)
    await e._persist("s1", [tok("about b", "B"), why("b", "B"),
                            ev.ToolCallStart(id="tb", tool="search", args_raw="{}",
                                             delegation_id="B"),
                            ev.AssistantMessageComplete(content="found b", delegation_id="B")],
                     start_args=start_args, streams=streams)
    rows = await d.get_messages("s1")
    assert [(r["role"], r["content"]) for r in rows if r["role"] == "thought"] == \
        [("thought", "thinking about b")]
    answer = [r for r in rows if r["role"] == "assistant"]
    assert [(r["content"], r["reasoning"]) for r in answer] == [("found b", "because b")]
    await d.close()


# ── 4. a delegation's position and a flush's never collide ─────────────────────────────────


async def test_a_delegation_row_and_a_flush_never_take_the_same_position(tmp_path):
    """`next_seq` is MAX+1: a flush and a delegation registering at the same moment were both
    handed it. The delay makes the window wide enough to hit every time."""
    calls_a = [_delegate("c1", "look into a", "implement")]
    calls_b = [_delegate("c2", "look into b", "implement")]

    class _TwoTurns(_RoutingLLM):
        async def complete(self, messages, tools, **kw):
            if _first_user(messages).startswith("look into "):
                return await super().complete(messages, tools, **kw)
            self.n = getattr(self, "n", 0) + 1
            if self.n == 1:
                return AssistantTurn(content="", tool_calls=calls_a)
            if self.n == 2:
                return AssistantTurn(content="", tool_calls=calls_b)
            return AssistantTurn(content="Done.", tool_calls=[])

    def _slow_seq(eng):
        orig = eng.db.next_seq

        async def slow(sid):
            v = await orig(sid)
            await asyncio.sleep(0.05)
            return v
        eng.db.next_seq = slow

    d, _, _ = await _engine(_TwoTurns([], parallel=1), tmp_path, setup=_slow_seq)
    seqs = [r["seq"] for r in await d.get_messages("s1") if r.get("seq") is not None]
    seqs += [t["seq"] for t in await d.get_tool_events("s1") if t.get("seq") is not None]
    dels = await d.list_delegations("s1")
    assert len(dels) == 2
    seqs += [r["seq"] for r in dels]
    assert len(seqs) == len(set(seqs)), sorted(seqs)


# ── 5. a turn left mid-way ─────────────────────────────────────────────────────────────────


async def test_a_run_left_mid_way_gives_every_call_a_result_and_cancels_every_sub_agent():
    """Every delegate call is answered at once (`started`, in the background), so none is left
    `running`; a run cancelled while they work must cancel each sub-agent that began."""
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
    events = []
    run = asyncio.create_task(run_agent("go", llm, _registry(runner), events.append,
                                        verify_before_done=False))
    for _ in range(100):
        if len(started) == 2:
            break
        await asyncio.sleep(0.01)
    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run
    results = {e.id: e for e in events if e.type == "tool_call_result"}
    assert set(results) == {"c1", "c2"}
    assert all(r.result.get("background") and r.result.get("status") == "started"
               for r in results.values())
    assert sorted(cancelled) == sorted(started) == ["a", "b"], "no sub-agent outlives the run"


async def test_stopped_sub_agents_are_not_failed_attempts(monkeypatch):
    """A sub-agent Stop cancelled did not try and fail. Counted, three stopped delegates read as the
    same action failing over and over, and the run ended as `stuck` instead of stopped."""
    from glyph import config as _config
    monkeypatch.setattr(_config, "NOPROGRESS_STOP", 2)
    stop = {"now": False}
    started, cancelled = [], []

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
    await asyncio.wait_for(run_agent("go", llm, _registry(runner), events.append,
                                     verify_before_done=False, should_stop=lambda: stop["now"]),
                           timeout=10)
    said = " ".join(getattr(e, "content", "") or getattr(e, "message", "") for e in events)
    assert "stuck" not in said.lower(), said
    assert any(e.type == "assistant_message_complete" and "Stopped" in e.content for e in events)
    results = [e for e in events if e.type == "tool_call_result"]
    assert [r.id for r in results] == ["c1", "c2", "c3"]
    assert all(r.result.get("status") == "started" for r in results)
    assert sorted(cancelled) == ["a", "b", "c"]


class _NotingDelegate(DelegateTool):
    """Remembers the task each sub-agent runner ran in — so a test can cancel it a second time."""
    tasks: list = []

    @property
    def runner(self):
        return self._runner

    @runner.setter
    def runner(self, fn):
        if fn is None:
            self._runner = None
            return

        async def noted(*a, **k):
            _NotingDelegate.tasks.append(asyncio.current_task())
            return await fn(*a, **k)
        self._runner = noted


async def test_a_second_cancel_does_not_lose_the_stopped_record(tmp_path):
    _NotingDelegate.tasks = []
    calls = [_delegate("c1", "look into a"), _delegate("c2", "look into b")]
    box = {}

    class _Hangs(_RoutingLLM):
        async def complete(self, messages, tools, **kw):
            if _first_user(messages).startswith("look into "):
                self.inside.append(_first_user(messages))
                if len(self.inside) == 2:
                    box["e"]._stop_sessions.add("s1")
                await asyncio.sleep(30)
            return await super().complete(messages, tools, **kw)

    def _setup(eng):
        box["e"] = eng
        orig = eng.db.set_delegation_result

        async def second_cancel(did, status, *a, **k):
            if status == "stopped":
                for t in _NotingDelegate.tasks:
                    t.cancel()                   # the run going away while the row is written
                await asyncio.sleep(0.05)
            return await orig(did, status, *a, **k)
        eng.db.set_delegation_result = second_cancel

    d, events, _ = await _engine(_Hangs(calls, parallel=3), tmp_path, setup=_setup,
                                 delegate_cls=_NotingDelegate)
    rows = await d.list_delegations("s1")
    # The run's tail marks any row still `running` as stopped — a backstop with no words. The
    # sub-agent's own record is the one that says what happened, and announces it.
    assert len(rows) == 2 and all(r["result"] == "Stopped before the sub-task finished."
                                  for r in rows), rows
    done = [e for e in events if e.get("type") == "delegation_complete"]
    assert len(done) == 2 and all(e.get("status") == "stopped" for e in done)


# ── 6. a read-only run's refusal says why ──────────────────────────────────────────────────


async def test_a_read_only_runs_refusal_says_it_only_reads(tmp_path):
    reg = ToolRegistry([FilesTool(), _Named("shell")])
    _engine_mod.lock_read_only(reg)
    files = reg.get("files")
    why = await files.refuse_write(tmp_path / "a.txt")
    assert why and "only reads" in why and "plan" not in why.lower()
    plan = FilesTool()
    plan.read_only = True                                  # plan mode keeps its own words
    assert "plan-mode" in await plan.refuse_write(tmp_path / "a.txt")


# ── 8. duplicate call ids ──────────────────────────────────────────────────────────────────


def test_a_turn_with_a_repeated_call_id_stays_sequential():
    reg = _registry(lambda *a: None)
    calls = [_delegate("c1", "a"), _delegate("c1", "b")]
    assert not _runs_concurrently(calls, reg, {}, 4)
    assert _runs_concurrently([_delegate("c1", "a"), _delegate("c2", "b")], reg, {}, 4)


# ── 10. a cancel during setup ──────────────────────────────────────────────────────────────


async def test_a_cancel_during_setup_never_ends_a_delegation_that_never_started(tmp_path):
    calls = [_delegate("c1", "look into a"), _delegate("c2", "look into b")]
    box = {"hung": 0}

    class _Orchestrator(_RoutingLLM):
        async def complete(self, messages, tools, **kw):
            if not self.asked:
                eng = box["e"]
                orig = eng.db.list_delegations

                async def hang(sid, *a, **k):
                    if box["hung"] < 2:          # both runners' setup reads prior work here
                        box["hung"] += 1
                        if box["hung"] == 2:
                            eng._stop_sessions.add("s1")
                        await asyncio.sleep(30)
                    return await orig(sid, *a, **k)
                eng.db.list_delegations = hang
            return await super().complete(messages, tools, **kw)

    d, events, _ = await _engine(_Orchestrator(calls, parallel=3), tmp_path,
                                 setup=lambda eng: box.__setitem__("e", eng))
    assert box["hung"] == 2
    seen_start = set()
    ended = []
    for e in events:
        if e.get("type") == "delegation_started":
            seen_start.add(e["id"])
        elif e.get("type") == "delegation_complete":
            assert e["id"] in seen_start, "an end went out for a delegation that never started"
            ended.append(e["id"])
    assert len(ended) == 2


# ── 11. a read-only browser uploads nothing ────────────────────────────────────────────────


async def test_a_read_only_browser_refuses_an_upload_before_it_starts():
    from glyph.tools.browser import BrowserArgs, BrowserTool
    b = BrowserTool()
    b.read_only = True

    async def _never(*a, **k):
        raise AssertionError("a refused upload must not start a browser")
    b._ensure_page = _never
    out = await b.run(BrowserArgs(action="upload", path="secrets.env", element_index=1))
    assert out["ok"] is False and "read-only" in out["error"]


# ── 12. the watchdog lets its researcher clean up ──────────────────────────────────────────


async def test_the_research_watchdog_waits_for_its_researchers_cleanup():
    from glyph.agent.research import _run_with_inactivity_watchdog
    released = []

    async def researcher():
        try:
            await asyncio.sleep(30)
        finally:
            await asyncio.sleep(0.05)           # release(reg): closing its browser takes a moment
            released.append(True)

    outer = asyncio.create_task(_run_with_inactivity_watchdog(
        researcher, time.monotonic, 60, poll=0.05))
    await asyncio.sleep(0.1)
    outer.cancel()
    with pytest.raises(asyncio.CancelledError):
        await outer
    assert released == [True]


async def test_a_cancelled_deep_research_releases_every_registry_before_it_returns(tmp_path):
    from glyph.agent.research import deep_research

    class _Hangs(_ResearchLLM):
        async def complete(self, messages, tools, **kw):
            system = messages[0]["content"] if messages[0].get("role") == "system" else ""
            if "Break the research topic" in system:
                return AssistantTurn(content="alpha?\nbeta?", tool_calls=[])
            await asyncio.sleep(30)

    made, released = [], []

    def factory():
        reg = ToolRegistry([_Named("search")])
        made.append(reg)
        return reg

    async def release(reg):
        await asyncio.sleep(0.05)
        released.append(reg)

    run = asyncio.create_task(deep_research(
        "topic", "hurtig", llm=_Hangs(parallel=2), registry_factory=factory, release=release,
        store=_Store(tmp_path), emit=lambda e: None))
    for _ in range(100):
        if len(made) == 2:
            break
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.05)
    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run
    assert len(made) == 2 and len(released) == 2


# ── follow-up round ────────────────────────────────────────────────────────────────────────


async def test_a_splitters_reasoning_never_rides_on_a_later_message():
    """The task splitter (`_architect_decompose`) streams the orchestrator's reasoning between two
    leaves and ends in no message. Carried past the leaf's flush, it was saved hours later as the
    reasoning of the next phase report. Reasoning is saved with the message it produced — or not
    at all, as before the buffers were carried."""
    d = await Database.connect(":memory:")
    await d.create_project("p1", "P")
    await d.create_session("s1", "p1", "S", kind="execution")
    e = Engine.__new__(Engine)
    e.db = d
    start_args, streams = {}, {"draft": {}, "reasoning": {}}
    await e._persist("s1", [ev.ReasoningToken(delta="split task X into three because..."),
                            ev.AssistantToken(delta='["a", "b", "c"]'),
                            ev.DelegationComplete(id="leaf", ok=True, result="r", status="done")],
                     start_args=start_args, streams=streams)
    await e._persist("s1", [ev.ToolCallStart(id="t1", tool="files", args_raw="{}"),
                            ev.AssistantMessageComplete(content="Phase 1 finished: ...")],
                     start_args=start_args, streams=streams)
    rows = await d.get_messages("s1")
    report = [r for r in rows if r["role"] == "assistant"]
    assert [(r["content"], r["reasoning"]) for r in report] == [("Phase 1 finished: ...", None)]
    assert not [r for r in rows if r["role"] == "thought"]      # nor its JSON as a "thought"
    # and a finished delegation's leftovers are not held for the rest of the run
    await e._persist("s1", [ev.ReasoningToken(delta="x", delegation_id="R"),
                            ev.DelegationComplete(id="R", ok=True, result="r", status="done")],
                     start_args=start_args, streams=streams)
    assert "R" not in streams["reasoning"] and None not in streams["reasoning"]
    await d.close()


def _slow_next_seq(eng):
    orig = eng.db.next_seq

    async def slow(sid):
        v = await orig(sid)
        await asyncio.sleep(0.05)       # a wide window between reading MAX and writing
        return v
    eng.db.next_seq = slow


async def test_concurrent_researchers_take_distinct_positions(tmp_path):
    """N researchers of a round register at the same moment — the exact race a delegate's runner
    had. Each row takes its position under the run's one lock."""
    llm = _ResearchLLM(parallel=2)
    d, _, _ = await _engine(llm, tmp_path, deep_research=True, setup=_slow_next_seq,
                            tools=("delegate", "files", "browser", "search"))
    dels = await d.list_delegations("s1")
    assert len(dels) == 2
    seqs = [r["seq"] for r in dels]
    seqs += [r["seq"] for r in await d.get_messages("s1") if r.get("seq") is not None]
    seqs += [t["seq"] for t in await d.get_tool_events("s1") if t.get("seq") is not None]
    assert len(seqs) == len(set(seqs)), sorted(seqs)


class _StaggeredLLM(_ResearchLLM):
    """alpha thinks, calls search and reports at once; beta says half its thought, waits until
    alpha's delegation has ended (and the flush that end schedules has run), then says the rest."""

    def __init__(self, parallel, alpha_done):
        super().__init__(parallel)
        self.alpha_done = alpha_done
        self.beta_began = asyncio.Event()

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None,
                       **kw):
        system = messages[0]["content"] if messages and messages[0].get("role") == "system" else ""
        first = _first_user(messages)
        if system and ("Break the research topic" in system or "Write a thorough" in system
                       or "UNANSWERED" in system):
            return await super().complete(messages, tools, on_token, on_reasoning, **kw)
        name = "alpha" if "alpha?" in first else "beta"
        answered = any(m.get("role") == "tool" or "<tool_response" in str(m.get("content"))
                       for m in messages)
        if answered:
            return AssistantTurn(content=f"found {name} http://x.invalid/{name}", tool_calls=[])
        on_token("thinking ")
        if name == "alpha":
            await asyncio.wait_for(self.beta_began.wait(), timeout=5)   # beta is mid-thought
        else:
            self.beta_began.set()
            await asyncio.wait_for(self.alpha_done.wait(), timeout=5)
            await asyncio.sleep(0.1)                  # the flush alpha's end scheduled runs now
        on_token(f"about {name}")
        return AssistantTurn(content="", tool_calls=[
            ToolCall(f"t-{name}", "search", json.dumps({"text": name}))])


async def test_a_run_flushing_mid_stream_keeps_the_siblings_thought_whole(tmp_path):
    """The whole run, not `_persist` alone: alpha's end schedules a flush while beta is halfway
    through its thought. The flush and every later write share what beta has streamed so far."""
    alpha_done = asyncio.Event()
    llm = _StaggeredLLM(parallel=2, alpha_done=alpha_done)

    def _watch(eng):
        sink = eng.broadcast

        def broadcast(data):
            sink(data)
            if data.get("type") == "delegation_complete":
                alpha_done.set()
        eng.broadcast = broadcast

    d, _, _ = await _engine(llm, tmp_path, deep_research=True, setup=_watch,
                            tools=("delegate", "files", "browser", "search"))
    rows = {r["task"]: r["id"] for r in await d.list_delegations("s1")}
    thoughts = {m["delegation_id"]: m["content"] for m in await d.get_messages("s1")
                if m["role"] == "thought"}
    assert thoughts == {rows["alpha?"]: "thinking about alpha",
                        rows["beta?"]: "thinking about beta"}, thoughts


@pytest.mark.parametrize("write", ["open", "close"])
async def test_a_stop_during_a_researchers_own_write_still_ends_its_line(tmp_path, write):
    """Stop lands while a researcher's row is being opened, or its outcome written. The write
    completes, and the line that started gets its end — never `running` until the tail's backstop."""
    box = {"hit": False}

    def _setup(eng):
        name = "add_delegation" if write == "open" else "set_delegation_result"
        orig = getattr(eng.db, name)

        async def slow(*a, **k):
            out = await orig(*a, **k)
            if not box["hit"] and (write == "open" or a[1] == "done"):
                box["hit"] = True
                eng._stop_sessions.add("s1")
                await asyncio.sleep(1.5)       # the watchdog's stop poll lands here
            return out
        setattr(eng.db, name, slow)

    d, events, _ = await _engine(_ResearchLLM(parallel=2), tmp_path, deep_research=True,
                                 setup=_setup, tools=("delegate", "files", "browser", "search"))
    assert box["hit"]
    started = [e["id"] for e in events if e.get("type") == "delegation_started"]
    ended = [e["id"] for e in events if e.get("type") == "delegation_complete"]
    rows = await d.list_delegations("s1")
    assert {r["id"] for r in rows} == set(started)
    assert sorted(ended) == sorted(started), "a researcher's line never got its end"
    assert all(r["result"] for r in rows), rows          # its own record, not the tail's backstop
