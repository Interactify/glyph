"""LLM client abstraction for the agent loop.

The loop depends only on the ``complete`` method, which streams text tokens to a
callback and returns the assembled assistant turn (text + any tool calls). This
keeps the loop testable with a scripted fake and lets the real client talk to
Ollama's OpenAI-compatible endpoint.
"""
from __future__ import annotations

import asyncio
import contextlib
from contextvars import ContextVar
import json
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Callable, Optional

# Every model call waits on its OWN server's limiter (glyph.model_servers.limiter_for), which has
# that server's `parallel` slots — 1 by default, for the reason given at DEFAULT_PARALLEL there.
# Substrings marking a transient "model is (un)loading / just got swapped" error worth retrying.
_TRANSIENT_LOAD_ERRORS = ("not started loading", "has been unloaded", "operation cancel",
                          "failed to load", "model not found", "is loading", "no models loaded")


def _is_usage_option_rejection(exc: Exception) -> bool:
    """True when a server refused `stream_options` / `include_usage` itself."""
    s = str(exc).lower()
    named = "stream_options" in s or "include_usage" in s
    client_error = "400" in s or "invalid" in s or "unknown" in s or "unsupported" in s or "extra" in s
    return named and client_error


#: Whether a server accepts `stream_options.include_usage`, keyed by base_url (a property of the
#: server, like `_effort_support`). Without it an OpenAI-compatible stream carries NO usage at all —
#: oMLX, like OpenAI itself, only reports prompt_tokens when asked — and every number Glyph then
#: showed and learned as "the server's" was its own chars/4 guess.
_usage_option_support: dict[str, bool] = {}


#: Whether a server accepts `chat_template_kwargs` (sent beside effort "off"), keyed by base_url like
#: `_effort_support`. Some servers (TensorFold's CUDA server among them) accept reasoning_effort
#: "none" without acting on it, while their chat template turns thinking off through
#: `enable_thinking`; vLLM and SGLang read the same field.
_template_kwargs_support: dict[str, bool] = {}


def _is_template_kwargs_rejection(exc: Exception) -> bool:
    """True when a server refused the chat_template_kwargs field itself (a client error naming it)."""
    s = str(exc).lower()
    client_error = "400" in s or "422" in s or "invalid" in s or "unknown" in s or "unsupported" in s \
        or "extra" in s or "unrecognized" in s
    return ("chat_template_kwargs" in s or "enable_thinking" in s) and client_error


def _is_effort_rejection(exc: Exception) -> bool:
    """True when a server refused the reasoning_effort field itself (rather than failing for
    some unrelated reason). Matched on the field name plus a client-error marker so a 500 or a
    timeout never silently disables the feature."""
    s = str(exc).lower()
    named = "reasoning_effort" in s or "reasoning effort" in s
    client_error = "400" in s or "invalid" in s or "unknown parameter" in s or "unsupported" in s
    return named and client_error

# Whether a server accepts `reasoning_effort`, keyed by base_url. This is a property of the SERVER,
# not of a client object: build_llm hands out a FRESH OllamaClient for every run, so a rejection
# learned on one run would be forgotten by the next and we would 400-and-retry forever. Keyed by
# base_url rather than being one global flag because the five supported providers differ — Ollama
# takes the field, LM Studio and vLLM may not, and an install can point at either.
# Missing key means "not known to be incapable" → True.
_effort_support: dict[str, bool] = {}


#: Whether a server accepts `reasoning_content` on assistant messages in `messages` (interleaved
#: thinking across tool calls, per DeepSeek / GLM-5 / Qwen spec). Default True; flipped to False
#: only if a server explicitly rejects the field with a 400/422 error naming it.
_reasoning_content_support: dict[str, bool] = {}


def _is_reasoning_content_rejection(exc: Exception) -> bool:
    s = str(exc).lower()
    client_error = "400" in s or "422" in s or "invalid" in s or "unknown" in s or "unsupported" in s \
        or "extra" in s or "unrecognized" in s
    return "reasoning_content" in s and client_error


def _strip_reasoning_content(messages: list[dict]) -> list[dict]:
    if not any(isinstance(m, dict) and "reasoning_content" in m for m in messages):
        return messages
    return [({k: v for k, v in m.items() if k != "reasoning_content"}
             if isinstance(m, dict) and "reasoning_content" in m else m)
            for m in messages]


def _strip_images_for_text_model(messages: list[dict]) -> list[dict]:
    """Replace `image_url` parts with a plain text placeholder when sending to a model whose
    server explicitly advertises `vision: false` (e.g. Muse-Glimmer, Inkling)."""
    has_img = any(
        isinstance(m, dict) and isinstance(m.get("content"), list)
        and any(isinstance(p, dict) and p.get("type") == "image_url" for p in m["content"])
        for m in messages
    )
    if not has_img:
        return messages
    out: list[dict] = []
    for m in messages:
        if isinstance(m, dict) and isinstance(m.get("content"), list):
            parts = [
                {"type": "text", "text": "[Image omitted: model does not support vision input]"}
                if isinstance(p, dict) and p.get("type") == "image_url" else p
                for p in m["content"]
            ]
            out.append({**m, "content": parts})
        else:
            out.append(m)
    return out


def _reset_effort_support() -> None:
    """Forget every learned rejection. For tests only — process-wide state would otherwise leak
    from one test to the next (autouse fixture in tests/backend/conftest.py)."""
    _effort_support.clear()
    _template_kwargs_support.clear()
    _reasoning_content_support.clear()


# How many reasoning chars to accumulate between loop-detector scans. See the stride comment in
# _stream_once for the measurement that set it.
_REASONING_SCAN_STRIDE = 200

# Live registry of in-flight model calls, so the UI can show them (queued → running) like the task
# queue. Each entry: id -> {"model", "state": "queued"|"running", "since": epoch seconds, "server"}.
# `server` is the id of the server whose limiter the call waits on (`LLMClient.complete`): the ONE
# per-server in-flight count there is — `llm_load` and GET /api/model-servers/load read it here.
_llm_calls: dict[str, dict] = {}
_llm_broadcast: Optional[Callable[[dict], None]] = None

#: The clock every call's durations are read from (wait_ms, gen_ms, ttft_ms). A name of its own so a
#: test can move time without patching `time.monotonic`, which the event loop itself reads.
_now = time.monotonic
#: Wall-clock seconds for `at` on a speed sample (how old the shown number is). Patched in tests.
_wall = time.time

# How fast each server's model WRITES, from the last few calls that finished on it. `gen_ms` alone
# cannot say: it runs from owning the slot to the end, so it includes the model READING the prompt
# (prefill) — which on a 20-60k-token prompt is most of it — and completion / gen_ms reads a long
# prompt as a slow model. So a call notes when its first streamed token arrives (`ttft_ms`), and its
# writing speed is the tokens after that one over the time after it. Only measured calls are samples
# (see `writing_speed` and `_speed_sample`). Kept beside the in-flight registry: GET /api/model-servers/load and the
# `llm_queue` push read both. In memory only — a restart starts with no speed rather than an old one.
_SPEED_WINDOW = 5
#: (server id, model) -> deque of {"tok_s", "ttft_ms", "at", "streams"}: one window per model ON a
#: server. Kept longer than the window shown, which is the last few made at the latest load.
_SPEED_KEEP = 20
_speed_samples: dict[tuple[str, str], deque] = {}
#: server id -> deque of {"start", "end", "tokens"} (monotonic seconds): each measured call's writing
#: stretch. A stream's own speed is not the server's: four streams at 17 tok/s are ~68 tok/s of
#: writing (9/10, a "15 tok/s" pill under four sub-agents). The total is read from these.
_TOTAL_WINDOW_S = 60.0
_writes: dict[str, deque] = {}
#: Live per-stream sliding window for combined in-flight tok/s so the top bar shows the total across
#: all active streams while they are running (not waiting until every stream finishes).
_LIVE_WINDOW_S = 5.0
_LIVE_BROADCAST_S = 1.0
_MIN_LIVE_TOKENS = 4
_DEFAULT_CHARS_PER_TOKEN = 4.0
_last_live_push: dict[str, tuple[float, int]] = {}
#: (server id, model) -> deque of measured chars/token ratios from completed calls, so live
#: in-flight tok/s matches multi-token/MTP/batched SSE streams (e.g. DeepSeek emitting ~2 tokens
#: / ~8 chars per SSE chunk) as accurately as 1-token-per-chunk servers.
_chars_per_token: dict[tuple[str, str], deque] = {}
_active_cid: ContextVar[str] = ContextVar("_llm_active_cid", default="")
#: server id -> the model that made its latest sample: the window a server shows.
_speed_latest: dict[str, str] = {}
# Below these a call's writing is too short to time: gen_ms is int()-truncated and ttft_ms rounded,
# so a burst can leave a 1 ms window and read as 50 000 tok/s.
_MIN_SPEED_TOKENS = 8
_MIN_WRITING_MS = 250


