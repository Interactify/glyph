"""A run died with "Message too long: 53351 tokens exceeds the 38400-token context window".

Glyph never compacted because it believed the window was 262144 — the value LM Studio reports as
`max_context_length`, the ARCHITECTURE's ceiling. The model was actually loaded with 38400. Detection
can't see that when the model isn't loaded yet, but the rejection itself names the true number, so the
failure is also the calibration signal."""
import pytest

from glyph.agent.loop import _window_from_error


@pytest.mark.parametrize("msg,expected", [
    ("Message too long: 53351 tokens exceeds the 38400-token context window.", 38400),
    ("This model's maximum context length is 8192 tokens, however you requested 9000", 8192),
    ("Requested 12000 tokens, larger than 4,096 token context window", 4096),
    ("prompt is beyond the 131072-token context window", 131072),
])
def test_it_reads_the_real_window_out_of_the_rejection(msg, expected):
    assert _window_from_error(msg) == expected


@pytest.mark.parametrize("msg", [
    "Connection refused", "", "model not found", "rate limited, try again in 30 seconds",
])
def test_unrelated_errors_yield_nothing(msg):
    assert _window_from_error(msg) is None


def test_absurd_numbers_are_rejected():
    """A stray number in an error must not become the context window."""
    assert _window_from_error("exceeds the 12-token context window") is None
    assert _window_from_error("exceeds the 99999999999-token context window") is None


async def test_the_engine_remembers_it_and_prefers_it_over_detection():
    from glyph.agent.engine import Engine

    class _DB:
        def __init__(self):
            self.saved = {}

        async def set_setting(self, k, v):
            self.saved[k] = v

    e = Engine.__new__(Engine)
    e.db, e._ctx_override = _DB(), {}
    e.context_learn = e.context_forget = None
    await e._learn_context_window("qwen3.6-27b", 38400)
    assert e._ctx_override["qwen3.6-27b"] == 38400
    assert e.db.saved["ctx_learned_qwen3.6-27b"] == "38400"   # survives a restart


async def test_junk_is_not_remembered():
    from glyph.agent.engine import Engine
    e = Engine.__new__(Engine)
    e.db, e._ctx_override = None, {}
    e.context_learn = e.context_forget = None
    await e._learn_context_window("", 38400)
    await e._learn_context_window("m", 0)
    assert e._ctx_override == {}


# ---------------------------------------------------------------------------
# A learned ceiling is an observation of ONE load, not a permanent property.
#
# Real failure it comes from: `ctx_window_qwen3.8:27b-mlx = 8192` was learned from an LM Studio
# rejection months earlier. The same model name later ran on Ollama with 262144, but the learned
# value beat detection outright and for good — so every tool result was capped at 2,621 characters
# and every run compacted from its second turn. Nothing said so.
# ---------------------------------------------------------------------------

async def test_a_learned_ceiling_is_stored_apart_from_a_user_pin():
    """They must not share a key: a user's deliberate pin is authoritative, a learned ceiling is
    provisional, and the Settings field re-saves whatever it is shown."""
    from glyph.agent.engine import Engine

    class _DB:
        def __init__(self):
            self.saved = {}

        async def set_setting(self, k, v):
            self.saved[k] = v

    e = Engine.__new__(Engine)
    e.db, e._ctx_override = _DB(), {}
    e.context_learn = e.context_forget = None
    await e._learn_context_window("qwen3.6-27b", 38400)
    assert e.db.saved == {"ctx_learned_qwen3.6-27b": "38400"}
    assert "ctx_window_qwen3.6-27b" not in e.db.saved


async def test_a_successful_prompt_bigger_than_the_ceiling_disproves_it():
    """The window is at least as big as a prompt the provider ACCEPTED — evidence that outranks a
    rejection remembered from a load that is no longer running. This is the fallback path, with no
    server hook to ask; the hooked path asks what is loaded instead."""
    from glyph.agent.engine import Engine

    class _DB:
        def __init__(self):
            self.saved = {}

        async def set_setting(self, k, v):
            self.saved[k] = v

    e = Engine.__new__(Engine)
    e.db, e._ctx_override = _DB(), {"m": 8192}
    e.context_learn = e.context_forget = e.context_recheck = None
    assert await e._on_model_answered("m", 12000) == 12000
    assert "m" not in e._ctx_override
    assert e.db.saved["ctx_learned_m"] == "0"


async def test_a_prompt_within_the_ceiling_proves_nothing_on_its_own():
    from glyph.agent.engine import Engine
    e = Engine.__new__(Engine)
    e.db, e._ctx_override = None, {"m": 8192}
    e.context_learn = e.context_forget = e.context_recheck = None
    assert await e._on_model_answered("m", 4000) is None
    assert e._ctx_override == {"m": 8192}


