"""A turn of read-only calls runs them at the same time (C1 widened past `delegate`).

Each tool declares its own nature in code (`concurrency(args)`); the loop never asks the model.
A `delegate` is no longer part of a turn's concurrency: it starts its sub-agent in the background
and answers at once (agent/background.py), so the turn's other calls follow these rules alone."""
import asyncio
import json
import threading
import time

import pytest
from pydantic import BaseModel

from glyph import config as glyph_config
from glyph.agent.llm import AssistantTurn, ToolCall
from glyph.agent.loop import (CALL_STOPPED, FINISHED_UNREAD, READ_CALLS_AT_ONCE,
                              _call_concurrency, run_agent)
from glyph.builtin import tools as builtin_tools
from glyph.builtin.tools import (CodeSearchArgs, CodeSearchTool, DelegationReadTool, FilesTool,
                                 RecallTool, SkillsTool)
from glyph.tools.base import Tool, ToolRegistry
from glyph.tools.search import SearchTool
from tests.backend.test_parallel_delegates import (_Probe, _SeqLLM, _delegate, _registry,
                                                   _reports, _tool_results)


def _call(tool, **args):
    return ToolCall("c1", tool, json.dumps(args))


def _files(tmp_path, approver=None):
    f = FilesTool()
    f.base_dir = str(tmp_path)
    f.approver = approver
    return f


async def _no(*_a):
    return False


# ── Task 1: each tool declares its own nature ────────────────────────────────────────────────


@pytest.mark.parametrize("args, kind", [
    ({"action": "read", "path": "a.txt"}, "read"),
    ({"action": "list", "path": "."}, "read"),
    ({"action": "write", "path": "a.txt", "content": "x"}, None),
    ({"action": "edit", "path": "a.txt", "find": "x", "replace": "y"}, None),
    ({"action": "append", "path": "a.txt", "content": "x"}, None),
])
def test_files_declares_reads_inside_the_project(tmp_path, args, kind):
    reg = ToolRegistry([_files(tmp_path, approver=_no)])
    assert _call_concurrency(_call("files", **args), reg) == kind


def test_a_files_read_that_would_ask_the_person_runs_alone(tmp_path):
    reg = ToolRegistry([_files(tmp_path / "project", approver=_no)])
    assert _call_concurrency(_call("files", action="read", path="/etc/hosts"), reg) is None
    # with no approver nothing is asked, so it is a plain read
    reg = ToolRegistry([_files(tmp_path / "project")])
    assert _call_concurrency(_call("files", action="read", path="/etc/hosts"), reg) == "read"


def test_the_always_read_tools_declare_read(tmp_path):
    reg = ToolRegistry([CodeSearchTool(), RecallTool(), DelegationReadTool(), SkillsTool()])
    assert _call_concurrency(_call("code_search", pattern="x"), reg) == "read"
    assert _call_concurrency(_call("recall", id="r1"), reg) == "read"
    assert _call_concurrency(_call("delegation_read", id="d1"), reg) == "read"
    assert _call_concurrency(_call("skills", action="list"), reg) == "read"
    assert _call_concurrency(_call("skills", action="load", name="x"), reg) is None


def test_search_and_browser_keep_their_turn_sequential():
    from glyph.tools.browser import BrowserTool
    reg = ToolRegistry([SearchTool(providers=[]), BrowserTool()])
    assert _call_concurrency(_call("search", query="q"), reg) is None
    assert _call_concurrency(_call("browser", action="read"), reg) is None


async def test_two_file_reads_overlap_on_the_disk(tmp_path, monkeypatch):
    """Without the thread, `read_text` ran on the event loop, so two reads 'at once' were one after
    the other: this barrier would break (BrokenBarrierError after 2 s) and the reads would fail."""
    (tmp_path / "a.txt").write_text("A")
    (tmp_path / "b.txt").write_text("B")
    barrier = threading.Barrier(2, timeout=2)
    real = builtin_tools._read_text

    def meeting(p):
        barrier.wait()
        return real(p)
    monkeypatch.setattr(builtin_tools, "_read_text", meeting)
    f = _files(tmp_path)
    a, b = await asyncio.gather(
        f.run(f.args_model(action="read", path="a.txt")),
        f.run(f.args_model(action="read", path="b.txt")))
    assert (a["ok"], a["content"], b["ok"], b["content"]) == (True, "A", True, "B")