def _reset_speed_samples() -> None:
    """Forget every server's speed samples. For tests only (autouse fixture in conftest.py)."""
    _speed_samples.clear()
    _speed_latest.clear()
    _writes.clear()
    _last_live_push.clear()
    _chars_per_token.clear()


def writing_speed(usage: dict) -> Optional[float]:
    """Tokens per second of WRITING — the tokens after the first, over gen_ms minus the time to that
    first token (the first token ends the read; counting it would overstate a short turn by
    n/(n-1)) — or None when any part of that was not measured: no first token seen, no
    server-reported completion tokens (`estimated` marks Glyph's own chars/4 guess), or a writing
    stretch too short to time (fewer than _MIN_SPEED_TOKENS tokens, or under _MIN_WRITING_MS).
    Never a guess: a missing speed shows as nothing, a guessed one as a fact."""
    # completion_tokens INCLUDES reasoning tokens: a server that does not stream its reasoning as
    # deltas spends that thinking before the first visible token, inside ttft, and overstates this.
    if usage.get("estimated"):
        return None
    completion, gen_ms, ttft_ms = usage.get("completion"), usage.get("gen_ms"), usage.get("ttft_ms")
    if not completion or gen_ms is None or ttft_ms is None:
        return None
    writing_ms = gen_ms - ttft_ms
    if completion < _MIN_SPEED_TOKENS or writing_ms < _MIN_WRITING_MS:
        return None
    return (completion - 1) / (writing_ms / 1000)


def record_speed(server: str, model: str, tok_s: float, ttft_ms: int, streams: int = 1) -> None:
    """One measured call of `model` on `server`, made while at most `streams` calls ran there at
    once. Each model on a server has its own window — a mean across two models describes neither,
    yet would be shown beside one's name — and a server that alternates models (two roles on one
    server) keeps both rather than starting over each time."""
    window = _speed_samples.setdefault((server, model), deque(maxlen=_SPEED_KEEP))
    window.append({"tok_s": tok_s, "ttft_ms": ttft_ms, "at": _wall(), "streams": max(1, streams)})
    _speed_latest[server] = model


def record_write(server: str, *, start: float, end: float, tokens: int, model: str = "") -> None:
    """One call's writing stretch on `server`: `tokens` written from `start` to `end` (monotonic)."""
    if end > start and tokens > 0:
        _writes.setdefault(server, deque(maxlen=400)).append(
            {"start": start, "end": end, "tokens": tokens, "model": model})


def llm_speed_total(server: str, model: str = "") -> Optional[float]:
    """Tokens per second `server` (or `model` on `server`) wrote in the last minute, across every
    stream: each call's tokens (a call straddling the minute's start counts its share) over the
    time at least one call was writing — an idle gap is not writing time. None when nothing was
    written in that minute."""
    now = _now()
    lo = now - _TOTAL_WINDOW_S
    want = model.lower() if model else ""
    spans, tokens = [], 0.0
    for w in list(_writes.get(server) or ()):
        if want and str(w.get("model") or "").lower() != want:
            continue
        a, b = max(w["start"], lo), min(w["end"], now)
        if b <= a:
            continue
        tokens += w["tokens"] * (b - a) / (w["end"] - w["start"])
        spans.append((a, b))
    busy, reach = 0.0, None
    for a, b in sorted(spans):
        if reach is None or a > reach:
            busy += b - a
            reach = b
        elif b > reach:
            busy += b - reach
            reach = b
    return round(tokens / busy, 1) if busy > 0 else None


def _record_chars_per_token(server: str, model: str, chars: int, tokens: int) -> None:
    """Calibrate live chars-per-token from a completed call's real server-reported token count."""
    if chars <= 0 or tokens < _MIN_SPEED_TOKENS or not server or not model:
        return
    ratio = max(0.5, min(8.0, chars / tokens))
    _chars_per_token.setdefault((server, model), deque(maxlen=_SPEED_WINDOW)).append(ratio)


def _estimate_live_tokens(server: str, model: str, chunks: int, chars: int) -> float:
    """Estimate tokens written in a live sliding window. Uses the calibrated chars/token ratio for
    (server, model) once measured; before the first call finishes, `max(chunks, chars / 4.0)`
    handles both 1-token-per-chunk streams and multi-token/MTP chunks (~8 chars = ~2 tokens)."""
    cal = _chars_per_token.get((server, model))
    if cal and chars > 0:
        cpt = sum(cal) / len(cal)
        return chars / cpt
    return max(float(chunks), chars / _DEFAULT_CHARS_PER_TOKEN)


def _record_live_delta(cid: str, now: float, text: str, exact_tokens: float = 0.0) -> None:
    """Track live writing deltas on an in-flight call and push a throttled speed update.
    `exact_tokens` carries server-reported held-back tokens (e.g. Slipstream buffering a tool call)
    so multi-stream live throughput stays accurate even while tool calls are held back."""
    if not cid:
        return
    entry = _llm_calls.get(cid)
    if entry is None or entry.get("state") != "running":
        return
    if entry.get("write_start") is None:
        entry["write_start"] = now
        entry["last_delta_at"] = now
        entry["live_ticks"] = deque()
        entry["live_chars"] = 0
        if exact_tokens <= 0:
            return
        # Back-date start slightly when the very first live event is a 1s held-token heartbeat
        entry["write_start"] = now - 1.0
    n_chars = len(text or "")
    ticks = entry.setdefault("live_ticks", deque())
    ticks.append((now, n_chars, float(exact_tokens)))
    entry["live_chars"] = entry.get("live_chars", 0) + n_chars
    entry["last_delta_at"] = now
    lo = now - _LIVE_WINDOW_S
    while ticks and ticks[0][0] < lo:
        ticks.popleft()
    server = str(entry.get("server") or "")
    if _llm_broadcast and server:
        prev_t, prev_streams = _last_live_push.get(server, (-1e9, 0))
        live_now = llm_live_speed(server)
        if live_now is not None and (now - prev_t >= _LIVE_BROADCAST_S or live_now[1] != prev_streams):
            _last_live_push[server] = (now, live_now[1])
            try:
                _llm_broadcast(_queue_event())
            except Exception:
                pass


def llm_live_speed(server: str, model: str = "") -> Optional[tuple[float, int, str]]:
    """Combined live writing speed (tok/s) across every stream actively writing on `server` (or
    just `model` on `server`) right now, how many streams are writing, and the model name. None
    when no stream has enough live writing time yet."""
    now = _now()
    lo = now - _LIVE_WINDOW_S
    want = model.lower() if model else ""
    total, active, last_model = 0.0, 0, ""
    for c in list(_llm_calls.values()):
        if c.get("state") != "running" or str(c.get("server") or "") != server:
            continue
        c_model = str(c.get("model") or "")
        if want and c_model.lower() != want:
            continue
        wstart = c.get("write_start")
        if wstart is None:
            continue
        if now - c.get("last_delta_at", 0.0) > _LIVE_WINDOW_S:
            continue
        ticks = c.get("live_ticks")
        if not ticks:
            continue
        chunks, chars, exact = 0, 0, 0.0
        for item in ticks:
            t = item[0]
            if t >= lo:
                ex = item[2] if len(item) > 2 else 0.0
                if ex > 0:
                    exact += ex
                else:
                    chunks += 1
                    chars += item[1]
        if chunks == 0 and exact <= 0:
            continue
        tokens = exact + (_estimate_live_tokens(server, c_model, chunks, chars) if chunks > 0 else 0.0)
        elapsed = now - max(wstart, lo)
        if tokens < _MIN_LIVE_TOKENS or elapsed < _MIN_WRITING_MS / 1000:
            continue
        total += tokens / elapsed
        active += 1
        if c_model:
            last_model = c_model
    return (round(total, 1), active, last_model) if active > 0 else None


