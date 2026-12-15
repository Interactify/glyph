"""Tests for the run-level unproductive-turn circuit-breaker (Task 1)."""
import json

import glyph.config as _config
from glyph.agent.loop import run_agent
from glyph.agent.llm import AssistantTurn, ToolCall
from glyph.tools.base import ToolRegistry
from glyph.tools.shell import ShellTool


class ScriptedLLM:
    def __init__(self, turns):
        self.turns = list(turns)
        self.calls = 0

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        turn = self.turns[self.calls % len(self.turns)]
        self.calls += 1
        if turn.content and on_token:
            on_token(turn.content)
        return turn


def _collector():
    out = []
    return out, out.append


def _types(out):
    return [e.type for e in out]


async def test_loop_progress_events_emitted_with_climbing_count():
    """Turns with no tool calls emit loop_progress with incrementing count."""
    turns = [AssistantTurn(content="", tool_calls=[], reasoning="thinking...") for _ in range(6)]
    turns.append(AssistantTurn(content="Done.", tool_calls=[]))

    reg = ToolRegistry([ShellTool()])
    out, emit = _collector()
    old_stop, old_nudge = _config.LOOP_STOP, _config.LOOP_NUDGE
    _config.LOOP_STOP = 5
    _config.LOOP_NUDGE = 3
    try:
        await run_agent("test", ScriptedLLM(turns), reg, emit, max_steps=20)
    finally:
        _config.LOOP_STOP = old_stop
        _config.LOOP_NUDGE = old_nudge

    lp_events = [e for e in out if e.type == "loop_progress"]
    assert lp_events, "loop_progress events must be emitted"
    counts = [e.count for e in lp_events]
    # first event is count=0 (emitted at run start); subsequent ones climb
    increments = [c for c in counts if c > 0]
    assert increments, "loop_progress must emit non-zero counts on unproductive turns"
    assert increments[0] >= 1
    assert increments[-1] >= 3


async def test_nudge_injected_at_loop_nudge():
    """A note is appended to messages at LOOP_NUDGE consecutive unproductive turns."""
    turns = [AssistantTurn(content="", tool_calls=[], reasoning="still thinking") for _ in range(6)]
    turns.append(AssistantTurn(content="Here is my answer.", tool_calls=[]))

    class CapturingLLM:
        def __init__(self, scripted_turns):
            self.turns = scripted_turns
            self.calls = 0
            self.seen_messages = []

        async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
            self.seen_messages.append(list(messages))
            turn = self.turns[self.calls % len(self.turns)]
            self.calls += 1
            return turn

    reg = ToolRegistry([ShellTool()])
    out, emit = _collector()
    old_stop, old_nudge = _config.LOOP_STOP, _config.LOOP_NUDGE
    _config.LOOP_STOP = 5
    _config.LOOP_NUDGE = 2
    llm = CapturingLLM(turns)
    try:
        await run_agent("test", llm, reg, emit, max_steps=20)
    finally:
        _config.LOOP_STOP = old_stop
        _config.LOOP_NUDGE = old_nudge

    nudge_found = False
    for msgs in llm.seen_messages:
        for m in msgs:
            if isinstance(m.get("content"), str) and "neither a tool call nor an answer" in m["content"].lower():
                nudge_found = True
                break
    assert nudge_found, "The deliberating note must appear in messages at LOOP_NUDGE"


async def test_subagent_aborts_with_stuck_sentinel_at_loop_stop():
    """Sub-agent (verifier=None) aborts at LOOP_STOP with a STUCK_SENTINEL result."""
    turns = [AssistantTurn(content="", tool_calls=[], reasoning="pondering") for _ in range(10)]

    reg = ToolRegistry([ShellTool()])
    out, emit = _collector()
    old_stop, old_nudge = _config.LOOP_STOP, _config.LOOP_NUDGE
    _config.LOOP_STOP = 5
    _config.LOOP_NUDGE = 3
    try:
        await run_agent("test", ScriptedLLM(turns), reg, emit, max_steps=20, verifier=None)
    finally:
        _config.LOOP_STOP = old_stop
        _config.LOOP_NUDGE = old_nudge

    t = _types(out)
    assert "run_finished" in t, "run_finished must be emitted on abort"
    amc_events = [e for e in out if e.type == "assistant_message_complete"]
    assert amc_events, "AssistantMessageComplete must be emitted"
    last_amc = amc_events[-1]
    assert last_amc.content.startswith(_config.STUCK_SENTINEL), (
        f"Sub-agent abort must start with STUCK_SENTINEL, got: {last_amc.content!r}"
    )
    # The raw sentinel must be marked internal so the UI never renders it; a clean Notice explains it.
    assert last_amc.internal is True, "STUCK sentinel message must be internal (captured, not shown raw)"
    notices = [e for e in out if e.type == "notice"]
    assert any("stuck" in n.message.lower() for n in notices), "a clean Notice must explain the stop"


async def test_orchestrator_aborts_with_finished_message_at_loop_stop():
    """Orchestrator (verifier is not None) aborts with a clear finished message."""
    turns = [AssistantTurn(content="", tool_calls=[], reasoning="pondering") for _ in range(10)]

    reg = ToolRegistry([ShellTool()])
    out, emit = _collector()
    old_stop, old_nudge = _config.LOOP_STOP, _config.LOOP_NUDGE
    _config.LOOP_STOP = 5
    _config.LOOP_NUDGE = 3

    async def fake_verifier(messages, **_):
        return True, "ok"

    try:
        await run_agent("test", ScriptedLLM(turns), reg, emit, max_steps=20, verifier=fake_verifier)
    finally:
        _config.LOOP_STOP = old_stop
        _config.LOOP_NUDGE = old_nudge

    t = _types(out)
    assert "run_finished" in t
    amc_events = [e for e in out if e.type == "assistant_message_complete"]
    assert amc_events
    last_amc = amc_events[-1]
    assert not last_amc.content.startswith(_config.STUCK_SENTINEL), (
        "Orchestrator abort must NOT use STUCK_SENTINEL"
    )
    assert ("stuck" in last_amc.content.lower()
            or "loop" in last_amc.content.lower()
            or "progress" in last_amc.content.lower())


async def test_productive_tool_calls_reset_unproductive_counter():
    """A run that makes real tool calls each turn never trips the circuit-breaker."""
    turns = [
        AssistantTurn(content="", tool_calls=[
            ToolCall(id=f"c{i}", name="shell", arguments=json.dumps({"command": f"echo {i}"}))
        ])
        for i in range(10)
    ]
    turns.append(AssistantTurn(content="All done!", tool_calls=[]))

    reg = ToolRegistry([ShellTool()])
    out, emit = _collector()
    old_stop, old_nudge = _config.LOOP_STOP, _config.LOOP_NUDGE
    _config.LOOP_STOP = 5
    _config.LOOP_NUDGE = 3
    try:
        await run_agent("test", ScriptedLLM(turns), reg, emit, max_steps=20, verifier=None)
    finally:
        _config.LOOP_STOP = old_stop
        _config.LOOP_NUDGE = old_nudge

    t = _types(out)
    assert "run_finished" in t
    assert "run_error" not in t
    lp_events = [e for e in out if e.type == "loop_progress" and e.count > 0]
    assert not lp_events, "Productive runs must not emit non-zero loop_progress"
    amc_events = [e for e in out if e.type == "assistant_message_complete"]
    for e in amc_events:
        assert not e.content.startswith(_config.STUCK_SENTINEL)