async def test_two_directory_lists_overlap_on_the_disk(tmp_path, monkeypatch):
    (tmp_path / "d1").mkdir()
    (tmp_path / "d2").mkdir()
    (tmp_path / "d1" / "x").write_text("")
    barrier = threading.Barrier(2, timeout=2)
    real = builtin_tools._list_dir

    def meeting(p):
        barrier.wait()
        return real(p)
    monkeypatch.setattr(builtin_tools, "_list_dir", meeting)
    f = _files(tmp_path)
    a, b = await asyncio.gather(
        f.run(f.args_model(action="list", path="d1")),
        f.run(f.args_model(action="list", path="d2")))
    assert (a["ok"], a["entries"], b["ok"], b["entries"]) == (True, ["x"], True, [])


class _HangingProc:
    returncode = None

    def __init__(self):
        self.killed = False

    async def communicate(self):
        await asyncio.sleep(3600)

    def kill(self):
        self.killed = True
        self.returncode = -9


def _fake_rg(monkeypatch):
    procs = []

    async def fake_exec(*a, **k):
        procs.append(_HangingProc())
        return procs[-1]
    monkeypatch.setattr(builtin_tools.shutil, "which", lambda n: f"/usr/bin/{n}")
    monkeypatch.setattr(builtin_tools.asyncio, "create_subprocess_exec", fake_exec)
    return procs


async def test_a_cancelled_code_search_kills_its_ripgrep(tmp_path, monkeypatch):
    procs = _fake_rg(monkeypatch)
    cs = CodeSearchTool()
    cs.cwd = str(tmp_path)
    task = asyncio.create_task(cs.run(CodeSearchArgs(pattern="x")))
    while not procs:
        await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert procs[0].killed


async def test_a_timed_out_code_search_kills_its_ripgrep(tmp_path, monkeypatch):
    procs = _fake_rg(monkeypatch)
    monkeypatch.setattr(CodeSearchTool, "TIMEOUT_S", 0.05)
    cs = CodeSearchTool()
    cs.cwd = str(tmp_path)
    out = await cs.run(CodeSearchArgs(pattern="x"))
    assert out == {"ok": False, "error": "search timed out"}
    assert procs[0].killed


# ── Task 2: the loop runs a turn of reads at once, under a bound of its own ──────────────────


class _ReadArgs(BaseModel):
    key: str = ""


class _Reader(Tool):
    """A read-only tool (declares "read"). `delays` makes calls finish in a chosen order;
    `barrier` makes a call wait until N calls are inside `run` together."""
    name = "reader"
    description = "reader"
    args_model = _ReadArgs

    def __init__(self, probe=None, delays=None, barrier=None):
        self.probe, self.delays, self.barrier = probe or _Probe(), delays or {}, barrier

    def concurrency(self, args):
        return "read"

    async def run(self, args):
        async with self.probe.running():
            if self.barrier is not None:
                async with asyncio.timeout(2):
                    await self.barrier.wait()
            await asyncio.sleep(self.delays.get(args.key, 0.01))
        return {"ok": True, "key": args.key}


class _Writer(_Reader):
    name = "writer"

    def concurrency(self, args):
        return None


def _read(cid, key, name="reader"):
    return ToolCall(cid, name, json.dumps({"key": key}))


async def _go(calls, *tools, parallel=None, **kw):
    events = []
    llm = _SeqLLM([AssistantTurn(content="", tool_calls=calls)], parallel=parallel)
    messages = await run_agent("go", llm, ToolRegistry(list(tools)), events.append,
                               verify_before_done=False, **kw)
    return messages, events


