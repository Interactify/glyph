"""Two ways the meter and the gate lied, both measured on a six-day run.

THE GATE. An acceptance that greps for a literal in a file the task is allowed to edit is not a
test — it is an instruction to write that literal. Measured: `step-2-camera-rig-scene-layout`'s
acceptance is `grep -E 'collision_mask *= 2' camera/camera_rig.tscn`. Commit 52075e1 had correctly
changed that value 2 -> 128 ("detector masks occluder bit 128, not the player bit", because
actors/player.tscn:9 puts the PLAYER on layer 2). Commit f38b723 changed it back to 2 to satisfy the
gate. The gate did not miss the bug; it required it.

THE METER. `calib` is learned as prompt_tokens/raw and clamped to [0.5, 4.0]. 66% of 3,537 calls sat
exactly on a clamp. A screenshot makes this server report a +217,900-token jump that is not a real
prefill (a "253k" prompt generated at 55 ms/output-token against 48 ms for a 21.6k one), so one such
turn writes 4.0, and the next turn's estimate — raw x 4 — crosses the split ratio at a real
occupancy near 13% of the window. 17.3 hours of generation were discarded that way."""
import pytest

from glyph.agent.accept_runner import extract_command_check


# ── a gate may not be satisfiable by writing the string it looks for ─────────────────────────────

REAL = "Run `grep -E 'collision_mask *= 2' camera/camera_rig.tscn` from the project root; exit code is 0."


def test_the_gate_that_reverted_a_correct_fix_is_refused():
    """The exact acceptance from the run. A task can satisfy this by typing the value, and one did —
    by undoing a reasoned fix."""
    assert extract_command_check(REAL) is None


@pytest.mark.parametrize("cmd", [
    "grep -q 'collision_mask = 2' camera/camera_rig.tscn",
    "grep -E 'OCCLUDER_LAYER *:= *2' camera/camera_rig.gd",
    "test -f out.txt && grep -q Camera3D out.txt",
    "rg --quiet 'const SPEED := 5' player.gd",
])
def test_a_check_that_only_looks_for_text_in_a_file_is_not_a_gate(cmd):
    assert extract_command_check(f"Run `{cmd}` and confirm.") is None, cmd


@pytest.mark.parametrize("cmd", [
    "test -f camera/camera_rig.tscn",
    "pytest -q tests/",
    "godot --headless --check-only project.godot",
    "gdparse camera/camera_rig.gd",
    "npm test",
])
def test_a_check_that_observes_behaviour_or_existence_still_runs(cmd):
    """Existence and real tools are still facts a task cannot fake by typing a string: it has to
    make the file, or make the parser accept it."""
    assert extract_command_check(f"Run `{cmd}`; exit code is 0.") is not None, cmd


def test_a_mixed_command_keeps_only_its_observing_half_or_nothing():
    """`test -f x && grep -q LITERAL x` is a grep wearing a file check as a hat: the grep half is
    still satisfiable by typing. Refuse the whole thing rather than run half of it."""
    assert extract_command_check("Run `test -f a.tscn && grep -q 'mask = 2' a.tscn`.") is None


# ── the meter may not learn from a reading the clock contradicts ─────────────────────────────────

def test_a_clamped_reading_is_never_written():
    """`load_ctx_calib` already refuses to LOAD a factor sitting on a clamp — nothing refused to
    WRITE one, so every restart re-poisoned itself within a turn."""
    from glyph.agent.loop import learn_calibration

    assert learn_calibration(prompt_toks=250_000, raw=47_000) is None, "10x over: not a ratio"
    assert learn_calibration(prompt_toks=5_000, raw=40_000) is None, "8x under: not a ratio"


def test_an_ordinary_reading_is_learned():
    from glyph.agent.loop import learn_calibration

    assert learn_calibration(prompt_toks=18_000, raw=20_000) == pytest.approx(0.9)
    assert learn_calibration(prompt_toks=26_000, raw=20_000) == pytest.approx(1.3)


def test_the_band_is_where_real_content_actually_measures():
    """Measured against this server: prose 0.77-0.96, dense JSON 1.79, tool schemas 1.07, repetitive
    text 0.31-0.51. The band has to admit all of those and reject the 5x+ spike."""
    from glyph.agent.loop import learn_calibration

    for ratio in (0.31, 0.51, 0.77, 0.96, 1.07, 1.79, 2.5):
        assert learn_calibration(prompt_toks=int(20_000 * ratio), raw=20_000) is not None, ratio


def test_a_run_with_a_spike_keeps_the_factor_it_had():
    """The behaviour that matters: one absurd reading must not move the gate the next turn runs on."""
    from glyph.agent.loop import _CTX_CALIB, context_calibration, learn_calibration

    orig = dict(_CTX_CALIB)
    try:
        _CTX_CALIB["spiky"] = 0.9
        if (f := learn_calibration(prompt_toks=237_547, raw=44_120)) is not None:
            _CTX_CALIB["spiky"] = f
        assert context_calibration("spiky") == 0.9, "the spike must leave the meter alone"
    finally:
        _CTX_CALIB.clear()
        _CTX_CALIB.update(orig)
