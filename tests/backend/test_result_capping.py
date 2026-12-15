"""A single tool result must not be able to overflow the model's window.

Observed: a run died at 38,400 tokens where the CONVERSATION was only ~5,000 characters — all the
weight was 31 tool results totalling 141,584 characters, one of them a 38,382-character file read.
`_compact_run_messages` trims the OLDEST results but deliberately keeps the 8 most recent intact, so
it can never rescue a run whose recent results are individually huge."""
import json

from glyph.agent.loop import _cap_result_payload


def test_a_small_result_is_untouched():
    payload = json.dumps({"name": "files", "content": {"ok": True, "content": "hello"}})
    assert _cap_result_payload(payload, "c1", 38400) == payload


def test_a_huge_result_is_capped_against_the_window():
    payload = "x" * 60_000
    out = _cap_result_payload(payload, "c1", 38400, summary="read world.ts")
    assert len(out) < len(payload)
    assert len(out) < 38400 * 4 * 0.2          # comfortably inside the window


def test_the_cap_points_at_the_full_output():
    """Nothing is lost — recall_store already holds it, so the model must be told how to get it."""
    out = _cap_result_payload("y" * 60_000, "call_42", 38400)
    assert 'recall("call_42")' in out
    assert "60,000 characters" in out          # and how much it's missing


def test_the_cap_scales_with_the_window():
    small = _cap_result_payload("z" * 200_000, "c", 8_000)
    large = _cap_result_payload("z" * 200_000, "c", 128_000)
    assert len(small) < len(large)             # a tiny window keeps less


def test_an_unknown_window_still_bounds_the_payload():
    out = _cap_result_payload("q" * 500_000, "c", 0)
    assert len(out) < 25_000


def test_the_cap_never_collapses_to_nothing():
    """Even a tiny window must leave a usable amount of the result."""
    out = _cap_result_payload("w" * 50_000, "c", 100)
    assert len(out) > 2000