@pytest.mark.parametrize("parallel", [None, 1, 4])
async def test_three_reads_run_at_once_whatever_the_servers_slots(parallel):
    """A barrier of 3 only opens if all three reads are inside `run` together. The model server's
    slots do not matter: a read holds no model slot."""
    tool = _Reader(barrier=asyncio.Barrier(3))
    messages, _ = await _go([_read("c1", "a"), _read("c2", "b"), _read("c3", "c")], tool,
                            parallel=parallel)
    assert [r["ok"] for _, r in _tool_results(messages)] == [True, True, True]


async def test_real_file_reads_run_at_once_through_the_loop(tmp_path, monkeypatch):
    (tmp_path / "a.txt").write_text("A")
    (tmp_path / "b.txt").write_text("B")
    barrier = threading.Barrier(2, timeout=2)
    real = builtin_tools._read_text

    def meeting(p):
        barrier.wait()
        return real(p)
    monkeypatch.setattr(builtin_tools, "_read_text", meeting)
    calls = [ToolCall("c1", "files", json.dumps({"action": "read", "path": "a.txt"})),
             ToolCall("c2", "read", json.dumps({"path": "b.txt"}))]    # the alias _dispatch accepts
    messages, _ = await _go(calls, _files(tmp_path))
    assert [(r["ok"], r.get("content")) for _, r in _tool_results(messages)] == [(True, "A"), (True, "B")]


async def test_results_and_events_keep_the_order_asked_not_the_order_finished():
    tool = _Reader(delays={"a": 0.09, "b": 0.05, "c": 0.01})
    messages, events = await _go([_read("c1", "a"), _read("c2", "b"), _read("c3", "c")], tool)
    assert [cid for cid, _ in _tool_results(messages)] == ["c1", "c2", "c3"]
    assert [r["key"] for _, r in _tool_results(messages)] == ["a", "b", "c"]
    kinds = [(e.type, e.id) for e in events if e.type in ("tool_call_start", "tool_call_result")]
    assert kinds == [("tool_call_start", "c1"), ("tool_call_start", "c2"), ("tool_call_start", "c3"),
                     ("tool_call_result", "c1"), ("tool_call_result", "c2"), ("tool_call_result", "c3")]
    ms = {e.id: e.ms for e in events if e.type == "tool_call_result"}
    assert ms["c3"] < ms["c1"]                  # each call's own time, not its wait for the others


async def test_reads_are_capped_by_their_own_bound_not_the_servers():
    probe = _Probe()
    calls = [_read(f"c{i}", f"k{i}") for i in range(READ_CALLS_AT_ONCE + 2)]
    messages, _ = await _go(calls, _Reader(probe=probe, delays={f"k{i}": 0.03 for i in range(9)}),
                            parallel=16)
    assert probe.peak == READ_CALLS_AT_ONCE
    assert [cid for cid, _ in _tool_results(messages)] == [c.id for c in calls]


@pytest.mark.parametrize("second", [
    lambda: _read("c2", "b", name="writer"),                                    # a writer
    lambda: ToolCall("c2", "search", json.dumps({"query": "q"})),               # declared sequential
])
async def test_a_mixed_turn_stays_sequential(second):
    probe = _Probe()
    reader, writer = _Reader(probe=probe), _Writer(probe=probe)
    messages, events = await _go([_read("c1", "a"), second()], reader, writer,
                                 SearchTool(providers=[]))
    assert probe.peak == 1
    kinds = [(e.type, e.id) for e in events if e.type in ("tool_call_start", "tool_call_result")]
    assert kinds == [("tool_call_start", "c1"), ("tool_call_result", "c1"),
                     ("tool_call_start", "c2"), ("tool_call_result", "c2")]


