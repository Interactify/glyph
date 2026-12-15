"""What a response body IS, with everything that makes it this response stripped out.

A generated test that asserts values is brittle by construction: an id, a timestamp and a token
differ on every run, so pinning them produces a test that fails for reasons the code did not cause.
What survives two runs is the structure — which fields exist and what type each holds — and that is
the only thing this module reports.

Purely mechanical, like `journeys/carrier.py`: no model, no guess about what a field MEANS, and a
body that is not JSON is described as "text" rather than pattern-matched into a pretend structure.
The descriptor is a plain string so it can be compared, stored and shown without a schema library.

Every bound here (depth, keys, elements, alternatives) exists because the input is a body nobody
vetted. Past a bound the descriptor says so — `...`, `[mixed]` — instead of growing."""
from __future__ import annotations

import json

__all__ = ["shape_of"]

#: How far down a nested body is described before the descriptor says "deeper than we look".
MAX_DEPTH = 6
#: Keys described per object. Sorted first, so which 100 survive is stable across runs rather than
#: whichever the serialiser happened to emit first.
MAX_KEYS = 100
#: Elements read from a list. A list is described by its ELEMENT shape, so reading all 50,000 rows
#: of a page-less endpoint buys nothing the first few hundred did not already say.
MAX_ITEMS = 200
#: Distinct element shapes a list may hold before it is called mixed and left at that.
MAX_ALTS = 3


def shape_of(body: str) -> str:
    """A value-free descriptor of `body`: `{active:bool,id:int,name:str}`, `[{id:int}]`, `[]`,
    `text`, `empty`.

    "text" and "empty" are answers, not failures — an HTML document really is describable only as
    text, and the two must stay distinct because an endpoint that starts returning nothing is a
    change worth seeing. Note that the recorder leaves `text` empty for a body it chose not to read
    (`BrowserTool._body_text`), so "empty" here means "nothing was captured OR the body was empty",
    and this layer cannot tell those apart."""
    text = (body or "").strip()
    if not text:
        return "empty"
    try:
        parsed = json.loads(text)
    except (ValueError, TypeError):
        return "text"
    return _describe(parsed, 0)


def _describe(value, depth: int) -> str:
    if depth >= MAX_DEPTH:
        return "..."
    # bool BEFORE int: `isinstance(True, int)` is True in Python, and a table written in the obvious
    # order therefore describes every flag as an int — after which a field that changes from `true`
    # to `1` reads as no change at all.
    if isinstance(value, bool):
        return "bool"
    if value is None:
        return "null"
    if isinstance(value, int):
        return "int"
    # `1` and `1.0` are one type in JSON and two here. The cost is real and lands the safe way: an
    # amount that is whole in one run and fractional in the next makes the two runs disagree, and
    # `stable_across` then declines to assert that endpoint rather than asserting the wrong type.
    if isinstance(value, float):
        return "float"
    if isinstance(value, str):
        return "str"
    if isinstance(value, dict):
        return _describe_dict(value, depth)
    if isinstance(value, list):
        return _describe_list(value, depth)
    return "text"   # json.loads produces nothing else; this is the door being shut, not a branch


def _describe_dict(value: dict, depth: int) -> str:
    # Sorted, so two runs whose fields arrive in a different order compare equal. Field order is a
    # property of the serialiser, not of the contract, and a descriptor that kept it would report a
    # change every time a worker, a dict iteration or a library version reordered them.
    keys = sorted(str(k) for k in value)
    kept, over = keys[:MAX_KEYS], len(keys) > MAX_KEYS
    inner = ",".join(f"{k}:{_describe(value[k], depth + 1)}" for k in kept)
    return "{" + inner + (",..." if over else "") + "}"


def _describe_list(value: list, depth: int) -> str:
    """A list is its element shape, never its length: two rows and two hundred are the same
    contract, and asserting the count would fail every time the database held different data."""
    if not value:
        return "[]"
    # The union of what the elements are, not element 0's shape. Taking the first is the cheap way
    # to write this and it hides the case worth seeing — a list that started carrying a second kind
    # of row. Sorted so the same union from two runs produces the same string.
    alts = sorted({_describe(e, depth + 1) for e in value[:MAX_ITEMS]})
    if len(alts) > MAX_ALTS:
        return "[mixed]"    # heterogeneous past the point where naming each one says anything
    return "[" + "|".join(alts) + "]"
