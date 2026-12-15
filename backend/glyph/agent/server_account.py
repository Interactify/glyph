"""What the model server says about a model that has not started answering.

A stream that brings nothing has two possible causes. The model may still be reading the prompt.
Or the server may never have started the model at all. Glyph cannot tell these apart from the
stream: a router that is waiting to start a model sends only SSE comments, and the SDK drops them.
In session 98947f0d (2026-11-14) the router had DeepSeek-V4.1-Flash "stopped", because node-b's
capacity was 28 GB and the model needs 120 GB there. It said so on /router/status the whole time.
The run still ended with "did not start answering", twice, and the person looked at compaction.

Only slipstream's router has /router/status. Any other server answers without the route, and then
this says nothing. Nothing here decides anything: it only adds words to an error that is already
being raised.
"""
from __future__ import annotations

import asyncio
import logging

log = logging.getLogger(__name__)

#: Long enough for a router on the LAN, short enough that the error is never held up by it.
TIMEOUT_S = 5.0


def _root(base_url: str) -> str:
    """The server's root: the OpenAI base URL without its `/v1`."""
    url = (base_url or "").rstrip("/")
    return url[:-3] if url.endswith("/v1") else url


def _gb(v) -> str:
    return f"{float(v):g} GB"


def _placement_shortfalls(node_names: list, mem: float, nodes: dict) -> list[str]:
    short = []
    for n in node_names:
        node = nodes.get(n) if isinstance(nodes, dict) else None
        if not isinstance(node, dict):
            continue
        try:
            cap, held = float(node.get("capacity_gb")), float(node.get("held_gb") or 0)
        except (TypeError, ValueError):
            continue
        if mem > cap:
            short.append(f"{_gb(mem)} on {n}, which has {_gb(cap)}")
        elif mem > cap - held:
            short.append(f"{_gb(mem)} on {n}, where other models hold {held:g} of {_gb(cap)}")
    return short


def _memory(row: dict, nodes: dict) -> str:
    """Where the model does not fit, in the router's own numbers ("" when it would fit)."""
    placements = row.get("placements")
    if isinstance(placements, list) and placements:
        # A model with multiple valid placements fits as soon as ANY placement fits.
        all_short: list[str] = []
        checked = False
        for p in placements:
            if not isinstance(p, dict) or not p.get("nodes"):
                continue
            try:
                pmem = float(p.get("mem_gb") if p.get("mem_gb") is not None else row.get("mem_gb"))
            except (TypeError, ValueError):
                continue
            checked = True
            short = _placement_shortfalls(p["nodes"], pmem, nodes)
            if not short:
                return ""
            all_short.extend(short)
        if checked:
            return "it needs " + "; and ".join(dict.fromkeys(all_short)) if all_short else ""
    try:
        mem = float(row.get("mem_gb"))
    except (TypeError, ValueError):
        return ""
    short = _placement_shortfalls(row.get("nodes") or [], mem, nodes)
    return "it needs " + "; and ".join(short) if short else ""


def account_from_status(data, model: str) -> str:
    """One sentence about `model` from a /router/status body, or "" when it does not name it."""
    if not isinstance(data, dict) or not isinstance(data.get("models"), list):
        return ""
    want = (model or "").lower()
    row = next((m for m in data["models"]
                if isinstance(m, dict) and isinstance(m.get("id"), str) and m["id"].lower() == want), None)
    if row is None:
        return ""
    mid, state = row["id"], row.get("state")
    if state == "loading":
        return f"the model server was still starting {mid}"
    if state == "failed":
        err = row.get("error")
        return f"the model server could not start {mid}" + (f": {err}" if err else "")
    if state == "ready":
        active = row.get("active")
        busy = f", {active} requests in flight" if isinstance(active, int) else ""
        return f"the model server reports {mid} as running{busy}"
    if state in ("stopped", "stopping"):
        why = _memory(row, data.get("nodes") or {})
        return f"the model server has not started {mid}" + (f": {why}" if why else "")
    return ""


async def server_account(base_url: str, api_key: str, model: str, timeout: float = TIMEOUT_S,
                         transport=None) -> str:
    """What the server at `base_url` says about `model`, or "" (no route, no answer, no such model)."""
    import httpx

    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    try:
        # asyncio.timeout, not wait_for: the bound must cancel the read itself (wait-for-swallows-cancel).
        async with asyncio.timeout(timeout):
            async with httpx.AsyncClient(timeout=timeout, transport=transport) as client:
                resp = await client.get(_root(base_url) + "/router/status", headers=headers)
                if resp.status_code != 200:
                    return ""
                return account_from_status(resp.json(), model)
    except TimeoutError:
        return ""
    except Exception as exc:  # noqa: BLE001 — an account is extra words, never a second failure
        log.debug("No server account for %r at %s: %s", model, base_url, exc)
        return ""
