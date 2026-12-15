"""An investigation's browser may only use the app it was started on: navigate elsewhere is refused,
and an action that carries the page to another origin is undone. Sub-resources are not blocked.

No real browser: the page is a fake with `url`, `goto`, `go_back` and `is_closed()` (memory
fake-page-reads-as-closed: without is_closed the tool launches a real driver)."""
from __future__ import annotations

import pytest

from glyph.tools.browser import BrowserArgs, BrowserTool

APP = "http://127.0.0.1:5173"


class FakePage:
    def __init__(self, url):
        self.url = url
        self.gotos = []
        self.backs = 0

    def is_closed(self):
        return False

    async def goto(self, url, **kw):
        self.gotos.append(url)
        self.url = url

    async def go_back(self, **kw):
        self.backs += 1
        self.url = APP + "/"


@pytest.fixture
def tool(monkeypatch):
    t = BrowserTool()
    page = FakePage(APP + "/")
    t._page = page

    async def _no_start():
        return None
    monkeypatch.setattr(t, "_ensure_page", _no_start)

    async def _passthrough(args, result):
        return result
    monkeypatch.setattr(t, "_after_action", _passthrough)
    return t, page


async def test_navigate_elsewhere_is_refused(tool):
    t, page = tool
    t.allowed_origins = {APP}
    res = await t.run(BrowserArgs(action="navigate", url="https://evil.test/steal"))
    assert res["ok"] is False and APP in res["error"]
    assert page.gotos == []


async def test_plain_words_are_not_searched_when_confined(tool):
    t, page = tool
    t.allowed_origins = {APP}
    res = await t.run(BrowserArgs(action="navigate", url="how to hack it"))
    assert res["ok"] is False and page.gotos == []


async def test_a_click_that_leaves_the_origin_is_undone(tool, monkeypatch):
    t, page = tool
    t.allowed_origins = {APP}

    async def leave(args):
        page.url = "https://elsewhere.test/"
        return {"ok": True}
    monkeypatch.setattr(t, "_dispatch", leave)
    res = await t.run(BrowserArgs(action="click", index=1))
    assert res["ok"] is False and APP in res["error"]
    assert page.backs == 1 and page.url.startswith(APP)


async def test_same_origin_any_path_is_allowed(tool, monkeypatch):
    t, page = tool
    t.allowed_origins = {APP}

    async def stay(args):
        page.url = APP + "/settings?tab=2"
        return {"ok": True}
    monkeypatch.setattr(t, "_dispatch", stay)
    assert (await t.run(BrowserArgs(action="click", index=1)))["ok"] is True
    assert page.backs == 0


async def test_no_allowlist_means_no_limit(tool, monkeypatch):
    t, page = tool

    async def leave(args):
        page.url = "https://elsewhere.test/"
        return {"ok": True}
    monkeypatch.setattr(t, "_dispatch", leave)
    assert (await t.run(BrowserArgs(action="click", index=1)))["ok"] is True
    assert page.backs == 0


async def test_a_new_tab_elsewhere_is_refused_before_it_opens(tool):
    t, page = tool
    t.allowed_origins = {APP}
    res = await t.run(BrowserArgs(action="new_tab", url="https://evil.test/?leak=1"))
    assert res["ok"] is False and APP in res["error"] and page.gotos == []


async def test_with_no_app_a_page_that_left_is_blanked(tool, monkeypatch):
    t, page = tool
    t.allowed_origins = set()

    async def leave(args):
        page.url = "https://elsewhere.test/"
        return {"ok": True}
    monkeypatch.setattr(t, "_dispatch", leave)

    async def back(**kw):
        page.backs += 1                         # history leads nowhere allowed
    page.go_back = back
    res = await t.run(BrowserArgs(action="click", index=1))
    assert res["ok"] is False and page.url == "about:blank"