async def test_it_asks_what_is_loaded_once_the_model_has_answered():
    """The case a prompt alone cannot catch: compaction keeps prompts UNDER the window it was
    given, so an 8192 ceiling suppresses the very proof that would disprove it. But the model is
    running now, so the provider can finally be asked."""
    from glyph.agent.engine import Engine
    asked = []

    async def recheck(model, prompt_tokens):
        asked.append((model, prompt_tokens))
        return 262144

    e = Engine.__new__(Engine)
    e.db, e._ctx_override = None, {"m": 8192}
    e.context_learn = e.context_forget = None
    e.context_recheck = recheck
    assert await e._on_model_answered("m", 4000) == 262144
    assert asked == [("m", 4000)]
    assert "m" not in e._ctx_override


async def test_without_a_server_hook_an_empty_cache_means_nothing_to_do():
    """The embedded/test path has no hook to ask, so the in-process cache is all there is.

    The ENGINE deliberately does not gate the hook on that cache — see
    `test_the_recheck_is_asked_even_when_the_engine_has_learned_nothing_this_process`. Not spending
    a probe on the ordinary case is the hook's own job, and
    `test_the_recheck_costs_nothing_when_no_ceiling_is_in_force` (test_context_detect.py) holds it
    to that."""
    from glyph.agent.engine import Engine
    e = Engine.__new__(Engine)
    e.db, e._ctx_override, e._ctx_corrected = None, {}, {}
    e.context_learn = e.context_forget = e.context_recheck = None
    assert await e._on_model_answered("m", 999_999) is None


# ---------------------------------------------------------------------------
# The cold-start recheck has to be REACHABLE, and its answer has to travel.
#
# Both halves were missing. `_ctx_override` is written only by `_learn_context_window` and is never
# seeded from the database, so after a restart it is empty — and the gate that reads it made
# `recheck_context_window`, the entire mechanism written for the cold-start case, dead code on
# every restart. And when it did fire, the corrected window reached only the run loop's own local
# variable: every sub-agent, nudge run and the verifier launched afterwards kept the stale one.
# ---------------------------------------------------------------------------

async def test_the_recheck_is_asked_even_when_the_engine_has_learned_nothing_this_process():
    """After a restart the ceiling lives in the SERVER's settings-loaded state, not in the engine's
    in-process cache. Gating on the empty cache meant the hook was never called at all."""
    from glyph.agent.engine import Engine
    asked = []

    async def recheck(model, prompt_tokens):
        asked.append((model, prompt_tokens))
        return 262144

    e = Engine.__new__(Engine)
    e.db, e._ctx_override, e._ctx_corrected = None, {}, {}
    e.context_learn = e.context_forget = None
    e.context_recheck = recheck
    assert await e._on_model_answered("m", 4000) == 262144
    assert asked == [("m", 4000)]


async def test_a_correction_reaches_the_runs_that_start_after_it():
    """`limit` is computed once at the top of a run and handed to every sub-agent. A correction
    that only updated the main loop's local left the delegated half — the part that does the file
    reading — capped at 2,621 characters against a 262,144-token model, out of sight."""
    from glyph.agent.engine import Engine

    async def recheck(model, prompt_tokens):
        return 262144

    e = Engine.__new__(Engine)
    e.db, e._ctx_override, e._ctx_corrected = None, {}, {}
    e.context_learn = e.context_forget = None
    e.context_recheck = recheck

    assert e._limit_for("m", 8192) == 8192           # nothing corrected yet
    await e._on_model_answered("m", 4000)
    assert e._limit_for("m", 8192) == 262144         # …and afterwards every sub-run gets the truth


async def test_a_correction_never_shrinks_a_bigger_limit():
    from glyph.agent.engine import Engine
    e = Engine.__new__(Engine)
    e._ctx_corrected = {"m": 8192}
    assert e._limit_for("m", 262144) == 262144


async def test_no_correction_leaves_the_limit_exactly_as_it_was():
    from glyph.agent.engine import Engine
    e = Engine.__new__(Engine)
    e._ctx_corrected = {}
    assert e._limit_for("m", 38400) == 38400


async def test_a_correction_does_not_outlive_the_run_that_observed_it():
    """Kept across runs and max()-ed, a correction outlived the only thing that could overrule it.
    A user who then pins the real window in Settings would watch the main loop obey the pin while
    every delegated call was still handed the old, larger number — prompts several times the real
    window, compaction effectively off, and no way back short of a restart."""
    from glyph.agent.engine import Engine
    e = Engine.__new__(Engine)
    e._ctx_corrected = {"m": 262144}
    assert e._limit_for("m", 38400) == 262144      # within the run that observed it
    e.clear_corrected_windows()
    assert e._limit_for("m", 38400) == 38400       # the next run asks the resolver afresh
