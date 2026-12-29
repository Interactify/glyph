"""The model servers Glyph talks to, and how many calls each one takes at once.

There used to be ONE server (`LLM_SETTINGS["base_url"]`) and ONE process-wide lock in front of every
model call. A person with their main model on vLLM across two machines and a second model on their Mac
could not say so, and a vLLM started with `MAX_NUM_SEQS=4` answered one call at a time.

A server is a row: an id, a name, an address, a key, and `parallel` — how many requests it takes at
once. The server owns its window and its KV cache. The FIRST row is the primary; its address and key are mirrored into the top-level
`base_url`/`api_key` settings, which ~60 older readers (and older clients) still use, so an install with
today's settings is one primary server and behaves exactly as before.

A model reference is a model id, optionally qualified with its server: ``"mac::qwen3.8"``. An
unqualified id goes to the first server that lists it (primary first), else to the primary.
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import contextvars
import logging
import re
import secrets
import time
import weakref
from dataclasses import asdict, dataclass, field, replace
from typing import Awaitable, Callable, Iterable, Mapping

from glyph.key_mask import masked, unmasked

log = logging.getLogger(__name__)

PRIMARY_ID = "primary"
SEPARATOR = "::"
#: One call at a time unless the person says otherwise. Local servers (LM Studio, Ollama) load ONE
#: model at a time, so firing requests for DIFFERENT models concurrently makes them cancel an
#: in-progress load ("Operation canceled") or hit a not-yet-loaded model. Serial calls keep model
#: SWITCHING working — just never concurrently, which such a server cannot do anyway. A server that
#: batches sequences of the same model (vLLM: its MAX_NUM_SEQS) can be given more; nothing raises
#: this automatically.
DEFAULT_PARALLEL = 1
MAX_PARALLEL = 16
#: How long a server's model listing is trusted before it is asked again.
LISTING_TTL = 60.0


@dataclass(frozen=True)
class ModelServer:
    id: str          # stable slug, e.g. "primary", "mac-qwen"
    name: str
    base_url: str
    api_key: str = ""
    parallel: int = DEFAULT_PARALLEL   # 1..16
    #: Optional per-model slot overrides on this server (plain model id → 1..16).
    #: Useful on multi-node Slipstream routers where e.g. a 35B worker on one Spark can run
    #: 8 slots while a 120 GB orchestrator on the other Spark stays at 4.
    model_parallel: dict[str, int] = field(default_factory=dict)


def clamp_parallel(value) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return DEFAULT_PARALLEL
    return max(1, min(MAX_PARALLEL, n))


def normalize_model_parallel(raw) -> dict[str, int]:
    """Normalize a per-model parallel override map (`{model_id: slots}`).

    Blank keys and null/zero/negative values are dropped (meaning "inherit the server's default
    `parallel`"). Positive integers are clamped to `1..MAX_PARALLEL`. Deduplicated
    case-insensitively while preserving the latest entry's casing.
    """
    if not isinstance(raw, Mapping):
        return {}
    by_lower: dict[str, tuple[str, int]] = {}
    for k, v in raw.items():
        if not isinstance(k, str):
            continue
        mid = plain(k).strip()
        if not mid or v is None or v == "" or isinstance(v, bool):
            continue
        try:
            n = int(v)
        except (TypeError, ValueError):
            continue
        if n <= 0:
            by_lower.pop(mid.lower(), None)
            continue
        by_lower[mid.lower()] = (mid, max(1, min(MAX_PARALLEL, n)))
    return {mid: n for mid, n in by_lower.values()}


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")


def _unique(wanted: str, taken: set[str]) -> str:
    sid, n = wanted, 2
    while sid in taken:
        sid, n = f"{wanted}-{n}", n + 1
    return sid


def normalize(rows: Iterable[Mapping], previous: Iterable[ModelServer] = ()) -> list[ModelServer]:
    """Rows as a client or the database sends them → servers. An id is kept when given (it is what
    qualified references name). A row that brings none keeps the id of the stored server at its
    address, so a rename never silently re-points the references; any other row is a NEW server,
    with an id derived from its name that no stored server has. Ids are unique.

    A row whose `api_key` is missing or the mask GET showed (glyph.key_mask) keeps a stored key only
    when it IS that stored server: it brought the server's id (the owner's saved edit — even one
    that moved its address), or it is at the server's address. Never by position or by name: a
    first row with no id at another address used to take the primary's id and so its key, and the
    mask then carried that key to the new address. "" clears a key. A field this version does not
    keep (an older `kv_pool`) is ignored."""
    previous = list(previous)
    old = {s.id: s for s in previous}
    out: list[ModelServer] = []
    taken: set[str] = set()
    for i, row in enumerate(rows or []):
        if not isinstance(row, Mapping):
            continue
        name = str(row.get("name") or "").strip()
        base_url = str(row.get("base_url") or "").strip()
        wanted = slug(str(row.get("id") or ""))
        claimed = bool(wanted)
        if wanted:
            sid = _unique(wanted, taken)
        else:
            at = next((s.id for s in previous
                       if s.base_url.rstrip("/") == base_url.rstrip("/") and s.id not in taken), "")
            claimed = bool(at)
            # A new server may not take a stored server's id — that would be its identity (and key).
            sid = at or _unique(slug(name) or (PRIMARY_ID if i == 0 else "server"), taken | set(old))
        taken.add(sid)
        mine = sid in old and (claimed or old[sid].base_url.rstrip("/") == base_url.rstrip("/"))
        key = unmasked(row.get("api_key"), old[sid].api_key if mine else "")
        if "model_parallel" in row and row.get("model_parallel") is not None:
            mp = normalize_model_parallel(row.get("model_parallel"))
        elif mine:
            mp = dict(old[sid].model_parallel)
        else:
            mp = {}
        out.append(ModelServer(id=sid, name=name or ("Primary" if i == 0 else sid),
                               base_url=base_url,
                               api_key=str(key), parallel=clamp_parallel(row.get("parallel")),
                               model_parallel=mp))
    return out


def servers_from_settings(settings: Mapping) -> list[ModelServer]:
    """The configured servers, primary first. No/empty `model_servers` (every install before this
    existed) is ONE primary server built from `base_url`/`api_key`. The primary's address and key are
    always read from those top-level fields: they are what every older reader and writer uses, so
    they cannot drift apart."""
    base_url = str(settings.get("base_url") or "")
    api_key = str(settings.get("api_key") or "")
    servers = normalize(settings.get("model_servers") or [])
    if not servers:
        return [ModelServer(PRIMARY_ID, "Primary", base_url, api_key, DEFAULT_PARALLEL)]
    p = servers[0]
    if "base_url" in settings:
        p = ModelServer(p.id, p.name, base_url, api_key if "api_key" in settings else p.api_key,
                        p.parallel, dict(p.model_parallel))
    return [p, *servers[1:]]


def stored_rows(servers: Iterable[ModelServer]) -> list[dict]:
    """What is persisted (keys included, like `llm_api_key` beside it)."""
    rows: list[dict] = []
    for s in servers:
        row = {"id": s.id, "name": s.name, "base_url": s.base_url,
               "api_key": s.api_key, "parallel": s.parallel}
        if s.model_parallel:
            row["model_parallel"] = dict(s.model_parallel)
        rows.append(row)
    return rows


#: Salts `servers_version` for this process: a version can then be compared, never worked back to a
#: key; and a page loaded before a restart reads as stale after it, which is the safe side.
_VERSION_SALT = secrets.token_bytes(16)


def servers_version(servers: Iterable[ModelServer]) -> str:
    """Which server list a client was shown — GET /api/settings sends it, the full save sends it
    back, and a list that changed since (a row, an address, a key the mask hides) is never
    overwritten by the stale one (CLI B3 Minor 6). Names no key: a salted, truncated digest."""
    blob = json.dumps(stored_rows(servers), sort_keys=True).encode()
    return hashlib.sha256(_VERSION_SALT + blob).hexdigest()[:16]


def public_rows(servers: Iterable[ModelServer]) -> list[dict]:
    """What a client is shown: never a key — the mask for one that is set (glyph.key_mask)."""
    rows: list[dict] = []
    for s in servers:
        row = {"id": s.id, "name": s.name, "base_url": s.base_url, "parallel": s.parallel,
               "api_key": masked(s.api_key), "api_key_set": bool(s.api_key)}
        if s.model_parallel:
            row["model_parallel"] = dict(s.model_parallel)
        rows.append(row)
    return rows


# ---- keys from the environment -------------------------------------------------------------------

#: The (server id → key) pairs `apply_env_keys` put into memory at boot. `persistable` blanks exactly
#: these before a save, so a key from the environment is used by the process and never stored.
_FROM_ENV: dict[str, str] = {}


def env_keys(raw: str | None) -> dict[str, str]:
    """`GLYPH_API_KEYS` → {server id: key}.

    Text that starts with ``{`` or ``[`` is JSON and must be an object of strings (``"primary"``
    names the first server). Any other text is one bare key for the primary. Unset or blank is no
    keys. Anything malformed is ignored with a message that never echoes the value — it is a key."""
    text = (raw or "").strip()
    if not text:
        return {}
    if text[0] not in "{[":
        return {PRIMARY_ID: text}
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        data = None
    if not (isinstance(data, dict)
            and all(isinstance(k, str) and isinstance(v, str) for k, v in data.items())):
        print("Glyph: GLYPH_API_KEYS is not a JSON object of server id → key; ignored")
        return {}
    return {k: v.strip() for k, v in data.items() if v.strip()}


def apply_env_keys(settings: dict, keys: Mapping[str, str]) -> None:
    """Put `keys` into the live `settings`: each server row whose id is named gets its key, and
    ``"primary"`` names the first server whatever its id. The first server's key is also the
    top-level `api_key`, which every older reader uses. The applied pairs are remembered in
    `_FROM_ENV` (replacing what an earlier boot remembered). An id that matches no server is named;
    its key never is."""
    _FROM_ENV.clear()
    if not keys:
        return
    rows = [dict(r) for r in (settings.get("model_servers") or []) if isinstance(r, Mapping)]
    ids = [str(r.get("id") or "") for r in rows] or [PRIMARY_ID]
    first = ids[0]
    for sid, key in keys.items():
        target = first if sid == PRIMARY_ID else sid
        if target not in ids:
            print(f"Glyph: GLYPH_API_KEYS names no server '{sid}'")
            continue
        _FROM_ENV[target] = key
        for r in rows:
            if str(r.get("id") or "") == target:
                r["api_key"] = key
        if target == first:
            settings["api_key"] = key
    if rows:
        settings["model_servers"] = rows


def persistable(servers: Iterable[ModelServer]) -> list[ModelServer]:
    """`servers` as they may be written to the database: a key that came from `GLYPH_API_KEYS`
    becomes "". A key the person typed (anything else) is kept."""
    out = []
    for s in servers:
        env = _FROM_ENV.get(s.id)
        out.append(replace(s, api_key="") if env and s.api_key == env else s)
    return out


def split_ref(ref: str) -> tuple[str | None, str]:
    """``"mac::qwen3.8"`` → ``("mac", "qwen3.8")``; ``"glm"`` → ``(None, "glm")``. Ollama's single
    colon (``"qwen3.8:27b"``) is a tag, not a server."""
    ref = ref or ""
    sid, sep, model = ref.partition(SEPARATOR)
    if sep and sid and model:
        return sid, model
    return None, ref


def plain(ref: str) -> str:
    """The model id the server knows it by — what context windows are keyed on."""
    return split_ref(ref)[1]


# ---- listings ------------------------------------------------------------------------------------

def _parse_reasoning_efforts(raw) -> list[str]:
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str):
            continue
        s = item.strip().lower()
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out


#: Server-advertised reasoning effort levels per (base_url, model_id_lower), learned from /v1/models.
_efforts_cache: dict[tuple[str, str], list[str]] = {}
#: Server-advertised vision support per (base_url, model_id_lower), learned from /v1/models.
#: Absent = unknown (fail-open); False = explicitly text-only (e.g. Muse-Glimmer, Inkling).
_vision_cache: dict[tuple[str, str], bool] = {}


def _parse_vision(entry: Mapping) -> bool | None:
    v = entry.get("vision")
    if isinstance(v, bool):
        return v
    caps = entry.get("capabilities")
    if isinstance(caps, list) and caps:
        return any(isinstance(c, str) and c.strip().lower() == "vision" for c in caps)
    return None


def remember_vision(base_url: str, model_id: str, vision: bool | None) -> None:
    key = ((base_url or "").rstrip("/"), (model_id or "").strip().lower())
    if not key[0] or not key[1]:
        return
    if isinstance(vision, bool):
        _vision_cache[key] = vision
    else:
        _vision_cache.pop(key, None)


def model_supports_vision(base_url: str, model_id: str) -> bool | None:
    """Server-advertised vision support for `(base_url, model_id)`: True, False, or None (unknown)."""
    key = ((base_url or "").rstrip("/"), (model_id or "").strip().lower())
    return _vision_cache.get(key)


def remember_reasoning_efforts(base_url: str, model_id: str, efforts: list[str]) -> None:
    key = ((base_url or "").rstrip("/"), (model_id or "").strip().lower())
    if not key[0] or not key[1]:
        return
    if efforts:
        _efforts_cache[key] = list(efforts)
    else:
        _efforts_cache.pop(key, None)


def reasoning_efforts_for(base_url: str, model_id: str) -> list[str]:
    """Server-advertised reasoning_effort levels for (base_url, model_id), or [] if unknown."""
    key = ((base_url or "").rstrip("/"), (model_id or "").strip().lower())
    return list(_efforts_cache.get(key) or ())


async def fetch_models(server: ModelServer, timeout: float = 10.0) -> tuple[list[str], dict]:
    """One server's OpenAI-compatible ``/models``: the ids, and each id's ``max_model_len`` (vLLM
    reports the length it was started with; others report nothing → None). Raises on any failure."""
    import httpx

    headers = {"Authorization": f"Bearer {server.api_key}"} if server.api_key else {}
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.get(server.base_url.rstrip("/") + "/models", headers=headers)
        resp.raise_for_status()
        data = resp.json()
    ids: list[str] = []
    context: dict[str, int | None] = {}
    for m in (data.get("data") if isinstance(data, dict) else None) or []:
        mid = m.get("id") if isinstance(m, dict) else None
        if not mid:
            continue
        ids.append(mid)
        n = m.get("max_model_len")
        context[mid] = int(n) if isinstance(n, (int, float)) and n else None
        remember_reasoning_efforts(server.base_url, str(mid), _parse_reasoning_efforts(m.get("reasoning_efforts")))
        remember_vision(server.base_url, str(mid), _parse_vision(m))
    return ids, context


class CachedLister:
    """``await lister(server) -> set[str]``: the ids a server serves, cached per server for a minute.
    Never raises — a down server lists nothing, so resolution falls through to the next one."""

    def __init__(self, fetch: Callable[..., Awaitable] | None = None, ttl: float = LISTING_TTL,
                 clock: Callable[[], float] = time.monotonic, timeout: float = 5.0):
        self._fetch = fetch
        self._ttl = ttl
        self._clock = clock
        self._timeout = timeout
        self._cache: dict[tuple[str, str], tuple[float, set[str]]] = {}
        #: One fetch in flight per server: concurrent cold lookups share it.
        self._inflight: dict[tuple[str, str], asyncio.Task] = {}

    @staticmethod
    def _key(server: ModelServer) -> tuple[str, str]:
        return (server.id, server.base_url)

    def peek(self, server: ModelServer, stale_ok: bool = False) -> set[str] | None:
        """The cached listing (fresh only, unless `stale_ok`), or None — never asks the server."""
        hit = self._cache.get(self._key(server))
        if hit and (stale_ok or self._clock() - hit[0] < self._ttl):
            return hit[1]
        return None

    def remember(self, server: ModelServer, ids: Iterable[str]) -> None:
        self._cache[self._key(server)] = (self._clock(), set(ids))

    async def __call__(self, server: ModelServer) -> set[str]:
        cached = self.peek(server)
        if cached is not None:
            return cached
        key = self._key(server)
        loop = asyncio.get_running_loop()
        task = self._inflight.get(key)
        if task is None or task.done() or task.get_loop() is not loop:
            task = loop.create_task(self._load(server))
            self._inflight[key] = task
            task.add_done_callback(
                lambda t, k=key: self._inflight.pop(k, None) if self._inflight.get(k) is t else None)
        # shielded: one waiter giving up must not cancel the fetch the others are sharing
        return set(await asyncio.shield(task))

    async def _load(self, server: ModelServer) -> set[str]:
        fetch = self._fetch or fetch_models
        try:
            ids, _ = await asyncio.wait_for(fetch(server, self._timeout), timeout=self._timeout + 1)
            listing = set(ids)
        except Exception as exc:   # noqa: BLE001 — a down server lists nothing
            log.info("Model server %r (%s) could not be listed: %s", server.id, server.base_url, exc)
            listing = set()
        self.remember(server, listing)
        return listing


#: The process's listing cache, shared by build_llm and the context-window probes.
LISTER = CachedLister()


async def resolve(ref: str, servers: list[ModelServer], lister=None) -> tuple[ModelServer, str]:
    """Which server a reference runs on, and the model id to send it.

    Qualified → that server (an unknown id → the primary with the plain model, logged). Unqualified →
    the first server whose listing contains the id (primary first), else the primary."""
    lister = lister or LISTER
    primary = servers[0]
    sid, model = split_ref(ref)
    if sid is not None:
        for s in servers:
            if s.id == sid:
                return s, model
        log.warning("Model reference %r names no configured server; using the primary.", ref)
        return primary, model
    if len(servers) == 1:
        return primary, model

    async def listing(s):
        try:
            return await lister(s)
        except Exception:   # noqa: BLE001 — a lister is promised not to raise; hold it to that
            return set()
    # The primary first: it is where nearly every model lives, and asking the rest is only worth it
    # when it does not have this one. Then the rest at once, taken in order.
    if model in await listing(primary):
        return primary, model
    rest = servers[1:]
    for s, ids in zip(rest, await asyncio.gather(*(listing(s) for s in rest))):
        if model in ids:
            return s, model
    return primary, model


def resolve_now(ref: str, servers: list[ModelServer], lister: CachedLister | None = None
                ) -> tuple[ModelServer, str, bool]:
    """`resolve` without asking anyone, for synchronous callers (build_llm). The third value says
    whether the answer is certain; when it is not, the caller settles it with `resolve` before the
    first call."""
    lister = lister or LISTER
    primary = servers[0]
    sid, model = split_ref(ref)
    if sid is not None or len(servers) == 1:
        if sid is not None and not any(s.id == sid for s in servers):
            return primary, model, True
        return next((s for s in servers if s.id == sid), primary), model, True
    for s in servers:
        # A stale listing is still better than a guess; `resolve` refreshes it on the next ask.
        ids = lister.peek(s, stale_ok=True)
        if ids is None:
            return primary, model, False
        if model in ids:
            return s, model, True
    return primary, model, True


# ---- single-model mode ---------------------------------------------------------------------------

def main_server_id(settings: Mapping, servers: list[ModelServer] | None = None) -> str:
    servers = servers or servers_from_settings(settings)
    return resolve_now(str(settings.get("model") or ""), servers)[0].id


def on_other_server(ref: str, settings: Mapping) -> bool:
    """Is `ref` explicitly qualified with a configured server other than the main model's?"""
    sid, _ = split_ref(ref or "")
    if sid is None:
        return False
    servers = servers_from_settings(settings)
    if not any(s.id == sid for s in servers):
        return False
    return sid != main_server_id(settings, servers)


def honoured_role(ref: str, settings: Mapping) -> bool:
    """Does a role's own model apply? Always, unless single-model mode collapses it onto the main
    model — which it does not for a role explicitly placed on ANOTHER server (that is the point of
    having a second server)."""
    return bool(ref) and (not settings.get("single_model") or on_other_server(ref, settings))


async def main_server_id_async(settings: Mapping) -> str:
    """The main model's server, ASKED (which also warms the listing cache that `resolve_now` and so
    build_llm read). What a run decides single-model questions with at its start."""
    servers = servers_from_settings(settings)
    return (await resolve(str(settings.get("model") or ""), servers))[0].id


async def honoured_role_async(ref: str, settings: Mapping) -> bool:
    """`honoured_role`, deciding the main model's server by asking rather than by the cache."""
    if not ref:
        return False
    if not settings.get("single_model"):
        return True
    sid, _ = split_ref(ref)
    if sid is None or not any(s.id == sid for s in servers_from_settings(settings)):
        return False
    return sid != await main_server_id_async(settings)


def effective_ref(ref: str | None, settings: Mapping) -> str:
    """The reference a client is built for: `ref` (or the main model), collapsed onto the main
    model in single-model mode unless `ref` is qualified with another server."""
    main = str(settings.get("model") or "")
    ref = ref or main
    if settings.get("single_model") and not on_other_server(ref, settings):
        return main
    return ref


# ---- limiters ------------------------------------------------------------------------------------

#: The live settings a client with no server of its own reads the primary from. server.py points
#: this at LLM_SETTINGS; until then (a bare script, a unit test) the primary is a serial server.
_settings_source: Callable[[], Mapping] | None = None


def set_settings_source(source: Callable[[], Mapping]) -> None:
    global _settings_source
    _settings_source = source


def default_server() -> ModelServer:
    """The primary, for a client built by a path that never named a server."""
    if _settings_source is not None:
        try:
            return servers_from_settings(_settings_source())[0]
        except Exception:   # noqa: BLE001
            pass
    return ModelServer(PRIMARY_ID, "Primary", "", "", DEFAULT_PARALLEL)


#: (loop id, server id, base_url, model_partition) → (loop ref, size, semaphore). Keyed by event loop
#: because an asyncio primitive binds to the first loop that waits on it; production runs one loop,
#: a test suite runs one per test. `model_partition` is "" for shared server slots and `<model>` for
#: independent partial-cluster models on a multi-node Slipstream router.
_limiters: dict[tuple[int, str, str, str], tuple[object, int, asyncio.Semaphore]] = {}


def _live(server: ModelServer) -> ModelServer:
    """`server` as the LIVE settings have it now — never the snapshot a client was built with, or a
    client made before the person changed a setting would keep the old one. A server no longer (or
    never) configured is its snapshot."""
    if _settings_source is not None:
        try:
            for s in servers_from_settings(_settings_source()):
                if s.id == server.id and s.base_url == server.base_url:
                    return s
        except Exception:   # noqa: BLE001
            pass
    return server


def configured_parallel(server: ModelServer, model: str = "") -> int:
    """How many calls `server` takes, from the LIVE settings (`_live`). When `model` is given and
    has a per-model override on `server`, that override wins; otherwise the server's `parallel`."""
    live = _live(server)
    if model and live.model_parallel:
        want = plain(model).strip().lower()
        if want:
            for k, v in live.model_parallel.items():
                if plain(k).strip().lower() == want:
                    return clamp_parallel(v)
    return clamp_parallel(live.parallel)


def _parallel_for(server: ModelServer, model: str = "") -> int:
    """Call `configured_parallel`, staying compatible with 1-arg test doubles (`lambda server: N`)."""
    if not model:
        return configured_parallel(server)
    try:
        return configured_parallel(server, model)
    except TypeError:
        return configured_parallel(server)


def main_parallel(settings: Mapping) -> int:
    """How many calls the MAIN model's server takes at once, from `settings` (the live dict): its
    configured `parallel` (honouring any per-model override for the main model), never below one.
    Asks no one — the server is resolved from the listing cache (`resolve_now`), the primary when
    that cannot tell. Never raises: a settings hiccup gives one, the old serial behaviour."""
    try:
        servers = servers_from_settings(settings)
        server, model, _ = resolve_now(effective_ref(None, settings), servers)
        if model and server.model_parallel:
            want = plain(model).strip().lower()
            for k, v in server.model_parallel.items():
                if plain(k).strip().lower() == want:
                    return max(1, clamp_parallel(v))
        return max(1, clamp_parallel(server.parallel))
    except Exception:   # noqa: BLE001
        return 1


# ---- load: every run on a server ------------------------------------------------------------------

def _server_key(server) -> tuple[str, str] | None:
    if not isinstance(server, ModelServer):
        return None
    return server.id, server.base_url.rstrip("/")


def _models_conflict(server, model_a: str, model_b: str) -> bool:
    """Whether `model_a` and `model_b` compete for slots on `server`.

    Conservative: when either model is unnamed or equal, they conflict. When both are named,
    different, and `models_coexist(server, a, b)` confirms disjoint Slipstream nodes, they do NOT
    conflict (each node owns its own KV cache and slot budget).
    """
    a = plain(model_a).strip().lower() if model_a else ""
    b = plain(model_b).strip().lower() if model_b else ""
    if not a or not b or a == b:
        return True
    if isinstance(server, ModelServer):
        try:
            from glyph.router_control import models_coexist
            if models_coexist(server, a, b):
                return False
        except Exception:   # noqa: BLE001
            pass
    return True


@dataclass
class _RunLoad:
    server: tuple[str, str] | None                         # where its orchestrator's calls go
    model: str = ""                                        # orchestrator's plain model id (lower)
    branches: dict[tuple[tuple[str, str], str], int] = field(default_factory=dict)   # (server, model) → live branches


#: The run the current task belongs to (its `ServerLoad` token), or None outside any run. Set by
#: `register_run` in the run's own task; the branches it launches copy it with their context.
_current_run: contextvars.ContextVar[int | None] = contextvars.ContextVar("glyph_current_run",
                                                                         default=None)


class ServerLoad:
    """Process-wide: which runs are alive, on which server (and model) their orchestrator talks,
    and how many branches each has running on each `(server, model)` — so a run can tell how many
    of a server/model's slots OTHER runs hold (`spare_slots`). On a multi-node Slipstream router,
    coexisting models on disjoint nodes do not count against each other. Never raises — a
    bookkeeping hiccup must not stop a run."""

    def __init__(self) -> None:
        self._runs: dict[int, _RunLoad] = {}
        self._next = 0

    def register_run(self, server=None, *, model: str = "") -> int:
        """Count a run (+1 for its orchestrator on `server`) while it is alive, and make it the
        current task's run. `server` may be given later (`place`), once the run knows its model.
        Always pair with `release(token)` in a `finally`."""
        self._next += 1
        token = self._next
        self._runs[token] = _RunLoad(_server_key(server), plain(model).strip().lower() if model else "")
        _current_run.set(token)
        return token

    def place(self, server, token: int | None = None, *, model: str = "") -> None:
        """Say which server (and optionally model) the current run's orchestrator talks to."""
        run = self._runs.get(token if token is not None else _current_run.get())
        if run is not None:
            run.server = _server_key(server)
            run.model = plain(model).strip().lower() if model else ""

    def release(self, token: int) -> None:
        """Stop counting the run. Idempotent."""
        self._runs.pop(token, None)
        if _current_run.get() == token:
            _current_run.set(None)

    @contextlib.contextmanager
    def branch(self, server, *, model: str = ""):
        """While the block runs, one branch of the current run holds a sequence on `(server, model)`."""
        run = self._runs.get(_current_run.get())
        key = _server_key(server)
        if run is None or key is None:
            yield
            return
        bkey = (key, plain(model).strip().lower() if model else "")
        run.branches[bkey] = run.branches.get(bkey, 0) + 1
        try:
            yield
        finally:
            left = run.branches.get(bkey, 0) - 1
            if left > 0:
                run.branches[bkey] = left
            else:
                run.branches.pop(bkey, None)

    def own(self, server, *, model: str = "") -> int:
        """Sequences the CURRENT run's orchestrator holds on `server` that conflict with `model`:
        1 when it talks there on a conflicting model, else 0. When the orchestrator and `model`
        coexist on disjoint Slipstream nodes, returns 0."""
        key = _server_key(server)
        run = self._runs.get(_current_run.get())
        if key is None or run is None or run.server != key:
            return 0
        return 1 if _models_conflict(server, run.model, model) else 0

    def others(self, server, *, model: str = "") -> int:
        """Sequences OTHER runs hold on `server` that conflict with `model`: each one's
        orchestrator and its live branches."""
        key = _server_key(server)
        mine = _current_run.get()
        if key is None:
            return 0
        total = 0
        for token, run in list(self._runs.items()):
            if token == mine:
                continue
            if run.server == key and _models_conflict(server, run.model, model):
                total += 1
            for (bserver, bmodel), cnt in list(run.branches.items()):
                if bserver == key and _models_conflict(server, bmodel, model):
                    total += cnt
        return total

    def my_branches(self, server, *, model: str = "") -> int:
        """Branches the CURRENT run has live on `server` that conflict with `model`."""
        key = _server_key(server)
        run = self._runs.get(_current_run.get())
        if key is None or run is None:
            return 0
        return sum(
            cnt for (bserver, bmodel), cnt in list(run.branches.items())
            if bserver == key and _models_conflict(server, bmodel, model)
        )


SERVER_LOAD = ServerLoad()


def concurrent_budget(server, requested_n: int, window: int, *, model: str = "") -> tuple[int, int]:
    """`(width, window)` for `requested_n` runs launched at once on `server`: the width is
    `requested_n`, never above the server/model's live `parallel`, and each run keeps its window —
    the server owns its KV cache and decides how to fit the sequences it runs. A `server` that is
    not a ModelServer (a test double, an embedded client) → `(1, window)`. Never raises."""
    if not isinstance(server, ModelServer):
        return 1, window
    try:
        return max(1, min(int(requested_n or 1), _parallel_for(server, model))), window
    except Exception:   # noqa: BLE001
        return 1, window


def background_width(orchestrator_server, subagent_server=None, *,
                     orchestrator_model: str = "", subagent_model: str = "") -> int:
    """How many background sub-agents one run may have running at once: the live `parallel` of the
    server/model they call (`subagent_server`; None → the orchestrator's own), less one for the
    run's orchestrator when it talks to that same server AND shares the same model/node pool. A
    background sub-agent does not stop it: it keeps calling the server while they run. Four
    sub-agents beside it on four slots were five conversations, and a server that keeps each
    conversation's prompt cache in a slot (vengine) evicted one for another — every 70k-token prompt
    prefilled from scratch (11/10, ~44 s each). When the orchestrator and sub-agents use two
    different co-schedulable models on a multi-node Slipstream router, they run on separate nodes
    and do not share a KV cache, so sub-agents get the full `parallel` slots for their model.
    A server that is not a ModelServer (a test double, an embedded client) → 1. Never raises."""
    server = orchestrator_server if subagent_server is None else subagent_server
    if not isinstance(server, ModelServer):
        return 1
    target_model = subagent_model or orchestrator_model
    try:
        parallel = _parallel_for(server, target_model)
    except Exception:   # noqa: BLE001
        return 1
    if _server_key(server) == _server_key(orchestrator_server):
        if orchestrator_model and subagent_model:
            try:
                from glyph.router_control import models_coexist
                if models_coexist(server, orchestrator_model, subagent_model):
                    return max(1, parallel)
            except Exception:   # noqa: BLE001
                pass
        # One slot (parallel = 1) stays one: a sub-agent and the orchestrator take turns on it,
        # as every call on that server always has (`limiter_for`) — there is nothing to leave.
        return max(1, parallel - 1)
    return max(1, parallel)


def _load_call(fn, server, model: str):
    if not model:
        return fn(server)
    try:
        return fn(server, model=model)
    except TypeError:
        return fn(server)


def spare_slots(server, *, model: str = "") -> int:
    """How many sub-agents `server` (for `model`, when given) could still run now: its live
    `parallel` minus what every OTHER run holds on conflicting models (`SERVER_LOAD.others`) and
    minus this run's own orchestrator when it conflicts there (`SERVER_LOAD.own`). On a multi-node
    Slipstream router where `model` coexists with the orchestrator on a disjoint node, the
    orchestrator does not consume one of `model`'s slots. 0 for a server that is not a ModelServer.
    Never raises."""
    if not isinstance(server, ModelServer):
        return 0
    try:
        return max(0, _parallel_for(server, model)
                   - _load_call(SERVER_LOAD.others, server, model)
                   - _load_call(SERVER_LOAD.own, server, model))
    except Exception:   # noqa: BLE001
        return 0


def reply_slots(server, *, model: str = "") -> int:
    """How many calls `server` could take now for a reply from THIS run's orchestrator (`model`),
    beside its own running work: its live `parallel` minus every other run's conflicting sequences
    there and this run's own conflicting branches. When workers run a coexisting model on a disjoint
    Slipstream node, they do not block orchestrator replies. 0 for a non-ModelServer. Never raises."""
    if not isinstance(server, ModelServer):
        return 0
    try:
        return max(0, _parallel_for(server, model)
                   - _load_call(SERVER_LOAD.others, server, model)
                   - _load_call(SERVER_LOAD.my_branches, server, model))
    except Exception:   # noqa: BLE001
        return 0


def main_spare_slots(settings: Mapping) -> int:
    """`spare_slots` of the sub-agent (or main) server, resolved as `main_parallel` resolves it —
    what a run would find now, for a caller outside any run (the plugin listing). Asks no one
    (`resolve_now` reads the listing cache). Never raises."""
    try:
        servers = servers_from_settings(settings)
        exec_raw = str(settings.get("execution_model") or "")
        ref = exec_raw if honoured_role(exec_raw, settings) else effective_ref(None, settings)
        server, model, _ = resolve_now(ref, servers)
        return spare_slots(server, model=model)
    except Exception:   # noqa: BLE001
        return 0


def client_parallel(client) -> int:
    """How many runs a model client's server takes at once: its live `parallel` slots (honouring
    any per-model override for `client.model`). A client that carries no known server (a test
    double, an embedded use) → 1, i.e. one at a time. Never raises."""
    server = getattr(client, "server", None)
    if isinstance(server, ModelServer):
        try:
            model = getattr(client, "model", "") or ""
            return max(1, _parallel_for(server, model))
        except Exception:   # noqa: BLE001
            return 1
    return 1


def limiter_for(server: ModelServer, model: str = "") -> asyncio.Semaphore:
    """The semaphore every model call to `server` waits on — one per (id, base_url), with the
    configured `parallel` slots (honouring per-model overrides). On a multi-node Slipstream router,
    a partial-cluster (e.g. 1-node) model gets its own per-model semaphore so two models running on
    different nodes stream in true parallel with their own slot budgets without blocking or starving
    each other. When the configured size changes, new calls get a new semaphore of the new size;
    calls already holding or waiting on the old one finish on it, uninterrupted."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    partition = ""
    if model:
        try:
            from glyph.router_control import is_independent_model
            if is_independent_model(server, model):
                partition = plain(model).strip().lower()
        except Exception:   # noqa: BLE001
            pass
    key = (id(loop) if loop is not None else 0, server.id, server.base_url, partition)
    size = _parallel_for(server, model)
    hit = _limiters.get(key)
    if hit is not None:
        ref, n, sem = hit
        same_loop = (ref is None and loop is None) or (ref is not None and ref() is loop)
        if same_loop and n == size:
            return sem
    sem = asyncio.Semaphore(size)
    _limiters[key] = (weakref.ref(loop) if loop is not None else None, size, sem)
    return sem


# ---- the chat-model listing (the per-session picker) ---------------------------------------------

#: How long a server's chat listing is trusted. Shorter than LISTING_TTL: the router's `status`
#: (ready / loading / stopped) is what the picker shows, and it changes as models load.
CHAT_LISTING_TTL = 30.0
#: A server that did not answer is asked again sooner: it may be starting, and a run that falls
#: back for 30 s after it came up would read as the choice being ignored.
CHAT_LISTING_DOWN_TTL = 5.0


@dataclass
class ChatModel:
    id: str
    ref: str                      # "<server id>::<model id>": what a session stores
    status: str | None            # the router's ready/loading/stopped; None where not reported
    context: int | None           # max_model_len
    concurrent_with_video: bool | None
    nodes: list[str] = field(default_factory=list)
    placements: list[dict] = field(default_factory=list)
    mem_gb: float | None = None
    reasoning_efforts: list[str] = field(default_factory=list)
    vision: bool | None = None


@dataclass
class ServerModels:
    id: str
    name: str
    reachable: bool
    models: list[ChatModel] = field(default_factory=list)
    router_nodes: dict[str, dict] | None = None


_chat_cache: dict[tuple[str, str], tuple[float, ServerModels]] = {}


def reset_chat_listing() -> None:
    _chat_cache.clear()
    _efforts_cache.clear()
    _vision_cache.clear()


def _chat_models(server: ModelServer, data) -> list[ChatModel]:
    out: list[ChatModel] = []
    for e in (data.get("data") if isinstance(data, dict) else None) or []:
        if not isinstance(e, dict) or not e.get("id"):
            continue
        # A plain OpenAI list has no `kind`; the router marks video and image models.
        if e.get("kind", "llm") != "llm":
            continue
        n, status, flag = e.get("max_model_len"), e.get("status"), e.get("concurrent_with_video")
        effs = _parse_reasoning_efforts(e.get("reasoning_efforts"))
        vis = _parse_vision(e)
        remember_reasoning_efforts(server.base_url, str(e["id"]), effs)
        remember_vision(server.base_url, str(e["id"]), vis)
        out.append(ChatModel(
            id=str(e["id"]), ref=f"{server.id}{SEPARATOR}{e['id']}",
            status=status if isinstance(status, str) else None,
            context=int(n) if isinstance(n, (int, float)) and not isinstance(n, bool) and n else None,
            concurrent_with_video=flag if isinstance(flag, bool) else None,
            reasoning_efforts=effs,
            vision=vis))
    return out


def _apply_router_status(server: ModelServer, sm: ServerModels, rstatus) -> ServerModels:
    if rstatus is None or not rstatus.supported or not rstatus.reachable:
        return sm
    by_id = {m.id.lower(): m for m in rstatus.models}
    merged: list[ChatModel] = []
    for m in sm.models:
        rm = by_id.get(m.id.lower())
        if rm is None:
            merged.append(m)
            continue
        merged.append(ChatModel(
            id=m.id,
            ref=m.ref,
            status=rm.state if rm.state and rm.state != "unknown" else m.status,
            context=m.context,
            concurrent_with_video=m.concurrent_with_video,
            nodes=list(rm.nodes),
            placements=[{"nodes": list(p.nodes), "mem_gb": p.mem_gb} for p in rm.placements],
            mem_gb=rm.mem_gb,
            reasoning_efforts=list(m.reasoning_efforts),
            vision=m.vision,
        ))
    nodes_dict = {k: asdict(v) for k, v in rstatus.nodes.items()}
    return ServerModels(sm.id, sm.name, sm.reachable, merged, router_nodes=nodes_dict)


async def _read_chat_server(server: ModelServer, timeout: float, transport) -> ServerModels:
    import httpx
    from glyph import router_control

    # The key goes to this server only, as in fetch_models.
    headers = {"Authorization": f"Bearer {server.api_key}"} if server.api_key else {}
    try:
        # asyncio.timeout, not wait_for: the bound must cancel the read itself, not outlive it.
        async with asyncio.timeout(timeout):
            async with httpx.AsyncClient(timeout=timeout, transport=transport) as client:
                resp = await client.get(server.base_url.rstrip("/") + "/models", headers=headers)
                resp.raise_for_status()
                data = resp.json()
        sm = ServerModels(server.id, server.name, True, _chat_models(server, data))
        # Warm /router/status on real HTTP servers (cached 10 s for Slipstream, 5 min for others).
        # Mock transports passed by unit tests stay single-request and still merge any cached status.
        rstatus = (await router_control.fetch_router_status(server, timeout=min(timeout, 3.0))
                   if transport is None else router_control.peek_router_status(server))
        return _apply_router_status(server, sm, rstatus)
    except Exception as exc:   # noqa: BLE001 — an unreachable server is a row, not an error
        log.info("Chat models of %r (%s) could not be listed: %s", server.id, server.base_url, exc)
        return ServerModels(server.id, server.name, False, [])


def window_in(listing: Iterable[ServerModels] | None, model: str) -> int:
    """The context window a chat listing names for the plain `model` id (`max_model_len`), or 0."""
    return next((int(m.context) for s in (listing or []) for m in s.models
                 if m.id == model and m.context), 0)


def listed_window(ref: str, servers: list[ModelServer]) -> int:
    """`window_in` the CACHED chat listing of `ref`'s server(s), or 0 when no cached listing names
    it. Asks no one: the run start reads the listing, and this is what a synchronous client build
    can know (agent/run_models.large_tier)."""
    sid, model = split_ref(ref or "")
    ids = {s.id for s in servers if sid is None or s.id == sid}
    return window_in([listed for (server_id, _), (_, listed) in list(_chat_cache.items())
                      if server_id in ids], model)


async def list_chat_models(servers: list[ModelServer], *, timeout: float = 3.0,
                           now: Callable[[], float] = time.monotonic,
                           transport=None) -> list[ServerModels]:
    """Every chat model on every server, in server order. One read per server, cached
    CHAT_LISTING_TTL, each bounded by `timeout`; never raises and never hangs. Deliberately not
    shared with the video plugin's discovery, whose cache outlives failures on purpose."""
    t = now()

    def fresh(entry) -> bool:
        return t - entry[0] < (CHAT_LISTING_TTL if entry[1].reachable else CHAT_LISTING_DOWN_TTL)

    async def one(s: ModelServer) -> ServerModels:
        key = (s.id, s.base_url)
        hit = _chat_cache.get(key)
        if hit and fresh(hit) and hit[1].name == s.name:
            return hit[1]
        got = await _read_chat_server(s, timeout, transport)
        _chat_cache[key] = (t, got)
        return got

    # By age, not by who was asked: a run checks only its chosen server, and must not evict the
    # picker's rows for the others.
    for k in [k for k, v in _chat_cache.items() if not fresh(v)]:
        del _chat_cache[k]
    return list(await asyncio.gather(*(one(s) for s in servers)))