async def test_a_real_mixed_files_turn_stays_sequential(tmp_path):
    calls = [ToolCall("c1", "files", json.dumps({"action": "read", "path": "a.txt"})),
             ToolCall("c2", "files", json.dumps({"action": "write", "path": "b.txt", "content": "x"}))]
    (tmp_path / "a.txt").write_text("A")
    _, events = await _go(calls, _files(tmp_path))
    kinds = [(e.type, e.id) for e in events if e.type in ("tool_call_start", "tool_call_result")]
    assert kinds == [("tool_call_start", "c1"), ("tool_call_result", "c1"),
                     ("tool_call_start", "c2"), ("tool_call_result", "c2")]


async def test_a_read_beside_a_branch_writer_takes_the_turns_own_path():
    """A read beside `implement` used to keep the turn sequential, so it read the checkout after
    the landing. A delegate now starts in the background and answers at once (spec §1): it is out
    of the turn's analysis, the read runs on the ordinary path, and the writer's work reaches the
    model as its report — the model is told it is still running, never that it has landed. The
    writer is judged a branch writer with the tree primed (no "same checkout" warning)."""
    async def runner(task, playbook=None):
        await asyncio.sleep(0.02)
        return f"built {task}"
    reg = _registry(runner, _Reader())
    reg.get("delegate").branching = lambda: True          # the tree may branch: implement is "branch"
    llm = _SeqLLM([AssistantTurn(content="", tool_calls=[
        _delegate("c1", "build it", "implement"), _read("c2", "a")])], parallel=4)
    events = []
    messages = await run_agent("go", llm, reg, events.append, verify_before_done=False)
    results = dict(_tool_results(messages))
    assert results["c1"]["status"] == "started" and "same checkout" not in results["c1"]["note"]
    assert results["c2"] == {"ok": True, "key": "a"}
    kinds = [(e.type, e.id) for e in events if e.type in ("tool_call_start", "tool_call_result")]
    # each call has ONE result, after its own start; the writer's row gets it when its sub-agent
    # begins — which may be while the read beside it runs
    assert sorted(cid for t, cid in kinds if t == "tool_call_result") == ["c1", "c2"]
    for cid in ("c1", "c2"):
        assert kinds.index(("tool_call_start", cid)) < kinds.index(("tool_call_result", cid))
    [rep] = _reports(messages)
    assert "Sub-agent finished: build it" in rep and "built build it" in rep


async def test_one_research_sub_agent_and_a_read_overlap_on_a_one_slot_server():
    """The sub-agent holds the one model slot; the read holds none — they run together."""
    barrier = asyncio.Barrier(2)

    async def runner(task, playbook=None):
        async with asyncio.timeout(2):
            await barrier.wait()
        return "found"
    reg = _registry(runner, _Reader(barrier=barrier))
    llm = _SeqLLM([AssistantTurn(content="", tool_calls=[
        _delegate("c1", "look"), _read("c2", "a")])], parallel=1)
    messages = await run_agent("go", llm, reg, lambda e: None, verify_before_done=False)
    assert [r["ok"] for _, r in _tool_results(messages)] == [True, True]


async def test_the_guards_count_calls_that_ran_at_once(tmp_path, monkeypatch):
    """Repeat detection saw both concurrent lists: the same list asked twice more in a row is
    served from the cache (cached_repeat_read) on the third time, as in a sequential run."""
    from glyph.agent.behaviours import CATALOGUE, Behaviour
    from glyph.agent.hooks import Hooks
    (tmp_path / "d1").mkdir()
    (tmp_path / "d2").mkdir()

    def ls(cid, d):
        return ToolCall(cid, "files", json.dumps({"action": "list", "path": d}))
    llm = _SeqLLM([AssistantTurn(content="", tool_calls=[ls("c1", "d1"), ls("c2", "d2")]),
                   AssistantTurn(content="", tool_calls=[ls("c3", "d1")]),
                   AssistantTurn(content="", tool_calls=[ls("c4", "d1")])])
    hooked = []
    # Hooks.on only takes a catalogued behaviour (hooks.py) — as tests/backend/test_hooks.py does
    monkeypatch.setitem(CATALOGUE, "probe_after_tool_result", Behaviour(
        name="probe_after_tool_result", purpose="Records that it fired.", hook="after_tool_result",
        bundles=frozenset({"small", "large"}), avoid_when="Always, outside a test."))
    hooks = Hooks()
    hooks.on("after_tool_result", "probe_after_tool_result", lambda s, m, e: hooked.append(len(m)))
    messages = await run_agent("go", llm, ToolRegistry([_files(tmp_path)]), lambda e: None,
                               verify_before_done=False, hooks=hooks)
    results = dict(_tool_results(messages))
    assert results["c1"]["ok"] and results["c2"]["ok"] and results["c3"]["ok"]
    assert results["c4"].get("repeated_read") is True
    assert len(hooked) == 4                     # after_tool_result fired once per call, in order


