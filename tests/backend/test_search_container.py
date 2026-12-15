"""The search browser: a container Glyph builds and starts itself, and the service inside it.

No Docker, no Playwright, no network here. The Docker CLI is an injected fake runner (exactly as
`test_searxng_autostart.py` does it); the service's reading of DuckDuckGo lite is tested on saved HTML
fixtures, and its one-browser / one-query-at-a-time / paced / restart-on-crash behaviour on a fake
browser session.
"""
from __future__ import annotations

import asyncio
import importlib.util
import os
import sys
import threading
import time

import pytest

from glyph import config
from glyph.search import container
from glyph.search.container import ensure_search_browser

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures", "search_browser")
SERVICE_DIR = os.path.join(config.GLYPH_ROOT, "search-browser")


def _fixture(name: str) -> str:
    with open(os.path.join(FIXTURES, name), encoding="utf-8") as fh:
        return fh.read()


def _load_service():
    spec = importlib.util.spec_from_file_location("glyph_search_browser_service",
                                                  os.path.join(SERVICE_DIR, "service.py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod        # dataclasses look their module up while the class is built
    spec.loader.exec_module(mod)
    return mod


service = _load_service()


# ---- ensure_search_browser: the Docker commands, with a fake runner --------------------------------

class FakeRunner:
    """Records docker commands; replays scripted (rc, out) by the longest matching command prefix."""

    def __init__(self, results):
        self.results = {tuple(k): v for k, v in results.items()}
        self.calls = []

    async def __call__(self, args):
        self.calls.append(list(args))
        for k in sorted(self.results, key=len, reverse=True):
            if tuple(args[:len(k)]) == k:
                return self.results[k]
        return (0, "")

    def verbs(self):
        return [" ".join(c[1:3]) if c[1] in ("image",) else c[1] for c in self.calls]


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setattr(config, "SEARCH_BROWSER_AUTOSTART", True)
    monkeypatch.setattr(config, "SEARCH_BROWSER_CONTAINER", "glyph-search-browser")
    monkeypatch.setattr(config, "SEARCH_BROWSER_IMAGE", "glyph-search-browser")
    monkeypatch.setattr(config, "SEARCH_BROWSER_PORT", "8890")


def _image():
    return f"glyph-search-browser:{container.context_tag()}"


async def test_autostart_off_makes_no_docker_calls(monkeypatch):
    monkeypatch.setattr(config, "SEARCH_BROWSER_AUTOSTART", False)
    run = FakeRunner({})
    assert await ensure_search_browser(run=run) == "disabled"
    assert run.calls == []


async def test_the_test_suite_never_autostarts_it():
    # conftest's autouse fixture: an app lifespan in any test must not reach Docker.
    assert config.SEARCH_BROWSER_AUTOSTART is False


@pytest.mark.parametrize("provider", ["searxng", "brave"])
async def test_another_search_provider_chosen_means_it_is_not_started(enabled, provider):
    run = FakeRunner({})
    assert await ensure_search_browser(run=run, provider=provider) == "disabled"
    assert run.calls == []


async def test_docker_down_tries_nothing_else(enabled):
    run = FakeRunner({("docker", "info"): (1, "Cannot connect to the Docker daemon")})
    assert await ensure_search_browser(run=run) == "docker-down"
    assert run.calls == [["docker", "info"]]


async def test_first_run_builds_the_image_then_runs_it_on_loopback_only(enabled):
    run = FakeRunner({
        ("docker", "image", "inspect"): (1, "No such image"),
        ("docker", "inspect"): (1, "No such object: glyph-search-browser"),
        ("docker", "run"): (0, "deadbeef"),
    })
    assert await ensure_search_browser(run=run) == "created"
    build = next(c for c in run.calls if c[1] == "build")
    assert build == ["docker", "build", "-t", _image(), SERVICE_DIR]
    docker_run = next(c for c in run.calls if c[1] == "run")
    assert docker_run == ["docker", "run", "-d", "--name", "glyph-search-browser",
                          "--init", "--restart", "unless-stopped",
                          "-p", "127.0.0.1:8890:8890", "--shm-size=1g", _image()]
    # Every published port is bound to loopback — nothing else on the network can reach it.
    ports = [docker_run[i + 1] for i, a in enumerate(docker_run) if a == "-p"]
    assert ports and all(p.startswith("127.0.0.1:") for p in ports)
    assert run.verbs() == ["info", "image inspect", "build", "inspect", "run"]


async def test_an_existing_container_on_the_current_image_is_started_not_rebuilt(enabled):
    run = FakeRunner({
        ("docker", "image", "inspect"): (0, "[{...}]"),
        ("docker", "inspect"): (0, _image() + "\n"),
        ("docker", "start"): (0, "glyph-search-browser"),
    })
    assert await ensure_search_browser(run=run) == "started"
    assert run.verbs() == ["info", "image inspect", "inspect", "start"]


async def test_an_image_that_exists_is_not_built_again(enabled):
    run = FakeRunner({
        ("docker", "image", "inspect"): (0, "[{...}]"),
        ("docker", "inspect"): (1, "No such object"),
        ("docker", "run"): (0, "deadbeef"),
    })
    assert await ensure_search_browser(run=run) == "created"
    assert "build" not in run.verbs()


async def test_a_container_from_an_older_service_is_replaced(enabled):
    # The service changed in the repository (new tag): the old container would otherwise run the old
    # code forever — a fix to the challenge detection would never reach the person.
    run = FakeRunner({
        ("docker", "image", "inspect"): (1, "No such image"),
        ("docker", "inspect"): (0, "glyph-search-browser:000000000000\n"),
        ("docker", "run"): (0, "deadbeef"),
    })
    assert await ensure_search_browser(run=run) == "created"
    assert run.verbs() == ["info", "image inspect", "build", "inspect", "rm", "run"]
    assert ["docker", "rm", "-f", "glyph-search-browser"] in run.calls


async def test_a_failed_build_runs_nothing(enabled):
    run = FakeRunner({
        ("docker", "image", "inspect"): (1, "No such image"),
        ("docker", "build"): (1, "failed to fetch base image"),
    })
    assert await ensure_search_browser(run=run) == "error"
    assert "run" not in run.verbs() and "start" not in run.verbs()


async def test_a_failed_run_is_an_error(enabled):
    run = FakeRunner({
        ("docker", "image", "inspect"): (0, "[]"),
        ("docker", "inspect"): (1, "No such object"),
        ("docker", "run"): (125, "port is already allocated"),
    })
    assert await ensure_search_browser(run=run) == "error"


async def test_a_missing_service_directory_is_an_error_without_docker(enabled, monkeypatch, tmp_path):
    monkeypatch.setattr(config, "GLYPH_ROOT", str(tmp_path))
    run = FakeRunner({})
    assert await ensure_search_browser(run=run) == "error"
    assert run.calls == []


def test_the_tag_follows_the_service_files_but_not_the_readme(tmp_path):
    for name, body in (("Dockerfile", "FROM x"), ("service.py", "a = 1"), ("README.md", "hi")):
        (tmp_path / name).write_text(body)
    tag = container.context_tag(str(tmp_path))
    (tmp_path / "README.md").write_text("changed prose")
    assert container.context_tag(str(tmp_path)) == tag
    (tmp_path / "service.py").write_text("a = 2")
    assert container.context_tag(str(tmp_path)) != tag
    assert len(tag) == 12


async def test_the_real_runner_is_bounded():
    # Not docker: a plain `sleep` shows the default runner gives up instead of waiting forever.
    started = time.monotonic()
    rc, out = await container._docker(["sleep", "5"], timeout=0.3)
    assert rc != 0 and "timed out" in out
    assert time.monotonic() - started < 3


async def test_the_real_runner_reports_a_missing_binary():
    rc, out = await container._docker(["glyph-no-such-binary-xyz"], timeout=5)
    assert rc == 127


def test_a_build_gets_longer_than_a_status_command():
    assert container._timeout_for(["docker", "build", "-t", "x", "."]) > \
        container._timeout_for(["docker", "info"])



# ---- the published port is the configured URL's, and only a local URL is Glyph's to run ----------
# (final review, item 7)

_FRESH = {("docker", "image", "inspect"): (0, ""), ("docker", "inspect"): (1, "No such object"),
          ("docker", "run"): (0, "deadbeef")}


def _published(run):
    docker_run = next(c for c in run.calls if c[1] == "run")
    return [docker_run[i + 1] for i, a in enumerate(docker_run) if a == "-p"]


async def test_the_published_port_comes_from_the_search_browser_url(enabled):
    run = FakeRunner(_FRESH)
    assert await ensure_search_browser(run=run, url="http://localhost:9123") == "created"
    assert _published(run) == ["127.0.0.1:9123:8890"]


async def test_a_loopback_address_is_local_too(enabled):
    run = FakeRunner(_FRESH)
    assert await ensure_search_browser(run=run, url="http://127.0.0.1:9124/") == "created"
    assert _published(run) == ["127.0.0.1:9124:8890"]


async def test_without_a_url_the_configured_default_port_is_published(enabled):
    run = FakeRunner(_FRESH)
    assert await ensure_search_browser(run=run) == "created"
    assert _published(run) == ["127.0.0.1:8890:8890"]


@pytest.mark.parametrize("url", ["http://192.168.1.20:8890", "http://searchbox.lan:8890",
                                 "https://search.example.com"])
async def test_a_remote_search_browser_is_the_persons_own_to_run(enabled, url):
    run = FakeRunner(_FRESH)
    assert await ensure_search_browser(run=run, url=url) == "remote"
    assert run.calls == []


@pytest.mark.parametrize("url,local", [
    ("http://localhost:8890", True), ("http://127.0.0.1:8890", True), ("http://LOCALHOST", True),
    ("http://10.0.0.2:8890", False), ("http://mac.local:8890", False), ("", False),
    ("not a url", False)])
def test_what_counts_as_local(url, local):
    assert container.is_local_url(url) is local


def test_the_lifespan_and_a_settings_choice_pass_the_configured_url(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from glyph import server

    seen, lock = [], threading.Lock()

    async def fake(run=None, *, provider="browser", url=None):
        with lock:
            seen.append((provider, url))
        return "disabled"

    monkeypatch.setattr(container, "ensure_search_browser", fake)
    monkeypatch.setitem(server.LLM_SETTINGS, "search_provider", "searxng")
    monkeypatch.setitem(server.LLM_SETTINGS, "search_browser_url", "http://localhost:9555")
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "s.db"))
    with TestClient(server.app) as c:
        assert _wait_for(lambda: seen == [("searxng", "http://localhost:9555")])
        body = c.get("/api/settings").json()
        body["search_provider"] = "browser"
        assert c.put("/api/settings", json=body).json()["ok"] is True
        assert _wait_for(lambda: len(seen) == 2)
    assert seen[1] == ("browser", "http://localhost:9555")

# ---- the lifespan starts it in the background, with the chosen provider -----------------------------

def test_the_lifespan_starts_it_in_the_background_with_the_chosen_provider(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from glyph import server

    seen, done = [], threading.Event()

    async def fake(run=None, *, provider="browser", url=None):
        seen.append(provider)
        done.set()
        return "disabled"

    monkeypatch.setattr(container, "ensure_search_browser", fake)
    monkeypatch.setitem(server.LLM_SETTINGS, "search_provider", "searxng")
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "s.db"))
    with TestClient(server.app) as c:
        assert done.wait(5)
        assert c.app.state.search_browser_task is not None
    assert seen == ["searxng"]


