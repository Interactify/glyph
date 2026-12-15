"""A click that fails says why, and a button under something else is marked before it is clicked.

On a real run a sub-agent's clicks failed seven times across four tasks, each reported as
`could not click (TimeoutError)` — after two 8-second waits — and the model tried another index.
Playwright had already written the reason into the exception: the menu's open panel was on top of
the button. Nothing passed it on.
"""
from pathlib import Path
import time

import pytest
import pytest_asyncio

from glyph.tools.browser import BrowserArgs, BrowserTool, why_not_clicked

COVERED_URL = (Path(__file__).parent / "fixtures" / "covered.html").as_uri()

# Verbatim from Playwright 1.x against the Global Front menu (the call log it attaches).
INTERCEPTED_SUBTREE = """ElementHandle.click: Timeout 8000ms exceeded.
Call log:
  - attempting click action
    2 × waiting for element to be visible, enabled and stable
      - element is visible, enabled and stable
      - scrolling into view if needed
      - done scrolling
      - <div class="gf-menu__credit">…</div> from <div data-view="credits" class="gf-menu__view is-active">…</div> subtree intercepts pointer events
    - retrying click action"""
INTERCEPTED = """ElementHandle.click: Timeout 3000ms exceeded.
Call log:
  - attempting click action (trial run)
    - waiting for element to be visible, enabled and stable
    - element is visible, enabled and stable
    - scrolling into view if needed
    - done scrolling
    - <div data-view="root" class="gf-menu__view is-active">…</div> intercepts pointer events"""


def test_the_panel_on_top_is_named():
    reason, retry = why_not_clicked(Exception(INTERCEPTED_SUBTREE))
    assert 'data-view="credits"' in reason and "on top of it" in reason
    assert retry is False, "the same click on a covered button fails the same way"


def test_a_single_element_on_top_is_named():
    reason, _ = why_not_clicked(Exception(INTERCEPTED))
    assert 'data-view="root"' in reason


def test_a_replaced_element_is_still_worth_one_retry():
    reason, retry = why_not_clicked(Exception("Element is not attached to the DOM"))
    assert retry is True and "re-rendered" in reason


def test_a_moving_element_says_so():
    reason, retry = why_not_clicked(Exception("Call log:\n  - element is not stable"))
    assert "moving" in reason and retry is False


@pytest_asyncio.fixture
async def tool():
    t = BrowserTool()
    try:
        yield t
    finally:
        await t.close()


def _find(elements, needle):
    for el in elements:
        if needle in (el.get("name") or ""):
            return el
    raise AssertionError(f"{needle!r} not in {elements}")


async def test_a_button_under_a_panel_is_marked_in_the_read(tool):
    await tool.run(BrowserArgs(action="navigate", url=COVERED_URL))
    read = await tool.run(BrowserArgs(action="read"))
    under = _find(read["elements"], "Start the game")
    assert "veil" in under.get("covered_by", ""), "the read says what a click would land on"
    assert "covered_by" not in _find(read["elements"], "Close panel"), "the panel's own button is not"


async def test_clicking_it_says_what_is_on_top_and_does_not_wait_twice(tool):
    await tool.run(BrowserArgs(action="navigate", url=COVERED_URL))
    read = await tool.run(BrowserArgs(action="read"))
    idx = _find(read["elements"], "Start the game")["index"]
    t0 = time.monotonic()
    res = await tool.run(BrowserArgs(action="click", element_index=idx))
    took = time.monotonic() - t0
    assert res["ok"] is False
    assert "on top of it" in res["error"] and "veil" in res["error"]
    assert took < 14, f"one 8s wait, not two ({took:.1f}s)"


async def test_once_the_panel_is_closed_the_button_is_clickable_and_unmarked(tool):
    await tool.run(BrowserArgs(action="navigate", url=COVERED_URL))
    read = await tool.run(BrowserArgs(action="read"))
    await tool.run(BrowserArgs(action="click", element_index=_find(read["elements"], "Close panel")["index"]))
    read2 = await tool.run(BrowserArgs(action="read"))
    under = _find(read2["elements"], "Start the game")
    assert "covered_by" not in under
    res = await tool.run(BrowserArgs(action="click", element_index=under["index"]))
    assert res["ok"] is True
    assert "under clicked" in (await tool.run(BrowserArgs(action="read")))["text"]
