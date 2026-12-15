"""One search layer: a browser service, SearXNG or Brave — chosen once, the others as fallbacks.

Every provider answers the same question the same way: `search(query, n, page)` → hits
`{title, url, content, engine}`, or `ProviderUnavailable` when it could not answer at all. The
difference between those two is the whole point of the layer. An EMPTY list is an answer — the
provider asked and the web had nothing — and is final: falling through to another provider would
turn "nothing on page 3" into somebody else's page 3. Unavailability (not running, refused, a
CAPTCHA, a rejected key) falls through to the next provider, and the caller is told which ones did.

- `browser` — a Chromium in a virtual display inside a container Glyph starts (search-browser/).
  Nothing here starts a browser: this is its HTTP client, and nothing else.
- `searxng` — a SearXNG instance's JSON API. It has no index of its own and its engines refuse its
  scraper, so "every engine refused" is reported as unavailable, never as an empty web.
- `brave` — Brave's Search API. Only with a key; never required.
"""
from __future__ import annotations

import asyncio
import re
import time
from typing import Callable, Optional, Protocol

import httpx

from glyph.search.ddg import unwrap_ddg

#: The order fallbacks are tried in, after whichever one the person chose.
ORDER = ("browser", "searxng", "brave")
DEFAULT_PROVIDER = "browser"

BRAVE_URL = "https://api.search.brave.com/res/v1/web/search"
#: Brave's own limits: at most 20 per page, and offset (in pages) at most 9 — so ten pages.
_BRAVE_MAX_COUNT = 20
_BRAVE_MAX_OFFSET = 9
#: The search browser serves pages 1..5 (`MAX_PAGE` in search-browser/service.py; a test holds the
#: two equal). Past a provider's last page there are no more results — an ANSWER, so the layer never
#: moves on to another provider's page 6 and presents it as more of the same search.
BROWSER_MAX_PAGE = 5

#: A search browser that does not answer is started again (it may have died, or Docker may have come
#: up since boot) — in the background, and at most once in this many seconds.
RESTART_EVERY_S = 300.0
_last_restart: float | None = None
_clock = time.monotonic
#: Restarts in flight, held so one cannot be garbage-collected mid-build.
_RESTARTS: set = set()


def _ensure_search_browser():
    """The container's start, looked up when needed (a test swaps it for a fake)."""
    from glyph.search.container import ensure_search_browser
    return ensure_search_browser


def _schedule_restart(url: str) -> None:
    """Start the search browser in the background — unless a start was scheduled in the last
    `RESTART_EVERY_S`. Never raises and never waits: the search this came from falls through to the
    next provider at once."""
    global _last_restart
    now = _clock()
    if _last_restart is not None and now - _last_restart < RESTART_EVERY_S:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    _last_restart = now
    ensure = _ensure_search_browser()

    async def _go():
        try:
            status = await ensure(provider="browser", url=url)
        except Exception as exc:          # best-effort, like the lifespan's start
            status = f"error ({type(exc).__name__})"
        print(f"Glyph: search browser restart (it did not answer) → {status}")
    task = loop.create_task(_go())
    _RESTARTS.add(task)
    task.add_done_callback(_RESTARTS.discard)

#: Said when the search browser did not answer and a start of it is under way; `search` adds which
#: provider is used meanwhile, because only the layer knows.
STARTING = ("The search browser did not answer — Glyph is trying to start it (it needs Docker "
            "running)")

_TAG = re.compile(r"<[^>]+>")

ClientFactory = Callable[[], httpx.AsyncClient]


class ProviderUnavailable(Exception):
    """The provider could not answer — as opposed to answering with nothing. `engines` names the
    engines behind it that refused, when it knows them (SearXNG does)."""

    def __init__(self, message: str, *, engines=(), starting: bool = False):
        super().__init__(message)
        self.engines = list(engines)
        #: The provider is being started in the background (the search browser); the layer finishes
        #: the message with the provider it searches with meanwhile.
        self.starting = starting


class Results(list):
    """A provider's hits, plus the engines behind them that refused (a PARTIAL answer)."""

    def __init__(self, items=(), unavailable_engines=()):
        super().__init__(items)
        self.unavailable_engines = list(unavailable_engines)


class SearchProvider(Protocol):
    name: str

    async def search(self, query: str, n: int, page: int) -> list[dict]: ...


