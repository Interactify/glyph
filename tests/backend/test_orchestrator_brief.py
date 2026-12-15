from glyph.agent.orchestrator import run_task
from glyph.agent.llm import AssistantTurn
from glyph.tools.base import ToolRegistry
from glyph.knowledge.store import KnowledgeStore


class _CaptureLLM:
    def __init__(self): self.system = None
    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        self.system = next((m["content"] for m in messages if m["role"] == "system"), "")
        return AssistantTurn(content="ok", tool_calls=[])


async def test_brief_is_injected_into_the_main_run_system_prompt(tmp_path):
    llm = _CaptureLLM()
    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))
    await run_task("byg det", llm, ToolRegistry([]), store, lambda e: None,
                   role="Du er Glyph.", brief="Mina Barbershop, Øverødvej 9A.", verify_before_done=False)
    assert "PROJECT BRIEF" in llm.system
    assert "Mina Barbershop" in llm.system
