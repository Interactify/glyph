"""What the adversarial review of the new input actions proved wrong, one test each.

Every case here was reproduced against the first version: an MUI-style checkbox and a text-only
clickable link hidden from the read, a control inside an invisible web component still offered, a
menu read while fading in called closed, a console that kept the FIRST 500 errors and so never showed
the crash, a held Shift+W that could not be held, a repeat-guard that would have refused a second
Escape, and a <select> nothing could change.
"""
import json
from pathlib import Path

import pytest_asyncio

from glyph.tools.browser import BrowserArgs, BrowserTool, key_name

FIX = Path(__file__).parent / "fixtures"
WIDGETS = (FIX / "widgets.html").as_uri()


@pytest_asyncio.fixture
async def tool():
    t = BrowserTool()
    try:
        await t.run(BrowserArgs(action="navigate", url=WIDGETS))
        yield t
    finally:
        await t.close()


async def _read(t):
    return await t.run(BrowserArgs(action="read"))


def _el(read, name):
    return next((e for e in read["elements"] if e["name"] == name), None)


async def _log(t):
    return (await _read(t))["text"].splitlines()[0]


# ── what the read offers ──────────────────────────────────────────────────────────────────────────

async def test_an_invisible_input_laid_over_a_drawn_checkbox_is_offered_and_works(tool):
    read = await _read(tool)
    box = _el(read, "Select row")
    assert box is not None, [e["name"] for e in read["elements"]]
    assert (await tool.run(BrowserArgs(action="click", element_index=box["index"])))["ok"]
    assert "row selected true" in await _log(tool)


async def test_a_link_clicked_through_its_text_is_offered(tool):
    link = _el(await _read(tool), "Open the link")
    assert link is not None
    assert (await tool.run(BrowserArgs(action="click", element_index=link["index"])))["ok"]
    assert "link activated" in await _log(tool)


async def test_a_control_inside_an_invisible_web_component_is_not_offered(tool):
    assert _el(await _read(tool), "Ghost inside") is None


async def test_a_visible_web_component_is_not_reported_as_covered_by_its_own_host(tool):
    shiny = _el(await _read(tool), "Shiny")
    assert shiny is not None and "covered_by" not in shiny
    assert (await tool.run(BrowserArgs(action="click", element_index=shiny["index"])))["ok"]
    assert "shiny clicked" in await _log(tool)


async def test_a_menu_read_while_it_fades_in_is_not_called_closed(tool):
    assert _el(await _read(tool), "Drawer item") is None           # closed: not offered
    opener = _el(await _read(tool), "Open drawer")
    await tool.run(BrowserArgs(action="click", element_index=opener["index"]))
    assert _el(await _read(tool), "Drawer item") is not None       # opening: offered


async def test_a_control_that_faded_out_after_the_read_is_not_clicked(tool):
    fader = _el(await _read(tool), "Fading button")
    await tool._page.evaluate("document.getElementById('fader').classList.add('gone')")
    res = await tool.run(BrowserArgs(action="click", element_index=fader["index"]))
    assert res["ok"] is False and "no longer visible" in res["error"]
    assert "fader clicked" not in await _log(tool)


async def test_a_select_is_changed_by_typing_the_option(tool):
    sel = next(e for e in (await _read(tool))["elements"] if e["role"] == "select")
    res = await tool.run(BrowserArgs(action="type", element_index=sel["index"], text="High"))
    assert res["ok"] is True
    assert "quality hi" in await _log(tool)
    bad = await tool.run(BrowserArgs(action="type", element_index=sel["index"], text="Ultra"))
    assert bad["ok"] is False and bad["options"] == ["Low", "High"]


# ── console ────────────────────────────────────────────────────────────────────────────────────────

async def test_the_crash_after_a_flood_is_still_there_and_the_count_is_true(tool):
    spam = _el(await _read(tool), "Spam then crash")
    await tool.run(BrowserArgs(action="click", element_index=spam["index"]))
    await tool.run(BrowserArgs(action="wait", ms=300))
    c = await tool.run(BrowserArgs(action="console"))
    assert c["count"] == 701
    assert c["errors"][-1]["text"].endswith("the click crashed")
    flood = next(e for e in c["errors"] if e["text"] == "frame error")
    assert flood["times"] == 700, "one line that says how often, not 700 lines"
    assert c["warning_count"] == 1 and c["warnings"][0]["text"] == "texture fallback"


