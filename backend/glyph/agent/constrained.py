"""Constrained / grammar-guided tool calling for weak local models.

Instead of passing native ``tools=[…]`` and hoping the model emits well-formed
``tool_calls``, strict mode constrains the model's *entire* output to a single
JSON object matching a discriminated union — "call exactly one registered tool
with schema-valid arguments, OR give a final answer". The local server enforces
this with its native structured-output / grammar support (llama.cpp GBNF behind
LM Studio & Ollama; guided decoding in vLLM), so the output is *always* valid,
names a real tool, and its arguments conform to that tool's schema.

The parsed JSON flows through Glyph's existing text-tool-call path
(``extract_text_tool_calls`` + the Hermes ``<tool_response>`` re-serialisation),
so the agent loop needs no new parsing.

Pure module — no I/O, no client. ``OllamaClient`` calls into it.
"""
from __future__ import annotations


def build_toolcall_schema(tool_schemas: list[dict]) -> dict:
    """A JSON schema constraining output to one tool call or a final answer.

    ``tool_schemas`` is the OpenAI/Ollama tool list (already sanitised):
    ``[{"type":"function","function":{"name","description","parameters"}}, …]``.
    """
    branches: list[dict] = []
    for t in tool_schemas:
        fn = t.get("function", t)
        name = fn.get("name")
        if not name:
            continue
        params = fn.get("parameters") or {"type": "object", "properties": {}}
        branches.append({
            "type": "object",
            "properties": {"tool": {"const": name}, "arguments": params},
            "required": ["tool", "arguments"],
        })
    # A final-answer branch is always available so the model can conclude.
    branches.append({
        "type": "object",
        "properties": {"final": {"type": "string"}},
        "required": ["final"],
    })
    return {"oneOf": branches}


# Providers whose OpenAI-compatible endpoint takes a JSON-schema response_format
# (backed by llama.cpp GBNF). vLLM uses guided_json in extra_body instead.
_RESPONSE_FORMAT_PROVIDERS = ("lmstudio", "ollama", "llamacpp")
_GUIDED_JSON_PROVIDERS = ("vllm",)


def constrained_kwargs(provider_id: str, schema: dict) -> dict:
    """Provider-specific ``chat.completions.create`` kwargs that constrain output
    to ``schema``. Unknown/unsure providers return ``{}`` so the caller's native
    tool-calling path is left byte-for-byte unchanged (fail-open)."""
    if provider_id in _RESPONSE_FORMAT_PROVIDERS:
        return {"response_format": {
            "type": "json_schema",
            "json_schema": {"name": "tool_call", "schema": schema, "strict": True},
        }}
    if provider_id in _GUIDED_JSON_PROVIDERS:
        return {"extra_body": {"guided_json": schema}}
    return {}


# Constraining an ANSWER (e.g. decomposer JSON) is a smaller ask than constraining a TOOL CALL.
# Uses OpenAI-compatible `response_format: {type: json_schema}` on providers known to honour it.
_ANSWER_SCHEMA_PROVIDERS = _RESPONSE_FORMAT_PROVIDERS


def answer_schema_kwargs(provider_id: str, schema: dict) -> dict:
    """Kwargs that constrain the model's ANSWER (not a tool call) to ``schema``.

    Fails open exactly like `constrained_kwargs`: a provider we have not measured gets ``{}`` and
    the caller must still parse defensively."""
    if provider_id in _ANSWER_SCHEMA_PROVIDERS:
        return {"response_format": {
            "type": "json_schema",
            "json_schema": {"name": "answer", "schema": schema, "strict": True},
        }}
    return {}


# Models observed emitting tool calls as free-text JSON this process — a strong signal the model
# is weak at native tool-calling, so we auto-engage strict mode for it next time. In-memory (like
# the context-window cache), resets on restart.
_TEXT_TOOLCALL_MODELS: set[str] = set()


def note_text_toolcalls(model: str) -> None:
    """Record that ``model`` emitted a tool call as text (the loop promoted it)."""
    if model:
        _TEXT_TOOLCALL_MODELS.add(model)


def saw_text_toolcalls(model: str) -> bool:
    return bool(model) and model in _TEXT_TOOLCALL_MODELS


def should_use_strict(large: bool, model: str) -> bool:
    """Decide whether to constrain this model: an observed text tool call engages it, and a large
    model (agent/run_models.large_tier) is never constrained."""
    return not large and saw_text_toolcalls(model)


def _norm(url: str) -> str:
    return (url or "").rstrip("/")


def provider_id_for(base_url: str, presets: list[dict]) -> str:
    """Map an OpenAI-compatible ``base_url`` to a known preset id, else ``"custom"``.

    Matching (not URL-sniffing) keeps us conservative: a custom endpoint we don't
    recognise stays ``"custom"`` and constrained decoding no-ops there."""
    target = _norm(base_url)
    for p in presets:
        pid = p.get("id")
        if pid and pid != "custom" and _norm(p.get("base_url", "")) == target:
            return pid
    return "custom"
