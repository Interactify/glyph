"""Generic Slipstream router control and placement awareness (no hardcoded node names).

Slipstream routers expose:
- ``GET /router/status``: ``nodes`` (node name → ``held_gb``, ``capacity_gb``, ``mem_available_gb``)
  and ``models[]`` (``id``, ``state``, ``nodes``, ``mem_gb``, ``placements: [{"nodes": [...], "mem_gb": ...}]``).
- ``POST /router/load/<model>`` with ``{"node": "<node>"}`` or ``{"nodes": ["n1", "n2"]}`` to load
  or move a model to a specific placement (returns 400 when invalid).
- ``POST /router/unload/<model>`` to unload a model.
- Optional ``X-Slipstream-Node`` header on ``/v1/chat/completions`` for cold-start placement.

Any non-Slipstream server (Ollama, LM Studio, plain vLLM) answers 404/405 or without the schema;
that is cached as ``supported=False`` so Glyph adds no overhead and shows no router UI for it.
"""
from __future__ import annotations

import asyncio
import logging
import time
import urllib.parse
from dataclasses import asdict, dataclass, field
from typing import Any, Callable

from glyph.agent.server_account import _root

log = logging.getLogger(__name__)

ROUTER_STATUS_TTL = 10.0
ROUTER_UNSUPPORTED_TTL = 300.0
ROUTER_ERROR_TTL = 5.0
ROUTER_TIMEOUT_S = 5.0


@dataclass(frozen=True)
class RouterNode:
    name: str
    held_gb: float
    capacity_gb: float
    mem_available_gb: float | None = None


@dataclass(frozen=True)
class RouterPlacement:
    nodes: list[str]
    mem_gb: float | None = None


@dataclass(frozen=True)
class RouterModel:
    id: str
    state: str
    nodes: list[str] = field(default_factory=list)
    mem_gb: float | None = None
    placements: list[RouterPlacement] = field(default_factory=list)
    active: int | None = None
    error: str | None = None


@dataclass(frozen=True)
class RouterStatus:
    supported: bool
    reachable: bool
    nodes: dict[str, RouterNode] = field(default_factory=dict)
    models: list[RouterModel] = field(default_factory=list)
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "supported": self.supported,
            "reachable": self.reachable,
            "nodes": {k: asdict(v) for k, v in self.nodes.items()},
            "models": [
                {
                    "id": m.id,
                    "state": m.state,
                    "nodes": list(m.nodes),
                    "mem_gb": m.mem_gb,
                    "placements": [{"nodes": list(p.nodes), "mem_gb": p.mem_gb} for p in m.placements],
                    "active": m.active,
                    "error": m.error,
                }
                for m in self.models
            ],
            **({"error": self.error} if self.error else {}),
        }


def _float_or_none(v: Any) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _str_list(v: Any) -> list[str]:
    if not isinstance(v, list):
        return []
    return [str(x) for x in v if isinstance(x, str) and x]


def parse_router_status(data: Any) -> RouterStatus:
    """Parse a ``GET /router/status`` JSON body into a ``RouterStatus``."""
    if not isinstance(data, dict) or not isinstance(data.get("models"), list):
        return RouterStatus(supported=False, reachable=True)
    raw_nodes = data.get("nodes")
    if raw_nodes is not None and not isinstance(raw_nodes, dict):
        return RouterStatus(supported=False, reachable=True)

    nodes: dict[str, RouterNode] = {}
    for name, info in (raw_nodes or {}).items():
        if not isinstance(name, str) or not isinstance(info, dict):
            continue
        cap = _float_or_none(info.get("capacity_gb"))
        held = _float_or_none(info.get("held_gb"))
        avail = _float_or_none(info.get("mem_available_gb"))
        nodes[name] = RouterNode(
            name=name,
            held_gb=held if held is not None else 0.0,
            capacity_gb=cap if cap is not None else 0.0,
            mem_available_gb=avail,
        )

    models: list[RouterModel] = []
    for row in data["models"]:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row["id"]:
            continue
        row_nodes = _str_list(row.get("nodes"))
        row_mem = _float_or_none(row.get("mem_gb"))
        raw_placements = row.get("placements")
        placements: list[RouterPlacement] = []
        if isinstance(raw_placements, list):
            for p in raw_placements:
                if not isinstance(p, dict):
                    continue
                p_nodes = _str_list(p.get("nodes"))
                if not p_nodes:
                    continue
                p_mem = _float_or_none(p.get("mem_gb"))
                placements.append(RouterPlacement(nodes=p_nodes, mem_gb=p_mem if p_mem is not None else row_mem))
        elif row_nodes:
            placements.append(RouterPlacement(nodes=row_nodes, mem_gb=row_mem))
        active = row.get("active") if isinstance(row.get("active"), int) and not isinstance(row.get("active"), bool) else None
        err = row.get("error") if isinstance(row.get("error"), str) and row.get("error") else None
        models.append(RouterModel(
            id=row["id"],
            state=str(row.get("state") or "unknown"),
            nodes=row_nodes,
            mem_gb=row_mem,
            placements=placements,
            active=active,
            error=err,
        ))
    return RouterStatus(supported=True, reachable=True, nodes=nodes, models=models)