def _recording_ensure(monkeypatch):
    seen, lock = [], threading.Lock()

    async def fake(run=None, *, provider="browser", url=None):
        with lock:
            seen.append(provider)
        return "disabled"

    monkeypatch.setattr(container, "ensure_search_browser", fake)
    return seen


def _wait_for(pred, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.02)
    return pred()


def test_choosing_the_browser_in_settings_starts_it_without_a_restart(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from glyph import server

    seen = _recording_ensure(monkeypatch)
    monkeypatch.setitem(server.LLM_SETTINGS, "search_provider", "searxng")
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "s.db"))
    with TestClient(server.app) as c:
        assert _wait_for(lambda: seen == ["searxng"])          # the boot call
        body = c.get("/api/settings").json()
        body["search_provider"] = "browser"
        assert c.put("/api/settings", json=body).json()["ok"] is True
        assert _wait_for(lambda: seen == ["searxng", "browser"])
        # Saving again with the browser already chosen changes nothing and starts nothing new.
        assert c.put("/api/settings", json=body).json()["ok"] is True
        time.sleep(0.2)
        assert seen == ["searxng", "browser"]
        # The task is held, so it cannot be garbage-collected mid-build.
        assert all(isinstance(t, asyncio.Task) for t in server._SEARCH_BROWSER_STARTS)