def llm_speed_models(server: str) -> dict[str, dict]:
    """Per-model speed breakdown for `server`: `model -> {tok_s, ttft_ms, model, samples, at,
    streams, total_tok_s, live?}`. Keeps coexisting models on a multi-node Slipstream router
    distinct instead of mixing their throughput into a single number."""
    model_names: list[str] = []
    seen_lower: set[str] = set()
    for (sid, m) in list(_speed_samples.keys()):
        if sid == server and m and m.lower() not in seen_lower:
            seen_lower.add(m.lower())
            model_names.append(m)
    for c in list(_llm_calls.values()):
        if c.get("state") == "running" and str(c.get("server") or "") == server:
            m = str(c.get("model") or "")
            if m and m.lower() not in seen_lower:
                seen_lower.add(m.lower())
                model_names.append(m)
    out: dict[str, dict] = {}
    for m in model_names:
        kept = list(_speed_samples.get((server, m)) or ())
        live = llm_live_speed(server, m)
        if live is not None:
            live_total, live_streams, _ = live
            per_stream = round(live_total / live_streams, 1)
            if kept:
                k_streams = kept[-1].get("streams", 1)
                samples = [x for x in kept if x.get("streams", 1) == k_streams][-_SPEED_WINDOW:]
                n = len(samples)
                ttft_ms = int(round(sum(x["ttft_ms"] for x in samples) / n))
            else:
                n = 0
                ttft_ms = None
            out[m] = {
                "tok_s": per_stream,
                "ttft_ms": ttft_ms,
                "model": m,
                "samples": n,
                "at": _wall(),
                "streams": live_streams,
                "total_tok_s": live_total,
                "live": True,
            }
            continue
        if not kept:
            continue
        streams = kept[-1].get("streams", 1)
        samples = [x for x in kept if x.get("streams", 1) == streams][-_SPEED_WINDOW:]
        n = len(samples)
        mean_tok_s = round(sum(x["tok_s"] for x in samples) / n, 1)
        tot = llm_speed_total(server, m)
        if streams > 1 and tot is not None and tot < mean_tok_s:
            tot = None
        out[m] = {
            "tok_s": mean_tok_s,
            "ttft_ms": int(round(sum(x["ttft_ms"] for x in samples) / n)),
            "model": m,
            "samples": n,
            "at": samples[-1]["at"],
            "streams": streams,
            "total_tok_s": tot,
        }
    return out


def llm_speed() -> dict[str, dict]:
    """server id → the window of the model that made its latest sample: {"tok_s": mean writing speed
    (one decimal), "ttft_ms": mean time to the first token, "model", "samples": how many calls,
    "at": epoch seconds of the latest sample, "models": per-model breakdown}. When streams are
    actively writing on a server right now, reports their live combined throughput (`total_tok_s`,
    `live: True`) so multi-stream runs never look like a single slow stream while in flight."""
    out: dict[str, dict] = {}
    sids = list(dict.fromkeys([
        *_speed_latest.keys(),
        *(str(c.get("server") or "") for c in list(_llm_calls.values())
          if c.get("state") == "running" and c.get("server")),
    ]))
    for sid in sids:
        model = _speed_latest.get(sid)
        kept = list(_speed_samples.get((sid, model)) or ()) if model else []
        by_model = llm_speed_models(sid)
        live = llm_live_speed(sid)
        if live is not None:
            live_total, live_streams, live_model = live
            per_stream = round(live_total / live_streams, 1)
            if kept:
                k_streams = kept[-1].get("streams", 1)
                samples = [x for x in kept if x.get("streams", 1) == k_streams][-_SPEED_WINDOW:]
                n = len(samples)
                ttft_ms = int(round(sum(x["ttft_ms"] for x in samples) / n))
            else:
                n = 0
                ttft_ms = None
            out[sid] = {
                "tok_s": per_stream,
                "ttft_ms": ttft_ms,
                "model": live_model or model,
                "samples": n,
                "at": _wall(),
                "streams": live_streams,
                "total_tok_s": live_total,
                "live": True,
                **({"models": by_model} if by_model else {}),
            }
            continue
        if not kept:
            continue
        # Only calls made at the latest load: one of four sharing the server writes slower than
        # one alone, and a mean over both describes neither.
        streams = kept[-1].get("streams", 1)
        samples = [x for x in kept if x.get("streams", 1) == streams][-_SPEED_WINDOW:]
        n = len(samples)
        mean_tok_s = round(sum(x["tok_s"] for x in samples) / n, 1)
        tot = llm_speed_total(sid)
        if streams > 1 and tot is not None and tot < mean_tok_s:
            tot = None
        out[sid] = {"tok_s": mean_tok_s,
                    "ttft_ms": int(round(sum(x["ttft_ms"] for x in samples) / n)),
                    "model": model, "samples": n, "at": samples[-1]["at"],
                    "streams": streams, "total_tok_s": tot,
                    **({"models": by_model} if by_model else {})}
    return out


def _queue_event() -> dict:
    """The `llm_queue` push: the in-flight calls, and each server's writing speed beside them."""
    return {"type": "llm_queue", "calls": llm_queue_snapshot(), "speed": llm_speed()}


def set_llm_broadcast(fn: Optional[Callable[[dict], None]]) -> None:
    """Wire the ws broadcast so model-call state changes reach the frontend (called from the server)."""
    global _llm_broadcast
    _llm_broadcast = fn


def llm_queue_snapshot() -> list[dict]:
    """Current in-flight model calls (running first), for the /api/llm-queue endpoint + ws events."""
    now = time.time()
    calls = [{"id": cid, "model": c["model"], "state": c["state"],
              "since": c["since"], "elapsed_ms": int((now - c["since"]) * 1000),
              "server": c.get("server", ""),
              **({"kind": c["kind"]} if c.get("kind") else {}),
              # Additive: only a call made inside a run knows whose it is (the conversation shows
              # its own session's video wait from this).
              **({"session": c["session"]} if c.get("session") else {})}
             for cid, c in _llm_calls.items()]
    calls.sort(key=lambda c: (c["state"] != "running", c["since"]))  # running first, then oldest-queued
    return calls


def llm_load() -> dict[str, tuple[int, int]]:
    """server id → (running, queued): the in-flight model calls on each server right now."""
    out: dict[str, list[int]] = {}
    for c in list(_llm_calls.values()):
        n = out.setdefault(str(c.get("server") or ""), [0, 0])
        n[0 if c.get("state") == "running" else 1] += 1
    return {sid: (r, q) for sid, (r, q) in out.items()}


def llm_load_by_model() -> dict[str, dict[str, tuple[int, int]]]:
    """server id → {model → (running, queued)}: per-model in-flight counts on each server."""
    out: dict[str, dict[str, list[int]]] = {}
    for c in list(_llm_calls.values()):
        sid = str(c.get("server") or "")
        mid = str(c.get("model") or "")
        n = out.setdefault(sid, {}).setdefault(mid, [0, 0])
        n[0 if c.get("state") == "running" else 1] += 1
    return {sid: {m: (r, q) for m, (r, q) in models.items()} for sid, models in out.items()}