def find_model(status: RouterStatus | None, model_id: str) -> RouterModel | None:
    if status is None or not status.supported or not model_id:
        return None
    want = model_id.lower()
    return next((m for m in status.models if m.id.lower() == want), None)


def _effective_placements(model: RouterModel) -> list[list[str]]:
    if model.placements:
        return [p.nodes for p in model.placements if p.nodes]
    if model.nodes:
        return [list(model.nodes)]
    return []


def can_coexist(status: RouterStatus | None, model_a: str, model_b: str) -> bool | None:
    """Whether ``model_a`` and ``model_b`` can run concurrently on disjoint nodes of ``status``.

    Returns ``None`` when ``status`` is not a reachable Slipstream router or either model is not
    listed; ``False`` when they are the same model or share no disjoint placement pair; ``True``
    when they are currently on disjoint nodes or have at least one disjoint placement pair.
    """
    if status is None or not status.supported or not status.reachable:
        return None
    if not model_a or not model_b:
        return None
    if model_a.lower() == model_b.lower():
        return False
    ma = find_model(status, model_a)
    mb = find_model(status, model_b)
    if ma is None or mb is None:
        return None
    # Currently loaded on disjoint non-empty node sets → definitely coexisting.
    if ma.state in ("ready", "loading") and mb.state in ("ready", "loading") and ma.nodes and mb.nodes:
        if set(ma.nodes).isdisjoint(set(mb.nodes)):
            return True
    pa = _effective_placements(ma)
    pb = _effective_placements(mb)
    if not pa or not pb:
        return False
    return any(set(a).isdisjoint(set(b)) for a in pa for b in pb)


def is_partial_cluster_model(status: RouterStatus | None, model_id: str) -> bool:
    """Whether ``model_id`` can be placed on a strict subset of the router's nodes (e.g. a 1-node
    model on a 2-node cluster), so it can run in parallel alongside another model on another node."""
    if status is None or not status.supported or not status.reachable:
        return False
    n_nodes = len(status.nodes)
    if n_nodes < 2:
        return False
    m = find_model(status, model_id)
    if m is None:
        return False
    if m.state in ("ready", "loading") and m.nodes and len(set(m.nodes)) < n_nodes:
        return True
    return any(0 < len(set(p)) < n_nodes for p in _effective_placements(m))


# ---- cache & node hints --------------------------------------------------------------------------

# (server_id, base_url) -> (timestamp, RouterStatus)
_status_cache: dict[tuple[str, str], tuple[float, RouterStatus]] = {}

# (server_id, model_id_lower) -> preferred node name for X-Slipstream-Node cold-start
_node_hints: dict[tuple[str, str], str] = {}

# (server_id, model_id_lower) -> in-flight background pre-warm task (deduped)
_prewarm_tasks: dict[tuple[str, str], asyncio.Task] = {}


def _cache_key(server) -> tuple[str, str]:
    sid = getattr(server, "id", "") or ""
    url = (getattr(server, "base_url", "") or "").rstrip("/")
    return (sid, url)


