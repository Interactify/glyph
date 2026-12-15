"""The large tier is the model's window, for every run: no switch, and no strict-grammar switch."""
from glyph.agent import constrained
from glyph.agent.run_models import LARGE_WINDOW, large_tier


def test_large_tier_is_the_window():
    assert large_tier(1_048_576) is True
    assert large_tier(LARGE_WINDOW) is True
    assert large_tier(38_400) is False


def test_an_unknown_window_is_the_small_tier():
    assert large_tier(0) is False
    assert large_tier(None) is False


def test_strict_grammar_is_automatic_only(monkeypatch):
    monkeypatch.setattr(constrained, "_TEXT_TOOLCALL_MODELS", set())
    assert constrained.should_use_strict(False, "m") is False
    constrained.note_text_toolcalls("m")
    assert constrained.should_use_strict(False, "m") is True
    assert constrained.should_use_strict(True, "m") is False      # a large model is never constrained


def test_the_switches_are_gone():
    from glyph import server
    for k in ("large_model_mode", "strict_tool_grammar", "reasoning_cap_tokens"):
        assert k not in server.LLM_SETTINGS, k
        assert k not in server.SettingsBody.model_fields, k


def test_a_client_build_reads_the_models_window_from_the_cached_listing(monkeypatch):
    """build_llm is synchronous: a model the run did not name a tier for is judged by the window
    its server's cached listing names — the read the run start just made."""
    from glyph import model_servers as ms
    from glyph.model_servers import ChatModel, ModelServer, ServerModels
    s = ModelServer("primary", "P", "http://p/v1")
    monkeypatch.setattr(ms, "_chat_cache", {("primary", "http://p/v1"): (0.0, ServerModels(
        "primary", "P", True, [ChatModel("glm", "primary::glm", "ready", 1_048_576, None)]))})
    assert ms.listed_window("glm", [s]) == 1_048_576
    assert ms.listed_window("primary::glm", [s]) == 1_048_576
    assert ms.listed_window("qwen", [s]) == 0