def test_choosing_another_provider_in_settings_starts_nothing(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from glyph import server

    seen = _recording_ensure(monkeypatch)
    monkeypatch.setitem(server.LLM_SETTINGS, "search_provider", "browser")
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "s.db"))
    with TestClient(server.app) as c:
        assert _wait_for(lambda: seen == ["browser"])
        body = c.get("/api/settings").json()
        body["search_provider"] = "searxng"
        assert c.put("/api/settings", json=body).json()["ok"] is True
        time.sleep(0.2)
    assert seen == ["browser"]


def test_the_lifespan_does_not_wait_for_it(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from glyph import server

    release = asyncio.Event()

    async def slow(run=None, *, provider="browser", url=None):
        await release.wait()      # a first-run build takes minutes; boot must not wait for it
        return "created"

    monkeypatch.setattr(container, "ensure_search_browser", slow)
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "s.db"))
    started = time.monotonic()
    with TestClient(server.app) as c:
        assert c.get("/api/settings").status_code == 200
        assert not c.app.state.search_browser_task.done()
    assert time.monotonic() - started < 30


# ---- the service: reading DuckDuckGo lite ------------------------------------------------------------

def test_a_results_page_gives_unwrapped_results_without_ads():
    page = service.classify(_fixture("lite_results.html"), status=200, n=10)
    assert page.challenged is False
    assert page.has_next is True
    assert [r["url"] for r in page.results] == [
        "https://pubmed.ncbi.nlm.nih.gov/12345678/",
        "https://clinicaltrials.gov/study/NCT04488601",
        "https://www.example.org/rapamycin",
    ]
    first = page.results[0]
    assert first["title"] == "Rapamycin in aging: the PEARL trial - PubMed"
    assert first["content"].startswith("A 48-week randomized trial of intermittent low-dose rapamycin")
    assert first["engine"] == "duckduckgo (browser)"
    assert page.results[2]["title"] == "Rapamycin & longevity explained"
    assert all("duckduckgo.com" not in r["url"] for r in page.results)


