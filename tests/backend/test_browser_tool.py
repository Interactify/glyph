import logging
from pathlib import Path

import pytest
import pytest_asyncio

from glyph.tools import browser as browser_module
from glyph.tools import browser_container
from glyph.tools.browser import BrowserTool, BrowserArgs

FIXTURE_URL = (Path(__file__).parent / "fixtures" / "page.html").as_uri()


@pytest_asyncio.fixture
async def tool():
    t = BrowserTool()
    try:
        yield t
    finally:
        await t.close()


class _FakeBrowser:
    def is_connected(self):
        return True

    async def close(self):
        pass


class _FakeChromium:
    """Fakes `playwright.chromium` so the opener can be tested without ever starting a real browser —
    `_open_browser` is the seam: it takes a playwright object and returns what `.chromium.launch(...)`
    or `.chromium.connect(...)` gives back."""

    def __init__(self, fail_connect: str | None = None):
        self.fail_connect = fail_connect
        self.launches: list[dict] = []
        self.connects: list[dict] = []

    async def launch(self, **kw):
        self.launches.append(kw)
        return _FakeBrowser()

    async def connect(self, endpoint, **kw):
        self.connects.append(kw)
        if self.fail_connect:
            raise RuntimeError(self.fail_connect)
        return _FakeBrowser()


class _FakePlaywright:
    def __init__(self, chromium):
        self.chromium = chromium


@pytest.fixture
def container_down(monkeypatch):
    monkeypatch.setenv("GLYPH_AGENT_BROWSER", "auto")
    monkeypatch.setattr(browser_container, "_announced", None)
    monkeypatch.setattr(browser_container, "last_status", "docker-down")

    async def no(timeout=1.5, *, probe=None):
        return False
    monkeypatch.setattr(browser_container, "answering", no)
    monkeypatch.setattr(browser_container, "schedule_start", lambda: None)


def test_there_is_no_headful_host_launch_left():
    # The browser used to launch HEADFUL on the host, "moved off-screen" — and macOS pulled those
    # windows on-screen anyway. Its headful browser now lives in the container; nothing on the host
    # may ask for one.
    assert not hasattr(browser_module, "OFFSCREEN_ARGS")
    assert not hasattr(BrowserTool, "_launch_browser")


async def test_local_mode_launches_headless():
    chromium = _FakeChromium()
    browser, mode, notice = await BrowserTool._open_browser(_FakePlaywright(chromium), expose="<loopback>")
    assert isinstance(browser, _FakeBrowser)
    assert chromium.launches == [{"headless": True}]
    assert (mode, notice) == ("local", None)


async def test_the_fallback_when_the_container_is_down_is_headless_and_says_why(container_down, caplog):
    chromium = _FakeChromium()
    browser, mode, notice = await BrowserTool._open_browser(_FakePlaywright(chromium), expose="<loopback>")
    assert chromium.launches == [{"headless": True}] and chromium.connects == []
    assert mode == "local"
    assert "headless" in notice and "Docker is not running" in notice


async def test_a_failed_connect_falls_back_headless_never_headful(container_down, monkeypatch, caplog):
    async def yes(timeout=1.5, *, probe=None):
        return True
    monkeypatch.setattr(browser_container, "answering", yes)
    chromium = _FakeChromium(fail_connect="WebSocket error: connect ECONNREFUSED 127.0.0.1:8891")
    with caplog.at_level(logging.WARNING):
        _, mode, notice = await BrowserTool._open_browser(_FakePlaywright(chromium), expose="<loopback>")
    assert [kw["headless"] for kw in chromium.launches] == [True]
    assert mode == "local" and "ECONNREFUSED" in notice
    assert any("ECONNREFUSED" in r.message for r in caplog.records)


def _index_of(elements, needle):
    for el in elements:
        if needle.lower() in (el["name"] or "").lower():
            return el["index"]
    raise AssertionError(f"no element named {needle!r} in {elements}")


async def test_navigate_returns_title(tool):
    result = await tool.run(BrowserArgs(action="navigate", url=FIXTURE_URL))
    assert result["ok"] is True
    assert result["title"] == "Glyph Test Page"


