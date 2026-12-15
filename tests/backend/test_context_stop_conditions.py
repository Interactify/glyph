"""A leaf that outgrows its window has to land somewhere.

Diagnosing a real run that died: the leaf split (⟂SPLIT⟂ was emitted) and then blocked with no
children, 25 tasks behind it. `_architect_decompose` was not failing silently — it was never called.
`_leaf_split_ratio` arms the split and is deliberately NOT gated on the large tier ("a context
window is physics"); the decomposer that catches the split still was (then `large_model_mode`, the
switch the tier replaced). With that setting on, every split was a guaranteed block.

Two halves of one decision, drifting apart. They are one predicate now.
"""
import pytest

from glyph import config as _cfg
from glyph.agent.engine import Engine


def _eng(*, auto_decompose: bool) -> Engine:
    e = Engine.__new__(Engine)
    e.auto_decompose_enabled = (lambda: auto_decompose)
    e._llm_settings = {}
    return e


@pytest.mark.parametrize("auto_decompose", [True, False])
def test_the_split_and_the_decomposer_are_always_armed_together(auto_decompose):
    """Whatever the settings, a run that splits can decompose and a run that cannot decompose does
    not split. Arming one without the other is the defect this pins."""
    e = _eng(auto_decompose=auto_decompose)

    splits = e._leaf_split_ratio() is not None
    lands = e._context_decompose_on()

    assert splits == lands, "a split with nowhere to land is a guaranteed block"


def test_a_capable_model_still_gets_the_decomposer():
    """The large tier means 'this model is capable, drop the guard rails a small one needs'.
    A context window is not a guard rail, and neither predicate reads the tier."""
    e = _eng(auto_decompose=True)
    assert e._context_decompose_on() is True
    assert e._leaf_split_ratio() == _cfg.CONTEXT_SPLIT_RATIO


def test_turning_auto_decompose_off_turns_both_off():
    e = _eng(auto_decompose=False)
    assert e._context_decompose_on() is False
    assert e._leaf_split_ratio() is None


# ── trimming must never make the prompt bigger ───────────────────────────────────────────────────

def test_trimming_a_result_can_never_grow_it():
    """`_trim_range` substituted `entry["summary"]` unconditionally, and `_summarize` returns a
    failed call's error text VERBATIM. Measured on the leaf that died: 46 failed calls carried
    199,016 characters of "summary", the largest 43,524 — replacing a result the cap had already
    held to 32,000. Compaction, running because the prompt was too big, made it bigger."""
    from glyph.agent.loop import _trim_range

    huge_error = "Traceback: " + ("scene validation failed at node /root/Player; " * 900)
    messages = [
        {"role": "system", "content": "sys"},
        {"role": "tool", "tool_call_id": "c1", "content": "R" * 32_000},
        {"role": "tool", "tool_call_id": "c2", "content": "R" * 32_000},
    ]
    before = [len(m["content"]) for m in messages]
    store = {"c1": {"summary": huge_error, "full": huge_error}}

    _trim_range(messages, 1, len(messages), limit=8_000, recall_store=store, base=0, calib=1.0)

    after = [len(m["content"]) for m in messages]
    assert all(a <= b for a, b in zip(after, before)), f"trimming grew a message: {before} -> {after}"
    assert after[1] < before[1], "it still has to actually trim"


def test_a_trimmed_result_keeps_its_recall_pointer_even_when_the_summary_is_dropped():
    """Falling back to the short form must not cost the address of the full text — that pointer is
    the only thing that makes trimming recoverable."""
    from glyph.agent.loop import _trim_range

    messages = [{"role": "system", "content": "sys"},
                {"role": "tool", "tool_call_id": "c1", "content": "R" * 5_000}]
    store = {"c1": {"summary": "E" * 90_000, "full": "E" * 90_000}}

    _trim_range(messages, 1, len(messages), limit=1_000, recall_store=store, base=0, calib=1.0)

    assert 'recall("c1")' in messages[1]["content"]


# ── a learned factor sitting on either clamp is a reading, not a fact ────────────────────────────

def test_only_a_plausible_ratio_survives_a_restart():
    """This used to reject anything NEAR a clamp, on the theory that a low factor is the dangerous
    direction. A six-day run replaced that theory with a measurement: the real char/4 ratio on this
    server runs 0.31 (repetitive text) to 1.79 (dense JSON), so 0.4 is an honest reading and
    refusing it threw away good information. What is never honest is a value outside that band —
    and the exact clamp values 0.5 and 4.0 stay refused regardless, because they are the fingerprint
    of the writer that clamped instead of declining (see `learn_calibration`)."""
    from glyph.agent.loop import _CTX_CALIB, load_ctx_calib, context_calibration

    orig = dict(_CTX_CALIB)
    try:
        _CTX_CALIB.clear()
        load_ctx_calib({"clamped-low": 0.5, "clamped-high": 4.0,   # the old writer's fingerprint
                        "honest": 1.3, "repetitive": 0.4,          # both real ratios — kept
                        "impossible": 8.0, "absurd": 0.05})        # not ratios at all
        assert _CTX_CALIB == {"honest": 1.3, "repetitive": 0.4}
        for gone in ("clamped-low", "clamped-high", "impossible", "absurd"):
            assert context_calibration(gone) == 1.0, gone
    finally:
        _CTX_CALIB.clear()
        _CTX_CALIB.update(orig)


# ── when compaction cannot reach its target, say so ──────────────────────────────────────────────

class _Answers:
    def __init__(self):
        self.calls = 0

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        from glyph.agent.llm import AssistantTurn
        self.calls += 1
        return AssistantTurn(content="done", tool_calls=[], usage={})


async def _notices(task, limit):
    from glyph.agent.loop import run_agent
    from glyph.tools.base import ToolRegistry
    events = []
    await run_agent(task, _Answers(), ToolRegistry([]), events.append, max_steps=1,
                    context_limit=limit, model="m")
    return [e.message for e in events if getattr(e, "type", None) == "notice"]


async def test_it_says_so_when_the_prompt_is_over_budget_and_cannot_be_trimmed():
    """`_compact_run_messages` answers "did I trim anything", and the caller only ever used that to
    print a one-time notice. Nobody asked the question that matters — is it small enough NOW — so a
    run whose bulk is untrimmable (the task itself, tool-call arguments, assistant turns) sailed past
    its budget in silence until the provider refused it. This is not a behaviour change: the run
    still tries, and a rejection is still how the real window gets learned. It stops being silent."""
    msgs = await _notices("X" * 200_000, 8_000)
    said = [m for m in msgs if "8,000-token window" in m]
    assert said, msgs
    assert "already have been" in said[0], "it has to say compaction has nothing left to give"
    assert "outgrew the window rather than failing at the work" in said[0], (
        "and it has to name the distinction that matters when the run ends")


async def test_an_ordinary_run_stays_quiet():
    assert await _notices("a small task", 100_000) == []
