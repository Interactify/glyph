"""A large window is not a large budget.

GLM-5.3-Flash lists 1,048,576 tokens, so every gate set as a share of the window (trim at 0.75,
cap one result at 8%) sat far above anything a run reached: a week-long session peaked at 158,533
and never trimmed once, carrying 84k-token results. Measured on that model (2026-10-22, spec
docs/superpowers/specs/2026-10-22-context-carries-evidence-design.md): it still answers right at
300k but starts re-checking instead of recalling, and a cold read there takes 3.6 minutes. So the
gates take a per-model budget, and the window stays what it is."""
import json

from pydantic import BaseModel

from glyph.agent.context_budget import CARRY_MIN, carries_transcript, context_budget
from glyph.agent.llm import AssistantTurn, ToolCall
from glyph.agent.loop import _cap_result_payload, run_agent
from glyph.tools.base import Tool, ToolRegistry


def test_no_model_is_held_below_its_window():
    """The person's decision (2026-10-22): nothing is cut before it has to be. GLM and DeepSeek were
    measured (every answer right to 598k and 495k), and the measurement is kept as documentation,
    not as a limit."""
    assert context_budget("GLM-5.3-Flash", 1_048_576) == 1_048_576
    assert context_budget("DeepSeek-V4.1-Flash", 524_288) == 524_288


def test_a_ceiling_when_one_is_set_is_never_above_the_window(monkeypatch):
    from glyph.agent import context_budget as cb
    monkeypatch.setattr(cb, "MEASURED_CEILINGS", {"glm-5.3-flash": 300_000})
    assert context_budget("GLM-5.3-Flash", 1_048_576) == 300_000
    assert context_budget("glm-5.3-flash", 200_000) == 200_000
    assert context_budget("mac::GLM-5.3-Flash", 1_048_576) == 300_000  # a model on another server


def test_unmeasured_model_budget_is_its_window():
    assert context_budget("Qwen3.8-Flash-Next", 262_144) == 262_144


def test_carry_threshold():
    assert CARRY_MIN == 65_536
    assert carries_transcript(65_536)
    assert not carries_transcript(38_400)


class _BlobArgs(BaseModel):
    n: int = 1000


class _Blob(Tool):
    name = "blob"
    description = "returns a large result"
    args_model = _BlobArgs

    async def run(self, args: _BlobArgs) -> dict:
        return {"ok": True, "text": "R" * args.n}


class _Script:
    """Asks for a big result each turn (sizes differ so the repeat guard stays out of it), and
    keeps every prompt it was sent."""

    def __init__(self, chars: int, turns: int):
        self.chars, self.turns, self.calls, self.seen = chars, turns, 0, []

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        self.calls += 1
        self.seen.append([dict(m) for m in messages])
        if self.calls > self.turns:
            return AssistantTurn(content="done", tool_calls=[], usage={})
        return AssistantTurn(content="", usage={}, tool_calls=[
            ToolCall(f"c{self.calls}", "blob", json.dumps({"n": self.chars + self.calls}))])


def _pointers(prompt: list[dict]) -> int:
    return sum(1 for m in prompt if isinstance(m.get("content"), str) and 'recall("' in m["content"])


async def _run(budget):
    llm = _Script(chars=120_000, turns=12)
    await run_agent("t", llm, ToolRegistry([_Blob()]), lambda e: None, max_steps=20,
                    context_limit=1_048_576, model="m", large_model=True, context_budget=budget)
    return llm


async def test_trim_engages_at_the_budget_not_the_window():
    llm = await _run(300_000)
    assert _pointers(llm.seen[-1]) > 0, "≈290k tokens of results under a 300k budget must be cut"


async def test_without_a_budget_the_window_rules_as_before():
    llm = await _run(None)
    assert _pointers(llm.seen[-1]) == 0, "290k of a 1M window is under every gate"


def test_result_cap_follows_the_limit_it_is_given():
    assert len(_cap_result_payload("x" * 200_000, "id1", 300_000)) < 200_000
    assert _cap_result_payload("x" * 200_000, "id1", 1_048_576) == "x" * 200_000


async def test_the_loop_caps_one_result_against_the_budget():
    """One 200k-character read is 8% of a 1M window's cap (335k) but over a 300k budget's (96k)."""
    llm = _Script(chars=200_000, turns=1)
    await run_agent("t", llm, ToolRegistry([_Blob()]), lambda e: None, max_steps=5,
                    context_limit=1_048_576, model="m", large_model=True, context_budget=300_000)
    tool_msgs = [m for m in llm.seen[-1] if m.get("role") == "tool"]
    assert tool_msgs and len(tool_msgs[0]["content"]) < 200_000
    assert 'recall("c1")' in tool_msgs[0]["content"]


# ── the meter says what it shows ─────────────────────────────────────────────────────────────────

class _Measured:
    """Reports a server-measured prompt size per turn, rising then falling."""

    def __init__(self, sizes):
        self.sizes, self.calls = list(sizes), 0

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        size = self.sizes[min(self.calls, len(self.sizes) - 1)]
        self.calls += 1
        if self.calls >= len(self.sizes):
            return AssistantTurn(content="done", tool_calls=[], usage={"prompt": size, "prompt_last": size})
        return AssistantTurn(content="", usage={"prompt": size, "prompt_last": size}, tool_calls=[
            ToolCall(f"c{self.calls}", "blob", json.dumps({"n": 100 + self.calls}))])


async def test_every_reading_carries_the_runs_peak_and_budget():
    events = []
    await run_agent("t", _Measured([40_000, 158_533, 90_000]), ToolRegistry([_Blob()]), events.append,
                    max_steps=6, context_limit=1_048_576, model="m", large_model=True, context_budget=300_000)
    readings = [e for e in events if getattr(e, "type", None) == "context_usage"]
    assert readings and all(r.budget == 300_000 and r.window == 1_048_576 for r in readings)
    assert readings[-1].peak == 158_533


async def test_a_resting_reading_after_the_run(tmp_path):
    from glyph.agent import events as ev
    from glyph.agent.engine import Engine
    from glyph.persistence.db import Database
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    try:
        await db.create_project("p1", "Media", root_dir="")
        await db.create_session("s1", "p1", "Session")
        await db.set_session_context("s1", {"messages": [{"role": "user", "content": "x" * 40_000}],
                                            "runs": [0]}, answered_user_id=None, covers_seq=0)
        eng = Engine.__new__(Engine)
        eng.db = db
        out = []
        collected = [ev.ContextUsage(used=80_000, limit=1_048_576, peak=158_533,
                                     bill=[{"name": "persona", "tokens": 600}, {"name": "history", "tokens": 70_000}]),
                     ev.ContextUsage(used=5_000, limit=32_768, peak=9_000, delegation_id="d1")]
        await eng._emit_resting("s1", out.append, collected, budget=300_000, window=1_048_576, model="m",
                                saved=True)
        r = out[-1]
        assert r.resting is True and r.peak == 158_533 and r.budget == 300_000 and r.window == 1_048_576
        assert 10_000 + 600 <= r.used <= 10_000 + 600 + 50, "the snapshot's estimate plus the fixed prompt"
    finally:
        await db.close()