def test_results_are_capped_to_n():
    assert len(service.classify(_fixture("lite_results.html"), status=200, n=2).results) == 2


def test_the_last_page_has_no_next():
    page = service.classify(_fixture("lite_results_last_page.html"), status=200, n=10)
    assert page.challenged is False and page.has_next is False
    assert page.results[0]["url"] == "https://en.wikipedia.org/wiki/Sirolimus"


def test_a_genuine_no_results_page_is_an_empty_answer_not_a_challenge():
    page = service.classify(_fixture("lite_no_results.html"), status=200, n=10)
    assert page.results == [] and page.challenged is False


@pytest.mark.parametrize("name", ["ddg_anomaly.html", "recaptcha.html", "access_denied.html"])
def test_a_challenge_page_is_challenged_with_nothing_returned(name):
    page = service.classify(_fixture(name), status=200, n=10)
    assert page.challenged is True
    assert page.results == []
    assert page.reason


def test_an_unrecognised_page_counts_as_challenged_not_as_an_empty_web():
    page = service.classify(_fixture("unknown_page.html"), status=200, n=10)
    assert page.challenged is True and page.results == []


def test_an_error_status_is_challenged_even_on_a_results_page():
    page = service.classify(_fixture("lite_results.html"), status=403, n=10)
    assert page.challenged is True and page.results == []