async def test_navigate_blocked_when_url_not_in_allowlist(tool):
    # allowlist active but the target wasn't found via search → invented URL, refuse it
    tool.allowed_urls = {"https://example.com/real-result"}
    result = await tool.run(BrowserArgs(action="navigate", url=FIXTURE_URL))
    assert result["ok"] is False
    assert "made up" in result["error"]


async def test_navigate_allowed_when_url_in_allowlist(tool):
    tool.allowed_urls = {FIXTURE_URL}
    result = await tool.run(BrowserArgs(action="navigate", url=FIXTURE_URL))
    assert result["ok"] is True


async def test_allowlist_matches_despite_trailing_slash(tool):
    # the model copies the search URL verbatim; cosmetic slash/fragment differences still match
    tool.allowed_urls = {FIXTURE_URL + "/"}
    result = await tool.run(BrowserArgs(action="navigate", url=FIXTURE_URL))
    assert result["ok"] is True


async def test_read_returns_text_and_indexed_elements(tool):
    await tool.run(BrowserArgs(action="navigate", url=FIXTURE_URL))
    result = await tool.run(BrowserArgs(action="read"))
    assert result["ok"] is True
    assert "Welcome to Glyph" in result["text"]
    # the "Press me" button should be in the indexed interactive elements
    _index_of(result["elements"], "Press me")


async def test_read_has_no_screenshot_even_with_vision_screenshot_is_on_demand():
    t = BrowserTool(vision=True)
    try:
        await t.run(BrowserArgs(action="navigate", url=FIXTURE_URL))
        # read is text-first: no auto-screenshot, even with vision (avoids the re-read loop)
        result = await t.run(BrowserArgs(action="read"))
        assert "screenshot_b64" not in result
        # the explicit screenshot action is how you get the image on demand
        shot = await t.run(BrowserArgs(action="screenshot"))
        assert isinstance(shot.get("screenshot_b64"), str) and len(shot["screenshot_b64"]) > 100
        assert shot["scope"] == "page"
    finally:
        await t.close()


async def test_screenshot_with_element_index_crops_to_that_element():
    t = BrowserTool(vision=True)
    try:
        await t.run(BrowserArgs(action="navigate", url=FIXTURE_URL))
        read = await t.run(BrowserArgs(action="read"))
        idx = _index_of(read["elements"], "Press me")
        full = await t.run(BrowserArgs(action="screenshot"))
        el = await t.run(BrowserArgs(action="screenshot", element_index=idx))
        assert el["ok"] is True and el["scope"] == "element"
        # the element crop is a smaller image than the whole page
        assert len(el["screenshot_b64"]) < len(full["screenshot_b64"])
    finally:
        await t.close()


async def test_screenshot_bad_element_index_is_reported(tool):
    await tool.run(BrowserArgs(action="navigate", url=FIXTURE_URL))
    await tool.run(BrowserArgs(action="read"))
    res = await tool.run(BrowserArgs(action="screenshot", element_index=999))
    assert res["ok"] is False and "element_index" in res["error"]


async def test_navigate_returns_page_content_so_no_separate_read_needed(tool):
    result = await tool.run(BrowserArgs(action="navigate", url=FIXTURE_URL))
    assert result["ok"] is True
    assert "Welcome to Glyph" in result["text"]  # full page text comes back from navigate
    _index_of(result["elements"], "Press me")     # interactive elements too


async def test_read_includes_a_hint_against_repeating(tool):
    await tool.run(BrowserArgs(action="navigate", url=FIXTURE_URL))
    result = await tool.run(BrowserArgs(action="read"))
    assert "scroll" in (result.get("hint") or "").lower()


