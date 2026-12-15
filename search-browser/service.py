"""Glyph's search browser: `POST /search` answered by one real Chromium reading DuckDuckGo lite.

Runs inside the container this directory builds (see README.md); Glyph's `browser` search provider
(backend/glyph/search/providers.py, `BrowserServiceProvider`) is its only client:

    POST /search {"query": str, "n": int, "page": int}
      → 200 {"results": [{title, url, content, engine}], "challenged": bool}
      → 503 when the browser cannot be started at all

Why a headful browser: the engines block a scraper's fingerprint, not its address, and headless is
exactly what they detect (measured: headless 0 links on ddg-lite in 9 of 9 queries, headful 10). So
Chromium runs with a real window — in the container's virtual display (Xvfb), never on the person's
screen.

What it will not do: solve a CAPTCHA or disguise itself. A challenge, an error status, or any page it
does not recognise as DuckDuckGo lite answering is reported as `challenged: true` with no results, and
Glyph then asks its next provider. Only a recognisable lite page that says "No results" is an empty
answer — an empty answer is final for Glyph, so it must never be a refusal in disguise.

How it behaves: ONE Chromium and ONE page are kept alive and reused; queries run one at a time; every
request to DuckDuckGo is at least MIN_GAP seconds after the previous one; a browser that crashed or
disconnected is replaced (and the query retried once on the new one). The backlog is bounded: at most
MAX_QUEUE queries wait (one more is answered 503 at once), and a query that waited longer than
DEADLINE — its client gave up at 20 s — is dropped (503) instead of run.

Paging: `page` > 1 is reached by submitting lite's own "Next Page >" form `page - 1` times, the way a
person pages. That form is a POST carrying the offset (`s`) together with hidden state DuckDuckGo
fills in itself (`dc`, `vqd`, …); building an `s=` URL ourselves would mean guessing that state. When
the next page asked for follows the one the browser already shows for the same query, it clicks on from
there instead of starting over.
"""
from __future__ import annotations

import asyncio
import os
import time
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import parse_qs, quote_plus, unquote, urljoin, urlparse

from pydantic import BaseModel, Field

# ---- DuckDuckGo lite — a copy of backend/glyph/search/ddg.py's knowledge ------------------------------
# The image is built from this directory alone, so the backend module cannot be imported here. The
# backend test `test_the_service_reads_duckduckgo_exactly_like_the_backend_does` keeps the two equal.

LITE_URL = "https://lite.duckduckgo.com/lite/?q={q}"
ENGINE = "duckduckgo (browser)"


def lite_url(query: str) -> str:
    return LITE_URL.format(q=quote_plus(query or ""))


def unwrap_ddg(href: str) -> str:
    """The real destination behind a `duckduckgo.com/l/?uddg=...` redirect."""
    if not href or "/l/?" not in href:
        return href
    try:
        target = parse_qs(urlparse(href).query).get("uddg")
    except ValueError:
        return href
    return unquote(target[0]) if target else href


# ---- reading a page -----------------------------------------------------------------------------------

MIN_GAP = 1.5            # seconds between two requests to DuckDuckGo
MAX_PAGE = 5             # each page is one more paced request; the client waits 20 s in all
MAX_N = 30
NAV_TIMEOUT_MS = 8000
MAX_QUEUE = 8            # queries allowed to wait for the browser; one more is refused with 503
DEADLINE = 18.0          # seconds a query may wait for the browser — its client gives up at 20

#: Markup of a challenge. Looked for only in attributes that describe the page's own structure
#: (class, id, form action, script/image src, input name) — never in result text or link targets, so a
#: search ABOUT captchas is not mistaken for one.
_STRUCTURE_MARKERS = ("anomaly", "challenge", "captcha", "recaptcha", "hcaptcha", "h-captcha",
                      "cf-chl", "cf_chl", "turnstile", "px-captcha", "bot-detect")
