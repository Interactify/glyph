"""A run sized against a stale ceiling corrects itself as soon as the model answers.

Before the first call there is nothing running for the provider to describe, so a ceiling learned
from an old rejection sizes the whole run: results capped at a fraction of their length, compaction
from the second turn, and a final answer written with the evidence already gone. That is the shape
of the review this came from — 8,192 tokens against a model loaded with 262,144."""
from pydantic import BaseModel

from glyph.agent.llm import AssistantTurn, ToolCall
from glyph.agent.loop import run_agent
from glyph.tools.base import Tool, ToolRegistry


class _PingArgs(BaseModel):
    pass


class _Answering:
    def __init__(self, prompt_tokens=4000):
        self.prompt_tokens = prompt_tokens

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        return AssistantTurn(content="done", tool_calls=[],
                             usage={"prompt": self.prompt_tokens, "completion": 5})


def _collector():
    out = []
    return out, out.append


async def test_the_run_adopts_the_real_window_and_says_so():
    events, emit = _collector()
    asked = []

    async def answered(model, prompt_tokens):
        asked.append((model, prompt_tokens))
        return 262144

    await run_agent("t", _Answering(), ToolRegistry([]), emit, max_steps=1,
                    context_limit=8192, model="m", on_model_answered=answered)

    assert asked == [("m", 4000)]
    assert any(getattr(e, "type", None) == "notice" and "262,144" in getattr(e, "message", "")
               for e in events)
    usage = [e for e in events if getattr(e, "type", None) == "context_usage"]
    assert usage[-1].limit == 262144


class _Ping(Tool):
    name = "ping"
    description = "does nothing"
    args_model = _PingArgs

    async def run(self, args):
        return {"ok": True}


async def test_it_asks_once_when_nothing_is_wrong():
    """The hook is cheap but not free — an ordinary run must not re-ask on every turn."""
    calls = []

    async def answered(model, prompt_tokens):
        calls.append(prompt_tokens)
        return None

    _events, emit = _collector()

    class _ToolThenAnswer:
        def __init__(self):
            self.n = 0

        async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
            self.n += 1
            usage = {"prompt": 100 * self.n, "completion": 1}
            if self.n == 1:
                return AssistantTurn(content="", tool_calls=[ToolCall("c1", "ping", "{}")],
                                     usage=usage)
            return AssistantTurn(content="done", tool_calls=[], usage=usage)

    llm = _ToolThenAnswer()
    await run_agent("t", llm, ToolRegistry([_Ping()]), emit, max_steps=3,
                    context_limit=262144, model="m", on_model_answered=answered)
    assert llm.n >= 2          # the run really did make more than one model call
    assert calls == [100]      # …and the hook was asked only after the first


async def test_a_hook_that_fails_does_not_take_the_run_with_it():
    events, emit = _collector()

    async def boom(model, prompt_tokens):
        raise RuntimeError("provider unreachable")

    await run_agent("t", _Answering(), ToolRegistry([]), emit, max_steps=1,
                    context_limit=8192, model="m", on_model_answered=boom)
    assert any(getattr(e, "type", None) == "assistant_message_complete" for e in events)
