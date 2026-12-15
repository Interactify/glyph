"""Reading DuckDuckGo lite — kept for the search browser that runs in a container.

This is the half of the old host-side browser search that was never the problem. The launcher that
started a headful Chromium on the person's own machine is gone (its windows came on-screen); the
knowledge of the page it drove stays here, pure and browser-free, for the container service to use.

Why a real, headful browser at all — measured 2026-09-01 from one machine, one IP, minutes apart:

    headless=True   ddg-lite / ddg-html → 0 links,  startpage → "Access Denied"   (9 of 9 queries)
    headless=False  ddg-lite / ddg-html → 10 links, startpage → 10 links          (9 of 9 queries)
    --headless=new  ddg-lite            → 0 links

The engines block the scraper's fingerprint, not the address, and headless is exactly what they
detect. So the container runs Chromium headful inside a virtual display. No CAPTCHA solving and no
fingerprint spoofing: a challenged browser reports it and returns nothing.
"""
from __future__ import annotations

from urllib.parse import parse_qs, quote_plus, unquote, urlparse

#: The lightest surface DuckDuckGo has: server-rendered HTML, no JavaScript, stable markup.
LITE_URL = "https://lite.duckduckgo.com/lite/?q={q}"

#: Read the results out of the lite page. Each hit is three table rows: the link, its snippet, then
#: the display URL — so the snippet is the next row, not a child of the link's own.
EXTRACT_JS = """(n) => [...document.querySelectorAll('a.result-link')].slice(0, n).map(a => {
  const row = a.closest('tr');
  const next = row && row.nextElementSibling;
  return {title: (a.innerText || '').trim(), url: a.href,
          content: next ? (next.innerText || '').trim() : ''};
})"""

#: What the results carry as their engine.
ENGINE = "duckduckgo (browser)"


def lite_url(query: str) -> str:
    return LITE_URL.format(q=quote_plus(query or ""))


def unwrap_ddg(href: str) -> str:
    """The real destination behind a `duckduckgo.com/l/?uddg=...` redirect.

    Every link on the lite page is wrapped in one. Left as-is, each result would cite duckduckgo
    instead of its source — and deep research's browse allowlist, which is built from result URLs,
    would then refuse to open the very pages the search just found."""
    if not href or "/l/?" not in href:
        return href
    try:
        target = parse_qs(urlparse(href).query).get("uddg")
    except ValueError:
        return href
    return unquote(target[0]) if target else href


def normalise(rows, n: int) -> list[dict]:
    """`EXTRACT_JS`'s rows as search results: unwrapped, trimmed, at most `n`, none without a URL."""
    out = []
    for r in rows or []:
        url = unwrap_ddg((r or {}).get("url") or "")
        if url:
            out.append({"title": (r.get("title") or "").strip(), "url": url,
                        "content": (r.get("content") or "").strip()[:500], "engine": ENGINE})
    return out[:max(1, n)]
