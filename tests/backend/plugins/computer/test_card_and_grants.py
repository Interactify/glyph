"""The per-app card: asked the first time a conversation wants an app, answered by the person, and
never answered by anything else — not auto-approve, not a refused app, not missing permissions."""
from __future__ import annotations

import asyncio

import pytest

from tests.backend.plugins.computer.fake_cua import ACTION_TOOLS, App, _window
from tests.backend.plugins.computer.harness import Rig, settled


@pytest.fixture
async def rig():
    r = Rig()
    try:
        yield r
    finally:
        await r.close()


def _actions(rig):
    return [c for c in rig.state.calls if c[0] in ACTION_TOOLS]


async def test_open_asks_once_with_the_exact_sentence_and_launches_nothing_before(rig):
    for a in rig.state.apps:
        if a.name == "Calculator":
            a.running = False
    tool = rig.tool("s1")
    task = asyncio.create_task(rig.call(tool, action="open", app="Calculator"))
    async with asyncio.timeout(5):
        while not rig.of("app_access_requested"):
            await asyncio.sleep(0.01)
    cards = rig.of("app_access_requested")
    assert len(cards) == 1
    assert cards[0]["question"] == "Glyph wants to see and operate Calculator — allow for this session?"
    assert cards[0]["app"] == "Calculator" and cards[0]["bundle_id"] == "com.apple.calculator"
    assert _actions(rig) == []                     # nothing launched before the answer
    rig.approvals.resolve(cards[0]["id"], True)
    res = await task
    assert res["ok"], res
    assert _actions(rig) == [("launch_app", {"bundle_id": "com.apple.calculator"})]
    assert res["app"] == "Calculator"
    assert res["windows"] == [{"window": 11, "title": "Calculator"}]


async def test_a_running_app_is_not_launched(rig):
    tool = rig.tool("s1")
    res = await rig.open(tool, "Calculator")
    assert res["ok"], res
    assert _actions(rig) == []


async def test_a_second_open_in_the_same_session_asks_nothing_another_session_asks(rig):
    t1 = rig.tool("s1")
    assert (await rig.open(t1, "Calculator"))["ok"]
    assert len(rig.of("app_access_requested")) == 1
    res = await rig.call(t1, action="open", app="Calculator")     # no card needed: returns at once
    assert res["ok"]
    assert len(rig.of("app_access_requested")) == 1
    await rig.controller.release("s1")
    t2 = rig.tool("s2")
    assert (await rig.open(t2, "Calculator"))["ok"]
    assert len(rig.of("app_access_requested", "s2")) == 1


async def test_deny_refuses_and_nothing_is_sent(rig):
    tool = rig.tool("s1")
    res = await rig.open(tool, "Calculator", allow=False)
    assert res["ok"] is False
    assert res["error"] == "The person did not allow Glyph to operate Calculator."
    assert _actions(rig) == []
    assert rig.of("computer_status") == []


@pytest.mark.parametrize("app", ["Terminal", "com.apple.Terminal", "CuaDriver"])
async def test_a_refused_app_gets_no_card(rig, app):
    tool = rig.tool("s1")
    res = await rig.call(tool, action="open", app=app)
    assert res["ok"] is False and "does not operate" in res["error"]
    assert rig.of("app_access_requested") == []
    assert _actions(rig) == []


def _safari(rig, title: str) -> App:
    app = App("Safari", "com.apple.Safari", 707, [_window(77, 707, "Safari", title, 1000, 700)],
              launch_path="/Applications/Safari.app")
    rig.state.apps.append(app)
    return app


async def test_a_browser_gets_the_card_and_is_operated_on_a_yes(rig):
    _safari(rig, "Example Domain")
    tool = rig.tool("s1")
    res = await rig.open(tool, "Safari")
    assert res["ok"], res
    cards = rig.of("app_access_requested")
    assert [c["bundle_id"] for c in cards] == ["com.apple.Safari"]
    look = await rig.call(tool, action="look")
    assert look["ok"] and look["title"] == "Example Domain", look