def reset_router_status() -> None:
    _status_cache.clear()


def invalidate_router_status(server_id: str | None = None) -> None:
    if server_id is None:
        _status_cache.clear()
        return
    for k in [k for k in _status_cache if k[0] == server_id]:
        _status_cache.pop(k, None)


def remember_router_status(server, status: RouterStatus, *, now: Callable[[], float] = time.monotonic) -> None:
    _status_cache[_cache_key(server)] = (now(), status)


def peek_router_status(server) -> RouterStatus | None:
    """Return the last cached RouterStatus for ``server`` (never performs I/O)."""
    if server is None:
        return None
    hit = _status_cache.get(_cache_key(server))
    return hit[1] if hit is not None else None


def is_independent_model(server, model_id: str) -> bool:
    """Sync check for ``model_servers.limiter_for``: True when ``server`` is a known multi-node
    Slipstream router and ``model_id`` fits on a subset of its nodes."""
    return is_partial_cluster_model(peek_router_status(server), model_id)


def models_coexist(server, model_a: str, model_b: str) -> bool:
    """Sync check for ``model_servers.background_width``: True when ``model_a`` and ``model_b``
    are known to be able to coexist on disjoint nodes of ``server``."""
    return can_coexist(peek_router_status(server), model_a, model_b) is True


def set_node_hint(server_id: str, model_id: str, node: str) -> None:
    key = (server_id or "", (model_id or "").lower())
    n = (node or "").strip()
    if n:
        _node_hints[key] = n
    else:
        _node_hints.pop(key, None)


def get_node_hint(server_id: str, model_id: str) -> str:
    return _node_hints.get((server_id or "", (model_id or "").lower()), "")


def reset_node_hints() -> None:
    _node_hints.clear()


def export_node_hints() -> dict[str, str]:
    """Serialize live node hints as ``{"<server_id>::<model_lower>": "<node>"}`` for DB persistence."""
    return {f"{sid}::{mid}": node for (sid, mid), node in sorted(_node_hints.items()) if node}


def load_node_hints(raw: Any) -> None:
    """Restore persisted node hints from a JSON dict produced by ``export_node_hints``."""
    _node_hints.clear()
    if not isinstance(raw, dict):
        return
    for k, v in raw.items():
        if not isinstance(k, str) or not isinstance(v, str):
            continue
        sid, sep, mid = k.partition("::")
        node = v.strip()
        if sep and mid.strip() and node:
            _node_hints[(sid.strip(), mid.strip().lower())] = node


def maybe_prewarm_model(server, model_id: str, *, avoid_model: str = "",
                        transport=None) -> bool:
    """Kick off a non-blocking background load for a stopped coexisting model on a disjoint node.

    Only runs when:
    1. ``server`` has a cached reachable Slipstream ``RouterStatus``.
    2. ``model_id`` is currently ``stopped`` (never touches already-ready or loading models).
    3. ``avoid_model`` (if given) can coexist with ``model_id`` on disjoint nodes.
    4. A disjoint 1-node placement exists with sufficient unheld memory (never evicts another model).

    Returns ``True`` if a background pre-warm task was scheduled, ``False`` otherwise. Never raises.
    """
    if server is None or not model_id:
        return False
    status = peek_router_status(server)
    if status is None or not status.supported or not status.reachable:
        return False
    target = find_model(status, model_id)
    if target is None or target.state != "stopped":
        return False
    if avoid_model and avoid_model.lower() != model_id.lower():
        if can_coexist(status, avoid_model, model_id) is not True:
            return False
    node = suggested_cold_start_node(server, model_id, avoid_model=avoid_model)
    if not node:
        return False
    # Never trigger a cold-load that would evict something already sitting on `node`.
    rnode = status.nodes.get(node)
    placement = next((p for p in target.placements if len(p.nodes) == 1 and p.nodes[0] == node), None)
    need_gb = placement.mem_gb if (placement and placement.mem_gb is not None) else target.mem_gb
    if rnode is not None and need_gb is not None and rnode.capacity_gb > 0:
        unheld = max(0.0, rnode.capacity_gb - rnode.held_gb)
        if unheld + 1.0 < need_gb:
            return False
    sid = getattr(server, "id", "") or ""
    key = (sid, model_id.lower())
    existing = _prewarm_tasks.get(key)
    if existing is not None and not existing.done():
        return False
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return False

    async def _warm() -> None:
        try:
            ok, info, _ = await load_router_model(server, model_id, [node], transport=transport)
            if ok:
                log.info("Pre-warmed %s on %s/%s", model_id, sid or "primary", node)
            else:
                log.debug("Pre-warm %s on %s/%s skipped/failed: %s", model_id, sid or "primary", node, info)
        except Exception as exc:  # noqa: BLE001
            log.debug("Pre-warm %s on %s/%s failed: %s", model_id, sid or "primary", node, exc)

    task = loop.create_task(_warm())
    _prewarm_tasks[key] = task
    task.add_done_callback(lambda t, k=key: _prewarm_tasks.pop(k, None) if _prewarm_tasks.get(k) is t else None)
    return True