async def test_a_turn_with_a_call_seen_before_takes_the_sequential_path():
    probe = _Probe()
    tool = _Reader(probe=probe)
    llm = _SeqLLM([AssistantTurn(content="", tool_calls=[_read("c1", "a")]),
                   AssistantTurn(content="", tool_calls=[_read("c2", "a"), _read("c3", "b")])])
    await run_agent("go", llm, ToolRegistry([tool]), lambda e: None, verify_before_done=False)
    assert probe.peak == 1


# ── Task 3: Stop reaches every read, and each result says truthfully what happened ───────────


async def test_stop_reaches_every_read_and_kills_its_ripgrep(tmp_path, monkeypatch):
    procs = _fake_rg(monkeypatch)
    stop = {"now": False}
    cs = CodeSearchTool()
    cs.cwd = str(tmp_path)

    class _StopWhenBothStarted:
        def __call__(self):
            if len(procs) == 2:
                stop["now"] = True
            return stop["now"]
    calls = [ToolCall("c1", "code_search", json.dumps({"pattern": "a"})),
             ToolCall("c2", "code_search", json.dumps({"pattern": "b"}))]
    events = []
    t0 = time.monotonic()
    async with asyncio.timeout(10):
        messages = await run_agent(
            "go", _SeqLLM([AssistantTurn(content="", tool_calls=calls)]), ToolRegistry([cs]),
            events.append, verify_before_done=False, should_stop=_StopWhenBothStarted())
    assert time.monotonic() - t0 < 5
    results = _tool_results(messages)
    assert [cid for cid, _ in results] == ["c1", "c2"]                # every call has its result
    assert all(r == {"ok": False, "error": CALL_STOPPED, "stopped": True} for _, r in results)
    await asyncio.sleep(0.05)                                         # let the tool tasks unwind
    assert [p.killed for p in procs] == [True, True]                  # no orphaned ripgrep
    assert any(e.type == "assistant_message_complete" and "Stopped" in e.content for e in events)


async def test_stop_cancels_every_background_sub_agent_and_never_calls_one_finished():
    """Stop while two sub-agents run in the background: each that began is cancelled, none
    outlives the run, and no report claims it finished. The call results said `started`, which was
    true when they were said."""
    stop = {"now": False}
    began, cancelled = [], []

    async def runner(task, playbook=None):
        began.append(task)
        stop["now"] = True
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.append(task)
            raise
    llm = _SeqLLM([AssistantTurn(content="", tool_calls=[_delegate("c1", "a"), _delegate("c2", "b")])],
                  parallel=3)
    async with asyncio.timeout(10):
        messages = await run_agent("go", llm, _registry(runner), lambda e: None,
                                   verify_before_done=False, should_stop=lambda: stop["now"])
    assert began and sorted(cancelled) == sorted(began)
    assert all(r["status"] == "started" for _, r in _tool_results(messages))
    assert _reports(messages) == []
    await asyncio.sleep(0.05)
    assert sorted(cancelled) == sorted(began), "no sub-agent outlives the run"


class _FailArgs(BaseModel):
    key: str = ""


class _Fails(Tool):
    name = "fails"
    description = "fails"
    args_model = _FailArgs

    def concurrency(self, args):
        return "read"

    async def run(self, args):
        await asyncio.sleep(0.05)
        return {"ok": False, "error": "nope"}


