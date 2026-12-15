from glyph.agent.loop import run_agent
from glyph.agent.llm import AssistantTurn
from glyph.tools.base import ToolRegistry


class LoopedLLM:
    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        return AssistantTurn(content="kort svar", tool_calls=[], looped=True)


def _collector():
    out = []
    return out, out.append


async def test_run_agent_emits_a_notice_when_the_turn_looped():
    events, emit = _collector()
    await run_agent("opgave", LoopedLLM(), ToolRegistry([]), emit, max_steps=1)
    assert any(getattr(e, "type", None) == "notice" and "looping" in getattr(e, "message", "")
               for e in events)