def test_an_empty_page_is_challenged():
    assert service.classify("", status=200, n=10).challenged is True


def test_challenge_words_inside_results_are_not_a_challenge():
    page = service.classify(_fixture("lite_results_about_captchas.html"), status=200, n=10)
    assert page.challenged is False
    assert page.results[0]["url"] == "https://support.google.com/recaptcha/"


def test_the_challenge_markup_wins_over_any_links_on_the_page():
    html = _fixture("ddg_anomaly.html").replace(
        "</body>", '<a class="result-link" href="https://a.org/">A</a></body>')
    page = service.classify(html, status=200, n=10)
    assert page.challenged is True and page.results == []


def test_the_service_reads_duckduckgo_exactly_like_the_backend_does():
    # The service is built from its own directory, so it carries a copy of glyph/search/ddg.py's
    # knowledge. This keeps the copy from drifting.
    from glyph.search import ddg
    assert service.LITE_URL == ddg.LITE_URL
    assert service.ENGINE == ddg.ENGINE
    assert service.lite_url("a b&c") == ddg.lite_url("a b&c")
    for href in ("https://duckduckgo.com/l/?uddg=https%3A%2F%2Fa.org%2Fx%3Fy%3D1&rut=z",
                 "//duckduckgo.com/l/?uddg=https%3A%2F%2Fb.org%2F",
                 "https://plain.org/page", "", "https://duckduckgo.com/l/?kh=1"):
        assert service.unwrap_ddg(href) == ddg.unwrap_ddg(href)


# ---- the service: one browser, one query at a time, paced, restarted after a crash ------------------

class FakeSession:
    """Stands in for the one Chromium page: serves fixture HTML per navigation."""

    def __init__(self, pages, log):
        self.pages = list(pages)      # (status, html) served in order: goto, then next_page…
        self.log = log
        self.alive_flag = True
        self.closed = False

    def alive(self):
        return self.alive_flag and not self.closed

    async def goto(self, url):
        self.log.append(("goto", url))
        return self._serve()

    async def next_page(self):
        self.log.append(("next",))
        return self._serve()

    def _serve(self):
        item = self.pages.pop(0)
        if isinstance(item, Exception):
            self.alive_flag = False
            raise item
        return item

    async def close(self):
        self.closed = True


class Clock:
    def __init__(self):
        self.t = 1000.0
        self.slept = []

    def __call__(self):
        return self.t

    async def sleep(self, s):
        self.slept.append(round(s, 3))
        self.t += s


def _searcher(sessions, clock=None, log=None):
    log = [] if log is None else log
    queue = list(sessions)
    launches = []

    async def launch():
        s = FakeSession(queue.pop(0), log)
        launches.append(s)
        return s

    clock = clock or Clock()
    return service.Searcher(launch, clock=clock, sleep=clock.sleep), launches, log


RESULTS = (200, _fixture("lite_results.html"))
LAST = (200, _fixture("lite_results_last_page.html"))
ANOMALY = (200, _fixture("ddg_anomaly.html"))


async def test_one_browser_serves_many_queries():
    s, launches, log = _searcher([[RESULTS, RESULTS, RESULTS]])
    for q in ("a", "b", "c"):
        out = await s.search(q, 5, 1)
        assert out["challenged"] is False and len(out["results"]) == 3
    assert len(launches) == 1
    assert log[0] == ("goto", service.lite_url("a"))