_STRUCTURE_ATTRS = {"class", "id", "action", "src", "name", "data-sitekey", "data-testid"}

#: Wording of a challenge or a refusal. Only consulted when the page gave no results, and never in the
#: <title> or wherever the query itself is echoed — a search for "captcha solver" that finds nothing
#: is an empty answer, not a challenge. Phrases, not bare words that a query could carry.
_TEXT_MARKERS = ("bots use duckduckgo", "complete the following challenge", "unusual traffic",
                 "are you a robot", "not a robot", "verify you are human", "access denied",
                 "captcha", "too many requests", "rate limit", "you have been blocked",
                 "has been blocked", "temporarily blocked")

_NO_RESULTS = ("no results", "no more results")


@dataclass
class Page:
    results: list = field(default_factory=list)
    challenged: bool = False
    has_next: bool = False
    reason: str = ""


class _LiteParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.results: list[dict] = []
        self.markers: list[str] = []
        self.text: list[str] = []
        self.has_query_box = False
        self.query = ""               # the query as the search box echoes it
        self._in_title = False
        self.has_next = False
        self._row_sponsored = False
        self._link = None            # the result link being read
        self._snippet = None         # the snippet cell being read
        self._snippet_depth = 0

    def handle_starttag(self, tag, attrs):
        a = {k: (v or "") for k, v in attrs}
        for k, v in a.items():
            if k in _STRUCTURE_ATTRS:
                low = v.lower()
                hit = next((m for m in _STRUCTURE_MARKERS if m in low), None)
                if hit or k == "data-sitekey":
                    self.markers.append(f"{tag}[{k}={v[:60]}]")
        classes = a.get("class", "").split()
        if tag == "title":
            self._in_title = True
        elif tag == "tr":
            self._row_sponsored = "result-sponsored" in classes
        elif tag == "input":
            if a.get("name") == "q" and a.get("type", "text") == "text":
                self.has_query_box = True
                self.query = self.query or a.get("value", "")
            if a.get("type") == "submit" and a.get("value", "").strip().lower().startswith("next"):
                self.has_next = True
        elif tag == "a" and "result-link" in classes:
            href = a.get("href", "")
            ad = self._row_sponsored or "/y.js" in href
            self._link = {"href": href, "title": [], "ad": ad}
        elif tag == "td" and "result-snippet" in classes:
            self._snippet, self._snippet_depth = [], 1
        elif tag == "td" and self._snippet is not None:
            self._snippet_depth += 1

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        elif tag == "a" and self._link is not None:
            link, self._link = self._link, None
            if not link["ad"]:
                self.results.append({"href": link["href"], "title": "".join(link["title"]),
                                     "content": ""})
            else:
                self.results.append(None)     # keeps its snippet from landing on a real result
        elif tag == "td" and self._snippet is not None:
            self._snippet_depth -= 1
            if self._snippet_depth <= 0:
                text, self._snippet = " ".join("".join(self._snippet).split()), None
                if self.results and self.results[-1] is not None and not self.results[-1]["content"]:
                    self.results[-1]["content"] = text

    def handle_data(self, data):
        if not self._in_title:
            self.text.append(data)
        if self._link is not None:
            self._link["title"].append(data)
        if self._snippet is not None:
            self._snippet.append(data)


def _absolute(href: str) -> str:
    return urljoin("https://lite.duckduckgo.com/lite/", href.strip()) if href else ""


