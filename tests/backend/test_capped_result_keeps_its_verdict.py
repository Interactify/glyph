"""A capped tool result kept its header and dropped its verdict.

`_cap_result_payload` takes `payload[:budget]` — the front. For a file read that is right: the
interesting part is the top. For a build, a test run or a scene validation it is exactly wrong: the
command prints its work and then its judgement, so cutting the tail removes "3 failed", the compiler
summary, the exit status — the one line the task is graded on.

deepseek-harness splits the same budget instead of taking a prefix: `DEFAULTS = { thresholdChars:
8192, headChars: 4096, tailChars: 1024 }` (packages/compaction/compaction-tool-result-pruner/
src/config.ts, fetched and byte-verified). A 4:1 head-to-tail split, with a marker in between."""
import pytest

from glyph.agent.loop import _cap_result_payload


def _run_output(head_lines: int) -> str:
    body = "\n".join(f"compiling module_{i}.gd … ok" for i in range(head_lines))
    return body + "\n\nFAILED: 3 of 412 checks did not pass\nexit status 1\n"


def test_the_verdict_at_the_end_survives_the_cut():
    """The regression this file exists for."""
    payload = _run_output(4_000)
    out = _cap_result_payload(payload, "call_1", limit=20_000)

    assert len(out) < len(payload), "it still has to cap"
    assert "FAILED: 3 of 412" in out, "the verdict is the point of the output"
    assert "exit status 1" in out


def test_the_beginning_survives_too():
    payload = _run_output(4_000)
    out = _cap_result_payload(payload, "call_1", limit=20_000)
    assert "compiling module_0.gd" in out, "and the start is still there"


def test_the_cut_is_marked_where_it_happened():
    out = _cap_result_payload(_run_output(4_000), "call_1", limit=20_000)
    assert out.count("…") >= 1 or "truncated" in out
    assert 'recall("call_1")' in out, "and the way back to the full text is kept"


def test_the_budget_is_still_the_budget():
    """Adding a tail may not smuggle in extra context."""
    budget = max(2000, int(20_000 * 4 * 0.08))
    out = _cap_result_payload(_run_output(9_000), "c", limit=20_000)
    assert len(out) <= budget + 400, f"{len(out)} against a {budget} budget plus the marker"


def test_a_result_that_fits_is_untouched():
    payload = "short and complete"
    assert _cap_result_payload(payload, "c", limit=20_000) == payload


def test_a_payload_barely_over_the_budget_does_not_lose_its_middle_twice():
    """head + tail must not overlap and repeat text back to the model."""
    budget = max(2000, int(20_000 * 4 * 0.08))
    payload = "A" * (budget + 50)
    out = _cap_result_payload(payload, "c", limit=20_000)
    assert out.count("A") <= budget + 10