async def test_queries_are_paced_at_least_one_and_a_half_seconds_apart():
    clock = Clock()
    s, _, _ = _searcher([[RESULTS, RESULTS]], clock=clock)
    await s.search("a", 5, 1)
    await s.search("b", 5, 1)
    assert clock.slept and sum(clock.slept) >= 1.5


async def test_concurrent_queries_run_one_at_a_time():
    active, peak = 0, 0

    class Slow(FakeSession):
        async def goto(self, url):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.01)
            active -= 1
            return await super().goto(url)

    async def launch():
        return Slow([RESULTS] * 3, [])

    s = service.Searcher(launch, min_gap=0)
    await asyncio.gather(*(s.search(q, 5, 1) for q in ("a", "b", "c")))
    assert peak == 1


async def test_a_later_page_submits_the_next_page_form():
    s, _, log = _searcher([[RESULTS, LAST]])
    out = await s.search("rapamycin", 5, 2)
    assert log == [("goto", service.lite_url("rapamycin")), ("next",)]
    assert out["results"][0]["url"] == "https://en.wikipedia.org/wiki/Sirolimus"


async def test_asking_for_the_following_page_continues_from_where_the_browser_is():
    s, _, log = _searcher([[RESULTS, RESULTS, LAST]])
    await s.search("q", 5, 1)
    await s.search("q", 5, 2)
    await s.search("q", 5, 3)
    assert log == [("goto", service.lite_url("q")), ("next",), ("next",)]


@pytest.mark.parametrize("query", ["blocked websites", "captcha solver xqzvwk",
                                   "rate limit plorbnatt", "access denied error qqq"])
def test_a_query_with_a_challenge_word_that_finds_nothing_is_an_empty_answer(query):
    # The query is echoed in <title> and in the search box; neither is the page's own wording.
    html = _fixture("lite_no_results.html").replace("xqzvwk plorbnatt", query)
    assert query in html
    page = service.classify(html, status=200, n=10)
    assert page.results == [] and page.challenged is False, page.reason


def test_the_bare_word_blocked_is_not_a_challenge_marker():
    assert "blocked" not in service._TEXT_MARKERS


async def test_no_next_button_means_the_results_ran_out_never_the_same_page_again():
    class NoNext(FakeSession):
        async def next_page(self):
            self.log.append(("next",))
            return None

    log = []

    async def launch():
        return NoNext([RESULTS], log)

    s = service.Searcher(launch, min_gap=0)
    assert await s.search("q", 5, 2) == {"results": [], "challenged": False}


class _FakeLocator:
    def __init__(self, n):
        self.n = n

    async def count(self):
        return self.n


class _FakePage:
    def __init__(self, n):
        self.n, self.selectors = n, []

    def locator(self, selector):
        self.selectors.append(selector)
        return _FakeLocator(self.n)

    async def content(self):
        raise AssertionError("the current page must not be returned as the next one")


async def test_the_chromium_session_signals_no_next_page_and_matches_case_insensitively():
    page = _FakePage(0)
    session = service.ChromiumSession(None, None, None, page)
    assert await session.next_page() is None
    assert page.selectors and all(" i]" in sel for sel in page.selectors)


async def test_a_full_queue_is_refused_not_left_to_pile_up():
    gate = asyncio.Event()

    class Held(FakeSession):
        async def goto(self, url):
            await gate.wait()
            return await super().goto(url)

    async def launch():
        return Held([RESULTS] * 50, [])

    s = service.Searcher(launch, min_gap=0, max_queue=3)
    running = [asyncio.create_task(s.search(f"q{i}", 5, 1)) for i in range(4)]   # 1 runs, 3 wait
    await asyncio.sleep(0.05)
    with pytest.raises(service.Busy):
        await s.search("one too many", 5, 1)
    gate.set()
    done = await asyncio.gather(*running)
    assert all(len(d["results"]) == 3 for d in done)


