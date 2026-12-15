"""Reasoning effort: one string, one precedence rule, one wire mapping. Pure — no I/O.

The person picks a LEVEL (off < low < medium < high). Which `reasoning_effort` value gives that
level is a property of the model and its server, not of the names: GLM-5.3-Flash's chat template
reads only `low` and `high` and treats everything else (including no field) as its max, so on it
`high` thinks less than `medium`; on qwen3.8 (2026-08-17) the names ascended. So nothing here
assumes an order. `calibrate` turns a measurement (glyph/agent/effort_calibration.py) into the wire
value each level sends; until a model has been measured, a level is sent under its own name.
"""
from __future__ import annotations

import statistics

# What the person picks from, in the order they mean. "off" disables thinking outright.
LADDER: tuple[str, ...] = ("off", "low", "medium", "high")

# Stored rows from the five-level ladder. `minimal` sat between low and medium on qwen3.8 only.
_ALIASES: dict[str, str] = {"minimal": "low"}

# The wire values a calibration measures, "" = the field left out (the server's own default).
PROBE_WIRES: tuple[str, ...] = ("low", "minimal", "medium", "high", "")

# Below this many reasoning chars a sample counts as "barely thinks": 0 vs 120 is not a depth.
_FLOOR = 200
# Two wire values whose medians are within this factor think the same; the spread of three samples
# at one value reached 5x on GLM, so the median is compared, never a single sample.
_SAME = 2.0


def resolve_effort(*candidates: str | None) -> str | None:
    """Task > project. First non-empty wins.

    Returns None when every layer is empty, which means: omit the field entirely so the
    server's own default applies. Sending nothing is NOT the same as sending a value.
    """
    for c in candidates:
        if c:
            return c
    return None


def effort_wire(value: str | None, levels: dict[str, str] | None = None) -> str | None:
    """The value as the API spells it, or None when there is nothing to send.

    `levels` is a calibration's level -> wire map ("" = leave the field out). "off" is never
    remapped: it is "none" plus the chat template's thinking switch (llm.py)."""
    if not value:
        return None
    if value == "off":
        return "none"
    if levels and value in levels:
        return levels[value] or None
    return value


def normalize_effort(value: object) -> str:
    """Clean a value arriving from an API/DB/UI boundary. Unknown input becomes "" (inherit)
    rather than raising, so a stale client or hand-edited DB row can never wedge a run.

    The value is not guaranteed to be a string: a stale queue row or a hand-edited DB row can hold
    anything. Coerce to str before stripping — an int/float/bool/list/dict must fall through to ""
    like any other junk, not raise and take the whole request down with it."""
    v = str(value or "").strip().lower()
    v = _ALIASES.get(v, v)
    return v if v in LADDER else ""


def _same(a: float, b: float) -> bool:
    a, b = max(a, _FLOOR), max(b, _FLOOR)
    return max(a, b) / min(a, b) <= _SAME


def calibrate(chars: dict[str, list[int]]) -> dict:
    """Reasoning chars per sample, keyed by the wire value sent ("off" = Glyph's off, "" = field
    left out) -> which wire value each level sends, and what it measured.

    low takes the value that thought least, high the one that thought most, medium the one nearest
    the middle (geometric: depths differ by factors), or high's when there is no middle. Inside a level's depth the level's own name
    wins, then the server's default (""), so a model whose names already ascend keeps them. A level
    that measured no different from its neighbour is reported in `same_as` and sends the same."""
    med = {w: statistics.median(v) for w, v in chars.items() if w != "off" and v}
    if not med:
        return {"wire": {}, "same_as": {}, "chars": {}, "off_thinks": False}
    # A wire value with zero thinking (e.g. omitted "" on a server whose default disables thinking,
    # observed on oMLX Qwen4-35B-A3B where "" measured 0 while "low" measured 534 chars) is
    # effectively "off" — never map `low` to it when other wire values actually think.
    thinking = {w: m for w, m in med.items() if m > 0}
    if thinking:
        med = thinking

    def pick(level: str, target: float) -> str:
        near = [w for w in med if _same(med[w], target)]
        for w in (level, ""):
            if w in near:
                return w
        return min(near, key=lambda w: abs(med[w] - target))

    lo, hi = min(med.values()), max(med.values())
    mid_target = (max(lo, _FLOOR) * max(hi, _FLOOR)) ** 0.5
    wire = {"low": pick("low", lo), "high": pick("high", hi)}
    # Only two depths (or one): medium goes with the deeper one, and `same_as` says so.
    inner = [w for w in med if not _same(med[w], lo) and not _same(med[w], hi)]
    mid = min(inner, key=lambda w: abs(med[w] - mid_target)) if inner else wire["high"]
    wire["medium"] = pick("medium", med[mid])

    same_as: dict[str, str] = {}
    if _same(med[wire["high"]], med[wire["low"]]):
        same_as = {"medium": "low", "high": "low"}
    elif _same(med[wire["medium"]], med[wire["high"]]):
        same_as = {"medium": "high"}
    elif _same(med[wire["medium"]], med[wire["low"]]):
        same_as = {"medium": "low"}
    for level, other in same_as.items():
        wire[level] = wire[other]

    off = statistics.median(chars["off"]) if chars.get("off") else 0
    return {"wire": wire, "same_as": same_as,
            "chars": {"off": int(off), **{lv: int(med[w]) for lv, w in wire.items()}},
            "off_thinks": off > _FLOOR}