def _hit(title, url, content, engine) -> dict:
    return {"title": str(title or "").strip(), "url": str(url or "").strip(),
            "content": str(content or "").strip()[:500], "engine": str(engine or "")}


def _engine_names(unresponsive) -> list[str]:
    """The engine names out of SearXNG's `unresponsive_engines`, whose entries are
    `[name, reason]` pairs (older builds send a bare string)."""
    names: list[str] = []
    for entry in (unresponsive or []):
        if isinstance(entry, (list, tuple)) and entry:
            names.append(str(entry[0]))
        elif entry:
            names.append(str(entry))
    return names


class BrowserServiceProvider:
    """Client of the search-browser container: `POST {base}/search {"query","n","page"}` →
    `{"results": [...], "challenged": bool}`."""

    name = "browser"
    timeout = 20

    def __init__(self, base_url: str, *, client_factory: Optional[ClientFactory] = None,
                 autostart: bool = True):
        """`autostart`: start the container again when it does not answer. Only for the CHOSEN
        provider — as a fallback behind another choice nothing starts it (build_providers)."""
        self.base_url = (base_url or "").rstrip("/")
        self._client_factory = client_factory or (lambda: httpx.AsyncClient(timeout=self.timeout))
        self.autostart = autostart

    async def search(self, query: str, n: int, page: int) -> list[dict]:
        if page > BROWSER_MAX_PAGE:
            return []
        try:
            async with self._client_factory() as client:
                resp = await client.post(f"{self.base_url}/search",
                                         json={"query": query, "n": n, "page": page})
                resp.raise_for_status()
                data = resp.json()
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            # Nothing is listening. A container Glyph runs itself (a local address — a remote one
            # is the person's own to run) is started again; the message says only what is true.
            from glyph.search.container import is_local_url
            if self.autostart and is_local_url(self.base_url):
                _schedule_restart(self.base_url)
                raise ProviderUnavailable(STARTING, starting=True) from exc
            raise ProviderUnavailable(
                f"the search browser at {self.base_url} did not answer ({type(exc).__name__})"
            ) from exc
        except Exception as exc:
            raise ProviderUnavailable(
                f"the search browser at {self.base_url} did not answer ({type(exc).__name__})"
            ) from exc
        if data.get("challenged"):
            # Not solved, not spoofed: a challenge is the engine refusing, and says so. Whatever rows
            # came with it are not the engine's answer, so the next provider is asked.
            raise ProviderUnavailable("the search browser was challenged by the engine (a CAPTCHA)",
                                      engines=["duckduckgo (browser)"])
        hits = [_hit(r.get("title"), unwrap_ddg(r.get("url") or ""), r.get("content"),
                     r.get("engine") or "duckduckgo (browser)")
                for r in (data.get("results") or []) if isinstance(r, dict)]
        return hits[:n]


class SearxngProvider:
    """A SearXNG instance's JSON API, one page at a time."""

    name = "searxng"

    def __init__(self, base_url: str, *, client_factory: Optional[ClientFactory] = None):
        self.base_url = (base_url or "").rstrip("/")
        self._client_factory = client_factory or (lambda: httpx.AsyncClient(timeout=15))

    async def search(self, query: str, n: int, page: int) -> list[dict]:
        try:
            async with self._client_factory() as client:
                resp = await client.get(f"{self.base_url}/search",
                                        params={"q": query, "format": "json", "pageno": page})
                resp.raise_for_status()
                data = resp.json()
        except Exception as exc:
            raise ProviderUnavailable(
                f"could not reach SearXNG at {self.base_url} ({type(exc).__name__}) — start it "
                "with Docker (see README) or correct the URL in Settings") from exc
        engines = _engine_names(data.get("unresponsive_engines"))
        hits = [_hit(r.get("title"), r.get("url"), r.get("content"), r.get("engine"))
                for r in (data.get("results") or []) if isinstance(r, dict)][:n]
        if not hits and engines:
            # SearXNG's "every engine refused me" is byte-identical to "the web has nothing on
            # this": `results: []`. Only the unresponsive list tells them apart.
            raise ProviderUnavailable(
                f"the engines behind SearXNG did not answer ({', '.join(sorted(engines))}) — they "
                "rate-limit and CAPTCHA its scraper", engines=engines)
        return Results(hits, unavailable_engines=engines)