async def test_a_result_that_finished_but_was_never_read_says_so(monkeypatch):
    """The stuck counter halts the run on the turn's first call; the second had already finished.
    'Stopped before this call finished' about a finished call would be a line that lies — and so
    would a red step: it carries its REAL result and its real `ok`, plus the note (M1)."""
    monkeypatch.setattr(glyph_config, "NOPROGRESS_STOP", 2)
    llm = _SeqLLM([AssistantTurn(content="", tool_calls=[ToolCall("c0", "fails", '{"key": "x"}')]),
                   AssistantTurn(content="", tool_calls=[ToolCall("c1", "fails", '{"key": "y"}'),
                                                         _read("c2", "fast")])])
    events = []
    await run_agent("go", llm, ToolRegistry([_Fails(), _Reader(delays={"fast": 0})]), events.append,
                    verify_before_done=False)
    c2 = [e for e in events if e.type == "tool_call_result" and e.id == "c2"]
    assert len(c2) == 1
    assert c2[0].ok is True and c2[0].summary == FINISHED_UNREAD
    assert c2[0].result == {"ok": True, "key": "fast", "unread": FINISHED_UNREAD}


async def test_a_failure_that_finished_unread_keeps_its_own_error(monkeypatch):
    """The same, for a call that finished by failing: its own error, never a borrowed success."""
    monkeypatch.setattr(glyph_config, "NOPROGRESS_STOP", 2)

    class _FailsFast(_Fails):
        name = "fails_fast"

        async def run(self, args):
            return {"ok": False, "error": "no such file"}
    llm = _SeqLLM([AssistantTurn(content="", tool_calls=[ToolCall("c0", "fails", '{"key": "x"}')]),
                   AssistantTurn(content="", tool_calls=[ToolCall("c1", "fails", '{"key": "y"}'),
                                                         ToolCall("c2", "fails_fast", "{}")])])
    events = []
    await run_agent("go", llm, ToolRegistry([_Fails(), _FailsFast()]), events.append,
                    verify_before_done=False)
    [c2] = [e for e in events if e.type == "tool_call_result" and e.id == "c2"]
    assert c2.ok is False
    assert c2.result == {"ok": False, "error": "no such file", "unread": FINISHED_UNREAD}


async def test_a_read_dropped_before_it_finished_says_call(monkeypatch):
    """The same halt, but the read beside it was still running: it did not finish, and it was a
    call, not a sub-task."""
    monkeypatch.setattr(glyph_config, "NOPROGRESS_STOP", 2)
    llm = _SeqLLM([AssistantTurn(content="", tool_calls=[ToolCall("c0", "fails", '{"key": "x"}')]),
                   AssistantTurn(content="", tool_calls=[ToolCall("c1", "fails", '{"key": "y"}'),
                                                         _read("c2", "slow")])])
    events = []
    async with asyncio.timeout(10):
        await run_agent("go", llm, ToolRegistry([_Fails(), _Reader(delays={"slow": 30})]),
                        events.append, verify_before_done=False)
    c2 = [e for e in events if e.type == "tool_call_result" and e.id == "c2"]
    assert len(c2) == 1
    assert c2[0].summary == CALL_STOPPED and c2[0].result["stopped"] is True


# ── Final fix round ──────────────────────────────────────────────────────────────────────────


async def _yes(*_a):
    return True


async def test_a_judgement_that_raises_leaves_the_turn_sequential_not_the_run_dead(tmp_path):
    """I1: a NUL byte in a path makes `FilesTool.concurrency` raise (realpath: embedded null byte).
    Judged per turn, that must mean "runs alone" — the ordinary path then reports the call's own
    error, and the turn's other call still runs, as on master."""
    (tmp_path / "a.txt").write_text("A")
    calls = [ToolCall("c1", "files", json.dumps({"action": "read", "path": "a\u0000b"})),
             ToolCall("c2", "files", json.dumps({"action": "read", "path": "a.txt"}))]
    messages, _ = await _go(calls, _files(tmp_path, approver=_yes))
    results = _tool_results(messages)
    assert [cid for cid, _ in results] == ["c1", "c2"]
    assert results[0][1]["ok"] is False and "null byte" in results[0][1]["error"]
    assert (results[1][1]["ok"], results[1][1]["content"]) == (True, "A")


