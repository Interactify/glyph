"""The quality bar is found by SEARCHING the web, not by asking a model to recall URLs.

The first version asked the utility model — typically a ~2B model — to list URLs from memory. It
returned nothing parseable, so "Researching what 'Diablo 2 resurrected' looks like…" was always
followed by "could not capture a reference". The search tool's own description warns against exactly
this: 'Prefer this over guessing URLs: search first to locate the right page'.
"""
import glyph.server as server


class _Search:
    """Stands in for SearchTool: records queries, returns canned results."""
    def __init__(self, results, ok=True):
        self.results, self.ok, self.queries = results, ok, []

    async def run(self, args):
        self.queries.append(args.query)
        if not self.ok:
            return {"ok": False, "error": "SearXNG unreachable"}
        return {"ok": True, "results": self.results}


def _wire(monkeypatch, search):
    import glyph.tools.search as st
    monkeypatch.setattr(st, "SearchTool", lambda *a, **k: search)
    monkeypatch.setattr(server, "_autopilot_log", lambda *a, **k: None)


async def test_it_searches_for_what_the_thing_looks_like(monkeypatch):
    s = _Search([{"url": "https://blizzardwatch.com/gallery/d2r/"},
                 {"url": "https://steamcommunity.com/app/1/screenshots/"}])
    _wire(monkeypatch, s)
    urls = await server._research_reference_urls("p1", "Diablo 2 resurrected")
    assert urls[0].startswith("https://")
    assert any("screenshot" in q.lower() for q in s.queries)      # asks to SEE it, not read about it


async def test_one_url_per_host(monkeypatch):
    """Six shots of the same site is a worse bar than three of three."""
    _wire(monkeypatch, _Search([{"url": "https://a.com/1"}, {"url": "https://a.com/2"},
                                {"url": "https://b.com/1"}, {"url": "https://c.com/1"}]))
    urls = await server._research_reference_urls("p1", "x")
    assert len({u.split("/")[2] for u in urls}) == len(urls)


async def test_it_stops_at_the_requested_count(monkeypatch):
    _wire(monkeypatch, _Search([{"url": f"https://h{i}.com/"} for i in range(9)]))
    assert len(await server._research_reference_urls("p1", "x", want=2)) == 2


async def test_junk_results_are_skipped(monkeypatch):
    _wire(monkeypatch, _Search([{"url": "not-a-url"}, {}, {"url": "https://ok.com/"}]))
    assert await server._research_reference_urls("p1", "x") == ["https://ok.com/"]


async def test_search_being_down_yields_nothing_rather_than_raising(monkeypatch):
    _wire(monkeypatch, _Search([], ok=False))
    assert await server._research_reference_urls("p1", "x") == []


async def test_no_llm_is_asked_to_remember_urls(monkeypatch):
    """Guard the regression itself: this path must not call a model."""
    import inspect
    src = inspect.getsource(server._research_reference_urls)
    assert "build_llm" not in src and "utility_model" not in src
    assert "SearchTool" in src
