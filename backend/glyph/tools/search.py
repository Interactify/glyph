"""Web search — so the employee can FIND the right page instead of guessing URLs and looping.
Returns the top results (title, url, snippet); the model answers from the snippets, or `browser`
reads the best link if it needs the full page, or asks for `page` 2 for the next results.

The searching itself is `glyph.search`: a browser service, SearXNG or Brave, chosen once in
Settings with the others as fallbacks. This tool is the part that decides what an answer MEANS.

The engines behind any of them rate-limit and CAPTCHA automated askers, and "every engine refused
me" can look exactly like "the web has nothing on this". So an empty answer is never taken at face
value here. If no provider could answer it is a FAILURE, said out loud with the providers (and the
engines, when known) that refused; if one answered with nothing, the query is broadened once and
retried. Either way it does not spend the per-run budget, because a budget the engines' CAPTCHAs
can drain is not a research budget. Observed live: five searches in a row returned nothing while
brave was rate-limited and duckduckgo and startpage served CAPTCHAs, and the researcher was then
locked out and told to work from "the results you already have".
"""
from __future__ import annotations

from typing import Callable, Optional

import httpx
from pydantic import BaseModel, Field

from glyph.search import SearxngProvider
from glyph.search import search as search_providers
from glyph.tools.base import Tool

#: Boolean operators stripped when auto-broadening a 0-result query.
_OPERATORS = {"OR", "AND", "|"}
#: How many core terms a broadened retry keeps.
_BROADEN_TERMS = 5
#: How many times over its budget a run may TRY before we stop it. Fruitless searches are refunded,
#: which without this would mean no bound at all: a SearXNG whose engines are all blocked would let
#: a researcher search until its step cap. Attempts are counted even when they cost nothing.
_ATTEMPTS_PER_CALL = 3


def _broaden(query: str) -> Optional[str]:
    """Simplify an over-specific query so a 0-result search can retry ONCE: strip quotes and
    boolean operators, and keep only the first few core terms. Returns None when there is
    nothing to simplify — so we never pointlessly repeat an identical search."""
    cleaned = (query or "").replace('"', " ").replace("'", " ")
    tokens = [t for t in cleaned.split()
              if t.upper() not in _OPERATORS and not t.lower().startswith("site:")]
    alt = " ".join(tokens[:_BROADEN_TERMS])
    norm = lambda s: " ".join(s.lower().split())      # noqa: E731
    if not alt or norm(alt) == norm(query):
        return None
    return alt


#: Results per page: the default, and the most a single search may ask for.
_DEFAULT_RESULTS = 8
_MAX_RESULTS = 20


class SearchArgs(BaseModel):
    query: str = Field(..., description="What to search the web for.")
    max_results: int = Field(default=_DEFAULT_RESULTS,
                             description=f"How many results to return (1–{_MAX_RESULTS}).")
    page: int = Field(default=1, description=(
        "Which page of results: 1 first; 2, 3… for the NEXT results of the same query."))