def _llm_set(cid: str, model: str, state: str, server: str = "", kind: str = "",
             server_obj=None) -> None:
    """`kind`: for "waiting_media", what renders ("video", "image") — what the person is told."""
    from glyph.media import gate as _gate
    from glyph.model_servers import _models_conflict
    prev = _llm_calls.get(cid) or {}
    peak = prev.get("peak", 0)
    srv_obj = server_obj if server_obj is not None else prev.get("server_obj")
    _llm_calls[cid] = {"model": model, "state": state, "since": time.time(), "server": server,
                       "session": _gate.run_session.get(), "peak": peak, "kind": kind,
                       "server_obj": srv_obj}
    if state == "running":
        # The most calls each running call has shared its node/model pool with: the load its speed
        # is measured at. On a multi-node Slipstream router, coexisting models on disjoint nodes do
        # not count as mates for each other.
        mates = [c for c in _llm_calls.values()
                 if c.get("state") == "running" and c.get("server") == server
                 and _models_conflict(srv_obj or c.get("server_obj"), str(c.get("model") or ""), model)]
        for c in mates:
            c["peak"] = max(c.get("peak", 0), len(mates))
    if _llm_broadcast:
        try:
            _llm_broadcast(_queue_event())
        except Exception:
            pass


def _llm_clear(cid: str) -> None:
    _llm_calls.pop(cid, None)
    if _llm_broadcast:
        try:
            _llm_broadcast(_queue_event())
        except Exception:
            pass


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str  # raw JSON string as emitted by the model


#: How often a call waiting on the model asks whether it was stopped or has gone silent too long.
_STREAM_POLL_S = 0.25


class ModelStalled(TimeoutError):
    """The model went silent mid-call and a fresh request went silent too. A TimeoutError, so the
    run says it as the model failing to respond, never as a broken connection."""


@dataclass
class AssistantTurn:
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    reasoning: str = ""  # chain-of-thought from a reasoning model (kept out of content)
    finish_reason: str = ""  # "stop" | "length" | … — "length" means the model was cut
    #                          off mid-output (e.g. a reasoning model that spent its whole
    #                          generation budget thinking), so an empty turn isn't "done".
    usage: dict = field(default_factory=dict)  # {"prompt": n, "completion": n} for the session meter
    looped: bool = False  # a repetition loop was detected this call (retried once, then cut)
    # When the first streamed token (answer OR reasoning) arrived, on `_now`'s clock; None = none
    # was seen. `token_deltas` counts the deltas that carried one, and `attempts` the streams this
    # turn took (a loop / reasoning-cap retry is 2). All three decide whether the call is a speed
    # sample (`LLMClient.complete`); none of them is the server's word.
    first_token_at: Optional[float] = None
    token_deltas: int = 0
    attempts: int = 1


def _phrase_looping(s: str, *, words: int = 8, occurrences: int = 4) -> bool:
    """True if some normalized `words`-word phrase appears >= `occurrences` times in `s`. Catches a
    model 'circling' — re-stating the same idea in slightly different words — which the exact-block
    check misses. Word-level + lowercased so minor punctuation/spacing changes don't hide the repeat."""
    if words < 2 or occurrences < 2:
        return False
    import re
    from collections import Counter
    toks = re.findall(r"\w+", s.lower())
    if len(toks) < words * occurrences:
        return False
    counts: Counter = Counter()
    for i in range(len(toks) - words + 1):
        shingle = tuple(toks[i:i + words])
        counts[shingle] += 1
        if counts[shingle] >= occurrences:
            return True
    return False


def _looping(text: str, *, min_unit: int = 40, repeats: int = 5, tail: int = 4000,
             phrase_words: int = 8, phrase_repeats: int = 5) -> bool:
    """True if the tail of `text` is stuck repeating — either a verbatim block (>= min_unit chars
    repeated >= repeats times, the classic stuck-model loop) OR the same phrase re-stated many times
    (near-verbatim 'circling', via _phrase_looping). Long, progressing thinking is NOT flagged."""
    if repeats < 2:
        return False
    s = text[-tail:]
    max_unit = len(s) // repeats
    for unit in range(min_unit, max_unit + 1):
        seg = s[-unit * repeats:]
        if seg[:unit] * repeats == seg:
            return True
    return _phrase_looping(s, words=phrase_words, occurrences=phrase_repeats)


def _merged_usage(first: dict, retry: dict) -> dict:
    """Fold a retry's usage into the first attempt's.

    Everything is summed — the first attempt really did consume its tokens, and the session meter
    must say so. `prompt_last` is the exception: it is the size of ONE prompt (the retry's), because
    that is the number the context bar reports and the calibration factor is learned from. Summing
    it made a retried turn read as roughly double its real context, which pinned one model's
    calibration at the 4.0 clamp and inflated the bar for every run after it.
    """
    merged = {k: first.get(k, 0) + retry.get(k, 0) for k in set(first) | set(retry) if k != "estimated"}
    merged["prompt_last"] = retry.get("prompt_last", retry.get("prompt", 0))
    # `estimated` qualifies prompt_last, and prompt_last is the retry's alone. The first attempt of a
    # retried turn is ALWAYS an estimate — the loop detector closes the stream before the usage chunk
    # every server sends last — so taking the flag from it threw away the retry's real prompt_tokens
    # on exactly the long, expensive turns.
    if retry.get("estimated"):
        merged["estimated"] = True
    return merged


#: How often a call held at the video gate asks whether its run was stopped. A render holds the
#: server for minutes, and Stop is cooperative: without this the person's Stop waited for the video.
_GATE_STOP_POLL_S = 0.25


def _held_stop(*checks) -> Optional[Callable[[], bool]]:
    """One "was this stopped?" from the call's own `should_stop` and its run's (gate.run_stopped).
    A check that raises reads as not stopped."""
    live = [c for c in checks if c is not None]
    if not live:
        return None

    def stopped() -> bool:
        for c in live:
            try:
                if c():
                    return True
            except Exception:  # noqa: BLE001
                pass
        return False
    return stopped


async def _enter_unless_stopped(stack: contextlib.AsyncExitStack, cm, stopped) -> bool:
    """Enter `cm` (the gate) on `stack`, or give up when `stopped()` turns true. False = stopped.
    The entry runs as its own task so it can be cancelled; a cancelled waiter leaves the gate as it
    found it, and an entry that won the race is on `stack`, which releases it."""
    if stopped is None:
        await stack.enter_async_context(cm)
        return True
    enter = asyncio.ensure_future(stack.enter_async_context(cm))
    try:
        while True:
            done, _ = await asyncio.wait({enter}, timeout=_GATE_STOP_POLL_S)
            if done:
                enter.result()
                return True
            if stopped():
                return False
    finally:
        if not enter.done():
            enter.cancel()
            # Not `await enter` under `except CancelledError: pass`: a cancel aimed at THIS task
            # (Stop's branch cancel, the tool clock, shutdown) landing in this tick was eaten by
            # it, and the cancelled call returned as if nothing had happened.
            await asyncio.wait({enter})
        if enter.done() and not enter.cancelled():
            enter.exception()                      # retrieved; a raise above already carries it
        if asyncio.current_task().cancelling():
            raise asyncio.CancelledError


async def _await_watched(aw, stopped, deadline) -> tuple[str, object]:
    """Await `aw` while asking, every _STREAM_POLL_S, whether the call was stopped or the clock
    (`_now`) has passed `deadline()`. ("ok", result) | ("stopped", None) | ("stalled", None); what
    `aw` raises is raised. Without this a silent server held the call — and the person's Stop —
    until the SDK's 600 s read timeout. A stopped or stalled wait cancels `aw`; so does a cancel
    aimed at this task, which still propagates."""
    task = asyncio.ensure_future(aw)
    try:
        while True:
            done, _ = await asyncio.wait({task}, timeout=_STREAM_POLL_S)
            if done:
                return "ok", task.result()
            if stopped is not None and stopped():
                return "stopped", None
            if _now() >= deadline():
                return "stalled", None
    finally:
        if not task.done():
            task.cancel()
            await asyncio.wait({task})              # not `await task`: see _enter_unless_stopped
        if not task.cancelled():
            task.exception()                        # retrieved; a raise above already carries it


async def _close_stream(stream) -> None:
    for name in ("close", "aclose"):
        fn = getattr(stream, name, None)
        if fn is not None:
            try:
                await fn()
            except Exception:  # noqa: BLE001
                pass
            return


