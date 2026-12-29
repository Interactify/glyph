"""Measure, once per model and server, which `reasoning_effort` value gives which depth of thinking.

The names do not order themselves. GLM-5.3-Flash's chat template reads only `low` and `high` and
thinks at its max for anything else, so sent as named, `high` thought less than `medium` and a deep
review asked for at `high` came back shallow (2026-10-15). So the first time a run asks a model for a
level, Glyph sends the same question at each wire value — through the client a run uses, so the
request is exactly a run's — counts the reasoning, and keeps the result in
`<GLYPH_HOME>/effort_calibration.json`. From then on each level sends the value that measured that
deep (effort.calibrate). Nothing for the person to keep up: a new model or server is measured anew.
"""
from __future__ import annotations

import asyncio
import copy
import json
import logging
import os
import time

from glyph import config
from glyph.agent.effort import _FLOOR, PROBE_WIRES, calibrate

log = logging.getLogger(__name__)

#: A question that needs some thought but has a short answer: the depth of thinking is the signal.
PROMPT = ("A Node service calls `return redisClient.hgetall(key, (err, v) => { return v; })` inside an "
          "async function using ioredis. What does an `await` on that function give the caller? Answer "
          "in two sentences.")
#: Samples per wire value; their median is compared (one value's samples spread 5x on GLM).
SAMPLES = 3
#: A sample is stopped here: past it, a value is already the deepest and more only costs time.
CAP_CHARS = 16000
#: Off in tests (tests/backend/conftest.py): a test that sets a level must not start a measurement.
AUTO = True

_tasks: dict[str, asyncio.Task] = {}
_failed: set[str] = set()
_cache: dict[str, tuple[float, dict]] = {}


def path() -> str:
    return os.path.join(config.GLYPH_HOME, "effort_calibration.json")


def key(base_url: str, model: str) -> str:
    return f"{(base_url or '').rstrip('/')}|{model}"


def _read() -> dict:
    p = path()
    try:
        mtime = os.path.getmtime(p)
    except OSError:
        return {}
    hit = _cache.get(p)
    if hit and hit[0] == mtime:
        return hit[1]
    try:
        with open(p) as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}
    data = data if isinstance(data, dict) else {}
    _cache[p] = (mtime, data)
    return data


def _write(data: dict) -> None:
    p = path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=1, sort_keys=True)
    os.replace(tmp, p)
    _cache.pop(p, None)


def _entry(base_url: str, model: str) -> dict | None:
    e = _read().get(key(base_url, model))
    if not isinstance(e, dict):
        return None
    if e.get("pinned"):
        return e
    samples = e.get("samples")
    if isinstance(samples, dict) and samples:
        # Re-apply calibrate() to stored raw samples so calibration-logic fixes take effect
        # immediately for already-measured models without re-probing the server.
        recomputed = calibrate(samples)
        if recomputed.get("wire"):
            return {**e, **recomputed}
    return e


def levels_for(base_url: str, model: str) -> dict | None:
    """The measured level -> wire map ("" = leave the field out), or None when not measured."""
    e = _entry(base_url, model)
    w = e.get("wire") if e else None
    return w if isinstance(w, dict) and w else None


def _k(n: int) -> str:
    return f"{n / 1000:.1f}k".replace(".0k", "k") if n >= 1000 else str(n)


def describe(base_url: str, model: str) -> dict[str, str]:
    """What each level measured, as the dial says it; {} when this model was never measured."""
    e = _entry(base_url, model)
    if not e or not e.get("wire"):
        return {}
    chars, same_as = e.get("chars") or {}, e.get("same_as") or {}
    out = {"off": (f"has no effect on this model: still thinks ~{_k(int(chars.get('off', 0)))} chars"
                   if e.get("off_thinks") else "no thinking")}
    for level in ("low", "medium", "high"):
        n = int(chars.get(level, 0))
        out[level] = (f"same as {same_as[level]} on this model" if level in same_as
                      else "barely thinks" if n < _FLOOR else f"thinks ~{_k(n)} chars")
    return out


async def _sample(probe, wire: str) -> int:
    """One request at one wire value ("off" = Glyph's off); the reasoning chars it produced."""
    probe.wire_effort = "none" if wire == "off" else wire
    seen = [0]

    def on_reasoning(t: str) -> None:
        seen[0] += len(t)

    turn = await probe.complete([{"role": "user", "content": PROMPT}], [],
                                on_reasoning=on_reasoning, should_stop=lambda: seen[0] >= CAP_CHARS)
    return len(turn.reasoning or "")


async def measure(client) -> dict:
    """Ask the client's model the same question at every wire value, SAMPLES times each, rounds
    interleaved so a busy spell on the server spreads over every value alike."""
    probe = copy.copy(client)
    chars: dict[str, list[int]] = {w: [] for w in ("off", *PROBE_WIRES)}
    for _ in range(SAMPLES):
        for wire in chars:
            chars[wire].append(await _sample(probe, wire))
    result = calibrate(chars)
    result["samples"] = chars
    return result


async def measure_and_store(client) -> dict:
    result = await measure(client)
    result["measured_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    data = dict(_read())
    data[key(client._base_url, client.model)] = result
    _write(data)
    log.info("reasoning effort measured for %s: %s", key(client._base_url, client.model), result["wire"])
    return result


def ensure(client) -> None:
    """Start measuring this client's model in the background unless it is measured, being measured,
    or failed already in this process. The call that asked goes on with the unmeasured names."""
    if not AUTO:
        return
    k = key(client._base_url, client.model)
    if k in _tasks or k in _failed or _entry(client._base_url, client.model):
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return

    async def run() -> None:
        try:
            await measure_and_store(client)
        except Exception as exc:  # noqa: BLE001 — a failed measurement leaves the names as they are
            _failed.add(k)
            log.warning("reasoning effort measurement failed for %s: %s", k, exc)
        finally:
            _tasks.pop(k, None)

    _tasks[k] = loop.create_task(run())


async def settled() -> None:
    """Wait for every measurement in flight (tests, and a clean shutdown)."""
    while _tasks:
        await asyncio.gather(*list(_tasks.values()), return_exceptions=True)


def _reset() -> None:
    """Forget in-process state. For tests (tests/backend/conftest.py)."""
    for t in _tasks.values():
        t.cancel()
    _tasks.clear()
    _failed.clear()
    _cache.clear()
