"""Find the server that serves each media kind (video, image), from its own /v1/models — nothing
the person configures. One listing serves every kind: a router lists its chat models with one flag
per kind (`concurrent_with_video`, `concurrent_with_image`) and its media models with their `kind`."""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Optional

import httpx

from glyph.model_servers import ModelServer

TTL = 60.0
#: The media kinds a router lists beside its chat models.
KINDS = ("video", "image")


def _flag_field(kind: str) -> str:
    """The boolean on each `"kind": "llm"` entry of /v1/models that says whether that model runs
    beside the `kind` model. Confirmed live 2026-10-09/10 (GLM-5.3-Flash false for both,
    Qwen3.8-Flash-Next true for both)."""
    return f"concurrent_with_{kind}"
#: A render keeps the router busy for minutes; if one read of /models then times out, the answer
#: from before is still true. Forgetting it would unregister the tool and drop the gate mid-render.
STALE_OK = 600.0


@dataclass
class Found:
    server: ModelServer
    model: str
    exclusive: bool                     # some chat model the router lists waits for a render
    waiting_models: list[str] = field(default_factory=list)


@dataclass
class _Entry:
    checked: float                      # last attempt, good or bad: rate-limits retries
    good: Optional[float] = None        # last time the server actually answered
    #: kind -> the first model of that kind; a kind absent = the server serves none of it.
    models: dict[str, str] = field(default_factory=dict)
    llms: bool = False                  # lists chat models
    #: kind -> each listed chat model's flag for it, None where the router gave no boolean.
    flags: dict[str, dict[str, Optional[bool]]] = field(default_factory=dict)
    server: Optional[ModelServer] = None

    def mixed(self, kind: str) -> bool:
        """Lists chat models AND a `kind` model: only then can a render of it hold chat back."""
        return self.llms and kind in self.models

    def waiting(self, kind: str) -> list[str]:
        if not self.mixed(kind):
            return []
        return [m for m, f in self.flags.get(kind, {}).items() if f is not True]


_cache: dict[tuple[str, str], _Entry] = {}

LIST_TIMEOUT = 10.0


async def _models(base_url: str, api_key: str = "", transport=None) -> list[dict]:
    """The server's `/v1/models` entries. Raises on anything but a 200 with a `data` list: an answer
    that cannot be read is not "serves nothing" (the caller keeps its stale verdict instead)."""
    u = (base_url or "").rstrip("/")
    root = u[:-3] if u.endswith("/v1") else u
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    async with httpx.AsyncClient(timeout=LIST_TIMEOUT, transport=transport) as c:
        r = await c.get(f"{root}/v1/models", headers=headers)
    r.raise_for_status()
    data = r.json()
    if not isinstance(data, dict) or not isinstance(data.get("data"), list):
        raise ValueError(f"{root}/v1/models answered with an unexpected shape")
    return [e for e in data["data"] if isinstance(e, dict)]


def reset() -> None:
    _cache.clear()


def _read(entries: list[dict]) -> tuple[dict[str, str], bool, dict[str, dict[str, Optional[bool]]]]:
    """`concurrent_kinds` is deliberately not read: it is true when SOME chat model fits beside the
    video (Qwen, 2026-10-09) and cannot say which — GLM still alternates, and a GLM call let through
    on it would hang behind the render. Only a model's own flag frees that model."""
    models: dict[str, str] = {}
    for kind in KINDS:
        mid = next((e.get("id") for e in entries if e.get("kind") == kind and e.get("id")), None)
        if mid:
            models[kind] = str(mid)
    llms = [e for e in entries if e.get("kind", "llm") == "llm" and e.get("id")]   # a plain OpenAI list has no kind
    flags: dict[str, dict[str, Optional[bool]]] = {}
    for kind in KINDS:
        per: dict[str, Optional[bool]] = {}
        for e in llms:
            f = e.get(_flag_field(kind))
            per[str(e["id"])] = f if isinstance(f, bool) else None
        flags[kind] = per
    return models, bool(llms), flags