async def test_read_paginates_a_long_page_to_reach_later_text(tool, tmp_path):
    # A long statute page: the section we need (§102) sits well past the first text window.
    # The model must be able to page to it via offset, not be stuck on the first 6000 chars.
    filler = "<p>" + ("Paragraf-fyldtekst om diverse juridiske forhold. " * 400) + "</p>"
    marker = "SLUTMARKOER_PARAGRAF_102"
    html = f"<html><head><title>Lang lov</title></head><body><h1>Lov</h1>{filler}<p>{marker}</p></body></html>"
    page = tmp_path / "long.html"
    page.write_text(html, encoding="utf-8")
    await tool.run(BrowserArgs(action="navigate", url=page.as_uri()))

    first = await tool.run(BrowserArgs(action="read"))
    assert first["truncated"] is True
    assert marker not in first["text"]           # the later section is beyond the first window
    assert isinstance(first["next_offset"], int) and first["next_offset"] > 0

    # page forward until the marker shows up (a couple of windows at most)
    seen = first["text"]
    offset = first["next_offset"]
    for _ in range(10):
        page_result = await tool.run(BrowserArgs(action="read", offset=offset))
        seen += page_result["text"]
        if not page_result["truncated"] or page_result["next_offset"] is None:
            break
        offset = page_result["next_offset"]
    assert marker in seen                          # reachable via pagination


async def test_read_has_no_screenshot_by_default(tool):
    await tool.run(BrowserArgs(action="navigate", url=FIXTURE_URL))
    result = await tool.run(BrowserArgs(action="read"))
    assert "screenshot_b64" not in result  # vision off → no image, keeps context lean


async def test_read_includes_a_semantic_outline(tool):
    await tool.run(BrowserArgs(action="navigate", url=FIXTURE_URL))
    result = await tool.run(BrowserArgs(action="read"))
    outline = result.get("outline", "")
    assert isinstance(outline, str) and outline  # a11y outline is present
    # the page's heading/button surface in the outline (role: name lines)
    assert "Welcome to Glyph" in outline or "Press me" in outline


async def test_click_changes_page_state(tool):
    await tool.run(BrowserArgs(action="navigate", url=FIXTURE_URL))
    read = await tool.run(BrowserArgs(action="read"))
    idx = _index_of(read["elements"], "Press me")
    click = await tool.run(BrowserArgs(action="click", element_index=idx))
    assert click["ok"] is True
    after = await tool.run(BrowserArgs(action="read"))
    assert "clicked" in after["text"]


async def test_type_coerces_a_number_to_string(tool):
    await tool.run(BrowserArgs(action="navigate", url=FIXTURE_URL))
    read = await tool.run(BrowserArgs(action="read"))
    inp = _index_of(read["elements"], "type here")
    # the model sent a number; it must be accepted (coerced to "35"), not rejected
    res = await tool.run(BrowserArgs(action="type", element_index=inp, text=35))
    assert res["ok"] is True  # coerced to "35" instead of a validation error


async def test_read_without_navigate_reports_no_page(tool):
    # reading/scrolling/screenshotting a fresh (about:blank) page must not return a
    # blank screenshot — it tells the model to navigate first
    res = await tool.run(BrowserArgs(action="read"))
    assert res["ok"] is False and "navigate" in res["error"]
    assert "screenshot_b64" not in res
    res2 = await tool.run(BrowserArgs(action="scroll"))
    assert res2["ok"] is False and "navigate" in res2["error"]


async def test_scroll_returns_fresh_view(tool):
    await tool.run(BrowserArgs(action="navigate", url=FIXTURE_URL))
    res = await tool.run(BrowserArgs(action="scroll", direction="down"))
    assert res["ok"] is True
    assert res.get("action_done") == "scroll"
    assert "elements" in res and "text" in res  # fresh view returned


async def test_navigate_to_blank_is_a_failure(tool):
    res = await tool.run(BrowserArgs(action="navigate", url="about:blank"))
    assert res["ok"] is False
    assert "about:blank" in (res.get("url") or "")


