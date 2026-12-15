"""Sanitise a JSON schema for weak local models and grammar compilers.

Pydantic's ``model_json_schema()`` (and many MCP servers) emit constructs that
llama.cpp GBNF / vLLM guided decoding and small models handle poorly: ``$ref``/
``$defs`` indirection, ``title`` noise, ``anyOf:[T, null]`` for optionals, and
long descriptions. This module flattens all of that into a self-contained,
lean schema while preserving the semantics the model actually needs (``type``,
``enum``, ``required``, ``properties``, ``items``).

Pure and idempotent: ``sanitize_schema(sanitize_schema(x)) == sanitize_schema(x)``
and the input is never mutated.
"""
from __future__ import annotations

import copy
from typing import Any

_DESC_CAP = 200
# Keywords that add tokens/complexity without helping generation on local models.
_DROP_KEYS = ("title", "additionalProperties", "examples", "default", "$schema", "$id")
# Keys whose VALUE is a map of user-chosen names → subschema (not schema keywords). Their names
# must be preserved even if a name collides with a drop-key (e.g. a field literally named 'title').
_NAME_MAPS = ("properties", "patternProperties", "$defs", "definitions")


def sanitize_schema(schema: dict) -> dict:
    """Return a lean, self-contained copy of ``schema`` (see module docstring)."""
    if not isinstance(schema, dict):
        return schema
    defs = {}
    for holder in ("$defs", "definitions"):
        if isinstance(schema.get(holder), dict):
            defs.update(schema[holder])
    root = copy.deepcopy(schema)
    for holder in ("$defs", "definitions"):
        root.pop(holder, None)
    return _clean(root, defs, _seen=())


def _clean(node: Any, defs: dict, _seen: tuple) -> Any:
    if isinstance(node, list):
        return [_clean(v, defs, _seen) for v in node]
    if not isinstance(node, dict):
        return node

    # 1. Resolve a $ref against the collected defs (guard against ref cycles).
    ref = node.get("$ref")
    if isinstance(ref, str):
        name = ref.split("/")[-1]
        if name in _seen:  # cycle → leave a permissive object rather than recursing forever
            return {"type": "object"}
        target = defs.get(name)
        if isinstance(target, dict):
            merged = {**target, **{k: v for k, v in node.items() if k != "$ref"}}
            return _clean(merged, defs, _seen + (name,))

    node = {k: v for k, v in node.items() if k not in _DROP_KEYS}

    # 2. Collapse anyOf/oneOf that only exist to express "optional" (a null branch).
    for combo in ("anyOf", "oneOf"):
        branches = node.get(combo)
        if not isinstance(branches, list):
            continue
        non_null = [b for b in branches if not (isinstance(b, dict) and b.get("type") == "null")]
        has_null = len(non_null) != len(branches)
        if has_null:
            node.pop(combo)
            if len(non_null) == 1 and isinstance(non_null[0], dict):
                # merge the sole real branch up so `type`/`enum`/... sit on the property,
                # letting sibling keys (description) stay put; mark it nullable.
                for k, v in non_null[0].items():
                    node.setdefault(k, v)
                node["nullable"] = True
            elif non_null:
                node[combo] = non_null
                node["nullable"] = True
    late = node.get("$ref")
    if isinstance(late, str) and isinstance(defs.get(late.split("/")[-1]), dict):
        # The sole real branch was a `$ref` (`Optional[Model]`), merged up after step 1 ran:
        # resolve it now, or the model is shown a reference to the `$defs` dropped above.
        return _clean(node, defs, _seen)

    # 3. Cap descriptions.
    desc = node.get("description")
    if isinstance(desc, str) and len(desc) > _DESC_CAP:
        node["description"] = desc[:_DESC_CAP].rstrip() + "…"

    # 4. Recurse. For name-maps (properties/$defs/…) the child KEYS are user field names, not schema
    #    keywords — clean each subschema VALUE but keep every name (so a field named 'title'/'default'
    #    isn't dropped). Everything else recurses normally.
    out: dict = {}
    for k, v in node.items():
        if k in _NAME_MAPS and isinstance(v, dict):
            out[k] = {name: _clean(sub, defs, _seen) for name, sub in v.items()}
        else:
            out[k] = _clean(v, defs, _seen)
    return out
