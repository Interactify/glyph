import json

import pytest

from glyph.agent.llm import AssistantTurn, ToolCall
from glyph.agent.orchestrator import run_task
from glyph.builtin.tools import FilesTool
from glyph.knowledge.models import Skill
from glyph.knowledge.store import KnowledgeStore
from glyph.tools.base import ToolRegistry
from glyph.tools.shell import ShellTool


class ScriptedLLM:
    def __init__(self, turns):
        self.turns = list(turns)
        self.calls = 0
        self.first_messages = None

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        if self.calls == 0:
            self.first_messages = messages
        turn = self.turns[self.calls]
        self.calls += 1
        return turn


@pytest.fixture
def store(tmp_path):
    return KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))


async def test_run_task_injects_memory_and_returns_transcript(store):
    # Skills are on-demand now; only durable memory is injected into the base prompt.
    store.append_memory("Server lives at example.com", "global")
    llm = ScriptedLLM([
        AssistantTurn(content="All done.", tool_calls=[]),  # agent turn only — no reflection inline
    ])
    events = []
    transcript = await run_task("do x", llm, ToolRegistry([ShellTool()]), store, events.append)

    # durable memory was injected into the agent's first (system) message
    system = next(m for m in llm.first_messages if m["role"] == "system")
    assert "example.com" in system["content"]

    # the run announced memory in play, but did NOT pre-list skills (those load on demand)
    used = next(e for e in events if getattr(e, "type", None) == "knowledge_used")
    assert used.skills == []
    assert used.memory >= 1

    # run_task no longer reflects inline — only the single agent turn ran
    assert llm.calls == 1
    assert not any(getattr(e, "type", None) == "knowledge_learned" for e in events)

    # run_task RETURNS the transcript (list of message dicts) for the engine to reflect on:
    # the system prompt first, then the user task.
    assert isinstance(transcript, list)
    assert transcript[0]["role"] == "system"
    assert any(m["role"] == "user" and m["content"] == "do x" for m in transcript)


class _Scripted:
    def __init__(self, turns):
        self.turns = list(turns); self.calls = 0
    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        t = self.turns[self.calls]; self.calls += 1
        return t


@pytest.mark.parametrize("flag", [True, False])
async def test_run_task_forwards_the_verify_gate(tmp_path, monkeypatch, flag):
    import glyph.agent.orchestrator as orch
    seen = {}

    async def fake_run_agent(task, llm, registry, emit, **kw):
        seen["verify_before_done"] = kw["verify_before_done"]
        return []
    monkeypatch.setattr(orch, "run_agent", fake_run_agent)
    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))
    await run_task("change", _Scripted([]), ToolRegistry([FilesTool()]),
                   store, (lambda e: None), verify_before_done=flag)
    assert seen["verify_before_done"] is flag
