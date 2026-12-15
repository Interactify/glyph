from glyph.agent.llm import _looping, _phrase_looping


def test_detects_a_repeated_block():
    block = "I think the best approach here is to carefully reconsider. "  # 58 chars
    assert _looping(block * 6, min_unit=40, repeats=5) is True


def test_normal_prose_is_not_a_loop():
    text = ("The capital of France is Paris. It sits on the Seine and is known for the "
            "Louvre, the Eiffel Tower, and its cafes. Tourism drives much of its economy.")
    assert _looping(text, min_unit=40, repeats=5) is False


def test_repetition_below_threshold_is_not_a_loop():
    block = "I think the best approach here is to carefully reconsider. "
    assert _looping(block * 4, min_unit=40, repeats=5) is False  # 4 < 5


def test_exactly_threshold_repeats_trips():
    block = "I think the best approach here is to carefully reconsider. "
    assert _looping(block * 5, min_unit=40, repeats=5) is True


# ── Near-verbatim "circling" — the reasoning-loop class the exact-block check missed ──────────────

def test_phrase_circling_loop_detected():
    # The model re-states the SAME long phrase with different framing each time — NOT a verbatim block
    # (so the exact-block check above misses it), but clearly stuck circling the same idea.
    phrase = "scans around each building's perimeter for empty tiles adjacent to roads"
    text = (
        f"First, I'll add a function that {phrase} and places parking. "
        f"Wait, let me reconsider — the function should {phrase}, then place zones. "
        f"Actually the cleanest is a helper that {phrase} before placing parking. "
        f"Hmm, re-thinking it: the routine simply {phrase} and then drops zones. "
        f"So to summarize: add something that {phrase} and drops parking zones there."
    )
    assert _looping(text, min_unit=40, repeats=5) is True


def test_phrase_looping_helper_direct():
    p = "the same long phrase repeated several distinct times here now"
    assert _phrase_looping(p + " a " + p + " b " + p + " c " + p, words=8, occurrences=4) is True


def test_progressive_reasoning_is_not_a_loop():
    # Long, genuinely-progressing thinking must NOT be flagged — no phrase repeats.
    text = (
        "I need to generate the road grid first, with main avenues every few blocks. "
        "Then place buildings along those roads, varying their footprints and colours. "
        "After that, parking zones go beside buildings wherever there is free space. "
        "Finally the player and the cars need collision against the building rectangles, "
        "and the camera should follow the player smoothly across the scrolling map."
    )
    assert _looping(text, min_unit=40, repeats=5) is False


# ---------------------------------------------------------------------------
# Docs-only runs are not invisible (the markdown carve-out)
# ---------------------------------------------------------------------------
import json as _json
import pytest as _pytest

from glyph.agent.llm import AssistantTurn as _Turn, ToolCall as _Call
from glyph.agent.loop import (EMPTY_DONE_MSG, ERROR_RESULT_MARKERS, NO_RESPONSE_MSG, run_agent)
from glyph.tools.base import ToolRegistry as _Registry
from glyph.builtin.tools import FilesTool as _FilesTool


class _Scripted:
    def __init__(self, turns):
        self.turns = list(turns)
    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        return self.turns.pop(0) if self.turns else _Turn(content="done", tool_calls=[])


@_pytest.mark.asyncio
async def test_a_docs_only_run_faces_the_verifier(tmp_path):
    """The exact hole behind 'wrote one markdown file, reported done': doc writes never set
    code_changed, so BOTH verify gates were skipped. A docs-only run now meets the verifier."""
    calls = []
    async def verifier(messages, *, task="", acceptance="", **_):
        calls.append(True)
        return True, "GODKENDT"

    turns = [
        _Turn(content="", tool_calls=[_Call("c1", "files", _json.dumps(
            {"action": "write", "path": str(tmp_path / "notes.md"), "content": "# hi"}))]),
        _Turn(content="I wrote the document.", tool_calls=[]),
    ]
    await run_agent("write notes.md", _Scripted(turns), _Registry([_FilesTool()]),
                    lambda e: None, verify_before_done=True, verifier=verifier, max_steps=6)
    assert calls == [True]


@_pytest.mark.asyncio
async def test_a_pure_answer_run_still_skips_the_verifier(tmp_path):
    """No writes at all → nothing to verify; a Q&A turn must not pay a verifier round-trip."""
    calls = []
    async def verifier(messages, *, task="", acceptance="", **_):
        calls.append(True)
        return True, "GODKENDT"
    await run_agent("what is 2+2?", _Scripted([_Turn(content="4", tool_calls=[])]),
                    _Registry([_FilesTool()]), lambda e: None,
                    verify_before_done=True, verifier=verifier, max_steps=4)
    assert calls == []


def test_the_canned_messages_are_error_results():
    """The engine detects a report-less run by CONSTANT — if the emit-site strings drift, this
    breaks the build instead of silently re-opening the hole."""
    assert NO_RESPONSE_MSG in ERROR_RESULT_MARKERS
    assert EMPTY_DONE_MSG in ERROR_RESULT_MARKERS
    assert "did not give a response" in NO_RESPONSE_MSG
