import httpx

from glyph.tools.search import SearchTool, SearchArgs


def _tool(handler, base="http://searx.test"):
    def factory():
        return httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return SearchTool(base_url=base, client_factory=factory)


async def test_returns_parsed_results_capped_to_max():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["q"] = request.url.params.get("q")
        seen["format"] = request.url.params.get("format")
        seen["pageno"] = request.url.params.get("pageno")
        return httpx.Response(200, json={"results": [
            {"title": "DR TV", "url": "https://dr.dk/tv", "content": "Aftenens program ..."},
            {"title": "TV 2", "url": "https://tv2.dk/tv-guide", "content": "Se tv-guiden ..."},
            {"title": "Third", "url": "https://x", "content": "..."},
        ]})

    tool = _tool(handler)
    out = await tool.run(SearchArgs(query="tv i aften", max_results=2))

    assert seen == {"path": "/search", "q": "tv i aften", "format": "json", "pageno": "1"}
    assert out["ok"] is True
    assert len(out["results"]) == 2  # capped to max_results
    assert out["results"][0] == {"title": "DR TV", "url": "https://dr.dk/tv",
                                 "content": "Aftenens program ...", "engine": "searxng"}


async def test_unreachable_instance_is_a_helpful_error_not_a_crash():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    tool = _tool(handler, base="http://localhost:8888")
    out = await tool.run(SearchArgs(query="anything"))

    assert out["ok"] is False
    assert "localhost:8888" in out["error"]  # tells the user where/what to fix


async def test_max_calls_caps_searches_and_directs_to_conclude():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"results": [
            {"title": "A", "url": "https://a.dk", "content": "..."}]})

    tool = _tool(handler)
    tool.max_calls = 2
    assert (await tool.run(SearchArgs(query="q1")))["ok"] is True
    assert (await tool.run(SearchArgs(query="q2")))["ok"] is True
    out = await tool.run(SearchArgs(query="q3"))  # over the cap
    assert out["ok"] is False
    assert "search no more" in out["error"]


async def test_cache_serves_repeated_query_without_refetching_or_counting():
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(200, json={"results": [
            {"title": "A", "url": "https://a.dk", "content": "..."}]})

    tool = _tool(handler)
    tool.cache = {}
    tool.max_calls = 1  # only ONE real (uncached) search allowed
    r1 = await tool.run(SearchArgs(query="Same Query"))
    r2 = await tool.run(SearchArgs(query="same   query"))  # normalises to the same key
    assert r1["ok"] and r2["ok"]
    assert calls["n"] == 1               # second was a cache hit — no second HTTP call
    assert r1["results"] == r2["results"]
    # the cache hit did not consume the cap, but a genuinely NEW query is still capped
    r3 = await tool.run(SearchArgs(query="brand new query"))
    assert r3["ok"] is False and "search no more" in r3["error"]


async def test_seen_urls_records_result_urls_when_wired():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"results": [
            {"title": "A", "url": "https://a.dk/x", "content": "..."},
            {"title": "B", "url": "https://b.dk/y", "content": "..."},
        ]})

    tool = _tool(handler)
    seen: set = set()
    tool.seen_urls = seen
    await tool.run(SearchArgs(query="q"))
    assert seen == {"https://a.dk/x", "https://b.dk/y"}


# --- a search that found nothing must not cost the budget -------------------------------------
#
# Measured on a live instance while a research run was going: `longevity biomarkers 2025` returned
# 0 results with brave rate-limited and duckduckgo + startpage serving CAPTCHAs. Under the old
# accounting those five nothings spent the whole per-researcher budget, and the researcher was then
# told to "pick the best sources from the results you already have" — of which it had none.

def _empty(unresponsive=None):
    def handler(request: httpx.Request) -> httpx.Response:
        body = {"results": []}
        if unresponsive:
            body["unresponsive_engines"] = unresponsive
        return httpx.Response(200, json=body)
    return handler


async def test_a_search_that_found_nothing_does_not_spend_the_budget():
    tool = _tool(_empty())
    tool.max_calls = 2
    for _ in range(4):
        out = await tool.run(SearchArgs(query=f"nothing here {_}"))
        assert "search no more" not in (out.get("error") or ""), "fruitless searches locked it out"


async def test_a_productive_search_does_spend_it():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"results": [{"title": "A", "url": "https://a", "content": ""}]})
    tool = _tool(handler)
    tool.max_calls = 1
    assert (await tool.run(SearchArgs(query="q1")))["ok"] is True
    assert "search no more" in (await tool.run(SearchArgs(query="q2")))["error"]