def classify(html: str, status: int = 200, n: int = 10) -> Page:
    """Read one page the browser landed on: its results, or why it is not an answer."""
    p = _LiteParser()
    try:
        p.feed(html or "")
        p.close()
    except Exception as exc:          # malformed beyond repair is not an answer either
        return Page(challenged=True, reason=f"unreadable page ({type(exc).__name__})")
    if status >= 400:
        return Page(challenged=True, reason=f"HTTP {status}")
    if p.markers:
        return Page(challenged=True, reason="challenge markup: " + ", ".join(p.markers[:3]))

    results = []
    for r in p.results:
        if r is None:
            continue
        url = unwrap_ddg(_absolute(r["href"]))
        if url.startswith(("http://", "https://")):
            results.append({"title": " ".join(r["title"].split()), "url": url,
                            "content": r["content"][:500], "engine": ENGINE})
    if results:
        return Page(results=results[:max(1, n)], has_next=p.has_next)

    text = " ".join(" ".join(p.text).split()).lower()
    echoed = " ".join(p.query.split()).lower()
    if echoed:
        text = text.replace(echoed, " ")
    hit = next((m for m in _TEXT_MARKERS if m in text), None)
    if hit:
        return Page(challenged=True, reason=f"challenge wording: {hit!r}")
    if status != 200:
        return Page(challenged=True, reason=f"HTTP {status} without results")
    if p.has_query_box and any(m in text for m in _NO_RESULTS):
        return Page()                 # DuckDuckGo lite answering, with nothing on this query
    # Neither results, nor a recognisable "no results", nor a known challenge: an interstitial nobody
    # anticipated. Saying "the web has nothing" here would be a guess — report it as a refusal.
    return Page(challenged=True, reason="not a results page")


# ---- the browser ------------------------------------------------------------------------------------

