"""One search layer: a browser service, SearXNG or Brave — chosen once, the others as fallbacks.

The person's Mac got browser windows from the old fallback (a headful Chromium started on the HOST),
and SearXNG's scraper is refused by the engines. Search now goes through providers behind one
interface; the browser lives in a container (Task 6) and this side is only its HTTP client. Brave is
an option with a key, never a requirement. Every test here uses a fake transport — no network, no
Docker, no browser.
"""
import importlib
import json
from pathlib import Path

import httpx
import pytest

from glyph.search import (BraveProvider, BrowserServiceProvider, ProviderUnavailable,
                          SearxngProvider, build_providers, search)
from glyph.tools.search import SearchArgs, SearchTool

BACKEND = Path(__file__).resolve().parents[2] / "backend" / "glyph"


def _factory(handler):
    return lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler))


class _Fake:
    """A provider that answers from a script: a list of hits, or an exception to raise."""

    def __init__(self, name, answer):
        self.name, self.answer, self.calls = name, answer, []

    async def search(self, query, n, page):
        self.calls.append((query, n, page))
        if isinstance(self.answer, Exception):
            raise self.answer
        return list(self.answer)


def _hit(i=0, engine="x"):
    return {"title": f"Hit {i}", "url": f"https://example.com/{i}", "content": "c", "engine": engine}


# ---- the layer: order and fallback -------------------------------------------------------------

async def test_the_first_provider_that_answers_is_used_and_the_rest_are_not_asked():
    a, b = _Fake("browser", [_hit(0)]), _Fake("searxng", [_hit(1)])
    results, used, unavailable = await search("q", 5, 1, [a, b])
    assert used == "browser" and unavailable == []
    assert [r["url"] for r in results] == ["https://example.com/0"]
    assert b.calls == []


async def test_an_unavailable_provider_falls_through_to_the_next():
    a = _Fake("browser", ProviderUnavailable("no container"))
    b = _Fake("searxng", [_hit(1)])
    results, used, unavailable = await search("q", 5, 1, [a, b])
    assert used == "searxng" and unavailable == ["browser"]
    assert results[0]["url"] == "https://example.com/1"


async def test_an_empty_answer_is_an_answer_not_a_reason_to_fall_back():
    a, b = _Fake("browser", []), _Fake("searxng", [_hit(1)])
    results, used, unavailable = await search("q", 5, 1, [a, b])
    assert (results, used, unavailable) == ([], "browser", [])
    assert b.calls == []


async def test_nothing_answered_says_which_providers_were_down_and_why():
    reasons = {}
    a = _Fake("browser", ProviderUnavailable("no container"))
    b = _Fake("searxng", ProviderUnavailable("blocked", engines=["duckduckgo"]))
    results, used, unavailable = await search("q", 5, 1, [a, b], reasons=reasons)
    assert (results, used, unavailable) == ([], "", ["browser", "searxng"])
    assert reasons["searxng"].engines == ["duckduckgo"]


async def test_a_provider_that_crashes_counts_as_unavailable_not_as_a_crash():
    a = _Fake("browser", RuntimeError("bug"))
    b = _Fake("searxng", [_hit(1)])
    _, used, unavailable = await search("q", 5, 1, [a, b])
    assert used == "searxng" and unavailable == ["browser"]


async def test_the_layer_holds_every_provider_to_the_result_shape_and_the_count():
    a = _Fake("browser", [{"title": "T", "url": "https://a", "content": "x" * 900},
                          {"title": "no url"}, _hit(1), _hit(2)])
    results, _, _ = await search("q", 2, 1, [a])
    assert results[0] == {"title": "T", "url": "https://a", "content": "x" * 500, "engine": "browser"}
    assert [r["url"] for r in results] == ["https://a", "https://example.com/1"]


async def test_paging_passes_through_to_the_provider():
    a = _Fake("brave", [_hit(0)])
    await search("rapamycin", 7, 3, [a])
    assert a.calls == [("rapamycin", 7, 3)]


# ---- which providers exist, and in what order ---------------------------------------------------

_ALL = {"search_browser_url": "http://localhost:8890", "searxng_url": "http://localhost:8888",
        "brave_api_key": "k"}


