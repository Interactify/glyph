"""Tests for constrained / grammar-guided tool calling.

Strict mode replaces native ``tools=[…]`` with a single JSON output the server
constrains to a discriminated union: "call exactly one registered tool with
schema-valid arguments, OR give a final answer". The model then *cannot* emit a
malformed call, a hallucinated tool name, or schema-violating arguments — and
Glyph's existing ``extract_text_tool_calls`` path parses the result.
"""
from __future__ import annotations

from glyph.agent.constrained import (
    build_toolcall_schema,
    constrained_kwargs,
    provider_id_for,
)

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "files",
            "description": "read/write files",
            "parameters": {
                "type": "object",
                "required": ["action", "path"],
                "properties": {
                    "action": {"type": "string", "enum": ["read", "write"]},
                    "path": {"type": "string"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "shell",
            "description": "run a command",
            "parameters": {"type": "object", "properties": {"cmd": {"type": "string"}}},
        },
    },
]


# ---- build_toolcall_schema -------------------------------------------------

def test_union_has_one_branch_per_tool_plus_final():
    schema = build_toolcall_schema(TOOLS)
    assert len(schema["oneOf"]) == len(TOOLS) + 1  # +1 for the final-answer branch


def test_tool_branch_pins_name_and_param_schema():
    schema = build_toolcall_schema(TOOLS)
    files_branch = next(
        b for b in schema["oneOf"]
        if b.get("properties", {}).get("tool", {}).get("const") == "files"
    )
    assert files_branch["properties"]["arguments"] == TOOLS[0]["function"]["parameters"]
    assert set(files_branch["required"]) == {"tool", "arguments"}


def test_final_branch_present():
    schema = build_toolcall_schema(TOOLS)
    final = [b for b in schema["oneOf"] if "final" in b.get("properties", {})]
    assert len(final) == 1
    assert final[0]["properties"]["final"]["type"] == "string"


def test_empty_tools_still_allows_final_answer():
    schema = build_toolcall_schema([])
    assert len(schema["oneOf"]) == 1
    assert "final" in schema["oneOf"][0]["properties"]


# ---- constrained_kwargs (provider-aware) -----------------------------------

def test_lmstudio_uses_response_format():
    kw = constrained_kwargs("lmstudio", {"type": "object"})
    assert kw["response_format"]["type"] == "json_schema"
    assert kw["response_format"]["json_schema"]["schema"] == {"type": "object"}


def test_ollama_uses_response_format():
    kw = constrained_kwargs("ollama", {"type": "object"})
    assert kw["response_format"]["type"] == "json_schema"


def test_vllm_uses_guided_json_in_extra_body():
    kw = constrained_kwargs("vllm", {"type": "object"})
    assert kw["extra_body"]["guided_json"] == {"type": "object"}
    assert "response_format" not in kw


def test_unknown_provider_noops():
    # custom / unknown → no kwargs → native path unchanged (fail-open).
    assert constrained_kwargs("unknown", {"type": "object"}) == {}
    assert constrained_kwargs("custom", {"type": "object"}) == {}
    assert constrained_kwargs("", {"type": "object"}) == {}


# ---- provider_id_for -------------------------------------------------------

PRESETS = [
    {"id": "ollama", "base_url": "http://localhost:11434/v1"},
    {"id": "lmstudio", "base_url": "http://localhost:1234/v1"},
    {"id": "vllm", "base_url": "http://localhost:8000/v1"},
    {"id": "llamacpp", "base_url": "http://localhost:8080/v1"},
    {"id": "custom", "base_url": ""},
]


def test_provider_id_matches_preset_by_url():
    assert provider_id_for("http://localhost:1234/v1", PRESETS) == "lmstudio"
    assert provider_id_for("http://localhost:11434/v1/", PRESETS) == "ollama"  # trailing slash tolerant


def test_provider_id_unknown_url_is_custom():
    assert provider_id_for("http://example.com:9999/v1", PRESETS) == "custom"
    assert provider_id_for("", PRESETS) == "custom"


# ---- auto-engage tracking + engagement policy ------------------------------

def test_a_large_model_is_never_constrained():
    from glyph.agent.constrained import should_use_strict, note_text_toolcalls
    note_text_toolcalls("big-model")  # even a known-weak signal is overridden
    assert should_use_strict(True, model="big-model") is False


def test_auto_engages_after_model_emitted_text_toolcalls():
    from glyph.agent.constrained import should_use_strict, note_text_toolcalls
    assert should_use_strict(False, model="weak-model") is False
    note_text_toolcalls("weak-model")   # the loop observed a text-emitted tool call
    assert should_use_strict(False, model="weak-model") is True