class ChromiumSession:
    """The one Chromium page. Created by `launch_chromium`; the only code here that needs Playwright."""

    def __init__(self, pw, browser, context, page):
        self._pw, self.browser, self.context, self.page = pw, browser, context, page

    def alive(self) -> bool:
        try:
            return self.browser.is_connected() and not self.page.is_closed()
        except Exception:
            return False

    async def goto(self, url: str):
        resp = await self.page.goto(url, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
        return (resp.status if resp else 200), await self.page.content()

    async def next_page(self):
        """The next page, or None when there is none (the results ran out) — never the current page
        handed back as if it were the next one. Case-insensitive, like the parser's `has_next`."""
        button = self.page.locator('input[type="submit"][value^="next" i]')
        if await button.count() == 0:
            return None
        async with self.page.expect_navigation(wait_until="domcontentloaded",
                                               timeout=NAV_TIMEOUT_MS) as nav:
            await button.first.click()
        resp = await nav.value
        return (resp.status if resp else 200), await self.page.content()

    async def close(self):
        for closer in (self.context.close, self.browser.close, self._pw.stop):
            try:
                await closer()
            except Exception:
                pass


async def launch_chromium() -> ChromiumSession:
    """One headful Chromium in the container's virtual display (xvfb-run provides DISPLAY)."""
    from playwright.async_api import async_playwright   # only here: nothing else needs a driver

    pw = await async_playwright().start()
    try:
        browser = await pw.chromium.launch(headless=False, args=["--window-size=1280,800"])
        context = await browser.new_context(locale="en-US", viewport={"width": 1280, "height": 800})
        page = await context.new_page()
    except BaseException:
        await pw.stop()
        raise
    return ChromiumSession(pw, browser, context, page)


class Busy(Exception):
    """Too many queries are already waiting for the browser."""


class Expired(Exception):
    """A query waited so long for the browser that its client has certainly given up."""


class Searcher:
    """One browser, one query at a time, paced; replaced when it crashed; a bounded backlog."""

    def __init__(self, launch=None, *, clock=time.monotonic, sleep=asyncio.sleep,
                 min_gap: float = MIN_GAP, max_queue: int = MAX_QUEUE,
                 deadline: float = DEADLINE):
        self._launch = launch or launch_chromium
        self._clock, self._sleep, self._min_gap = clock, sleep, min_gap
        self._max_queue, self._deadline = max_queue, deadline
        self._waiting = 0
        self._lock = asyncio.Lock()
        self._session = None
        self._last = None             # clock() of the last request to DuckDuckGo
        self._at = None               # (query, page, has_next) the browser currently shows

    async def search(self, query: str, n: int = 10, page: int = 1) -> dict:
        n, page = max(1, min(int(n), MAX_N)), max(1, min(int(page), MAX_PAGE))
        if self._lock.locked() and self._waiting >= self._max_queue:
            raise Busy(f"{self._waiting} queries are already waiting for the browser")
        arrived = self._clock()
        self._waiting += 1
        try:
            await self._lock.acquire()
        finally:
            self._waiting -= 1
        try:
            if self._clock() - arrived > self._deadline:
                # Its client stopped waiting long ago; running it would only delay the next one.
                raise Expired(f"waited {self._clock() - arrived:.0f}s for the browser")
            try:
                return await self._search(query, n, page)
            except Exception:
                crashed = self._session is None or not self._session.alive()
                await self._drop()
                if not crashed:
                    raise
            return await self._search(query, n, page)     # once more, on a fresh browser
        finally:
            self._lock.release()

    async def close(self):
        async with self._lock:
            await self._drop()

    async def _drop(self):
        session, self._session, self._at = self._session, None, None
        if session is not None:
            try:
                await session.close()
            except Exception:
                pass

    async def _pace(self):
        if self._last is not None:
            wait = self._last + self._min_gap - self._clock()
            if wait > 0:
                await self._sleep(wait)
        self._last = self._clock()

    async def _search(self, query: str, n: int, page: int) -> dict:
        if self._session is not None and not self._session.alive():
            await self._drop()
        if self._session is None:
            self._session = await self._launch()
        s = self._session

        if self._at and self._at[0] == query and self._at[1] < page:
            current = self._at[1]
            parsed = Page(has_next=self._at[2])
        else:
            self._at = None
            await self._pace()
            status, html = await s.goto(lite_url(query))
            current, parsed = 1, classify(html, status, n)

        while current < page and not parsed.challenged:
            if not parsed.has_next:
                self._at = None
                return {"results": [], "challenged": False}     # the results ran out
            await self._pace()
            nxt = await s.next_page()
            if nxt is None:
                self._at = None
                return {"results": [], "challenged": False}     # no next page after all
            status, html = nxt
            current, parsed = current + 1, classify(html, status, n)

        if parsed.challenged:
            self._at = None
            print(f"search-browser: challenged ({parsed.reason}) for page {current}", flush=True)
            return {"results": [], "challenged": True, "reason": parsed.reason}
        self._at = (query, current, parsed.has_next)
        return {"results": parsed.results[:n], "challenged": False}


# ---- HTTP ---------------------------------------------------------------------------------------------

class Query(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    n: int = Field(default=10, ge=1, le=MAX_N)
    page: int = Field(default=1, ge=1, le=MAX_PAGE)


def build_app(searcher=None):
    from contextlib import asynccontextmanager

    from fastapi import FastAPI
    from fastapi.responses import JSONResponse

    searcher = searcher or Searcher()

    @asynccontextmanager
    async def lifespan(_app):
        yield
        await searcher.close()

    app = FastAPI(title="Glyph search browser", lifespan=lifespan)

    @app.post("/search")
    async def search(q: Query):
        try:
            return await searcher.search(q.query, q.n, q.page)
        except (Busy, Expired) as exc:
            return JSONResponse(status_code=503, content={"error": str(exc)[:300]})
        except Exception as exc:
            return JSONResponse(status_code=503,
                                content={"error": f"the browser failed: {type(exc).__name__}: {exc}"[:300]})

    @app.get("/health")
    async def health():
        return {"ok": True}

    return app


if __name__ == "__main__":
    import uvicorn

    # 0.0.0.0 INSIDE the container so Docker can publish it; Glyph publishes it on 127.0.0.1 only.
    uvicorn.run(build_app(), host="0.0.0.0", port=int(os.environ.get("PORT", "8890")))