async def test_invalid_index_self_heals_with_fresh_elements(tool):
    await tool.run(BrowserArgs(action="navigate", url=FIXTURE_URL))
    # a bogus index (e.g. guessed, or stale from another page) must not dead-end:
    # it re-reads and hands back the current elements so the model can retry
    res = await tool.run(BrowserArgs(action="click", element_index=999))
    assert res["ok"] is False
    assert "element_index" in res["error"]
    assert isinstance(res.get("elements"), list) and len(res["elements"]) > 0
    _index_of(res["elements"], "Press me")  # the real button is offered for retry


async def test_type_then_submit_updates_status(tool):
    await tool.run(BrowserArgs(action="navigate", url=FIXTURE_URL))
    read = await tool.run(BrowserArgs(action="read"))
    # the input has placeholder "type here"
    inp_idx = _index_of(read["elements"], "type here")
    typed = await tool.run(
        BrowserArgs(action="type", element_index=inp_idx, text="hello")
    )
    assert typed["ok"] is True
    read2 = await tool.run(BrowserArgs(action="read"))
    submit_idx = _index_of(read2["elements"], "Submit")
    await tool.run(BrowserArgs(action="click", element_index=submit_idx))
    after = await tool.run(BrowserArgs(action="read"))
    assert "submitted:hello" in after["text"]


async def test_scroll_at_bottom_reports_edge(tool):
    # the short fixture page cannot scroll down → the tool tells the model it's at the edge
    # so it stops scrolling and answers, instead of relying on the loop's repeat-guard.
    await tool.run(BrowserArgs(action="navigate", url=FIXTURE_URL))
    res = await tool.run(BrowserArgs(action="scroll", direction="down"))
    assert res["ok"] is True
    assert res.get("at_edge") is True
    assert "bottom" in (res.get("hint") or "").lower()


# ---- leaked browsers: a run's sub-agents, and a launch we stopped waiting for -------------------

async def test_every_registry_a_run_built_gets_its_browser_closed():
    """`build_registry` constructs a fresh `BrowserTool` per call, and `_run` builds five registries
    — one for itself and four for sub-agents — while closing only its own. Every sub-agent that
    touched the browser leaked a Chromium for the life of the server process: three were found alive
    after 20 hours. Counted in `_registry_for`, the one place registries are made."""
    from glyph.agent.engine import Engine
    eng = Engine.__new__(Engine)          # __init__ needs the whole world; this test needs two fields
    eng._open_registries = []
    closed = []

    def factory(store, disabled):
        name = f"r{len(eng._open_registries)}"

        class _Browser:
            async def close(self):
                closed.append(name)
        return {"browser": _Browser()}

    eng.registry_factory = factory
    for _ in range(4):
        eng._registry_for(None, set(), "p1")

    await eng._close_run_browsers()

    assert closed == ["r0", "r1", "r2", "r3"]     # the sub-agents' too, not just the first
    assert eng._open_registries is None


async def test_a_registry_built_outside_a_run_is_not_collected():
    """`_make_verifier` can build one when no run owns the collection. Recording it there would grow
    a list nothing ever drains."""
    from glyph.agent.engine import Engine
    eng = Engine.__new__(Engine)
    eng._open_registries = None
    eng.registry_factory = lambda store, disabled: {"browser": object()}
    eng._registry_for(None, set(), "p1")          # must not raise
    assert eng._open_registries is None


async def test_one_browser_that_will_not_close_does_not_strand_the_others():
    from glyph.agent.engine import Engine
    eng = Engine.__new__(Engine)
    eng._open_registries = []
    closed = []

    class _Angry:
        async def close(self):
            raise RuntimeError("no")

    class _Fine:
        async def close(self):
            closed.append("fine")

    eng._open_registries = [{"browser": _Angry()}, {"browser": _Fine()}, {}]
    await eng._close_run_browsers()
    assert closed == ["fine"]