async def test_calls_that_ran_at_once_count_toward_the_repeat_total(tmp_path):
    """M3: the concurrent turn's calls are in `seen` like any other. `ls d1` ran in the concurrent
    first turn; asked twice more with other calls between (never twice in a row), its THIRD time is
    served from the cache by REPEAT_TOTAL (3, a local of the loop) alone — not by the consecutive
    rule."""
    for d in ("d1", "d2", "d3", "d4"):
        (tmp_path / d).mkdir()

    def ls(cid, d):
        return ToolCall(cid, "files", json.dumps({"action": "list", "path": d}))
    llm = _SeqLLM([AssistantTurn(content="", tool_calls=[ls("c1", "d1"), ls("c2", "d2")]),
                   AssistantTurn(content="", tool_calls=[ls("c3", "d3")]),
                   AssistantTurn(content="", tool_calls=[ls("c4", "d1")]),
                   AssistantTurn(content="", tool_calls=[ls("c5", "d4")]),
                   AssistantTurn(content="", tool_calls=[ls("c6", "d1")])])
    messages = await run_agent("go", llm, ToolRegistry([_files(tmp_path)]), lambda e: None,
                               verify_before_done=False)
    results = dict(_tool_results(messages))
    assert all(results[c]["ok"] and not results[c].get("repeated_read") for c in ("c1", "c4", "c5"))
    assert results["c6"].get("repeated_read") is True


def _scoped_files(tmp_path, ids):
    from glyph.knowledge.components import Component
    f = _files(tmp_path, approver=_yes)
    f.component_scope = {"ids": ids, "components": [
        Component(id="api", name="Api", paths=["src/api"]),
        Component(id="store", name="Store", paths=["src/store"])]}
    return f


def test_a_read_inside_another_component_runs_alone(tmp_path):
    """M4: reading another component's internals asks the person first — questions come one at a
    time, in order, so that read keeps its turn sequential. Its own component's files do not ask."""
    reg = ToolRegistry([_scoped_files(tmp_path, ["api"])])
    assert _call_concurrency(_call("files", action="read", path="src/store/db.py"), reg) is None
    assert _call_concurrency(_call("files", action="list", path="src/store"), reg) is None
    assert _call_concurrency(_call("files", action="read", path="src/api/a.py"), reg) == "read"
    assert _call_concurrency(_call("files", action="read", path="README.md"), reg) == "read"


async def test_stopped_reads_never_count_as_a_stuck_action(monkeypatch):
    """M5: two reads of one tool that Stop cancelled did not try and fail. Counted, they are one
    action failing twice, and with the limit at 2 the run ends `stuck`, not stopped."""
    monkeypatch.setattr(glyph_config, "NOPROGRESS_STOP", 2)
    probe = _Probe()
    tool = _Reader(probe=probe, delays={"a": 30, "b": 30})
    events = []
    async with asyncio.timeout(10):
        messages = await run_agent(
            "go", _SeqLLM([AssistantTurn(content="", tool_calls=[_read("c1", "a"), _read("c2", "b")])]),
            ToolRegistry([tool]), events.append, verify_before_done=False,
            should_stop=lambda: probe.peak == 2)
    assert all(r == {"ok": False, "error": CALL_STOPPED, "stopped": True}
               for _, r in _tool_results(messages))
    said = [e.content for e in events if e.type == "assistant_message_complete"]
    assert said and "Stopped by user" in said[-1]
    assert not any(glyph_config.STUCK_SENTINEL in s for s in said)
    assert not any(e.type == "notice" and "stuck" in e.message for e in events)