async def test_a_link_to_a_new_page_starts_its_console_clean(tool):
    read = await _read(tool)
    await tool.run(BrowserArgs(action="click", element_index=_el(read, "Spam then crash")["index"]))
    await tool.run(BrowserArgs(action="wait", ms=200))
    assert (await tool.run(BrowserArgs(action="console")))["count"] > 0
    read = await _read(tool)
    await tool.run(BrowserArgs(action="click", element_index=_el(read, "Go to play")["index"]))
    await tool.run(BrowserArgs(action="wait", ms=300))
    assert (await tool.run(BrowserArgs(action="console")))["count"] == 0


async def test_a_refused_navigate_does_not_wipe_the_errors_of_the_page_still_open(tool):
    read = await _read(tool)
    await tool.run(BrowserArgs(action="click", element_index=_el(read, "Spam then crash")["index"]))
    await tool.run(BrowserArgs(action="wait", ms=200))
    tool.allowed_urls = {"https://example.com/only"}
    assert (await tool.run(BrowserArgs(action="navigate", url="https://elsewhere.test/")))["ok"] is False
    assert (await tool.run(BrowserArgs(action="console")))["count"] == 701


# ── keys, points, distances ────────────────────────────────────────────────────────────────────────

def test_key_names_a_small_model_writes():
    assert key_name("escape") == "Escape" and key_name("esc") == "Escape"
    assert key_name("ctrl+s") == "Control+s" and key_name("shift+tab") == "Shift+Tab"
    assert key_name("space") == "Space" and key_name(" ") == "Space"
    assert key_name("w") == "w" and key_name("W") == "W" and key_name("+") == "+"


async def test_a_chord_can_be_held_and_repeats_like_a_keyboard(tool):
    res = await tool.run(BrowserArgs(action="press", key="shift+w", hold_ms=800))
    assert res["ok"] is True and res["key"] == "Shift+w"
    assert "sprint repeat" in await _log(tool)
    await tool.run(BrowserArgs(action="press", key="down", hold_ms=900))
    assert await tool._page.evaluate("window.__down") > 3


async def test_a_point_needs_both_numbers_and_not_an_element_too(tool):
    only_x = await tool.run(BrowserArgs(action="click", x=10))
    assert only_x["ok"] is False and "both x and y" in only_x["error"]
    both = await tool.run(BrowserArgs(action="click", element_index=0, x=10, y=10))
    assert both["ok"] is False and "not both" in both["error"]


def test_a_coordinate_pair_is_a_point():
    a = BrowserArgs(**{"action": "click", "coordinate": [120, 45]})
    assert (a.x, a.y) == (120, 45)


async def test_scroll_with_a_distance_goes_that_way(tool):
    await tool.run(BrowserArgs(action="scroll", direction="down"))
    y0 = await tool._page.evaluate("scrollY")
    await tool.run(BrowserArgs(action="scroll", delta_y=-400))
    assert await tool._page.evaluate("scrollY") == y0 - 400


async def test_script_hidden_behind_a_tab_is_still_script(tool):
    res = await tool.run(BrowserArgs(action="navigate", url="java\tscript:document.title='x'"))
    assert res["ok"] is False and "does not run JavaScript" in res["error"]


async def test_a_drag_and_a_wheel_say_where_they_landed(tool):
    drag = await tool.run(BrowserArgs(action="drag", x=200, y=600, to_x=300, to_y=600))
    assert "started_on" in drag and "ended_on" in drag
    wheel = await tool.run(BrowserArgs(action="wheel", x=200, y=600, delta_y=100))
    assert "landed_on" in wheel


# ── the loop that runs it ──────────────────────────────────────────────────────────────────────────

async def test_a_second_escape_is_not_refused_as_a_repeat():
    from glyph.agent.llm import AssistantTurn, ToolCall
    from glyph.agent.loop import run_agent
    from glyph.tools.base import Tool, ToolRegistry
    from pydantic import BaseModel

    class _A(BaseModel):
        action: str = ""
        key: str = ""
        ms: int = 0

    class _B(Tool):
        name, description, args_model = "browser", "fake", _A

        def __init__(self):
            self.calls = []

        async def run(self, args):
            self.calls.append(args.action)
            return {"ok": True, "action_done": args.action}

    class _LLM:
        def __init__(self, turns):
            self.turns = turns

        async def complete(self, *a, **kw):
            return self.turns.pop(0)

    b = _B()
    call = lambda i, a: AssistantTurn(content="", tool_calls=[ToolCall(f"c{i}", "browser", json.dumps(a))])
    turns = [call(i, {"action": act, "key": "Escape"}) for i, act in
             enumerate(["press", "press", "press", "console", "console", "wait", "wait"])]
    await run_agent("x", _LLM(turns + [AssistantTurn(content="done", tool_calls=[])]),
                    ToolRegistry([b]), lambda e: None)
    assert b.calls == ["press", "press", "press", "console", "console", "wait", "wait"]