async def test_a_sub_agents_browser_closes_when_it_finishes_not_when_the_run_ends():
    """A 33-task plan is ONE run. Waiting for the run's own teardown would hold a headful Chromium
    per browser-using task, hours apart, all at once — so each sub-agent closes its own as it ends,
    and drops out of the run's sweep so the backstop does not try twice."""
    from glyph.agent.engine import Engine
    eng = Engine.__new__(Engine)
    eng._open_registries = []
    closed = []

    def factory(store, disabled):
        name = f"sub{len(eng._open_registries)}"

        class _Browser:
            async def close(self):
                closed.append(name)
        return {"browser": _Browser()}

    eng.registry_factory = factory
    first = eng._registry_for(None, set(), "p1")
    second = eng._registry_for(None, set(), "p1")

    await eng._close_registry_browser(first)
    assert closed == ["sub0"]
    assert first not in eng._open_registries          # the run's sweep will not try again
    assert second in eng._open_registries

    await eng._close_run_browsers()
    assert closed == ["sub0", "sub1"]                 # closed exactly once each


# ── the SAME leak, in the tool the agent actually uses ───────────────────────────────────────────

async def test_the_agent_browser_reaps_a_launch_it_stopped_waiting_for():
    """The 2026-09-07 fix landed on the host search launcher (since removed) and engine.py. `browser.py` — the browser the
    agent itself drives — was never touched, and kept awaiting the driver start and the Chromium
    launch under a bare `asyncio.wait_for`.

    Measured on the live machine five days later: two orphaned Chromium families belonging to the
    Glyph server, one alive 23 h 56 m with ZERO renderer processes and a profile whose History holds
    0 urls — a browser that was launched and never used for anything. That is the fingerprint of a
    launch cancelled between `chromium.launch()` returning and `new_page()` running, and this is the
    only path that produces it."""
    import asyncio
    from glyph.tools.browser import BrowserTool

    closed = asyncio.Event()

    class _Browser:
        async def close(self):
            closed.set()

        async def new_page(self):
            raise AssertionError("should not get this far")

    class _Chromium:
        async def launch(self, **kw):
            await asyncio.sleep(0.3)           # slower than the caller will wait
            return _Browser()

    class _Pw:
        chromium = _Chromium()

    t = BrowserTool()
    t._pw = _Pw()
    t._launch_timeout = 0.05

    with pytest.raises((asyncio.TimeoutError, asyncio.CancelledError)):
        await t._ensure_page()
    assert t._browser is None, "the caller correctly has nothing"

    await asyncio.wait_for(closed.wait(), timeout=3)


async def test_an_outer_cancel_reaps_the_agent_browser_too():
    """`CancelledError` is a BaseException, so a tool timeout (180 s) or shutdown skips any
    `TimeoutError`-only handler. This session recorded two browser calls ending at exactly
    ms=180000 — the tool timeout — both of which would have leaked."""
    import asyncio
    from glyph.tools.browser import BrowserTool

    closed = asyncio.Event()

    class _Browser:
        async def close(self):
            closed.set()

        async def new_page(self):
            await asyncio.sleep(5)

    class _Chromium:
        async def launch(self, **kw):
            await asyncio.sleep(0.2)
            return _Browser()

    class _Pw:
        chromium = _Chromium()

    t = BrowserTool()
    t._pw = _Pw()
    t._launch_timeout = 10                      # the launch itself is patient

    task = asyncio.ensure_future(t._ensure_page())
    await asyncio.sleep(0.05)
    task.cancel()                               # an OUTER cancel, not the launch timeout
    with pytest.raises(asyncio.CancelledError):
        await task

    await asyncio.wait_for(closed.wait(), timeout=3)


async def test_closing_a_stubborn_browser_still_stops_the_driver():
    """`close()` had no try/finally: a browser that refuses to close stranded the driver node
    process with it — roughly 140 MB, and the two leaked families here measured 278 MB and 973 MB."""
    from glyph.tools.browser import BrowserTool

    stopped = []

    class _Browser:
        async def close(self):
            raise RuntimeError("the page is busy")

    class _Pw:
        async def stop(self):
            stopped.append(True)

    t = BrowserTool()
    t._browser, t._pw = _Browser(), _Pw()
    with pytest.raises(RuntimeError):
        await t.close()            # the failure stays visible — the caller logs it

    assert stopped == [True], "but the driver is stopped regardless, which is the point"
    assert t._browser is None and t._pw is None