async def test_blocked_engines_are_a_failure_not_an_empty_web():
    """SearXNG has no index of its own — it asks Brave/DuckDuckGo/Startpage on your behalf, and
    they throttle. `results: []` because every engine was refused looks identical to "nothing
    exists", and a researcher that reads it the second way concludes from its own weights."""
    tool = _tool(_empty([["brave", "Suspended: too many requests"], ["duckduckgo", "CAPTCHA"]]))
    out = await tool.run(SearchArgs(query="longevity biomarkers 2025"))

    assert out["ok"] is False
    assert "brave" in out["error"] and "duckduckgo" in out["error"]
    assert "not" in out["error"].lower()          # says this is not evidence of absence
    assert out["engines_unavailable"]


async def test_a_genuine_zero_result_says_so_and_suggests_broadening():
    tool = _tool(_empty())
    out = await tool.run(SearchArgs(query='"an exact phrase nobody wrote" AND obscure'))
    assert out["ok"] is True and out["results"] == []
    assert out.get("hint")


async def test_an_over_specific_query_is_broadened_once_and_retried():
    tried = []

    def handler(request: httpx.Request) -> httpx.Response:
        q = request.url.params.get("q")
        tried.append(q)
        if len(tried) == 1:
            return httpx.Response(200, json={"results": []})
        return httpx.Response(200, json={"results": [
            {"title": "A", "url": "https://a.dk", "content": "..."}]})

    tool = _tool(handler)
    out = await tool.run(SearchArgs(query='"longevity biomarkers" AND "42 year old man" OR sarcopenia'))
    assert len(tried) == 2, tried
    assert tried[1] != tried[0] and '"' not in tried[1] and " AND " not in tried[1]
    assert out["ok"] is True and out["results"]
    assert out.get("broadened_to") == tried[1]


async def test_nothing_is_broadened_when_there_is_nothing_to_simplify():
    tried = []

    def handler(request: httpx.Request) -> httpx.Response:
        tried.append(request.url.params.get("q"))
        return httpx.Response(200, json={"results": []})

    tool = _tool(handler)
    await tool.run(SearchArgs(query="rapamycin dosing"))
    assert tried == ["rapamycin dosing"], "a retry of the identical query buys nothing"


async def test_an_empty_answer_is_not_cached():
    """Engines come back. Caching 'nothing' would make one blocked minute look like a settled fact
    for the rest of the run, for every sub-question that asks the same thing."""
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(200, json={"results": []})

    tool = _tool(handler)
    tool.cache = {}
    await tool.run(SearchArgs(query="same query"))
    before = calls["n"]
    await tool.run(SearchArgs(query="same query"))
    assert calls["n"] > before and tool.cache == {}


async def test_a_search_that_never_works_still_stops_eventually():
    """Refunding must not hand back an unbounded loop: if every attempt comes back empty the tool
    still has to say so and stop, rather than let a researcher search forever."""
    tool = _tool(_empty([["duckduckgo", "CAPTCHA"]]))
    tool.max_calls = 2
    outs = [await tool.run(SearchArgs(query=f"q{i}")) for i in range(20)]
    assert any("stopped searching" in (o.get("error") or "") for o in outs)


async def test_results_from_a_single_surviving_engine_say_so():
    """Enabling a fallback engine keeps research working when the defaults are throttled — but it
    also turns "0 results, engines blocked" (honest) into "10 results from one engine" (looks
    complete). Measured: with brave/duckduckgo/startpage all refusing, bing answered one query
    with ten relevant pages and another with ten pages about reading strategies. So when engines
    were lost, the results say how thin they are."""
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "results": [{"title": "A", "url": "https://a", "content": "", "engine": "bing"}],
            "unresponsive_engines": [["brave", "too many requests"], ["duckduckgo", "CAPTCHA"]]})

    tool = _tool(handler)
    out = await tool.run(SearchArgs(query="q"))
    assert out["ok"] is True and out["results"]
    assert out["engines_unavailable"] == ["brave", "duckduckgo"]
    assert "bing" in out["warning"] and "brave" in out["warning"]


async def test_a_clean_search_carries_no_warning():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"results": [
            {"title": "A", "url": "https://a", "content": "", "engine": "google"}]})

    tool = _tool(handler)
    out = await tool.run(SearchArgs(query="q"))
    assert "warning" not in out and "engines_unavailable" not in out


# ---- a fallback provider -----------------------------------------------------
# Measured 2026-09-01 from one machine, one IP, one minute: SearXNG reported brave "Suspended: too
# many requests", duckduckgo "CAPTCHA", startpage "Suspended: CAPTCHA" and returned nothing — while
# a real Chromium got ten relevant results from duckduckgo and startpage. The block is on SearXNG's
# scraper fingerprint, not on the IP, so another provider genuinely answers what the engines
# refused. The browser is no longer a special fallback wired into SearXNG: it is one provider of
# the layer (glyph/search), running in a container, and these are the same guarantees over it.