class SearchTool(Tool):
    name = "search"
    description = (
        "Search the web for up-to-date information. Returns a list of results with title, url "
        "and a short snippet. ALWAYS search first to locate the right page — never guess URLs or "
        "keep retrying them. Often the snippets already answer; else open the best result with "
        "'browser'. For more results on the same query, ask for page 2."
    )
    args_model = SearchArgs

    def __init__(self, base_url: str = "http://localhost:8888", *,
                 client_factory: Optional[Callable[[], httpx.AsyncClient]] = None,
                 providers: Optional[list] = None):
        """`providers` is the search layer's ordered list (`glyph.search.build_providers`). Without
        it, the tool searches the one SearXNG at `base_url` (none if that is empty)."""
        self.base_url = (base_url or "").rstrip("/")
        if providers is None:
            providers = ([SearxngProvider(self.base_url, client_factory=client_factory)]
                         if self.base_url else [])
        self.providers = list(providers)
        # Optional shared set: when wired (e.g. in deep research), every result URL is
        # recorded here so the browser can refuse to navigate to invented URLs.
        self.seen_urls: Optional[set] = None
        # Optional shared map url -> "title\nsnippet": when wired (an ideas run), what each result
        # SAID, so a quote cited from it can be checked in code (tools/file_ideas.py).
        self.seen_sources: Optional[dict] = None
        # Optional per-run cap (e.g. deep research): after this many searches THAT FOUND
        # SOMETHING, refuse more and tell the model to use its results / conclude. A search that
        # came back empty is not one of them. None = unlimited.
        self.max_calls: Optional[int] = None
        self._calls = 0
        self._attempts = 0          # every trip to the network, refunded or not
        # Optional shared query->result cache (e.g. across a whole research run): identical
        # queries from any sub-agent are searched once; the rest are served instantly. Cache
        # hits are free — they neither count against max_calls nor re-fetch. Empty answers are
        # never cached: engines come back, and one blocked minute must not become a fact.
        self.cache: Optional[dict] = None

    def _record_sources(self, results) -> None:
        if self.seen_sources is None:
            return
        for r in results or []:
            url = r.get("url") if isinstance(r, dict) else None
            if url and url not in self.seen_sources:
                self.seen_sources[url] = f"{r.get('title') or ''}\n{r.get('content') or ''}".strip()

    async def _search(self, query: str, n: int, page: int):
        """`(results, provider used, unavailable providers, their reasons)` for one search."""
        self._attempts += 1
        reasons: dict = {}
        results, used, unavailable = await search_providers(query, n, page, self.providers,
                                                            reasons=reasons)
        return results, used, unavailable, reasons

    async def run(self, args: SearchArgs) -> dict:
        if not self.providers:
            return {"ok": False, "error": (
                "No web search is configured — choose a search provider (browser, SearXNG or "
                "Brave) in Settings.")}
        page = max(1, int(args.page or 1))
        key = " ".join((args.query or "").lower().split())
        if page > 1:
            key = f"{key} #page {page}"
        if self.cache is not None and key in self.cache:
            cached = self.cache[key]
            if self.seen_urls is not None:  # keep this sub-agent's browse-allowlist in sync
                self.seen_urls.update(r["url"] for r in cached.get("results", []) if r.get("url"))
            self._record_sources(cached.get("results", []))
            return cached
        if self.max_calls is not None and self._calls >= self.max_calls:
            return {"ok": False, "error": (
                f"You have already searched {self._calls} times — search no more. Pick the best "
                "sources from the results you already have and open them with 'browser', or "
                "conclude from what you have found.")}
        if self.max_calls is not None and self._attempts >= self.max_calls * _ATTEMPTS_PER_CALL:
            return {"ok": False, "error": (
                f"Tried {self._attempts} searches and stopped searching: almost none of them came "
                "back with anything. Work with what you have and say plainly in your answer that "
                "the web search was not returning results.")}

        n = max(1, min(args.max_results, _MAX_RESULTS))
        results, used, unavailable, reasons = await self._search(args.query, n, page)

        broadened_to = None
        if used and not results and page == 1:
            # A provider answered, with nothing. Try once with a simpler query before concluding —
            # over-specific phrasing (quotes, AND/OR, a stuffed Danish sentence) is the single most
            # common reason a real topic returns zero. Not on a later page: an empty page 3 means
            # the results ran out, not that the question was phrased badly.
            alt = _broaden(args.query)
            if alt:
                alt_results, alt_used, alt_unavailable, alt_reasons = await self._search(alt, n, page)
                for name in alt_unavailable:
                    if name not in unavailable:
                        unavailable.append(name)
                reasons = {**alt_reasons, **reasons}
                if alt_results:
                    results, used, broadened_to = alt_results, alt_used, alt

        if not used:
            # NOT an empty web. Naming who refused is the whole point: "0 results" and "every
            # engine refused me" can be the same bytes, and only one of them is evidence.
            engines = sorted({e for r in reasons.values() for e in getattr(r, "engines", [])})
            detail = "; ".join(f"{name}: {reasons[name]}" if name in reasons else name
                               for name in unavailable)
            out = {"ok": False, "providers_unavailable": list(unavailable), "query": args.query,
                   "error": (f"The web search could not be run — {detail}. This is NOT evidence "
                             "that nothing exists on the topic. Try again with different "
                             "wording, or say in your answer that the search could not be run.")}
            if engines:
                out["engines_unavailable"] = engines
            return out

        if self.seen_urls is not None:
            self.seen_urls.update(r["url"] for r in results if r["url"])
        self._record_sources(results)
        out: dict = {"ok": True, "query": args.query, "provider": used, "page": page,
                     "results": list(results)}
        notes = []
        if broadened_to:
            out["broadened_to"] = broadened_to
            notes.append(f"The original query returned nothing; these results are for the "
                         f"broader '{broadened_to}'.")
        if unavailable:
            # Say where these came from: a fallback is not the provider the person chose, and the
            # reader should weigh it accordingly.
            out["providers_unavailable"] = list(unavailable)
            notes.append(f"{', '.join(unavailable)} did not answer, so these results come from "
                         f"{used}.")
        if notes:
            out["note"] = " ".join(notes)
        if not results:
            # A provider answered and found nothing. That IS a result — but a thin one, so say
            # what usually causes it rather than letting the model read it as settled.
            out["hint"] = (
                f"No results on page {page} — the earlier pages hold everything found." if page > 1
                else "No results. The search answered, so this is a real 'nothing found' — usually "
                     "an over-specific query. Try 2–4 core terms, drop quotes and AND/OR, and try "
                     "English if the topic is international.")
        lost = sorted(getattr(results, "unavailable_engines", []) or [])
        if results and lost:
            # Some engines answered and some were refused. Better than nothing, and not the same
            # as a full search: an engine that survives a block often does so by serving a decoy
            # page rather than a CAPTCHA, so ten results from one engine can be ten results about
            # something else entirely. Say which engines are behind this, and which are missing.
            survived = sorted({r["engine"] for r in results if r.get("engine")})
            out["engines_unavailable"] = lost
            out["warning"] = (
                f"These results come from {', '.join(survived) or 'a subset of engines'} alone — "
                f"{', '.join(lost)} were blocked. Coverage is partial, and a single "
                "engine under load sometimes returns pages that do not match the query at all, so "
                "check that each result is actually about what you searched for.")
        if results:
            self._calls += 1              # you pay for a search that found something
            if self.cache is not None:
                self.cache[key] = out
        return out