def test_the_chosen_provider_goes_first_then_the_others_in_a_fixed_order():
    assert [p.name for p in build_providers({**_ALL, "search_provider": "browser"})] == [
        "browser", "searxng", "brave"]
    assert [p.name for p in build_providers({**_ALL, "search_provider": "searxng"})] == [
        "searxng", "browser", "brave"]
    assert [p.name for p in build_providers({**_ALL, "search_provider": "brave"})] == [
        "brave", "browser", "searxng"]


def test_the_default_is_the_browser():
    assert build_providers(_ALL)[0].name == "browser"


def test_brave_is_skipped_without_a_key_even_when_chosen():
    names = [p.name for p in build_providers({**_ALL, "brave_api_key": "", "search_provider": "brave"})]
    assert names == ["browser", "searxng"]


def test_a_provider_without_an_address_is_skipped():
    assert [p.name for p in build_providers({"searxng_url": "http://sx"})] == ["searxng"]
    assert build_providers({}) == []


# ---- the browser service's client (Task 6 serves this contract) --------------------------------

async def test_the_browser_service_is_asked_over_http_with_query_count_and_page():
    seen = {}

    def handler(request):
        seen["method"], seen["url"] = request.method, str(request.url)
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"results": [
            {"title": "A", "url": "https://duckduckgo.com/l/?uddg=https%3A%2F%2Fa.org%2Fx",
             "content": "snip", "engine": "duckduckgo"}], "challenged": False})

    p = BrowserServiceProvider("http://localhost:8890/", client_factory=_factory(handler))
    out = await p.search("rapamycin", 6, 2)
    assert seen == {"method": "POST", "url": "http://localhost:8890/search",
                    "body": {"query": "rapamycin", "n": 6, "page": 2}}
    assert out == [{"title": "A", "url": "https://a.org/x", "content": "snip", "engine": "duckduckgo"}]


def test_the_browser_service_waits_twenty_seconds():
    p = BrowserServiceProvider("http://localhost:8890")
    assert p.timeout == 20


async def test_a_browser_service_that_is_not_running_is_unavailable():
    def handler(request):
        raise httpx.ConnectError("refused", request=request)

    # A fallback (not the chosen provider) is not restarted, so its message names where it looked;
    # the chosen one's restart and message are tested below (item 4).
    p = BrowserServiceProvider("http://localhost:8890", client_factory=_factory(handler),
                               autostart=False)
    with pytest.raises(ProviderUnavailable) as exc:
        await p.search("q", 5, 1)
    assert "localhost:8890" in str(exc.value)


async def test_a_challenged_browser_is_unavailable_not_an_empty_web():
    def handler(request):
        return httpx.Response(200, json={"results": [], "challenged": True})

    p = BrowserServiceProvider("http://localhost:8890", client_factory=_factory(handler))
    with pytest.raises(ProviderUnavailable) as exc:
        await p.search("q", 5, 1)
    assert "challenge" in str(exc.value).lower()


# ---- SearXNG ------------------------------------------------------------------------------------

async def test_searxng_is_asked_for_the_page():
    seen = {}

    def handler(request):
        seen.update(dict(request.url.params))
        return httpx.Response(200, json={"results": [{"title": "A", "url": "https://a", "content": ""}]})

    p = SearxngProvider("http://sx", client_factory=_factory(handler))
    await p.search("q", 5, 3)
    assert seen == {"q": "q", "format": "json", "pageno": "3"}


async def test_searxng_whose_engines_all_refused_is_unavailable_and_names_them():
    def handler(request):
        return httpx.Response(200, json={"results": [], "unresponsive_engines": [
            ["brave", "Suspended: too many requests"], ["duckduckgo", "CAPTCHA"]]})

    p = SearxngProvider("http://sx", client_factory=_factory(handler))
    with pytest.raises(ProviderUnavailable) as exc:
        await p.search("q", 5, 1)
    assert exc.value.engines == ["brave", "duckduckgo"]


async def test_searxng_whose_engines_all_answered_nothing_is_an_empty_answer():
    p = SearxngProvider("http://sx", client_factory=_factory(
        lambda r: httpx.Response(200, json={"results": []})))
    assert await p.search("q", 5, 1) == []


# ---- Brave --------------------------------------------------------------------------------------