_BLOCKED = {"results": [], "unresponsive_engines": [["duckduckgo", "CAPTCHA"],
                                                    ["brave", "Suspended: too many requests"]]}


def _blocked_handler(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json=_BLOCKED)


def _hits(n=2):
    return [{"title": f"Hit {i}", "url": f"https://example.com/{i}", "content": "snippet"}
            for i in range(n)]


class _Browser:
    name = "browser"

    def __init__(self, answer):
        self.answer, self.used = answer, []

    async def search(self, query, n, page):
        self.used.append(query)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def _searxng_then(handler, browser, base="http://searx.test"):
    from glyph.search import SearxngProvider
    factory = lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler))  # noqa: E731
    return SearchTool(providers=[SearxngProvider(base, client_factory=factory), browser])


async def test_the_browser_answers_when_every_engine_refused():
    out = await _searxng_then(_blocked_handler, _Browser(_hits(2))).run(
        SearchArgs(query="rapamycin longevity trial"))

    assert out["ok"] is True and out["provider"] == "browser"
    assert [r["url"] for r in out["results"]] == ["https://example.com/0", "https://example.com/1"]
    assert "searxng" in out["note"] and out["providers_unavailable"] == ["searxng"]  # said out loud


async def test_the_browser_is_not_used_when_the_engines_answered():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"results": [
            {"title": "T", "url": "https://a", "content": "c"}]})

    browser = _Browser(_hits(1))
    out = await _searxng_then(handler, browser).run(SearchArgs(query="q"))
    assert out["ok"] is True and browser.used == []


async def test_a_browser_that_finds_nothing_after_refused_engines_is_an_empty_answer():
    """The browser ANSWERED: an empty page from it is an answer, not a failure — but it is marked
    as coming from the fallback, and the empty answer carries the hint."""
    out = await _searxng_then(_blocked_handler, _Browser([])).run(SearchArgs(query="q"))
    assert out["ok"] is True and out["results"] == [] and out["provider"] == "browser"
    assert out.get("hint") and out["providers_unavailable"] == ["searxng"]


async def test_a_browser_that_is_down_too_leaves_the_honest_failure_standing():
    from glyph.search import ProviderUnavailable
    out = await _searxng_then(_blocked_handler,
                              _Browser(ProviderUnavailable("not running"))).run(SearchArgs(query="q"))
    assert out["ok"] is False
    assert "NOT evidence that nothing exists" in out["error"]
    assert out["engines_unavailable"] == ["brave", "duckduckgo"]


async def test_a_browser_that_breaks_does_not_break_the_search():
    out = await _searxng_then(_blocked_handler,
                              _Browser(RuntimeError("chromium would not start"))).run(
        SearchArgs(query="q"))
    assert out["ok"] is False and "engines" in out["error"]


async def test_the_browser_also_answers_when_searxng_itself_is_down():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    out = await _searxng_then(handler, _Browser(_hits(1)), base="http://localhost:8888").run(
        SearchArgs(query="q"))
    assert out["ok"] is True and out["results"][0]["url"] == "https://example.com/0"


async def test_browser_results_join_the_browse_allowlist_and_cost_a_search():
    tool = _searxng_then(_blocked_handler, _Browser(_hits(2)))
    tool.seen_urls = set()
    tool.max_calls = 3
    await tool.run(SearchArgs(query="q"))
    assert tool.seen_urls == {"https://example.com/0", "https://example.com/1"}
    assert tool._calls == 1        # it found something, so it is paid for


def test_a_duckduckgo_redirect_is_unwrapped_to_the_real_url():
    # Every link on lite.duckduckgo.com is a /l/?uddg= redirect. Left wrapped, the browse allowlist
    # and every citation would point at duckduckgo instead of the source.
    from glyph.search.ddg import unwrap_ddg
    assert unwrap_ddg(
        "https://duckduckgo.com/l/?uddg=https%3A%2F%2Fclinicaltrials.gov%2Fstudy%2FNCT04488601"
        "&rut=8f9cf58b5688781b572e1f3b7a067ede") == "https://clinicaltrials.gov/study/NCT04488601"
    assert unwrap_ddg("https://example.com/a?b=1") == "https://example.com/a?b=1"
    assert unwrap_ddg("https://duckduckgo.com/l/?rut=x") == "https://duckduckgo.com/l/?rut=x"
    assert unwrap_ddg("") == ""
