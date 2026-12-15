"""OllamaClient strict-tool-grammar wiring.

Verifies the client's decision seam ``_toolcall_request`` — what actually reaches
``chat.completions.create``: native ``tools`` vs a constrained ``response_format``.
"""
from __future__ import annotations

from glyph.agent.llm import OllamaClient

TOOLS = [
    {"type": "function", "function": {"name": "files", "description": "d",
                                      "parameters": {"type": "object", "properties": {}}}},
]


def test_native_mode_passes_tools_unchanged():
    c = OllamaClient("m")  # strict off by default
    tools, extra = c._toolcall_request(TOOLS)
    assert tools == TOOLS
    assert extra == {}


def test_strict_mode_keeps_tools_and_adds_grammar():
    # Native tools are KEPT (the model learns tool purpose from their descriptions; grammar isn't
    # rendered into the prompt) while the response_format grammar is added to force valid output.
    c = OllamaClient("m", strict_tool_grammar=True, provider_id="lmstudio")
    tools, extra = c._toolcall_request(TOOLS)
    assert tools == TOOLS  # kept — descriptions must still reach the model; also fail-safe
    rf = extra["response_format"]
    assert rf["type"] == "json_schema"
    # the constrained schema is the tool/final union built from TOOLS
    one_of = rf["json_schema"]["schema"]["oneOf"]
    assert any(b.get("properties", {}).get("tool", {}).get("const") == "files" for b in one_of)
    assert any("final" in b.get("properties", {}) for b in one_of)


def test_strict_mode_fails_open_for_unknown_provider():
    # provider we can't constrain → keep native tools rather than losing tool-calling.
    c = OllamaClient("m", strict_tool_grammar=True, provider_id="custom")
    tools, extra = c._toolcall_request(TOOLS)
    assert tools == TOOLS
    assert extra == {}


def test_strict_mode_no_tools_is_native_passthrough():
    c = OllamaClient("m", strict_tool_grammar=True, provider_id="lmstudio")
    tools, extra = c._toolcall_request([])
    assert extra == {}  # nothing to constrain; let the model just answer