async def test_brave_sends_the_key_the_count_and_the_page_as_an_offset():
    seen = {}

    def handler(request):
        seen["host"], seen["path"] = request.url.host, request.url.path
        seen["params"] = dict(request.url.params)
        seen["token"] = request.headers.get("X-Subscription-Token")
        return httpx.Response(200, json={"web": {"results": [
            {"title": "A", "url": "https://a.org", "description": "the <strong>real</strong> thing"}]}})

    p = BraveProvider("secret-key", client_factory=_factory(handler))
    out = await p.search("rapamycin", 12, 3)
    assert seen == {"host": "api.search.brave.com", "path": "/res/v1/web/search",
                    "params": {"q": "rapamycin", "count": "12", "offset": "2"}, "token": "secret-key"}
    assert out == [{"title": "A", "url": "https://a.org", "content": "the real thing", "engine": "brave"}]


async def test_brave_refusing_the_key_is_unavailable():
    p = BraveProvider("bad", client_factory=_factory(lambda r: httpx.Response(401, json={})))
    with pytest.raises(ProviderUnavailable) as exc:
        await p.search("q", 5, 1)
    assert "key" in str(exc.value).lower()


# ---- the tool over the layer --------------------------------------------------------------------

async def test_the_tool_names_the_provider_that_answered_and_the_ones_that_did_not():
    tool = SearchTool(providers=[_Fake("browser", ProviderUnavailable("no container")),
                                 _Fake("searxng", [_hit(0)])])
    out = await tool.run(SearchArgs(query="q"))
    assert out["ok"] is True and out["provider"] == "searxng"
    assert out["providers_unavailable"] == ["browser"]
    assert "browser" in out["note"]


async def test_the_tool_passes_the_page_and_defaults_to_eight_results():
    a = _Fake("browser", [_hit(0)])
    tool = SearchTool(providers=[a])
    out = await tool.run(SearchArgs(query="q", page=2))
    assert a.calls == [("q", 8, 2)] and out["page"] == 2


def test_the_tool_allows_up_to_twenty_results():
    assert SearchArgs(query="q").max_results == 8


async def test_the_tool_caps_the_count_at_twenty():
    a = _Fake("browser", [_hit(0)])
    await SearchTool(providers=[a]).run(SearchArgs(query="q", max_results=99))
    assert a.calls[0][1] == 20


async def test_a_later_page_is_cached_apart_from_the_first():
    a = _Fake("browser", [_hit(0)])
    tool = SearchTool(providers=[a])
    tool.cache = {}
    await tool.run(SearchArgs(query="q"))
    await tool.run(SearchArgs(query="q", page=2))
    assert [c[2] for c in a.calls] == [1, 2]


async def test_cache_distinguishes_requested_result_counts():
    provider = _Fake("browser", [_hit(i) for i in range(8)])
    tool = SearchTool(providers=[provider])
    tool.cache = {}

    eight = await tool.run(SearchArgs(query="q", max_results=8))
    two = await tool.run(SearchArgs(query="q", max_results=2))

    assert len(eight["results"]) == 8
    assert len(two["results"]) == 2
    assert [c[1] for c in provider.calls] == [8, 2]


async def test_an_empty_later_page_is_not_broadened():
    a = _Fake("browser", [])
    await SearchTool(providers=[a]).run(SearchArgs(query='"exact phrase" AND more', page=2))
    assert len(a.calls) == 1


async def test_every_provider_down_is_the_honest_failure_naming_each():
    tool = SearchTool(providers=[
        _Fake("browser", ProviderUnavailable("the search browser is not running")),
        _Fake("searxng", ProviderUnavailable("engines refused", engines=["duckduckgo"]))])
    out = await tool.run(SearchArgs(query="q"))
    assert out["ok"] is False
    assert out["providers_unavailable"] == ["browser", "searxng"]
    assert out["engines_unavailable"] == ["duckduckgo"]
    assert "NOT evidence that nothing exists" in out["error"]
    assert "browser" in out["error"] and "searxng" in out["error"]


async def test_no_provider_configured_is_said_plainly():
    out = await SearchTool(providers=[]).run(SearchArgs(query="q"))
    assert out["ok"] is False and "Settings" in out["error"]


# ---- the host launcher is gone ------------------------------------------------------------------

