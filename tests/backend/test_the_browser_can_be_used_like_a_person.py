"""A sub-agent tests an app the way a person uses it.

Asked to smoke-test a game — a menu over a WebGL scene — a sub-agent opened it as
`?menu=0&quality=Low` and `?selftest=1`: debug flags and a self-test earlier tasks had built into
the game, so the game graded itself. The browser gave it click-by-index, type and scroll; a canvas
has no index, and the acceptance asked for Escape, camera pan, zoom, resize and "no crashes". When it
did try to click, the read had offered seventeen buttons from a closed menu — every one at opacity 0
— and three clicks in a row timed out on them.

The fixture is that shape: a canvas, a menu that opens on Escape, a button that throws.
"""
from pathlib import Path

import pytest_asyncio

from glyph.tools.browser import BrowserArgs, BrowserTool

PLAY = (Path(__file__).parent / "fixtures" / "play.html").as_uri()


@pytest_asyncio.fixture
async def tool():
    t = BrowserTool()
    try:
        await t.run(BrowserArgs(action="navigate", url=PLAY))
        yield t
    finally:
        await t.close()


async def _log(t):
    return (await t.run(BrowserArgs(action="read")))["text"]


def _names(read):
    return [e["name"] for e in read["elements"]]


async def test_a_closed_menu_is_not_offered_as_buttons(tool):
    read = await tool.run(BrowserArgs(action="read"))
    assert "Resume" not in _names(read) and "Quit" not in _names(read)
    assert "Break" in _names(read)
    assert "2 more controls" in read["not_shown"]


async def test_escape_is_a_real_key_and_what_it_opens_can_then_be_clicked(tool):
    res = await tool.run(BrowserArgs(action="press", key="Escape"))
    assert res["ok"] is True and res["key"] == "Escape"
    assert "menu open trusted=true" in await _log(tool)
    read = await tool.run(BrowserArgs(action="read"))
    resume = next(e for e in read["elements"] if e["name"] == "Resume")
    assert (await tool.run(BrowserArgs(action="click", element_index=resume["index"])))["ok"]
    assert "resumed" in await _log(tool)


async def test_a_held_key_is_held(tool):
    res = await tool.run(BrowserArgs(action="press", key="w", hold_ms=300))
    assert res["ok"] and res["held_ms"] == 300
    walked = int((await _log(tool)).split("walked ")[1].split()[0])
    assert walked >= 250


async def test_a_drag_pans_in_many_small_moves(tool):
    res = await tool.run(BrowserArgs(action="drag", x=400, y=400, to_x=600, to_y=450, button="right"))
    assert res["ok"] is True
    text = await _log(tool)
    assert "panned 200,50" in text and "button=2" in text
    assert int(text.split(" in ")[1].split()[0]) > 5, "a movement, not a teleport"


async def test_the_wheel_zooms_where_it_is_pointed(tool):
    assert (await tool.run(BrowserArgs(action="wheel", x=400, y=400, delta_y=-300)))["ok"]
    assert "zoom -1" in await _log(tool)


async def test_a_click_on_a_canvas_goes_to_a_point_and_says_what_it_hit(tool):
    res = await tool.run(BrowserArgs(action="click", x=300, y=320))
    assert res["ok"] is True and res["landed_on"].startswith("canvas")
    assert "clicked canvas at 300,320" in await _log(tool)


async def test_resize_is_seen_by_the_page(tool):
    res = await tool.run(BrowserArgs(action="resize", width=800, height=600))
    assert res["viewport"] == {"width": 800, "height": 600}
    assert "size 800x600" in await _log(tool)


async def test_console_shows_what_broke_and_a_new_page_starts_clean(tool):
    quiet = await tool.run(BrowserArgs(action="console"))
    assert quiet["count"] == 0 and "no errors" in quiet["summary"]
    read = await tool.run(BrowserArgs(action="read"))
    await tool.run(BrowserArgs(action="click", element_index=_names(read).index("Break")))
    await tool.run(BrowserArgs(action="wait", ms=300))
    loud = await tool.run(BrowserArgs(action="console"))
    texts = " | ".join(e["text"] for e in loud["errors"])
    assert "texture missing" in texts and "boom: scene is null" in texts
    assert {e["kind"] for e in loud["errors"]} == {"console.error", "uncaught"}
    await tool.run(BrowserArgs(action="navigate", url=PLAY))
    assert (await tool.run(BrowserArgs(action="console")))["count"] == 0


async def test_script_is_not_a_way_to_click(tool):
    res = await tool.run(BrowserArgs(action="navigate",
                                     url="javascript:document.getElementById('resume').click()"))
    assert res["ok"] is False and "does not run JavaScript" in res["error"]
    assert "resumed" not in await _log(tool)


async def test_a_point_outside_the_window_is_refused_with_the_window_size(tool):
    res = await tool.run(BrowserArgs(action="click", x=5000, y=10))
    assert res["ok"] is False and "outside" in res["error"] and res["viewport"]["width"] > 0


async def test_missing_pieces_are_named(tool):
    assert "needs a key" in (await tool.run(BrowserArgs(action="press")))["error"]
    assert "to_x/to_y" in (await tool.run(BrowserArgs(action="drag", x=1, y=1)))["error"]
    assert "delta_y" in (await tool.run(BrowserArgs(action="wheel")))["error"]
    assert "width and height" in (await tool.run(BrowserArgs(action="resize", width=500)))["error"]


async def test_the_description_says_to_test_like_a_person():
    d = BrowserTool.description
    for word in ("press", "drag", "wheel", "resize", "console"):
        assert word in d
    assert "grading itself" in d
