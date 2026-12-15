# tests/backend/test_compaction_role.py
from glyph.agent.compaction import summarize


class _CaptureLLM:
    def __init__(self): self.system = None
    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        self.system = next((m["content"] for m in messages if m["role"] == "system"), "")
        from glyph.agent.llm import AssistantTurn
        return AssistantTurn(content="resumé", tool_calls=[])


async def test_summarize_includes_the_project_role():
    llm = _CaptureLLM()
    await summarize([{"role": "user", "content": "hej"}], llm,
                    role="Projekt: fintech-mobilapp med OAuth.")
    assert "fintech-mobilapp" in llm.system


async def test_summarize_without_role_is_unchanged():
    llm = _CaptureLLM()
    await summarize([{"role": "user", "content": "hej"}], llm)
    from glyph.agent.compaction import SUMMARY_PROMPT
    assert llm.system == SUMMARY_PROMPT