def test_the_host_search_launcher_no_longer_exists():
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("glyph.tools.browser_search")


def test_no_search_code_can_start_playwright():
    files = [BACKEND / "tools" / "search.py", *sorted((BACKEND / "search").glob("*.py"))]
    for f in files:
        assert "playwright" not in f.read_text().lower(), f


def test_the_server_no_longer_wires_a_host_browser_into_search():
    src = (BACKEND / "server.py").read_text()
    assert "_with_browser_fallback" not in src and "BrowserSearch" not in src


async def test_a_search_with_every_provider_down_launches_nothing(monkeypatch):
    """The old fallback started Chromium on the host exactly when the engines refused. Now the
    same situation must end in the honest failure with no browser started at all."""
    import playwright.async_api as pw_api

    def _forbidden(*a, **k):
        raise AssertionError("a search tried to start Playwright on the host")
    monkeypatch.setattr(pw_api, "async_playwright", _forbidden)

    def down(request):
        raise httpx.ConnectError("refused", request=request)

    providers = build_providers({**_ALL, "brave_api_key": ""}, client_factory=_factory(down))
    out = await SearchTool(providers=providers).run(SearchArgs(query="q"))
    assert out["ok"] is False and out["providers_unavailable"] == ["browser", "searxng"]


def test_the_ddg_unwrapping_is_kept_for_the_container():
    from glyph.search.ddg import EXTRACT_JS, LITE_URL, unwrap_ddg
    assert unwrap_ddg("https://duckduckgo.com/l/?uddg=https%3A%2F%2Fx.org%2Fa&rut=1") == "https://x.org/a"
    assert "result-link" in EXTRACT_JS and "lite.duckduckgo.com" in LITE_URL


# ---- settings: the provider choice, the browser's address, Brave's key (masked) -----------------

_SKEYS = ("search_provider", "search_browser_url", "brave_api_key", "searxng_url")