async def test_a_query_whose_client_has_given_up_is_dropped_before_it_runs():
    clock = Clock()

    class SlowClock(FakeSession):
        async def goto(self, url):
            await asyncio.sleep(0.01)
            clock.t += 25                       # this query takes longer than any client waits
            return await super().goto(url)

    log = []

    async def launch():
        return SlowClock([RESULTS, RESULTS], log)

    s = service.Searcher(launch, clock=clock, sleep=clock.sleep)
    first = asyncio.create_task(s.search("a", 5, 1))
    await asyncio.sleep(0)                          # "a" holds the browser
    second = asyncio.create_task(s.search("b", 5, 1))   # arrives, waits behind it
    assert len((await first)["results"]) == 3
    with pytest.raises(service.Expired):
        await second
    assert [e for e in log if e[0] == "goto"] == [("goto", service.lite_url("a"))]


def test_busy_and_expired_answer_503():
    from fastapi.testclient import TestClient

    for exc in (service.Busy("full"), service.Expired("gone")):
        class Refusing:
            async def search(self, query, n, page, _exc=exc):
                raise _exc

            async def close(self):
                pass

        with TestClient(service.build_app(Refusing())) as c:
            assert c.post("/search", json={"query": "q"}).status_code == 503


async def test_a_page_past_the_last_is_an_empty_answer():
    s, _, _ = _searcher([[LAST]])
    assert await s.search("q", 5, 2) == {"results": [], "challenged": False}


async def test_a_challenge_is_reported_and_never_solved():
    s, _, log = _searcher([[ANOMALY]])
    out = await s.search("q", 5, 3)
    assert out["results"] == [] and out["challenged"] is True
    assert log == [("goto", service.lite_url("q"))]      # no clicking on, no retry


async def test_a_crashed_browser_is_restarted_and_the_query_retried():
    s, launches, _ = _searcher([[RuntimeError("Target page, context or browser has been closed")],
                                [RESULTS]])
    out = await s.search("q", 5, 1)
    assert len(out["results"]) == 3
    assert len(launches) == 2 and launches[0].closed


async def test_a_browser_that_died_between_queries_is_replaced():
    s, launches, _ = _searcher([[RESULTS], [RESULTS]])
    await s.search("a", 5, 1)
    launches[0].alive_flag = False
    await s.search("b", 5, 1)
    assert len(launches) == 2


async def test_a_browser_that_keeps_failing_raises_after_one_restart():
    s, launches, _ = _searcher([[RuntimeError("crash")], [RuntimeError("crash again")]])
    with pytest.raises(RuntimeError):
        await s.search("q", 5, 1)
    assert len(launches) == 2


def test_the_http_contract():
    from fastapi.testclient import TestClient

    class FakeSearcher:
        def __init__(self):
            self.calls = []

        async def search(self, query, n, page):
            self.calls.append((query, n, page))
            return {"results": [{"title": "t", "url": "https://a.org", "content": "c",
                                 "engine": service.ENGINE}], "challenged": False}

        async def close(self):
            pass

    fake = FakeSearcher()
    with TestClient(service.build_app(fake)) as c:
        r = c.post("/search", json={"query": "q", "n": 6, "page": 2})
        assert r.status_code == 200
        assert r.json() == {"results": [{"title": "t", "url": "https://a.org", "content": "c",
                                         "engine": "duckduckgo (browser)"}], "challenged": False}
        assert fake.calls == [("q", 6, 2)]
        assert c.post("/search", json={"query": "q", "n": 5, "page": 99}).status_code == 422
        assert c.get("/health").json()["ok"] is True


def test_a_service_whose_browser_cannot_start_answers_503():
    from fastapi.testclient import TestClient

    class Broken:
        async def search(self, query, n, page):
            raise RuntimeError("Executable doesn't exist")

        async def close(self):
            pass

    with TestClient(service.build_app(Broken())) as c:
        assert c.post("/search", json={"query": "q"}).status_code == 503


