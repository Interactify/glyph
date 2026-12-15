"""Detect a model's context window from the provider (best-effort).

LM Studio and Ollama both expose it via their native APIs. vLLM (and other
OpenAI-compatible servers) expose it on the OpenAI-compatible ``/v1/models`` endpoint
itself. Falls back to a default when unknown.

Two kinds of number come back, and they are not interchangeable:

* **Observed** — what the model is loaded with RIGHT NOW: LM Studio's
  ``loaded_context_length``, Ollama's ``/api/ps`` ``context_length``, vLLM's
  ``max_model_len`` (the length the server was STARTED with — a fact about the
  running process, not the weights). A fact about the running server.
* **Advertised** — the architecture's ceiling: LM Studio's ``max_context_length``,
  Ollama's ``/api/show`` ``<arch>.context_length``, or another OpenAI-compatible
  server's ``context_length`` / ``context_window`` / ``max_context_length``. A fact
  about the weights. A Qwen3 27B advertises 262144 whatever ``num_ctx`` the server
  was started with.

Only an observation may overrule something Glyph learned the hard way (a provider rejecting a
prompt and naming the real window). ``probe()`` therefore reports which kind it found.
"""
from __future__ import annotations


def _host(base_url: str) -> str:
    h = base_url.rstrip("/")
    if h.endswith("/v1"):
        h = h[: -len("/v1")]
    return h.rstrip("/")


def parse_lmstudio(data: dict, model: str) -> int | None:
    for m in data.get("data", []):
        if m.get("id") == model:
            # Prefer what the model is ACTUALLY loaded with. `max_context_length` is the
            # architecture's ceiling (262k for a Qwen3 27B) — the user's loaded setting is routinely a
            # small fraction of it (38400 here), and trusting the ceiling means never compacting and
            # then failing the call outright. Only fall back to it when we have nothing better.
            return m.get("loaded_context_length") or m.get("max_context_length")
    return None


def parse_lmstudio_loaded(data: dict, model: str) -> int | None:
    """Only the OBSERVED window — never the architecture's ceiling."""
    for m in data.get("data", []):
        if m.get("id") == model:
            return m.get("loaded_context_length")
    return None


def parse_vllm_loaded(data: dict, model: str) -> int | None:
    """vLLM's OpenAI-compatible ``/v1/models``: ``max_model_len`` is the length the server was
    STARTED with — an observation, not an advertisement of the weights' ceiling."""
    for m in data.get("data", []):
        if m.get("id") == model:
            n = m.get("max_model_len")
            return int(n) if n else None
    return None


def parse_vllm(data: dict, model: str) -> int | None:
    """Any other OpenAI-compatible ceiling field, for servers that don't report
    ``max_model_len``. An advertisement, like LM Studio's ``max_context_length``."""
    for m in data.get("data", []):
        if m.get("id") == model:
            for key in ("context_length", "context_window", "max_context_length"):
                n = m.get(key)
                if n:
                    return int(n)
    return None


def parse_ollama(info: dict, model: str) -> int | None:
    for key, value in (info.get("model_info") or {}).items():
        if key.endswith(".context_length"):
            return value
    return None


def parse_ollama_ps(data: dict, model: str) -> int | None:
    """The window the model is loaded with in the RUNNING Ollama instance.

    ``/api/show`` cannot answer this: it describes the weights, so it reports 262144 for a
    Qwen3 27B served with ``num_ctx=8192``. ``/api/ps`` describes the process."""
    for m in data.get("models") or []:
        if model in (m.get("name"), m.get("model")):
            n = m.get("context_length")
            return int(n) if n else None
    return None


async def probe(base_url: str, model: str, *,
                timeout: float = 12.0, attempts: int = 3,
                api_key: str = "") -> tuple[int | None, bool]:
    """Ask the provider for this model's context window.

    Returns ``(window, observed)``. ``observed`` is True only when the provider reported what the
    model is actually loaded with; False when all that was available was the architecture's
    ceiling. ``window`` is None when nothing answered.

    Retried a few times with a generous timeout: while the local server is busy
    loading/streaming another model, ``/api/v0/models`` can be slow or briefly
    unavailable — a one-off failure must NOT drop us to the tiny default when the
    real window (e.g. 262144) is available a moment later.

    `api_key` is the model's own server's key, sent as ``Authorization: Bearer`` on every request
    when given: a vLLM started with ``--api-key`` answers ``/v1/models`` with 401 to anything else.
    """
    import asyncio

    import httpx

    host = _host(base_url)
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    advertised: int | None = None
    for attempt in range(max(1, attempts)):
        async with httpx.AsyncClient(timeout=timeout, headers=headers) as client:
            try:  # LM Studio native API — lists all models with max/loaded context length
                r = await client.get(f"{host}/api/v0/models")
                if r.status_code == 200:
                    data = r.json()
                    n = parse_lmstudio_loaded(data, model)
                    if n:
                        return int(n), True
                    n = parse_lmstudio(data, model)
                    if n and advertised is None:
                        advertised = int(n)
            except Exception:
                pass
            try:  # Ollama: the RUNNING instance's window (an observation)
                r = await client.get(f"{host}/api/ps")
                if r.status_code == 200:
                    n = parse_ollama_ps(r.json(), model)
                    if n:
                        return int(n), True
            except Exception:
                pass
            try:  # vLLM (OpenAI-compatible): max_model_len is what the server was started with
                r = await client.get(f"{host}/v1/models")
                if r.status_code == 200:
                    data = r.json()
                    n = parse_vllm_loaded(data, model)
                    if n:
                        return int(n), True
                    n = parse_vllm(data, model)
                    if n and advertised is None:
                        advertised = int(n)
            except Exception:
                pass
            try:  # Ollama model card — the architecture's ceiling (an advertisement)
                r = await client.post(f"{host}/api/show", json={"name": model})
                if r.status_code == 200:
                    n = parse_ollama(r.json(), model)
                    if n and advertised is None:
                        advertised = int(n)
            except Exception:
                pass
        if advertised is not None:
            return advertised, False
        if attempt < attempts - 1:
            await asyncio.sleep(1.0)  # let the server settle (it may be mid model-load), then retry
    return None, False


async def detect(base_url: str, model: str, fallback: int,
                 *, timeout: float = 12.0, attempts: int = 3,
                 api_key: str = "") -> tuple[int, bool]:
    """Probe the provider for the model's context window.

    Returns ``(context_size, detected)`` where *detected* is ``True`` when a
    live value was retrieved and ``False`` when both provider APIs failed and
    *fallback* was used.  Callers that need to know whether the value is an
    observation or an advertisement should call :func:`probe` instead.
    """
    n, _observed = await probe(base_url, model, timeout=timeout, attempts=attempts, api_key=api_key)
    return (int(n), True) if n else (fallback, False)