@pytest.fixture
def settings_client(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from glyph import server
    for k in _SKEYS:
        monkeypatch.setitem(server.LLM_SETTINGS, k, server.LLM_SETTINGS.get(k))
    monkeypatch.setattr(server.config, "DB_PATH", str(tmp_path / "s.db"))
    return server, lambda: TestClient(server.app)


def test_search_settings_default_to_the_browser_service(settings_client):
    server, client = settings_client
    with client() as c:
        s = c.get("/api/settings").json()
    assert s["search_provider"] == "browser"
    assert s["search_browser_url"] == "http://localhost:8890"
    assert s["brave_api_key"] == "" and s["brave_api_key_set"] is False


def test_the_brave_key_is_never_sent_back_and_a_save_of_the_mask_keeps_it(settings_client):
    server, client = settings_client
    with client() as c:
        body = c.get("/api/settings").json()
        body.update(search_provider="brave", brave_api_key="real-secret",
                    search_browser_url="http://10.0.0.5:8890")
        assert c.put("/api/settings", json=body).json()["ok"] is True
        shown = c.get("/api/settings").json()
        assert "real-secret" not in json.dumps(shown)
        assert shown["brave_api_key_set"] is True and shown["brave_api_key"]
        # The Settings screen saves the whole form back — mask included. That must keep the key.
        assert c.put("/api/settings", json=shown).json()["ok"] is True
        assert server.LLM_SETTINGS["brave_api_key"] == "real-secret"
        # ...and an explicitly emptied field clears it.
        c.put("/api/settings", json={**shown, "brave_api_key": ""})
        assert server.LLM_SETTINGS["brave_api_key"] == ""


def test_search_settings_survive_a_restart(settings_client):
    server, client = settings_client
    with client() as c:
        body = c.get("/api/settings").json()
        body.update(search_provider="searxng", brave_api_key="k2",
                    search_browser_url="http://box:8890")
        c.put("/api/settings", json=body)
    for k, v in (("search_provider", "browser"), ("brave_api_key", ""),
                 ("search_browser_url", "http://localhost:8890")):
        server.LLM_SETTINGS[k] = v                        # forget them, as a restart would
    with client() as c:                                   # same database: the LOAD path runs
        c.get("/api/settings")
    assert (server.LLM_SETTINGS["search_provider"], server.LLM_SETTINGS["brave_api_key"],
            server.LLM_SETTINGS["search_browser_url"]) == ("searxng", "k2", "http://box:8890")


def test_a_client_that_does_not_know_the_search_fields_leaves_them_alone(settings_client):
    server, client = settings_client
    with client() as c:
        body = c.get("/api/settings").json()
        body.update(search_provider="brave", brave_api_key="k3")
        c.put("/api/settings", json=body)
        old = {k: v for k, v in body.items()
               if k not in ("search_provider", "brave_api_key", "search_browser_url")}
        c.put("/api/settings", json=old)
    assert server.LLM_SETTINGS["search_provider"] == "brave"
    assert server.LLM_SETTINGS["brave_api_key"] == "k3"


def test_an_unknown_provider_is_refused(settings_client):
    server, client = settings_client
    with client() as c:
        body = c.get("/api/settings").json()
        body["search_provider"] = "google"
        assert c.put("/api/settings", json=body).status_code == 422


def test_the_registry_search_tool_uses_the_configured_layer(settings_client, monkeypatch):
    server, _ = settings_client
    monkeypatch.setitem(server.LLM_SETTINGS, "search_provider", "searxng")
    monkeypatch.setitem(server.LLM_SETTINGS, "brave_api_key", "k")
    tool = server.build_registry().get("search")
    assert [p.name for p in tool.providers] == ["searxng", "browser", "brave"]


async def test_a_challenged_browser_is_unavailable_even_if_it_sent_rows():
    # `challenged` means the engine refused the browser; whatever rows came along are not its answer.
    def handler(request):
        return httpx.Response(200, json={"results": [{"title": "x", "url": "https://x.org"}],
                                         "challenged": True})

    p = BrowserServiceProvider("http://localhost:8890", client_factory=_factory(handler))
    with pytest.raises(ProviderUnavailable):
        await p.search("q", 5, 1)


# ---- paging past a provider's last page (final review, item 6) ---------------------------------
#
# Page 6 of the browser service used to come back as a 422 → "unavailable" → the NEXT provider's
# page 6: somebody else's results presented as more of the same search. Past its last page a
# provider has no more results, which is an answer ([]), never a reason to switch.

def _never_called(request):
    raise AssertionError(f"a page past the last must not be asked for: {request.url}")


def test_the_browser_providers_last_page_is_the_services():
    from glyph.search.providers import BROWSER_MAX_PAGE
    service = (BACKEND.parents[1] / "search-browser" / "service.py").read_text()
    assert f"MAX_PAGE = {BROWSER_MAX_PAGE} " in service


async def test_the_browser_service_past_its_last_page_is_no_more_results():
    from glyph.search.providers import BROWSER_MAX_PAGE
    p = BrowserServiceProvider("http://localhost:8890", client_factory=_factory(_never_called))
    assert await p.search("q", 5, BROWSER_MAX_PAGE + 1) == []


async def test_the_browser_service_is_still_asked_for_its_last_page():
    seen = []

    def handler(request):
        seen.append(json.loads(request.content)["page"])
        return httpx.Response(200, json={"results": [], "challenged": False})

    p = BrowserServiceProvider("http://localhost:8890", client_factory=_factory(handler))
    assert await p.search("q", 5, 5) == []
    assert seen == [5]


async def test_brave_past_its_last_page_is_no_more_results():
    p = BraveProvider("k", client_factory=_factory(_never_called))
    assert await p.search("q", 5, 11) == []


async def test_brave_is_still_asked_for_its_tenth_page():
    seen = {}

    def handler(request):
        seen.update(dict(request.url.params))
        return httpx.Response(200, json={"web": {"results": []}})

    p = BraveProvider("k", client_factory=_factory(handler))
    assert await p.search("q", 5, 10) == []
    assert seen["offset"] == "9"


async def test_paging_past_the_browsers_last_page_does_not_switch_providers():
    """The layer: a provider that answers [] is used — the fallback is never asked for its page 6."""
    fallback = _Fake("searxng", [_hit(0)])
    browser = BrowserServiceProvider("http://localhost:8890", client_factory=_factory(_never_called))
    results, used, unavailable = await search("q", 5, 6, [browser, fallback])
    assert (list(results), used, unavailable) == ([], "browser", [])
    assert fallback.calls == []


# ---- a search browser that does not answer is started again (final review, item 4) --------------

@pytest.fixture
def fake_ensure(monkeypatch):
    """The browser provider's restart, recorded instead of reaching Docker; the throttle's clock
    starts from nothing for every test."""
    from glyph.search import providers as prov
    calls = []

    async def ensure(run=None, *, provider="browser", url=None):
        calls.append({"provider": provider, "url": url})
        return "started"
    monkeypatch.setattr(prov, "_last_restart", None)
    monkeypatch.setattr(prov, "_ensure_search_browser", lambda: ensure)
    return calls


async def _settle():
    import asyncio
    for _ in range(5):
        await asyncio.sleep(0)


def _refused(request):
    raise httpx.ConnectError("refused", request=request)


async def test_a_browser_that_does_not_answer_is_started_again_in_the_background(fake_ensure):
    p = BrowserServiceProvider("http://localhost:8890", client_factory=_factory(_refused))
    with pytest.raises(ProviderUnavailable):
        await p.search("q", 5, 1)
    await _settle()
    assert fake_ensure == [{"provider": "browser", "url": "http://localhost:8890"}]


async def test_the_restart_is_tried_at_most_once_every_five_minutes(fake_ensure, monkeypatch):
    from glyph.search import providers as prov
    now = [1000.0]
    monkeypatch.setattr(prov, "_clock", lambda: now[0])
    p = BrowserServiceProvider("http://localhost:8890", client_factory=_factory(_refused))
    for _ in range(3):
        with pytest.raises(ProviderUnavailable):
            await p.search("q", 5, 1)
    await _settle()
    assert len(fake_ensure) == 1
    now[0] += prov.RESTART_EVERY_S - 1
    with pytest.raises(ProviderUnavailable):
        await p.search("q", 5, 1)
    await _settle()
    assert len(fake_ensure) == 1
    now[0] += 2
    with pytest.raises(ProviderUnavailable):
        await p.search("q", 5, 1)
    await _settle()
    assert len(fake_ensure) == 2
    assert prov.RESTART_EVERY_S == 300


async def test_a_busy_or_challenged_browser_is_not_restarted(fake_ensure):
    for handler in (lambda r: httpx.Response(503, json={}),
                    lambda r: httpx.Response(200, json={"results": [], "challenged": True})):
        p = BrowserServiceProvider("http://localhost:8890", client_factory=_factory(handler))
        with pytest.raises(ProviderUnavailable):
            await p.search("q", 5, 1)
    await _settle()
    assert fake_ensure == []


async def test_the_message_says_what_is_true_and_names_the_provider_used_meanwhile(fake_ensure):
    browser = BrowserServiceProvider("http://localhost:8890", client_factory=_factory(_refused))
    reasons = {}
    results, used, unavailable = await search("q", 5, 1, [browser, _Fake("searxng", [_hit(0)])],
                                              reasons=reasons)
    assert used == "searxng" and unavailable == ["browser"]
    assert str(reasons["browser"]) == (
        "The search browser did not answer — Glyph is trying to start it (it needs Docker "
        "running); searching with searxng meanwhile.")


async def test_with_nothing_to_fall_back_to_the_message_promises_no_other_search(fake_ensure):
    browser = BrowserServiceProvider("http://localhost:8890", client_factory=_factory(_refused))
    reasons = {}
    await search("q", 5, 1, [browser], reasons=reasons)
    msg = str(reasons["browser"])
    assert msg.startswith("The search browser did not answer — Glyph is trying to start it "
                          "(it needs Docker running)")
    assert "searching with" not in msg


async def test_a_fallback_browser_behind_another_chosen_provider_is_not_started(fake_ensure):
    """With SearXNG chosen, the browser is only a fallback: an earlier ruling says nothing starts
    it then, and a message about starting it would be untrue."""
    providers = build_providers({"search_provider": "searxng", "searxng_url": "http://sx",
                                 "search_browser_url": "http://localhost:8890"},
                                client_factory=_factory(_refused))
    reasons = {}
    await search("q", 5, 1, providers, reasons=reasons)
    await _settle()
    assert fake_ensure == []
    assert "trying to start" not in str(reasons["browser"])