def _stall_said(r: dict) -> str:
    gap = f"nothing for {r.get('stall_s', 0):g} s"
    if r.get("stalled") == "mid":
        return f"stopped responding mid-answer ({gap})"
    return f"did not start answering ({gap})"


class OllamaClient:
    """Talks to Ollama's OpenAI-compatible /v1 endpoint via the openai SDK."""

    def __init__(self, model: str, base_url: str = "http://localhost:11434/v1",
                 api_key: str = "ollama",
                 strict_tool_grammar: bool = False, provider_id: str = "",
                 server=None, node_hint: str = ""):
        from openai import AsyncOpenAI

        self.model = model
        # No sampling of its own: the model server decides temperature, top_p, top_k and the rest.
        # Strict mode: constrain output to a valid tool-call/final-answer grammar instead of
        # trusting a weak model's native tool_calls. provider_id selects the server's grammar API.
        self.strict_tool_grammar = strict_tool_grammar
        self.provider_id = provider_id
        # Reasoning effort: the per-run level the engine sets from the task/project layers; none
        # set = no field, and the server's own default applies. supports_effort flips to False the first time a provider rejects
        # the field, so we stop sending it instead of failing every request. It deliberately is
        # NOT initialised here — it lives in the process-wide _effort_support map (see above) so
        # the lesson survives this client being thrown away at the end of the run.
        self.effort_override = ""
        # A wire value sent verbatim instead of the level's ("" = no field): the effort calibration's
        # own handle, so it can measure every value a level might map to. None = map the level.
        self.wire_effort: str | None = None
        self._base_url = base_url
        self._api_key = api_key
        # local servers ignore the key, but the SDK requires a non-empty value
        self._client = AsyncOpenAI(base_url=base_url, api_key=api_key or "none")
        # The model server this client belongs to (glyph.model_servers.ModelServer): its calls wait
        # on THAT server's limiter. None = built by a path that never named one → the primary's.
        self.server = server
        # Optional Slipstream node hint sent as X-Slipstream-Node on cold-start requests.
        self.node_hint = (node_hint or "").strip()
        # build_llm is synchronous and cannot ask the servers which of them holds an unqualified
        # model; when it could not tell, it leaves an async `() -> (server, provider_id)` here and
        # the client settles its server before its first call.
        self._late_server = None
        self._settle_lock: asyncio.Lock | None = None

    def bind_server(self, server, provider_id: str | None = None) -> None:
        """Move this client to `server` (its address, key and limiter)."""
        from openai import AsyncOpenAI
        self.server = server
        if provider_id is not None:
            self.provider_id = provider_id
        if server.base_url != self._base_url or server.api_key != self._api_key:
            self._base_url = server.base_url
            self._api_key = server.api_key
            self._client = AsyncOpenAI(base_url=server.base_url, api_key=server.api_key or "none")

    async def _settle_server(self) -> None:
        """Settle a late-resolved server exactly once. Two first calls at the same moment both wait
        for it: the second must not run on the tentative primary while the first is still asking."""
        if self._late_server is None and self._settle_lock is None:
            return
        if self._settle_lock is None:
            self._settle_lock = asyncio.Lock()
        async with self._settle_lock:
            late = self._late_server
            if late is None:
                return               # settled while this call waited
            try:
                server, provider_id = await late()
            except Exception:   # noqa: BLE001 — the tentative server (the primary) stands
                self._late_server = None
                return
            self._late_server = None
            self.bind_server(server, provider_id)

    @property
    def supports_effort(self) -> bool:
        """Does this client's server accept `reasoning_effort`? Read/written as a plain attribute
        (loop.py getattrs it, tests set it) but backed by the per-base_url process map."""
        return _effort_support.get(self._base_url, True)

    @supports_effort.setter
    def supports_effort(self, value: bool) -> None:
        _effort_support[self._base_url] = bool(value)

    def _toolcall_request(self, tools):
        """Decide what actually reaches create() for tool calling. Native mode passes ``tools``
        through untouched. Strict mode (for a provider we can constrain) ADDS constrained-decoding
        kwargs so the output is forced to a grammar-valid tool call or final answer.

        Crucially the native ``tools`` array is kept even in strict mode: on llama.cpp-based
        servers the response_format/grammar is a sampling constraint that is NOT rendered into the
        prompt, so the model learns each tool's purpose only from the ``tools`` descriptions. Keeping
        both is also fail-safe — if the server honours the grammar we get our JSON union, and if it
        ignores response_format we still get native tool_calls; the loop parses either. Fails open on
        an unconstrainable provider or empty tool list (native behaviour byte-for-byte)."""
        if not (self.strict_tool_grammar and tools):
            return tools, {}
        from glyph.agent.constrained import build_toolcall_schema, constrained_kwargs
        extra = constrained_kwargs(self.provider_id, build_toolcall_schema(tools))
        return tools, extra  # extra == {} for providers we don't constrain (fail-open)

    def set_effort(self, value: str) -> None:
        """The task/project winner, resolved by the engine."""
        self.effort_override = value or ""

    def effective_effort(self) -> str:
        """The level that will actually be sent (pre-wire-mapping), or "" when every layer is
        unset. The engine resolves task > project into effort_override; nothing below it.

        Normalized on the way in: a stale queue row or an edited DB row can carry an alias like
        "ultra" or outright junk. normalize_effort turns anything off-ladder into "" (no opinion),
        so junk never reaches the wire. When the server advertises `reasoning_efforts` for this
        model, the normalized level is snapped to the closest supported level."""
        from glyph.agent.effort import normalize_effort, snap_to_advertised
        from glyph import model_servers
        advertised = model_servers.reasoning_efforts_for(self._base_url, self.model)
        level = normalize_effort(self.effort_override, allowed=advertised or None)
        return snap_to_advertised(level, advertised) if (level and advertised) else level

    def _effort_kwargs(self) -> dict:
        """{"reasoning_effort": ...} or {} — empty means the key is left out of the request
        entirely, so the server's own default applies. Effort "off" also asks the chat template
        for no thinking (`chat_template_kwargs.enable_thinking: false`), unless this server
        refused that field before: a server may take "none" and still think.

        When the server explicitly advertises `reasoning_efforts` on `/v1/models` (e.g. Slipstream),
        the chosen level is snapped to the closest advertised level and sent directly without
        running calibration probes. Otherwise, a level is sent as the wire value MEASURED to give
        that depth on this model and server (effort_calibration)."""
        from glyph import model_servers
        from glyph.agent import effort_calibration
        from glyph.agent.effort import effort_wire
        if self.wire_effort is not None:
            wire = self.wire_effort or None
        else:
            level = self.effective_effort()
            advertised = model_servers.reasoning_efforts_for(self._base_url, self.model) if level else []
            if advertised:
                wire = "none" if level == "off" else level
            else:
                levels = effort_calibration.levels_for(self._base_url, self.model) if level else None
                if level and level != "off" and levels is None:
                    effort_calibration.ensure(self)
                wire = effort_wire(level, levels)
        kw: dict = {}
        if wire and self.supports_effort:
            kw["reasoning_effort"] = wire
        if wire == "none" and _template_kwargs_support.get(self._base_url, True):
            kw["extra_body"] = {"chat_template_kwargs": {"enable_thinking": False}}
        return kw

    async def _stream_once(self, messages, tools, on_token, on_reasoning, should_stop, extra: dict,
                           on_tool_call_delta=None):
        from glyph import config as _cfg
        # Strict mode may suppress native tools and add constrained-decoding kwargs
        # (response_format / guided_json). Fails open to native tool-calling.
        eff_tools, constrained_extra = self._toolcall_request(tools)
        # Merge the effort kwargs, the caller's `extra` (browser-vision / loop-retry), then the
        # constrained kwargs — later sources win on a per-key clash, and extra_body deep-merges so
        # the template switch and guided_json coexist.
        merged_kw: dict = {}
        for add in (self._effort_kwargs(), extra, constrained_extra):
            if not add:
                continue
            eb = ({**merged_kw["extra_body"], **add["extra_body"]}
                  if merged_kw.get("extra_body") and add.get("extra_body") else None)
            merged_kw = {**merged_kw, **add}
            if eb is not None:
                merged_kw["extra_body"] = eb
        # Ask for the usage chunk: an OpenAI-compatible stream only carries prompt_tokens when asked.
        if _usage_option_support.get(self._base_url, True):
            merged_kw.setdefault("stream_options", {"include_usage": True})
        if self.node_hint:
            eh = dict(merged_kw.get("extra_headers") or {})
            eh.setdefault("X-Slipstream-Node", self.node_hint)
            merged_kw["extra_headers"] = eh

        # A silent server is bounded by the time since it last sent anything: STREAM_STALL_S once a
        # token has arrived, the looser STREAM_FIRST_TOKEN_S while it is still reading the prompt.
        # The request itself is inside the first bound: some servers answer it only after prefill.
        t0 = last_chunk_at = _now()
        first_token_at: Optional[float] = None   # the first content OR reasoning delta (ttft)

        def _bound() -> float:
            return _cfg.STREAM_STALL_S if first_token_at is not None else _cfg.STREAM_FIRST_TOKEN_S

        def _deadline() -> float:
            return last_chunk_at + _bound() if _bound() > 0 else float("inf")

        interrupted = ""                    # "stopped" | "stalled": the server never finished this call

        from glyph import model_servers as _ms
        wire_messages = (
            messages if _reasoning_content_support.get(self._base_url, True)
            else _strip_reasoning_content(messages)
        )
        if _ms.model_supports_vision(self._base_url, self.model) is False:
            wire_messages = _strip_images_for_text_model(wire_messages)

        async def _send(kw: dict):
            nonlocal interrupted
            state, opened = await _await_watched(self._client.chat.completions.create(
                model=self.model,
                messages=wire_messages,
                tools=eff_tools or None,
                stream=True,
                **kw,
            ), should_stop, _deadline)
            if state != "ok":
                interrupted = state
                return None
            return opened

        stream = None
        dropped_usage_option = False
        for _attempt in range(4):          # each refused optional field is dropped once, then retried
            try:
                stream = await _send(merged_kw)
                if interrupted:
                    break
                if dropped_usage_option:
                    # Remembered only now that leaving it out is what worked: an error that merely
                    # MENTIONS stream_options (beside a refused reasoning_effort) must not switch
                    # usage off for this server for the rest of the process.
                    _usage_option_support[self._base_url] = False
                break
            except Exception as exc:  # noqa: BLE001
                if self.supports_effort and "reasoning_effort" in merged_kw and _is_effort_rejection(exc):
                    # Checked first: a refusal of reasoning_effort may list stream_options among the
                    # fields it does accept. This provider does not speak reasoning_effort. Remember it
                    # so every later request skips the field, and retry this one without it rather
                    # than failing the run. loop.py reads supports_effort to decide whether /no_think
                    # is still needed.
                    self.supports_effort = False
                    merged_kw.pop("reasoning_effort", None)
                elif "chat_template_kwargs" in (merged_kw.get("extra_body") or {}) \
                        and _is_template_kwargs_rejection(exc):
                    # This server does not take chat_template_kwargs: remember it and retry without.
                    _template_kwargs_support[self._base_url] = False
                    eb = {k: v for k, v in merged_kw["extra_body"].items() if k != "chat_template_kwargs"}
                    merged_kw = {k: v for k, v in merged_kw.items() if k != "extra_body"}
                    if eb:
                        merged_kw["extra_body"] = eb
                elif "stream_options" in merged_kw and _is_usage_option_rejection(exc):
                    # This server may not take stream_options: try without it, and fall back to
                    # Glyph's own (marked) estimate for this server's usage.
                    dropped_usage_option = True
                    merged_kw.pop("stream_options", None)
                elif any(isinstance(m, dict) and "reasoning_content" in m for m in wire_messages) \
                        and _is_reasoning_content_rejection(exc):
                    # Provider rejects `reasoning_content` on historical assistant messages: remember
                    # per server and retry cleanly without it.
                    _reasoning_content_support[self._base_url] = False
                    wire_messages = _strip_reasoning_content(wire_messages)
                else:
                    raise
        if stream is None and not interrupted:
            stream = await _send(merged_kw)

        async def _chunks():
            nonlocal interrupted, last_chunk_at
            if stream is None:
                return
            it = stream.__aiter__()
            while True:
                try:
                    state, chunk = await _await_watched(it.__anext__(), should_stop, _deadline)
                except StopAsyncIteration:
                    return
                if state != "ok":
                    interrupted = state
                    await _close_stream(stream)
                    return
                last_chunk_at = _now()
                yield chunk

        content_parts: list[str] = []
        reasoning_parts: list[str] = []
        finish_reason = ""
        usage: dict = {}
        # accumulate streamed tool-call deltas keyed by their position index
        tool_acc: dict[int, dict] = {}
        looped = False
        since_scan = 0  # reasoning chars accumulated since the last loop-check (see the stride below)
        token_deltas = 0
        async for chunk in _chunks():
            # honour Stop mid-generation (reasoning models can stream for a long time)
            if should_stop and should_stop():
                try:
                    await stream.close()
                except Exception:
                    pass
                break
            u = getattr(chunk, "usage", None)  # present on some servers' final chunk
            if u:
                usage = {"prompt": getattr(u, "prompt_tokens", 0) or 0,
                         "completion": getattr(u, "completion_tokens", 0) or 0}
            sl = getattr(chunk, "slipstream", None)
            if sl is None:
                extra_fields = getattr(chunk, "model_extra", None)
                if isinstance(extra_fields, dict):
                    sl = extra_fields.get("slipstream")
            if isinstance(sl, dict) and sl.get("held_tokens"):
                ht = float(sl["held_tokens"])
                if ht > 0:
                    now_t = _now()
                    if first_token_at is None:
                        first_token_at = max(t0, now_t - 1.0)
                    _record_live_delta(_active_cid.get(), now_t, "", exact_tokens=ht)
            if not chunk.choices:
                continue
            if getattr(chunk.choices[0], "finish_reason", None):
                finish_reason = chunk.choices[0].finish_reason
            delta = chunk.choices[0].delta
            if delta.content:
                now_t = _now()
                if first_token_at is None:
                    first_token_at = now_t
                token_deltas += 1
                _record_live_delta(_active_cid.get(), now_t, delta.content)
                content_parts.append(delta.content)
                if on_token:
                    on_token(delta.content)
                if _cfg.LOOP_DETECT and _looping(
                    "".join(content_parts),
                    min_unit=_cfg.LOOP_MIN_UNIT,
                    repeats=_cfg.LOOP_REPEATS,
                    tail=_cfg.LOOP_TAIL,
                    phrase_words=_cfg.LOOP_PHRASE_WORDS,
                    phrase_repeats=_cfg.LOOP_PHRASE_REPEATS,
                ):
                    looped = True
            # Reasoning models (qwen3, deepseek-r1, …) stream their chain-of-thought in a
            # separate field — but the two OpenAI-compatible servers we target spell it
            # differently: LM Studio uses `reasoning_content`, Ollama uses `reasoning`.
            # Surface it on its own channel so the UI shows it as thinking, but keep it
            # OUT of the actual answer.
            reasoning = getattr(delta, "reasoning_content", None)
            if reasoning is None:
                extra_attr = getattr(delta, "model_extra", None)
                if extra_attr:
                    reasoning = extra_attr.get("reasoning_content") or extra_attr.get("reasoning")
            if reasoning:
                now_t = _now()
                if first_token_at is None:
                    first_token_at = now_t
                token_deltas += 1
                _record_live_delta(_active_cid.get(), now_t, reasoning)
                reasoning_parts.append(reasoning)
                since_scan += len(reasoning)
                if on_reasoning:
                    on_reasoning(reasoning)
                # Loop-check on a STRIDE, not on every delta. Each _looping call re-joins the
                # accumulated text and shingles a 4 000-char tail — ~0.37 ms. A reasoning model
                # streams roughly one token (~4 chars) per delta, so a 40 000-char `high` chain is
                # ~10 000 deltas: measured at 3.7 s of synchronous work blocking the event loop for
                # a single turn. This was a no-op before Ollama's `reasoning` field was read, which
                # is why it never showed up. A stride of 200 chars costs 0.07 s for the same chain.
                # 200 is not arbitrary: the smallest loop this detector can even see is
                # LOOP_MIN_UNIT * LOOP_REPEATS = 200 chars, so a shorter stride cannot find anything
                # a 200-char one misses. It is a runaway detector — it does not need per-token
                # resolution, only to notice within a few hundred characters. Content is left
                # checked per delta: answers are short and the user sees them as they arrive.
                if since_scan >= _REASONING_SCAN_STRIDE:
                    since_scan = 0
                    if _cfg.LOOP_DETECT and _looping(
                        "".join(reasoning_parts),
                        min_unit=_cfg.LOOP_MIN_UNIT,
                        repeats=_cfg.LOOP_REPEATS,
                        tail=_cfg.LOOP_TAIL,
                        phrase_words=_cfg.LOOP_PHRASE_WORDS,
                        phrase_repeats=_cfg.LOOP_PHRASE_REPEATS,
                    ):
                        looped = True
            if looped:
                try:
                    await stream.close()
                except Exception:
                    pass
                break
            tc_text_parts: list[str] = []
            for tc in (delta.tool_calls or []):
                slot = tool_acc.setdefault(tc.index, {"id": "", "name": "", "arguments": "", "emitted": False})
                if tc.id:
                    slot["id"] = tc.id
                name_delta = (tc.function.name if tc.function else None) or ""
                arg_delta = (tc.function.arguments if tc.function else None) or ""
                if name_delta:
                    slot["name"] = name_delta
                    tc_text_parts.append(name_delta)
                if arg_delta:
                    slot["arguments"] += arg_delta
                    tc_text_parts.append(arg_delta)
                if on_tool_call_delta is not None and slot["name"] and (name_delta or arg_delta):
                    is_first = not slot["emitted"]
                    slot["emitted"] = True
                    payload = slot["arguments"] if is_first else arg_delta
                    on_tool_call_delta(tc.index, slot["id"] or f"call_{tc.index}", slot["name"], payload, is_first)
            if tc_text_parts:
                _record_live_delta(_active_cid.get(), _now(), "".join(tc_text_parts))

        # The stride can leave up to _REASONING_SCAN_STRIDE-1 unscanned chars when the stream ends
        # (or when a short reasoning burst never reaches the stride at all). This final scan
        # catches a SUSTAINED loop still running at end-of-stream within the same stride as the
        # mid-stream checks. It is not lossless: _looping's verbatim-block check is anchored at
        # the tail (`seg = s[-unit*repeats:]`), so a repetition that stops and is followed by
        # >=200 chars of novel text can scroll out of that window and go undetected — by both the
        # mid-stream checks and this sweep, which shares the same predicate. That is an accepted
        # false-positive reduction for what is a runaway detector, not a general repetition
        # auditor: a loop that is still running gets caught; a burst that already stopped is not
        # worth flagging.
        if not looped and since_scan and _cfg.LOOP_DETECT and _looping(
            "".join(reasoning_parts),
            min_unit=_cfg.LOOP_MIN_UNIT,
            repeats=_cfg.LOOP_REPEATS,
            tail=_cfg.LOOP_TAIL,
            phrase_words=_cfg.LOOP_PHRASE_WORDS,
            phrase_repeats=_cfg.LOOP_PHRASE_REPEATS,
        ):
            looped = True

        tool_calls = [
            ToolCall(id=s["id"] or f"call_{i}", name=s["name"], arguments=s["arguments"] or "{}")
            for i, s in sorted(tool_acc.items())
            if s["name"]
        ]
        if not usage:
            # The server reported nothing, so this is Glyph's own estimate — good enough for a spend
            # meter, and marked so nothing treats it as the server's measurement. It used to be
            # `len(str(content)) // 4`, which for a screenshot is the base64 itself: a 1280x720 frame
            # read as ~330,000 prompt tokens. That number went on the context bar ("350,899 /
            # 150,000"), into the calibration factor, and into turn_metric as "what the server said".
            from glyph.agent.loop import _estimate_tokens
            out_chars = len("".join(content_parts)) + len("".join(reasoning_parts))
            usage = {"prompt": _estimate_tokens(messages), "completion": out_chars // 4,
                     "estimated": True}
        # Two different questions share this dict. "prompt" is a METER — a retried turn sums every
        # call it made, so the run reports what it truly spent. "prompt_last" answers "how big was
        # the prompt the model was actually given", which is what the context bar shows and what the
        # calibration factor is learned from. One call, so they agree here; _complete_locked keeps
        # them apart when it retries.
        usage["prompt_last"] = usage.get("prompt", 0)
        return {"content": "".join(content_parts), "reasoning": "".join(reasoning_parts),
                "tool_calls": tool_calls, "finish_reason": finish_reason, "usage": usage,
                "looped": looped,
                "first_token_at": first_token_at, "token_deltas": token_deltas,
                # A stall is the server going silent past its bound — never a finished answer, so
                # the caller retries it or says so (`_unstalled`). A Stop is not a stall.
                "stalled": ("" if interrupted != "stalled"
                            else "mid" if first_token_at is not None else "start"),
                "stall_s": _bound()}

    #: Backoff schedule (seconds) for transient "model is loading / swapping" errors (~44 s total,
    #: enough for a 120 GB model cold-load on a DGX Spark / Slipstream router).
    _LOAD_RETRY_BACKOFF_S: tuple[float, ...] = (2.0, 3.0, 5.0, 6.0, 8.0, 10.0, 10.0)

    async def _stream_with_load_retry(self, messages, tools, on_token, on_reasoning, should_stop, extra,
                                      on_tool_call_delta=None):
        """Run one completion, retrying transient 'model is (un)loading' errors — these happen when
        the local server or Slipstream router is mid-swap/cold-loading this model. Waits with
        cancellable backoff (checking `should_stop` frequently) until the load finishes."""
        last = None
        delays = self._LOAD_RETRY_BACKOFF_S
        for attempt in range(len(delays) + 1):
            try:
                return await self._stream_once(messages, tools, on_token, on_reasoning, should_stop, extra,
                                               on_tool_call_delta=on_tool_call_delta)
            except Exception as exc:  # noqa: BLE001
                if attempt < len(delays) and any(s in str(exc).lower() for s in _TRANSIENT_LOAD_ERRORS):
                    last = exc
                    rem = delays[attempt]
                    while rem > 0:
                        if should_stop is not None and should_stop():
                            raise
                        step = min(rem, _STREAM_POLL_S)
                        await asyncio.sleep(step)
                        rem -= step
                    continue
                raise
        raise last

    async def _server_account(self) -> str:
        """What this client's server says about its model, or "". Never raises: the stall is the error."""
        from glyph.agent import server_account as _sa
        try:
            return await _sa.server_account(self._base_url, self._api_key, self.model)
        except Exception:  # noqa: BLE001
            return ""

    async def _unstalled(self, attempt) -> dict:
        """Run `attempt()` (one streamed call); a stall is retried once as a fresh request, and a
        second stall raises ModelStalled. The person's partial answer stays on screen above the
        retry's; the meter counts both calls, and `attempts` says there were two."""
        r = await attempt()
        if not r.get("stalled"):
            return r
        first = r
        r = await attempt()
        if r.get("stalled"):
            said = f"it {_stall_said(first)}, and a retry {_stall_said(r)}"
            if r.get("stalled") == "start":
                # Never started: the stream cannot say why, but the server may. A router that waited to
                # start a model it could not place said so on /router/status the whole time (98947f0d).
                account = await self._server_account()
                if account:
                    said += f" — {account}"
            raise ModelStalled(said)
        r["usage"] = _merged_usage(first.get("usage", {}), r.get("usage", {}))
        if first.get("first_token_at") is not None:
            r["first_token_at"] = first["first_token_at"]
        r["attempts"] = r.get("attempts", 1) + 1
        return r

    async def complete(self, messages: list[dict], tools: list[dict],
                       on_token: Optional[Callable[[str], None]] = None,
                       on_reasoning: Optional[Callable[[str], None]] = None,
                       should_stop: Optional[Callable[[], bool]] = None,
                       response_schema: Optional[dict] = None,
                       on_tool_call_delta: Optional[Callable[[int, str, str, str, bool], None]] = None) -> AssistantTurn:
        """`response_schema` constrains the ANSWER (not a tool call) to a JSON schema, for the calls
        that ask a model for structured output in free text — the plan decomposer above all, where a
        prose reply means no subtasks and a blocked task. Fails open: a provider we cannot constrain
        gets an unchanged request, so the caller must still parse defensively."""
        from glyph import config as _cfg
        from glyph.model_servers import default_server, limiter_for
        from glyph.agent import offclock as _offclock
        from glyph.media import gate as _media_gate
        await self._settle_server()
        # Hold a slot of THIS server's limiter for the whole completion: a server that takes one call
        # at a time (LM Studio, Ollama) never gets a concurrent request for a different model, which
        # cancels its in-progress load; one that batches (vLLM) gets as many as it was given. Register
        # the call (queued → running) so the UI can show model calls lining up + executing.
        waits_on = self.server or default_server()
        limiter = limiter_for(waits_on, self.model)
        cid = uuid.uuid4().hex
        # The call counts on the server whose slot it waits for and then holds (GET
        # /api/model-servers/load): the same server as the limiter, decided once.
        _llm_set(cid, self.model, "queued", waits_on.id, server_obj=waits_on)
        # Two clocks, not one. The video gate and the limiter both hold calls back, so a single
        # duration on a busy run is mostly queueing — and "this model slows down on long prompts"
        # would be indistinguishable from "something else was running". `wait_ms` is both waits;
        # `gen_ms` starts only once this call actually owns a slot. On a retried turn it covers both
        # attempts, which is the honest cost of the turn even though `prompt_last` describes only
        # the second.
        _queued_at = _now()
        try:
            # The gate before the limiter: a chat request sent while a video or an image renders on
            # the router hangs in HTTP for the whole render, so it waits here, visibly, instead. Never
            # inside the limiter — a call holding a slot while it waited would stall the server's queue.
            kind = _media_gate.waiting(waits_on.id, self.model)
            gated = kind is not None
            if gated:
                _llm_set(cid, self.model, "waiting_media", waits_on.id, kind=kind, server_obj=waits_on)
            async with contextlib.AsyncExitStack() as held:
                # Every bound around this call stops while it waits here: a full video holds the
                # server ~6 minutes, longer than any of them, for a call the model never saw.
                if gated:
                    with _offclock.off_the_clock():
                        entered = await _enter_unless_stopped(
                            held, _media_gate.chat(waits_on.id, self.model),
                            _held_stop(should_stop, _media_gate.run_stopped.get()))
                    if not entered:
                        # Stopped while held: nothing was sent, so nothing is charged — the same
                        # empty turn a Stop before the first streamed token gives the loop.
                        return AssistantTurn(usage={
                            "prompt": 0, "completion": 0, "estimated": True, "prompt_last": 0,
                            "wait_ms": int((_now() - _queued_at) * 1000), "gen_ms": 0})
                    _llm_set(cid, self.model, "queued", waits_on.id, server_obj=waits_on)
                else:
                    await held.enter_async_context(_media_gate.chat(waits_on.id, self.model))
                async with limiter:
                    _running_at = _now()
                    _llm_set(cid, self.model, "running", waits_on.id, server_obj=waits_on)
                    # The run's Stop as well as the call's, read on a timer while the model is
                    # silent (`_await_watched`), not only when a chunk arrives.
                    _cid_tok = _active_cid.set(cid)
                    try:
                        turn = await self._complete_locked(
                            messages, tools, on_token, on_reasoning,
                            _held_stop(should_stop, _media_gate.run_stopped.get()), response_schema,
                            on_tool_call_delta=on_tool_call_delta)
                    finally:
                        _active_cid.reset(_cid_tok)
                    turn.usage["wait_ms"] = int((_running_at - _queued_at) * 1000)
                    turn.usage["gen_ms"] = int((_now() - _running_at) * 1000)
                    # A third clock inside gen_ms: from owning the slot to the first token. Before it the
                    # model reads the prompt; after it, it writes. Absent when no token was seen.
                    if turn.first_token_at is not None:
                        turn.usage["ttft_ms"] = int(round((turn.first_token_at - _running_at) * 1000))
                    self._speed_sample(turn, waits_on.id, cid)
                    return turn
        finally:
            _llm_clear(cid)

    def _speed_sample(self, turn: AssistantTurn, server_id: str, cid: str = "") -> None:
        """Record this call's writing speed on its server — when it is a measurement. Beyond
        `writing_speed`'s own rules, two shapes have no writing interval that means anything: a
        retried turn (its window holds a SECOND prompt read, and the first attempt's tokens are an
        estimate), and an answer that arrived as one delta (nothing was timed between tokens — a
        server that does not really stream would read as thousands of tok/s)."""
        if turn.attempts != 1 or turn.token_deltas < 2:
            return
        tok_s = writing_speed(turn.usage)
        if tok_s is not None:
            entry = _llm_calls.get(cid) or {}
            streams = entry.get("peak", 1) or 1
            written_tokens = int(turn.usage["completion"]) - 1
            record_speed(server_id, self.model, tok_s, turn.usage["ttft_ms"], streams)
            record_write(server_id, start=turn.first_token_at, end=_now(),
                         tokens=written_tokens, model=self.model)
            _record_chars_per_token(server_id, self.model, int(entry.get("live_chars", 0)),
                                    written_tokens)

    async def _complete_locked(self, messages, tools, on_token, on_reasoning, should_stop,
                               response_schema=None, on_tool_call_delta=None) -> AssistantTurn:
        from glyph import config as _cfg
        from glyph.agent.constrained import answer_schema_kwargs
        base = answer_schema_kwargs(self.provider_id, response_schema) if response_schema else {}
        r = await self._unstalled(lambda: self._stream_with_load_retry(
            messages, tools, on_token, on_reasoning, should_stop, base,
            on_tool_call_delta=on_tool_call_delta))
        # The call's first token is the first attempt's, whatever a retry does after it.
        first_token_at, attempts = r.get("first_token_at"), r.get("attempts", 1)
        if r["looped"] and _cfg.LOOP_DETECT:
            nudge = {"role": "system", "content":
                     "You started repeating yourself. Stop the repetition and give a short, "
                     "final answer without repeating earlier sentences."}
            # The nudge and a fresh draw, no penalty: the server decides sampling here too. A
            # repetition_penalty counts every token of the context on vLLM-style servers (vengine,
            # TensorFold), so 1.3 + frequency 0.5 on a 35k-token review left it no ordinary word to
            # pick — a few thousand tokens later it wrote Cyrillic and Greek letters as its answer.
            r2 = await self._unstalled(lambda: self._stream_once(
                messages + [nudge], tools, on_token, on_reasoning, should_stop, base,
                on_tool_call_delta=on_tool_call_delta))
            # The first (looped) attempt DID consume tokens — sum both so the meter is accurate.
            u1, u2 = r.get("usage", {}), r2.get("usage", {})
            r2["usage"] = _merged_usage(u1, u2)
            r = r2
            attempts += r2.get("attempts", 1)
            r["looped"] = True               # mark that a loop happened this call
            if r2["looped"]:
                r["finish_reason"] = "looped"  # retry also looped → we cut it off
        if first_token_at is None:
            first_token_at = r.get("first_token_at")
        return AssistantTurn(content=r["content"], tool_calls=r["tool_calls"],
                             reasoning=r["reasoning"], finish_reason=r["finish_reason"],
                             usage=r["usage"], looped=r["looped"],
                             first_token_at=first_token_at,
                             token_deltas=r.get("token_deltas", 0), attempts=attempts)
