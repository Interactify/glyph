"""The second review, which played Global Front again with the fixed tool.

It found the game's closed menu still in the layout — `display: grid` beat `[hidden]` — invisible
over the middle of the map, eating every drag and wheel and firing PLAY when the empty-looking centre
was clicked. The read called its seventeen controls hidden "so a person could not use them either",
which was the opposite of true, and a drag onto it reported only a class name. An endless background
animation anywhere up the tree switched the opacity test off; an overlay checkbox below the fold was
hidden; a flood of distinct errors pushed the crash out of what `console` showed; two missing files
with the same message became one; a failing call interleaved with key presses was never stopped.
"""
import json
from pathlib import Path

import pytest_asyncio

from glyph.tools.browser import BrowserArgs, BrowserTool

GHOST = (Path(__file__).parent / "fixtures" / "ghost.html").as_uri()


@pytest_asyncio.fixture
async def tool():
    t = BrowserTool()
    try:
        await t.run(BrowserArgs(action="navigate", url=GHOST))
        yield t
    finally:
        await t.close()


def _names(read):
    return [e["name"] for e in read["elements"]]


async def test_an_invisible_control_that_still_takes_clicks_is_reported_not_offered(tool):
    read = await tool.run(BrowserArgs(action="read"))
    assert "PLAY" not in _names(read)
    note = read["invisible_but_clickable"]
    assert "PLAY" in note and "report it as a bug" in note
    x, y = (int(v) for v in note.split(" at ")[1].split(".")[0].split(","))
    res = await tool.run(BrowserArgs(action="click", x=x, y=y))
    assert res["landed_on"].endswith("(invisible)"), res["landed_on"]


async def test_an_endless_animation_elsewhere_does_not_make_it_visible(tool):
    # the body cycles its background forever; the menu is still invisible
    assert "PLAY" not in _names(await tool.run(BrowserArgs(action="read")))


async def test_an_overlay_checkbox_below_the_fold_is_offered(tool):
    far = next((e for e in (await tool.run(BrowserArgs(action="read")))["elements"]
                if e["name"] == "Row far below"), None)
    assert far is not None and far.get("invisible") is True
    assert (await tool.run(BrowserArgs(action="click", element_index=far["index"])))["ok"]


async def test_a_canvas_game_is_named_as_one(tool):
    read = await tool.run(BrowserArgs(action="read"))
    assert read["canvas"]["width"] >= 1000
    assert "click, drag and wheel at x/y" in read["hint"]


async def test_the_crash_stays_in_view_when_later_errors_differ(tool):
    read = await tool.run(BrowserArgs(action="read"))
    flood = next(e for e in read["elements"] if e["name"] == "Flood")
    await tool.run(BrowserArgs(action="click", element_index=flood["index"]))
    await tool.run(BrowserArgs(action="wait", ms=400))
    c = await tool.run(BrowserArgs(action="console"))
    texts = [e["text"] for e in c["errors"]]
    assert any(t.endswith("the crash") for t in texts), texts[-3:]
    assert len(c["errors"]) <= BrowserTool.MAX_PROBLEMS


async def test_two_missing_files_are_two_errors(tool):
    c = await tool.run(BrowserArgs(action="console"))
    places = [e.get("at", "") for e in c["errors"]]
    assert any("missing-a.png" in p for p in places) and any("missing-b.png" in p for p in places)


async def test_a_data_page_starts_its_console_clean(tool):
    assert (await tool.run(BrowserArgs(action="console")))["count"] > 0
    await tool.run(BrowserArgs(action="navigate", url="data:text/html,<h1>clean</h1>"))
    assert (await tool.run(BrowserArgs(action="console")))["count"] == 0


async def test_an_empty_key_with_the_key_in_text_still_presses(tool):
    res = await tool.run(BrowserArgs(action="press", key="", text="Enter"))
    assert res["ok"] is True and res["key"] == "Enter"


async def test_up_with_a_downward_distance_is_refused(tool):
    res = await tool.run(BrowserArgs(action="scroll", direction="up", delta_y=300))
    assert res["ok"] is False and "negative delta_y" in res["error"]
