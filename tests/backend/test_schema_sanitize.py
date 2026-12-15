"""Tests for the tool-schema sanitizer.

The sanitizer turns raw Pydantic ``model_json_schema()`` output into a lean,
self-contained schema that weak local models and grammar compilers (llama.cpp
GBNF, vLLM guided decoding) can consume: no ``$ref``/``$defs``, no ``title``,
nullable collapsed, verbose keywords dropped, descriptions capped.
"""
from __future__ import annotations

import json

from glyph.tools.schema_sanitize import sanitize_schema


def _walk(node):
    """Yield every dict node in a schema tree."""
    if isinstance(node, dict):
        yield node
        for v in node.values():
            yield from _walk(v)
    elif isinstance(node, list):
        for v in node:
            yield from _walk(v)


def test_strips_titles_everywhere():
    schema = {
        "title": "Root",
        "type": "object",
        "properties": {"a": {"title": "A", "type": "string"}},
    }
    out = sanitize_schema(schema)
    assert all("title" not in n for n in _walk(out))


def test_collapses_nullable_anyof():
    schema = {
        "type": "object",
        "properties": {
            "content": {
                "anyOf": [{"type": "string"}, {"type": "null"}],
                "default": None,
                "description": "Content for write.",
            }
        },
    }
    out = sanitize_schema(schema)
    content = out["properties"]["content"]
    assert "anyOf" not in content
    assert content["type"] == "string"
    assert content.get("nullable") is True
    # sibling description survives the collapse
    assert content["description"] == "Content for write."


def test_inlines_refs_and_drops_defs():
    schema = {
        "type": "object",
        "$defs": {"Point": {"type": "object", "properties": {"x": {"type": "integer"}}}},
        "properties": {"p": {"$ref": "#/$defs/Point"}},
    }
    out = sanitize_schema(schema)
    assert "$defs" not in out
    assert all("$ref" not in n for n in _walk(out))
    # the referenced shape is inlined in place
    assert out["properties"]["p"]["properties"]["x"]["type"] == "integer"


def test_inlines_a_ref_behind_an_optional():
    """`Optional[Model]` is `anyOf: [{$ref}, {null}]`. Collapsing the null branch merged the bare
    `$ref` up — after the refs had been resolved — and `$defs` was dropped, so the model was shown
    a reference to nothing (propose_improvements' `serves`, until 2026-10-11)."""
    schema = {
        "type": "object",
        "$defs": {"Claim": {"type": "object", "properties": {"kind": {"type": "string"}},
                            "required": ["kind"]}},
        "properties": {"serves": {"anyOf": [{"$ref": "#/$defs/Claim"}, {"type": "null"}],
                                  "default": None, "description": "What it serves."}},
    }
    out = sanitize_schema(schema)
    assert all("$ref" not in n for n in _walk(out))
    serves = out["properties"]["serves"]
    assert serves["properties"]["kind"]["type"] == "string"
    assert serves["required"] == ["kind"]
    assert serves["description"] == "What it serves."
    assert serves.get("nullable") is True


def test_an_unresolvable_ref_behind_an_optional_does_not_recurse_forever():
    schema = {"type": "object",
              "properties": {"x": {"anyOf": [{"$ref": "#/$defs/Gone"}, {"type": "null"}]}}}
    out = sanitize_schema(schema)
    assert out["properties"]["x"]["$ref"] == "#/$defs/Gone"


def test_propose_improvements_schema_carries_no_ref():
    """Its schema is self-contained — `$defs` are dropped, so a `$ref` left behind points at
    nothing."""
    from glyph.tools.propose_improvements import ProposeImprovementsTool
    out = ProposeImprovementsTool().json_schema()
    assert all("$ref" not in n for n in _walk(out))


def test_truncates_long_description():
    long = "x" * 500
    out = sanitize_schema({"type": "string", "description": long})
    assert len(out["description"]) <= 210  # ~200 cap + ellipsis slack


def test_strips_verbose_keywords():
    schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {"a": {"type": "string", "examples": ["foo"], "default": "bar"}},
    }
    out = sanitize_schema(schema)
    assert "additionalProperties" not in out
    a = out["properties"]["a"]
    assert "examples" not in a
    assert "default" not in a


def test_preserves_required_and_enum():
    schema = {
        "type": "object",
        "required": ["action"],
        "properties": {"action": {"type": "string", "enum": ["read", "write"]}},
    }
    out = sanitize_schema(schema)
    assert out["required"] == ["action"]
    assert out["properties"]["action"]["enum"] == ["read", "write"]


def test_idempotent():
    schema = {
        "title": "FilesArgs",
        "type": "object",
        "required": ["action"],
        "properties": {
            "action": {"title": "Action", "type": "string", "enum": ["read"]},
            "content": {"anyOf": [{"type": "string"}, {"type": "null"}], "default": None},
        },
    }
    once = sanitize_schema(schema)
    twice = sanitize_schema(once)
    assert once == twice


def test_does_not_mutate_input():
    schema = {"title": "Root", "type": "string"}
    original = json.loads(json.dumps(schema))
    sanitize_schema(schema)
    assert schema == original  # sanitizer is pure


def test_tool_json_schema_is_sanitized():
    """Tool.json_schema() (what we hand the model) must already be sanitized:
    no title/$ref/anyOf leaks through to the LLM."""
    from glyph.builtin.tools import FilesTool

    params = FilesTool().json_schema()["function"]["parameters"]
    assert all("title" not in n and "$ref" not in n and "anyOf" not in n for n in _walk(params))
    assert set(params["required"]) == {"action", "path"}


def test_real_files_tool_round_trip():
    """A real nested Pydantic tool schema sanitizes to a smaller, grammar-safe shape
    that still carries the semantics the model needs (required, enum, properties)."""
    from glyph.builtin.tools import FilesTool

    raw = FilesTool().args_model.model_json_schema()
    out = sanitize_schema(raw)

    # semantics preserved
    assert set(out["required"]) == {"action", "path"}
    assert out["properties"]["action"]["enum"]
    assert set(out["properties"]) == set(raw["properties"])
    # grammar-hostile constructs gone
    assert all("title" not in n and "$ref" not in n and "anyOf" not in n for n in _walk(out))
    # strictly leaner
    assert len(json.dumps(out)) < len(json.dumps(raw))


def test_property_literally_named_title_is_preserved():
    # REGRESSION: the sanitizer strips the 'title' *keyword* (Pydantic display noise) but MUST NOT
    # strip a *property named* 'title' (e.g. github create_issue/open_pr) — that deleted the field
    # from the schema so the model could never send it.
    schema = {
        "type": "object",
        "required": ["title"],
        "properties": {
            "title": {"title": "Title", "type": "string", "description": "Issue title"},
            "body": {"title": "Body", "type": "string"},
        },
    }
    out = sanitize_schema(schema)
    assert "title" in out["properties"]                    # the FIELD survives
    assert out["properties"]["title"]["type"] == "string"
    assert "title" not in out["properties"]["title"]       # its display-metadata 'title' key is gone
    assert out["required"] == ["title"]


def test_github_tool_exposes_title_field():
    from glyph.tools.github import GithubTool
    params = GithubTool().json_schema()["function"]["parameters"]
    assert "title" in params["properties"]                 # create_issue/open_pr need it