def suggested_cold_start_node(server, model_id: str, *, avoid_model: str = "") -> str:
    """Choose an ``X-Slipstream-Node`` header value for ``model_id`` on ``server``, or ``""``.

    1. An explicit user node hint for ``(server.id, model_id)`` wins.
    2. Otherwise, when ``avoid_model`` is currently loaded on some node(s) and ``model_id`` is not
       loaded yet, pick a valid 1-node placement disjoint from ``avoid_model``'s active nodes
       (preferring the node with the most available memory).
    """
    if server is None or not model_id:
        return ""
    sid = getattr(server, "id", "") or ""
    explicit = get_node_hint(sid, model_id)
    if explicit:
        return explicit
    status = peek_router_status(server)
    if status is None or not status.supported or not status.reachable:
        return ""
    target = find_model(status, model_id)
    if target is None or target.state in ("ready", "loading"):
        return ""
    avoid_nodes: set[str] = set()
    if avoid_model and avoid_model.lower() != model_id.lower():
        other = find_model(status, avoid_model)
        if other is not None and other.state in ("ready", "loading") and other.nodes:
            avoid_nodes = set(other.nodes)
    if not avoid_nodes:
        return ""
    candidates: list[str] = []
    for p in target.placements:
        if len(p.nodes) == 1 and p.nodes[0] not in avoid_nodes:
            candidates.append(p.nodes[0])
    if not candidates:
        return ""

    def _free_gb(node_name: str) -> float:
        n = status.nodes.get(node_name)
        if n is None:
            return 0.0
        if n.mem_available_gb is not None:
            return n.mem_available_gb
        return max(0.0, n.capacity_gb - n.held_gb)

    candidates.sort(key=_free_gb, reverse=True)
    return candidates[0]


# ---- HTTP calls ----------------------------------------------------------------------------------

def _auth_headers(server) -> dict[str, str]:
    key = getattr(server, "api_key", "") or ""
    return {"Authorization": f"Bearer {key}"} if key else {}


async def fetch_router_status(server, *, force: bool = False, timeout: float = ROUTER_TIMEOUT_S,
                              now: Callable[[], float] = time.monotonic,
                              transport=None) -> RouterStatus:
    """Read ``GET <root>/router/status`` for ``server``, cached by TTL. Never raises."""
    import httpx

    key = _cache_key(server)
    t = now()
    if not force:
        hit = _status_cache.get(key)
        if hit is not None:
            ts, cached = hit
            ttl = (ROUTER_STATUS_TTL if cached.supported
                   else (ROUTER_UNSUPPORTED_TTL if cached.reachable else ROUTER_ERROR_TTL))
            if t - ts < ttl:
                return cached

    base_url = getattr(server, "base_url", "") or ""
    if not base_url:
        st = RouterStatus(supported=False, reachable=False, error="no base_url")
        _status_cache[key] = (t, st)
        return st

    url = _root(base_url) + "/router/status"
    try:
        async with asyncio.timeout(timeout):
            async with httpx.AsyncClient(timeout=timeout, transport=transport) as client:
                resp = await client.get(url, headers=_auth_headers(server))
        if resp.status_code == 200:
            try:
                st = parse_router_status(resp.json())
            except Exception:  # noqa: BLE001
                st = RouterStatus(supported=False, reachable=True)
        elif resp.status_code in (404, 405, 501):
            st = RouterStatus(supported=False, reachable=True)
        else:
            st = RouterStatus(supported=False, reachable=False, error=f"HTTP {resp.status_code}")
    except TimeoutError:
        st = RouterStatus(supported=False, reachable=False, error="timed out")
    except Exception as exc:  # noqa: BLE001
        log.debug("Router status check failed for %s: %s", url, exc)
        st = RouterStatus(supported=False, reachable=False, error=str(exc))

    _status_cache[key] = (now(), st)
    return st


