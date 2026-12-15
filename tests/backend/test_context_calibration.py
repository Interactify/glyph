import pytest

from glyph.agent.loop import (
    _clamp, _calibrated_used, context_calibration, _CTX_CALIB,
)
from glyph.persistence.db import Database


# ---- persistence tests (TDD: written before implementation) ------------------

@pytest.mark.asyncio
async def test_ctx_calib_persists_and_loads():
    """Writing a factor then reading it back from a fresh DB object returns the persisted value."""
    db = await Database.connect(":memory:")
    await db.set_ctx_calib("my-model", 2.5)
    loaded = await db.get_ctx_calib()
    assert loaded == {"my-model": 2.5}
    await db.close()


@pytest.mark.asyncio
async def test_ctx_calib_empty_returns_empty_dict():
    db = await Database.connect(":memory:")
    assert await db.get_ctx_calib() == {}
    await db.close()


@pytest.mark.asyncio
async def test_ctx_calib_overwrite():
    """set_ctx_calib is upsert — calling twice for same model keeps the latest factor."""
    db = await Database.connect(":memory:")
    await db.set_ctx_calib("m", 1.5)
    await db.set_ctx_calib("m", 3.0)
    loaded = await db.get_ctx_calib()
    assert loaded == {"m": 3.0}
    await db.close()


@pytest.mark.asyncio
async def test_ctx_calib_multiple_models():
    db = await Database.connect(":memory:")
    await db.set_ctx_calib("model-a", 1.2)
    await db.set_ctx_calib("model-b", 0.8)
    loaded = await db.get_ctx_calib()
    assert loaded == {"model-a": 1.2, "model-b": 0.8}
    await db.close()


def test_load_ctx_calib_into_in_process_dict():
    """After load_ctx_calib(), context_calibration() returns the persisted factor (not 1.0)."""
    from glyph.agent.loop import load_ctx_calib, _CTX_CALIB
    # Save originals so we can restore
    orig = dict(_CTX_CALIB)
    try:
        # Clear and load a synthetic persisted map
        _CTX_CALIB.clear()
        load_ctx_calib({"startup-model": 1.8})
        assert context_calibration("startup-model") == 1.8
        assert context_calibration("never-seen") == 1.0  # default still works
    finally:
        _CTX_CALIB.clear()
        _CTX_CALIB.update(orig)


def test_clamp_bounds():
    assert _clamp(0.1, 0.5, 4.0) == 0.5
    assert _clamp(9.0, 0.5, 4.0) == 4.0
    assert _clamp(2.0, 0.5, 4.0) == 2.0


def test_context_calibration_defaults_to_one():
    assert context_calibration("never-seen-model") == 1.0


def test_calibrated_used_applies_factor():
    msgs = [{"role": "user", "content": "x" * 400}]  # ~100 tokens raw (400 chars / 4)
    # factor 1.0 (unknown model) → raw estimate
    base = _calibrated_used(msgs, 0, "unknown-model-1")
    assert base == 100
    # with a learned factor of 2.0 → doubled
    _CTX_CALIB["calib-model-2"] = 2.0
    try:
        assert _calibrated_used(msgs, 0, "calib-model-2") == 200
        # schema_tokens are included before scaling
        assert _calibrated_used(msgs, 50, "calib-model-2") == 300
    finally:
        _CTX_CALIB.pop("calib-model-2", None)


from glyph.agent.loop import _compact_run_messages


def _big_tool_messages(n=10):
    # system + task + n large tool results that CAN be trimmed (role=tool, >200 chars) + a tail.
    # raw estimate ≈ (n*1200)/4 ≈ 3000 tokens for n=10. keep_recent=2 leaves the tool results in
    # the trimmable window.
    msgs = [{"role": "system", "content": "sys"}, {"role": "user", "content": "task"}]
    for i in range(n):
        msgs.append({"role": "tool", "tool_call_id": f"c{i}", "content": "R" * 1200})
    msgs.append({"role": "assistant", "content": "ok"})
    return msgs


def test_compaction_not_triggered_below_threshold_at_calib_1():
    msgs = _big_tool_messages()
    # raw ≈ 3000 tokens; 0.75 * 8000 = 6000 → stays under, nothing trimmed.
    assert _compact_run_messages(msgs, limit=8000, keep_recent=2, calib=1.0) is False


def test_compaction_triggered_when_calibration_scales_estimate_up():
    msgs = _big_tool_messages()
    # Same messages + limit, but a 3x calibration pushes ~3000 → ~9000 > 6000 → trims.
    assert _compact_run_messages(msgs, limit=8000, keep_recent=2, calib=3.0) is True