# ---- what the container is made of -------------------------------------------------------------------

def _read(name):
    with open(os.path.join(SERVICE_DIR, name), encoding="utf-8") as fh:
        return fh.read()


def test_the_image_is_the_playwright_version_the_backend_uses_with_a_virtual_display():
    dockerfile = _read("Dockerfile")
    assert "FROM mcr.microsoft.com/playwright/python:v1.60.0-jammy" in dockerfile
    assert "xvfb" in dockerfile
    assert "xvfb-run" in dockerfile and "service.py" in dockerfile


def test_every_python_dependency_is_pinned_for_a_reproducible_build():
    dockerfile = _read("Dockerfile")
    assert "-c constraints.txt" in dockerfile and "COPY requirements.txt constraints.txt" in dockerfile
    pins = {}
    for line in _read("constraints.txt").splitlines():
        line = line.split("#")[0].strip()
        if line:
            name, sep, version = line.partition("==")
            assert sep and version, f"not pinned: {line}"
            pins[name.lower().replace("_", "-")] = version
    for line in _read("requirements.txt").splitlines():
        line = line.split("#")[0].strip()
        if line:
            name, _, version = line.partition("==")
            assert pins.get(name.lower().replace("_", "-")) == version, line
    # fastapi's and uvicorn's own dependencies are in the lock too, not left to the day of the build.
    for dep in ("starlette", "pydantic", "pydantic-core", "anyio", "h11", "click",
                "typing-extensions", "annotated-types", "idna", "sniffio"):
        assert dep in pins, dep


def test_the_image_installs_the_playwright_package_at_the_base_images_version():
    # The base image carries Chromium, NOT the Python package: every search answered 503
    # "No module named 'playwright'". The package is installed and pinned to the image's tag.
    tag = _read("Dockerfile").split("playwright/python:v", 1)[1].split("-", 1)[0]
    reqs = [ln.split("#")[0].strip() for ln in _read("requirements.txt").splitlines()]
    assert f"playwright=={tag}" in reqs
    pins = [ln.split("#")[0].strip() for ln in _read("constraints.txt").splitlines()]
    assert f"playwright=={tag}" in pins
    assert any(p.startswith("greenlet==") for p in pins) and any(p.startswith("pyee==") for p in pins)


def test_chromium_is_launched_headful_inside_the_container():
    src = _read("service.py")
    assert "headless=False" in src
    assert "headless=True" not in src


def test_the_service_does_not_import_playwright_at_module_level():
    # So the backend's tests (and anything that reads the module) never start a driver.
    src = _read("service.py")
    top = [ln for ln in src.splitlines() if ln.startswith(("import ", "from "))]
    assert not any("playwright" in ln for ln in top)


async def test_two_starts_at_once_share_one_build(monkeypatch):
    """A search during the boot-time first build must not start a second `docker build` of the same
    image: while one start is in flight, a second call waits for it and returns its result."""
    import asyncio as _asyncio
    from glyph.search import container as c
    monkeypatch.setattr(c.config, "SEARCH_BROWSER_AUTOSTART", True)
    calls: list[list[str]] = []
    gate = _asyncio.Event()

    async def run(args):
        calls.append(args)
        if args[:2] == ["docker", "build"]:
            await gate.wait()                     # a slow first build
        if args[:3] == ["docker", "image", "inspect"]:
            return 1, "no such image"
        if args[:2] == ["docker", "info"]:
            return 0, ""
        if args[:2] == ["docker", "ps"] or args[:2] == ["docker", "inspect"]:
            return 1, ""
        return 0, ""

    first = _asyncio.create_task(c.ensure_search_browser(run))
    await _asyncio.sleep(0)
    second = _asyncio.create_task(c.ensure_search_browser(run))
    await _asyncio.sleep(0.05)
    gate.set()
    a, b = await _asyncio.gather(first, second)
    assert a == b
    assert sum(1 for x in calls if x[:2] == ["docker", "build"]) == 1
