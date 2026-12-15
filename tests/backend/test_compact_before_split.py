"""A plan leaf never compacted. It only ever split.

Measured over a six-day run: 27 splits, 24.25 of 68.8 hours of generation inside delegations that
ended in one, and the in-run compactor unreachable for every one of them. The cause is ordering, not
logic: the split gate at loop.py fires at CONTEXT_SPLIT_RATIO (0.65) and RETURNS, and the compactor
sits below it behind its own 0.75 gate. A leaf with a split ratio armed can never reach 0.75, so the
mechanism built to keep a run inside its window is dead code for exactly the runs it was built for.

Compacting first is also the right order on its own terms: splitting is expensive (the leaf's work
is discarded and the task is re-planned), trimming is cheap (the full text stays in recall_store).
You try the cheap remedy before the expensive one."""
import pytest

from glyph.agent.llm import AssistantTurn
from glyph.agent.loop import _compact_run_messages, run_agent
from pydantic import BaseModel

from glyph.tools.base import Tool, ToolRegistry


def _messages(n_results: int, chars: int) -> list[dict]:
    msgs = [{"role": "system", "content": "sys"}, {"role": "user", "content": "task"}]
    for i in range(n_results):
        msgs.append({"role": "tool", "tool_call_id": f"c{i}", "content": "R" * chars})
    return msgs


def test_the_compactor_can_be_asked_to_engage_earlier_than_a_split():
    """Its own gate is 0.75 and the split is 0.65 — so without a lower engage point, ordering alone
    changes nothing. The caller has to be able to say "start before the split would"."""
    msgs = _messages(10, 1200)                       # ~3,000 tokens estimated
    # 0.75 * 5000 = 3750 → the default gate does not fire
    assert _compact_run_messages(msgs, limit=5000, keep_recent=2, calib=1.0) is False
    # asked to engage at 0.5 → 2,500 → it does
    assert _compact_run_messages(msgs, limit=5000, keep_recent=2, calib=1.0, engage_at=0.5) is True


def test_engaging_early_still_stops_below_where_it_started():
    """A compactor that trims to a target ABOVE its own engage point would trim nothing, or loop."""
    msgs = _messages(14, 1200)
    _compact_run_messages(msgs, limit=5000, keep_recent=2, calib=1.0, engage_at=0.5)
    from glyph.agent.loop import _estimate_tokens
    assert _estimate_tokens(msgs) < 0.5 * 5000


# ── the ordering, end to end ─────────────────────────────────────────────────────────────────────

class _BigResults:
    """Calls the blob tool with a DIFFERENT size each turn — identical arguments would trip the
    repeat guard long before the context question ever arises."""

    def __init__(self, chars: int):
        self.chars, self.calls = chars, 0

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        from glyph.agent.llm import ToolCall
        import json
        self.calls += 1
        if self.calls > 9:
            return AssistantTurn(content="done", tool_calls=[], usage={})
        return AssistantTurn(content="", usage={}, tool_calls=[
            ToolCall(f"c{self.calls}", "blob", json.dumps({"n": self.chars + self.calls}))])


class _BlobArgs(BaseModel):
    n: int = 1000


class _Blob(Tool):
    name = "blob"
    description = "returns a large result"
    args_model = _BlobArgs

    async def run(self, args: _BlobArgs) -> dict:
        return {"ok": True, "text": "R" * args.n}


async def _run(split_ratio, limit, chars, task="t"):
    events = []
    llm = _BigResults(chars)
    await run_agent(task, llm, ToolRegistry([_Blob()]), events.append, max_steps=11,
                    context_limit=limit, model="m", context_split_ratio=split_ratio)
    split = any(getattr(e, "type", None) == "assistant_message_complete"
                and "⟂SPLIT⟂" in (getattr(e, "content", "") or "") for e in events)
    compacted = any(getattr(e, "type", None) == "notice"
                    and "Compressing" in (getattr(e, "message", "") or "") for e in events)
    return split, compacted, llm.calls


async def test_a_leaf_compacts_before_it_gives_up_and_splits():
    """The regression this file exists for. With the old ordering the run split on its second turn
    and the compactor never ran; trimming first keeps the leaf working on its own task."""
    split, compacted, calls = await _run(split_ratio=0.65, limit=8_000, chars=9_000)

    assert compacted, "the cheap remedy has to be tried"
    assert not split, "and it was enough — the leaf's work should not have been thrown away"
    assert calls > 2, "the leaf kept going instead of ending on turn two"


async def test_a_leaf_that_compaction_cannot_save_still_splits():
    """Compacting first must not DISARM the split — only make it the second answer, not the first.

    This asserts the split and not the compaction notice, deliberately. The notice fires when
    something was actually trimmed, and in a window this small there is nothing trimmable yet on the
    turn the budget is blown: the fixed preamble alone is most of it. An earlier version asserted
    "it still tried" and was really asserting a notice — which then broke the moment the system
    persona grew by a paragraph, for no reason connected to what it was guarding.

    The untrimmable part is the task itself here, not the persona: this test used to lean on a
    ≈2,500-token persona to blow a 3,000-token window, and passed only while the persona stayed
    that large. A task of ≈2,500 tokens makes "compaction cannot save it" a fact of the test."""
    split, _compacted, _ = await _run(split_ratio=0.65, limit=3_000, chars=60_000,
                                      task="build the thing " * 600)

    assert split, "when trimming cannot get under the ratio, the split is still there"