def _error_from_response(resp) -> str:
    try:
        body = resp.json()
        if isinstance(body, dict):
            err = body.get("error") or body.get("detail") or body.get("message")
            if isinstance(err, dict):
                err = err.get("message") or str(err)
            if err:
                return str(err)
    except Exception:  # noqa: BLE001
        pass
    text = (getattr(resp, "text", "") or "").strip()
    return text or f"HTTP {resp.status_code}"


async def load_router_model(server, model_id: str, nodes: list[str] | None = None, *,
                            timeout: float = 120.0, transport=None) -> tuple[bool, Any, int]:
    """Call ``POST <root>/router/load/<model>`` with an optional node/nodes placement.

    Returns ``(ok, payload_or_error, http_status)``.
    """
    import httpx
    from glyph import model_servers

    clean_nodes = [str(n).strip() for n in (nodes or []) if str(n).strip()]
    url = _root(server.base_url) + "/router/load/" + urllib.parse.quote(model_id, safe="")
    payload: dict[str, Any] = {}
    if len(clean_nodes) == 1:
        payload = {"node": clean_nodes[0]}
    elif len(clean_nodes) > 1:
        payload = {"nodes": clean_nodes}

    try:
        async with asyncio.timeout(timeout):
            async with httpx.AsyncClient(timeout=timeout, transport=transport) as client:
                resp = await client.post(url, headers=_auth_headers(server), json=payload)
    except TimeoutError:
        return False, "router load timed out", 504
    except Exception as exc:  # noqa: BLE001
        return False, str(exc), 502

    invalidate_router_status(getattr(server, "id", None))
    model_servers.reset_chat_listing()

    if 200 <= resp.status_code < 300:
        if len(clean_nodes) == 1:
            set_node_hint(getattr(server, "id", ""), model_id, clean_nodes[0])
        elif len(clean_nodes) > 1:
            set_node_hint(getattr(server, "id", ""), model_id, "")
        try:
            data = resp.json()
        except Exception:  # noqa: BLE001
            data = {"ok": True}
        return True, data, resp.status_code

    return False, _error_from_response(resp), resp.status_code


async def unload_router_model(server, model_id: str, *,
                              timeout: float = 30.0, transport=None) -> tuple[bool, Any, int]:
    """Call ``POST <root>/router/unload/<model>``. Returns ``(ok, payload_or_error, http_status)``."""
    import httpx
    from glyph import model_servers

    url = _root(server.base_url) + "/router/unload/" + urllib.parse.quote(model_id, safe="")
    try:
        async with asyncio.timeout(timeout):
            async with httpx.AsyncClient(timeout=timeout, transport=transport) as client:
                resp = await client.post(url, headers=_auth_headers(server))
    except TimeoutError:
        return False, "router unload timed out", 504
    except Exception as exc:  # noqa: BLE001
        return False, str(exc), 502

    invalidate_router_status(getattr(server, "id", None))
    model_servers.reset_chat_listing()

    if 200 <= resp.status_code < 300:
        try:
            data = resp.json()
        except Exception:  # noqa: BLE001
            data = {"ok": True}
        return True, data, resp.status_code

    return False, _error_from_response(resp), resp.status_code
