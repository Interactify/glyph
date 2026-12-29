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

# What the person picks from by default when a server does not advertise per-model levels.
LADDER: tuple[str, ...] = ("off", "low", "medium", "high")

# All named levels accepted across models whose servers advertise `reasoning_efforts` (e.g. Slipstream).
KNOWN_LEVELS: tuple[str, ...] = ("off", "low", "medium", "high", "xhigh", "max")

# Canonical ordering used when snapping a chosen level to the closest level a model actually supports.
EFFORT_ORDER: tuple[str, ...] = ("off", "minimal", "low", "medium", "high", "xhigh", "max")
_ORDER_IDX: dict[str, int] = {lv: i for i, lv in enumerate(EFFORT_ORDER)}


def snap_to_advertised(level: str, advertised: list[str] | tuple[str, ...] | None) -> str:
    """Map a normalized `level` onto the closest level present in `advertised`.

    Prevents sending unsupported values (e.g. `"medium"` to GLM-5.3 / Qwen4 which only advertise
    `off/low/high/max`, `"high"` to Qwen3.8 which advertises `off/low/medium/xhigh`, or `"off"` to
    Muse-Glimmer which advertises `low/medium/high/xhigh` and cannot turn thinking off).

    Rules:
    - Exact match wins verbatim.
    - `"off"` without `"off"` in `advertised` snaps to the lowest advertised level (e.g. `"low"`).
    - Any thinking level snaps to the closest thinking level in `advertised` (never down to `"off"`
      when thinking levels exist), breaking equidistant ties upward so e.g. `"medium"` → `"high"`
      on GLM-5.3/Qwen4 and `"high"` → `"xhigh"` on Qwen3.8.
    """
    if not level or not advertised:
        return level
    avail: list[str] = []
    seen: set[str] = set()
    for item in advertised:
        if isinstance(item, str):
            s = item.strip().lower()
            if s and s not in seen:
                seen.add(s)
                avail.append(s)
    if not avail:
        return level
    norm = level.strip().lower()
    if norm in seen:
        return norm
    known_avail = [a for a in avail if a in _ORDER_IDX]
    if not known_avail:
        return avail[0]
    known_avail.sort(key=lambda a: _ORDER_IDX[a])
    if norm == "off":
        return known_avail[0]
    thinking_avail = [a for a in known_avail if a != "off"]
    pool = thinking_avail or known_avail
    want_idx = _ORDER_IDX.get(norm)
    if want_idx is None:
        return pool[0]
    # Primary key: smallest distance on EFFORT_ORDER; tie-breaker: prefer higher index (-idx).
    return min(pool, key=lambda a: (abs(_ORDER_IDX[a] - want_idx), -_ORDER_IDX[a]))

# Model roles that accept a per-role reasoning effort override in Settings.
# Empty "" means inherit from the orchestrator/run (except `utility`, whose default is "off").
EFFORT_ROLES: tuple[str, ...] = ("decomposition", "verification", "execution", "utility", "escalation")


def normalize_role_efforts(raw: object) -> dict[str, str]:
    """Sanitise a role -> effort mapping from Settings / API / DB."""
    if not isinstance(raw, dict):
        return {}
    out: dict[str, str] = {}
    for role in EFFORT_ROLES:
        if role in raw:
            v = normalize_effort(raw.get(role))
            if v:
                out[role] = v
    return out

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


def normalize_effort(value: object, allowed: tuple[str, ...] | list[str] | None = None) -> str:
    """Clean a value arriving from an API/DB/UI boundary. Unknown input becomes "" (inherit)
    rather than raising, so a stale client or hand-edited DB row can never wedge a run.

    When `allowed` is given (server-advertised `reasoning_efforts` for a model), any level in
    `allowed` is accepted verbatim (including e.g. `minimal`, `xhigh`, `max`). Otherwise accepts
    any standard level in `KNOWN_LEVELS` (with legacy `minimal` -> `low`)."""
    v = str(value or "").strip().lower()
    if allowed:
        norm_allowed = {str(x).strip().lower() for x in allowed if isinstance(x, str) and x.strip()}
        if v in norm_allowed:
            return v
    v = _ALIASES.get(v, v)
    return v if v in KNOWN_LEVELS else ""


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