async def _entry(s: ModelServer, now: float, transport, fresh: bool = False) -> _Entry:
    key = (s.id, s.base_url)
    cur = _cache.get(key)
    if cur is not None and not fresh and now - cur.checked < TTL:
        return cur
    try:
        entries = await _models(s.base_url, s.api_key, transport=transport)
    except Exception:
        if cur is not None and cur.good is not None and now - cur.good < STALE_OK:
            cur.checked = now
            return cur
        e = _Entry(checked=now)
    else:
        models, llms, flags = _read(entries)
        e = _Entry(checked=now, good=now, models=models, llms=llms, flags=flags)
    e.server = s
    for k in [k for k in _cache if k[0] == s.id and k != key]:
        del _cache[k]      # an edited URL must not keep the old address's verdict
    _cache[key] = e
    return e


async def find(kind: str, servers: list[ModelServer], *, now=time.monotonic, transport=None,
               fresh: bool = False) -> Optional[Found]:
    """The first server (in model-server order) that serves a `kind` model. Reads EVERY server, not
    only up to the first that serves one: the gate asks about each server separately, and a server
    further down the list that turned mixed must be known before a chat call on it overlaps a render. A server no longer in the list is forgotten, so a removed one
    cannot stay exclusive. `fresh` ignores the 60 s cache (a settings save just changed something)."""
    t = now()
    found = await asyncio.gather(*(_entry(s, t, transport, fresh) for s in servers))
    keep = {(s.id, s.base_url) for s in servers}
    for k in [k for k in _cache if k not in keep]:
        del _cache[k]
    for s, e in zip(servers, found, strict=True):
        model = e.models.get(kind)
        if model:
            waiting = e.waiting(kind)
            return Found(server=s, model=model, exclusive=bool(waiting), waiting_models=waiting)
    return None


def offers(kind: str, servers: list[ModelServer]) -> Optional[bool]:
    """From the cache only, for code that cannot await (registering the tool): True when one of
    these servers was seen serving a `kind` model, False only when EVERY one of them answered without one,
    None when not all are known yet — an unknown is not a no, or the first run after boot would
    lose the tool to a cache nothing had filled."""
    entries = [_cache.get((s.id, s.base_url)) for s in servers]
    if any(e is not None and e.models.get(kind) for e in entries):
        return True
    if entries and all(e is not None and e.good is not None for e in entries):
        return False
    return None


def cached_model(kind: str, servers: list[ModelServer]) -> Optional[str]:
    """The first `kind` model these servers were seen serving, from the cache only — for a run's
    facts, which may not touch the network. None when none was seen (or not yet)."""
    for s in servers:
        e = _cache.get((s.id, s.base_url))
        if e is not None and e.models.get(kind):
            return e.models[kind]
    return None


def unanswered(servers: list[ModelServer]) -> list[ModelServer]:
    """The servers that have never answered /v1/models (or not for 10 minutes), from the cache."""
    out = []
    for s in servers:
        e = _cache.get((s.id, s.base_url))
        if e is None or e.good is None:
            out.append(s)
    return out


def exclusive_for(server_id: str, model: Optional[str] = None, kind: str = "video") -> bool:
    """Read by the gate on every chat call: cache only, never blocks, never raises. The last verdict
    holds however old: nothing polls, and an idle gap must not drop the gate mid-render.

    On a server that lists chat models and a `kind` model, a model's own boolean flag for that kind decides;
    without one — absent, not a boolean, a model the router does not list, or no model named — the
    call is exclusive: waiting a minute is visible, a request hung behind a render is not."""
    try:
        for k, e in list(_cache.items()):
            if k[0] == server_id and e.mixed(kind) and e.good is not None:
                flag = e.flags.get(kind, {}).get(model) if model is not None else None
                return not flag if isinstance(flag, bool) else True
        return False
    except Exception:
        return False