async def test_a_browser_showing_glyph_is_not_operated(rig):
    """Glyph's approval cards are on its own page: a click there would answer them as the person."""
    safari = _safari(rig, "Example Domain")
    tool = rig.tool("s1")
    assert (await rig.open(tool, "Safari"))["ok"]
    assert (await rig.call(tool, action="look"))["ok"]
    safari.windows[0]["title"] = "Glyph"            # the model switched to Glyph's tab
    for args in ({"action": "look"}, {"action": "click", "element": 1},
                 {"action": "key", "key": "return"}, {"action": "scroll", "direction": "down"}):
        res = await rig.call(tool, **args)
        assert res["ok"] is False and "Glyph's own page" in res["error"], (args, res)
    assert _actions(rig) == []


async def test_open_with_a_url_opens_it_in_the_browser(rig):
    """Typing an address and pressing Return is refused in a browser with two windows
    (same_pid_keyboard_ambiguity, 22/10): the address goes with the launch instead."""
    _safari(rig, "Example Domain")
    tool = rig.tool("s1")
    res = await rig.open(tool, "Safari", url="dev.oldboys.pw")
    assert res["ok"], res
    assert _actions(rig) == [("launch_app", {"bundle_id": "com.apple.Safari",
                                             "urls": ["https://dev.oldboys.pw"]})]
    assert res["opened"] == "https://dev.oldboys.pw"


async def test_a_url_is_only_for_a_browser(rig):
    res = await rig.open(rig.tool("s1"), "Notes", url="https://example.com")
    assert res["ok"] is False and "browser" in res["error"]
    assert rig.of("app_access_requested") == [] and _actions(rig) == []


async def test_a_bad_url_is_refused_before_the_card(rig):
    _safari(rig, "Example Domain")
    res = await rig.open(rig.tool("s1"), "Safari", url="file:///etc/passwd")
    assert res["ok"] is False
    assert rig.of("app_access_requested") == [] and _actions(rig) == []


async def test_a_window_titled_glyph_in_another_app_is_operated(rig):
    for a in rig.state.apps:
        if a.name == "Notes":
            a.windows[0]["title"] = "Glyph"
    tool = rig.tool("s1")
    assert (await rig.open(tool, "Notes"))["ok"]
    assert (await rig.call(tool, action="look"))["ok"]


async def test_auto_approve_does_not_grant_app_access(rig):
    """D7: the per-session auto-approve is a yes to risky commands, not to operating an app. The
    tool has no auto-approve path at all: the card is shown and waited on."""
    tool = rig.tool("s1")
    task = asyncio.create_task(rig.call(tool, action="open", app="Calculator"))
    await settled(rig, task)
    await asyncio.sleep(0.1)                       # and it keeps waiting
    assert not task.done()                         # waiting on the person
    assert len(rig.of("app_access_requested")) == 1
    rig.approvals.deny_session("s1")
    assert (await task)["ok"] is False


async def test_missing_screen_recording_is_an_honest_error_and_no_card(rig):
    rig.state.perms = {"accessibility": True, "screen_recording": False}
    tool = rig.tool("s1")
    res = await rig.call(tool, action="open", app="Calculator")
    assert res["ok"] is False
    assert "Screen Recording" in res["error"] and "Settings → Computer use" in res["error"]
    assert rig.of("app_access_requested") == []


async def test_missing_accessibility_names_it(rig):
    rig.state.perms = {"accessibility": False, "screen_recording": True}
    res = await rig.call(rig.tool("s1"), action="open", app="Calculator")
    assert res["ok"] is False and "Accessibility" in res["error"]


async def test_an_unknown_app_is_refused_without_a_card(rig):
    res = await rig.call(rig.tool("s1"), action="open", app="Calc")
    assert res["ok"] is False and "no app named" in res["error"]
    assert rig.of("app_access_requested") == []


async def test_forget_drops_the_grants(rig):
    tool = rig.tool("s1")
    assert (await rig.open(tool, "Calculator"))["ok"]
    assert rig.controller.granted("s1", "COM.APPLE.CALCULATOR")
    rig.controller.forget("s1")
    assert not rig.controller.granted("s1", "com.apple.calculator")
