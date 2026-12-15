"""A request carrying a screenshot failed, and Glyph said why — always the same why.

"📷 Screenshot omitted — the model's context is too small for vision. Increase the model's context
length in LM Studio (≥16k) to use images." On a run against oMLX with a 150,000-token window. The
server's own log, at the same second, said the Mac had hit its memory limit prefilling a 108k-token
prompt: `Request aborted: process memory limit exceeded (usage 111.1 GB, …)`. Wrong cause, wrong
server, wrong advice — and the real error was thrown away.
"""
import pytest

from glyph.agent import events as ev
from glyph.agent.llm import AssistantTurn
from glyph.agent.loop import run_agent, screenshot_dropped_notice
from glyph.tools.base import ToolRegistry

OMLX_MEMORY = ("Request aborted: process memory limit exceeded (usage 111.1 GB, abort threshold (hard "
               "watermark) 109.0 GB, dynamic ceiling 114.7 GB). Close other apps to free RAM (static cap "
               "is 122.00 GB but only 3.60 GB is reclaimable right now), raise memory_guard_tier (safe → "
               "balanced → aggressive), or reduce context length.")


def test_the_real_omlx_rejection_is_named_as_memory_not_context():
    text = screenshot_dropped_notice(OMLX_MEMORY)
    assert "ran out of memory" in text
    assert "process memory limit exceeded" in text          # the server's own words reach the person
    assert "LM Studio" not in text and "too small for vision" not in text
    assert "in Settings" not in text      # the server decides its window: nothing to pin there


@pytest.mark.parametrize("error", [
    "Message too long: 53351 tokens exceeds the 38400-token context window.",
    "This model's maximum context length is 8192 tokens, however you requested 9000",
])
def test_a_context_overflow_is_named_as_one(error):
    assert "did not fit the model's context window" in screenshot_dropped_notice(error)


@pytest.mark.parametrize("error", [
    "Error code: 400 - model does not support image input",
    "This model is not multimodal",
])
def test_a_model_that_takes_no_images_is_named_as_one(error):
    assert "could not take the image" in screenshot_dropped_notice(error)


def test_an_error_it_cannot_explain_is_shown_rather_than_explained():
    text = screenshot_dropped_notice("Connection reset by peer")
    assert "refused the request" in text and "Connection reset by peer" in text
    assert "memory" not in text and "context window" not in text


def test_a_huge_error_is_shortened():
    assert len(screenshot_dropped_notice("boom " * 500)) < 500


class _RejectsTheImageOnce:
    def __init__(self, error):
        self.error, self.calls = error, 0

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        self.calls += 1
        if any(isinstance(m.get("content"), list) for m in messages):
            raise RuntimeError(self.error)
        return AssistantTurn(content="Done.", tool_calls=[])


def _with_screenshot():
    return [{"role": "user", "content": [
        {"type": "text", "text": "Screenshot from the tool you just called — use the image to answer:"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,iVBORw0KGgo="}}]}]


async def test_through_the_run_loop_the_notice_carries_the_servers_reason():
    events = []
    llm = _RejectsTheImageOnce(OMLX_MEMORY)
    await run_agent("look at the map", llm, ToolRegistry([]), events.append, max_steps=2,
                    history=_with_screenshot(), context_limit=150_000, verify_before_done=False)
    notices = [e.message for e in events if isinstance(e, ev.Notice) and "Screenshot" in e.message]
    assert notices and "ran out of memory" in notices[0] and "LM Studio" not in notices[0]
    assert llm.calls == 2                                     # dropped and retried as text


async def test_a_rejection_that_names_the_window_is_learned_even_when_the_retry_works():
    learned = []

    async def on_overflow(model, window):
        learned.append((model, window))
    llm = _RejectsTheImageOnce("Message too long: 53351 tokens exceeds the 38400-token context window.")
    await run_agent("look", llm, ToolRegistry([]), lambda e: None, max_steps=2, model="m",
                    history=_with_screenshot(), context_limit=150_000, verify_before_done=False,
                    on_context_overflow=on_overflow)
    assert learned == [("m", 38400)]