class BraveProvider:
    """Brave's Search API (`X-Subscription-Token`). Built only when a key is set."""

    name = "brave"

    def __init__(self, api_key: str, *, client_factory: Optional[ClientFactory] = None):
        self.api_key = api_key
        self._client_factory = client_factory or (lambda: httpx.AsyncClient(timeout=15))

    async def search(self, query: str, n: int, page: int) -> list[dict]:
        offset = max(0, page - 1)
        if offset > _BRAVE_MAX_OFFSET:
            return []          # past Brave's last page: no more results, not "unavailable"
        try:
            async with self._client_factory() as client:
                resp = await client.get(
                    BRAVE_URL,
                    params={"q": query, "count": max(1, min(n, _BRAVE_MAX_COUNT)), "offset": offset},
                    headers={"X-Subscription-Token": self.api_key, "Accept": "application/json"})
        except Exception as exc:
            raise ProviderUnavailable(f"could not reach Brave's search API ({type(exc).__name__})") from exc
        if resp.status_code in (401, 403):
            raise ProviderUnavailable("Brave refused the API key — check it in Settings")
        if resp.status_code == 429:
            raise ProviderUnavailable("Brave's search API is rate-limiting this key")
        try:
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:
            raise ProviderUnavailable(f"Brave's search API failed (HTTP {resp.status_code})") from exc
        rows = ((data.get("web") or {}).get("results") or [])
        return [_hit(r.get("title"), r.get("url"), _TAG.sub("", r.get("description") or ""), "brave")
                for r in rows if isinstance(r, dict)][:n]


def build_providers(settings: dict, *, client_factory: Optional[ClientFactory] = None) -> list:
    """The providers the settings configure: the chosen one first, then the rest in `ORDER`.

    A provider with nothing to reach (no address, or Brave without a key) is left out — including
    the chosen one, so choosing Brave before pasting a key still searches with the others."""
    made = {}
    chosen = settings.get("search_provider") or DEFAULT_PROVIDER
    if (settings.get("search_browser_url") or "").strip():
        made["browser"] = BrowserServiceProvider(settings["search_browser_url"].strip(),
                                                 client_factory=client_factory,
                                                 autostart=chosen == "browser")
    if (settings.get("searxng_url") or "").strip():
        made["searxng"] = SearxngProvider(settings["searxng_url"].strip(),
                                          client_factory=client_factory)
    if (settings.get("brave_api_key") or "").strip():
        made["brave"] = BraveProvider(settings["brave_api_key"].strip(),
                                      client_factory=client_factory)
    order = [chosen] + [p for p in ORDER if p != chosen]
    return [made[p] for p in order if p in made]


async def search(query: str, n: int, page: int, providers: list,
                 *, reasons: Optional[dict] = None) -> tuple[list[dict], str, list[str]]:
    """`(results, provider used, providers that were unavailable)`.

    The first provider that ANSWERS is used — empty or not. Unavailable ones fall through, and
    `reasons` (when given) is filled with each one's `ProviderUnavailable`. None answering gives
    `([], "", [every name])`. A provider that raises something else is a bug in it, and is treated as
    unavailable rather than taking the search down."""
    unavailable: list[str] = []
    for i, provider in enumerate(providers):
        try:
            found = await provider.search(query, n, page)
        except ProviderUnavailable as exc:
            unavailable.append(provider.name)
            if getattr(exc, "starting", False):
                rest = providers[i + 1:]
                tail = (f"; searching with {rest[0].name} meanwhile." if rest else
                        ". No other search provider is configured, so try again in a minute.")
                exc = ProviderUnavailable(str(exc) + tail, engines=exc.engines, starting=True)
            if reasons is not None:
                reasons[provider.name] = exc
            continue
        except Exception as exc:
            unavailable.append(provider.name)
            if reasons is not None:
                reasons[provider.name] = ProviderUnavailable(
                    f"{provider.name} failed ({type(exc).__name__})")
            continue
        hits = [_hit(r.get("title"), r.get("url"), r.get("content"), r.get("engine") or provider.name)
                for r in (found or []) if isinstance(r, dict) and r.get("url")][:n]
        return (Results(hits, getattr(found, "unavailable_engines", ())), provider.name, unavailable)
    return [], "", unavailable