def test_browser_failures_are_counted_per_action():
    from glyph.agent.loop import coarse_fingerprint
    assert coarse_fingerprint("browser", '{"action": "click", "element_index": 3}') == "browser:click"
    assert coarse_fingerprint("browser", '{"action": "press", "key": "Escape"}') == "browser:press:escape"
    assert coarse_fingerprint("browser", '{"action": "navigate"}') != coarse_fingerprint("browser", '{"action": "drag"}')


# ── the second review: the loop must still stop a runaway ──────────────────────────────────────────

def _fake_browser_and_llm(turns, fail_when):
    from glyph.agent.llm import AssistantTurn
    from glyph.tools.base import Tool, ToolRegistry
    from pydantic import BaseModel

    class _A(BaseModel):
        action: str = ""
        key: str = ""
        element_index: int | None = None
        command: str = ""

    class _B(Tool):
        name, description, args_model = "browser", "fake", _A

        def __init__(self):
            self.calls = []

        async def run(self, args):
            self.calls.append(args.model_dump())
            ok = not fail_when(args)
            return {"ok": ok, "action_done": args.action, **({} if ok else {"error": "nope"})}

    class _Sh(Tool):
        name, description, args_model = "shell", "fake", _A

        def __init__(self):
            self.runs = 0

        async def run(self, args):
            self.runs += 1
            return {"ok": False, "exit_code": 1, "stdout": "", "stderr": "1 failing"}

    class _LLM:
        def __init__(self, t):
            self.t = t

        async def complete(self, *a, **kw):
            return self.t.pop(0) if self.t else AssistantTurn(content="done", tool_calls=[])

    b, sh = _B(), _Sh()
    return b, sh, ToolRegistry([b, sh]), _LLM(turns)


async def test_a_failing_click_between_working_key_presses_is_stopped():
    from glyph.agent.llm import AssistantTurn, ToolCall
    from glyph.agent.loop import run_agent
    turns = []
    for i in range(20):
        turns.append(AssistantTurn(content="", tool_calls=[ToolCall(f"a{i}", "browser", '{"action":"click","element_index":5}')]))
        turns.append(AssistantTurn(content="", tool_calls=[ToolCall(f"b{i}", "browser", '{"action":"press","key":"Escape"}')]))
    b, sh, reg, llm = _fake_browser_and_llm(turns, lambda a: a.action == "click")
    await run_agent("x", llm, reg, lambda e: None, max_steps=0)
    clicks = [c for c in b.calls if c["action"] == "click"]
    assert len(clicks) <= 3, f"the same failing click ran {len(clicks)} times"


async def test_a_failing_command_between_key_presses_is_still_stopped():
    from glyph.agent.llm import AssistantTurn, ToolCall
    from glyph.agent.loop import run_agent
    turns = []
    for i in range(20):
        turns.append(AssistantTurn(content="", tool_calls=[ToolCall(f"s{i}", "shell", '{"command":"npm test"}')]))
        turns.append(AssistantTurn(content="", tool_calls=[ToolCall(f"p{i}", "browser", '{"action":"press","key":"Escape"}')]))
    b, sh, reg, llm = _fake_browser_and_llm(turns, lambda a: False)
    await run_agent("x", llm, reg, lambda e: None, max_steps=0)
    assert sh.runs < 20, "a key press is not progress on a failing build"


async def test_the_same_input_without_end_is_stopped():
    from glyph.agent.llm import AssistantTurn, ToolCall
    from glyph.agent.loop import _SAME_INPUT_MAX, run_agent
    turns = [AssistantTurn(content="", tool_calls=[ToolCall(f"p{i}", "browser", '{"action":"press","key":"ArrowRight"}')])
             for i in range(_SAME_INPUT_MAX + 10)]
    b, sh, reg, llm = _fake_browser_and_llm(turns, lambda a: False)
    await run_agent("x", llm, reg, lambda e: None, max_steps=0)
    assert len(b.calls) == _SAME_INPUT_MAX
