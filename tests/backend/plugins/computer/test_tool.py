"""The `computer` tool end to end over the fake driver: the look, the actions, and the targets it
refuses — a window, an app, a key and a pid that are not the approved app's."""
from __future__ import annotations

import pytest

from glyph import config
from glyph.plugins.computer.tool import ComputerTool
from tests.backend.plugins.computer.fake_cua import ACTION_TOOLS, CALC_B64
from tests.backend.plugins.computer.harness import Rig


@pytest.fixture
async def rig():
    r = Rig()
    try:
        yield r
    finally:
        await r.close()


def _actions(rig):
    return [c for c in rig.state.calls if c[0] in ACTION_TOOLS]


async def _opened(rig, sid="s1", **kw):
    tool = rig.tool(sid, **kw)
    res = await rig.open(tool, "Calculator")
    assert res["ok"], res
    return tool


def test_the_description_is_short_and_says_how():
    d = ComputerTool.description
    assert len(d) <= 900
    assert "background" in d and "approves" in d and "look again" in d


@pytest.mark.parametrize("vision, key, other", [(True, "screenshot_b64", "preview_b64"),
                                                (False, "preview_b64", "screenshot_b64")])
async def test_look_goes_through_the_vision_rule_unchanged(rig, vision, key, other):
    tool = await _opened(rig, vision=vision)
    res = await rig.call(tool, action="look")
    assert res["ok"], res
    assert res[key] == CALC_B64                 # the driver's bytes, never rescaled by Glyph
    assert other not in res
    assert res["app"] == "Calculator" and res["window"] == 11 and res["size"] == [400, 600]
    assert "AXButton" in res["elements"]


async def test_the_elements_are_capped(rig, monkeypatch):
    monkeypatch.setattr(config, "COMPUTER_TREE_CHARS", 20)
    tool = await _opened(rig)
    res = await rig.call(tool, action="look")
    assert len(res["elements"]) <= 20 + len("\n… (cut)")


async def test_click_by_element_sends_the_window_the_snapshot_and_background(rig):
    tool = await _opened(rig)
    await rig.call(tool, action="look")
    res = await rig.call(tool, action="click", element=3)
    assert res == {"ok": True, "did": "click element 3 in Calculator", "effect": "verified"}
    assert _actions(rig)[-1] == ("click", {"pid": 101, "window_id": 11, "element_index": 3,
                                           "snapshot_id": "s00000001", "delivery_mode": "background"})


async def test_a_pixel_click_before_any_look_is_refused(rig):
    tool = await _opened(rig)
    res = await rig.call(tool, action="click", x=5, y=5)
    assert res["ok"] is False and "look" in res["error"]
    assert _actions(rig) == []


async def test_a_pixel_click_inside_the_latest_picture(rig):
    tool = await _opened(rig)
    await rig.call(tool, action="look")
    assert (await rig.call(tool, action="click", x=5, y=5))["ok"]
    assert _actions(rig)[-1][1]["x"] == 5
    res = await rig.call(tool, action="click", x=400, y=5)
    assert res["ok"] is False
    assert len(_actions(rig)) == 1


async def test_expired_capture_rebinds_once_when_window_size_matches(rig):
    tool = await _opened(rig)
    await rig.call(tool, action="look")
    rig.state.expired_captures.add("cap-1")
    res = await rig.call(tool, action="click", x=5, y=5)
    assert res["ok"] is True, res
    clicks = [a for name, a in rig.state.calls if name == "click"]
    assert len(clicks) == 2
    assert clicks[0]["capture_id"] == "cap-1"
    assert clicks[1]["capture_id"] == "cap-2"


async def test_expired_capture_refuses_when_window_resized(rig):
    tool = await _opened(rig)
    await rig.call(tool, action="look")
    rig.state.expired_captures.add("cap-1")
    rig.state.screenshot_size_override = (800, 600)
    res = await rig.call(tool, action="click", x=5, y=5)
    assert res["ok"] is False and "window size changed" in res["error"]
    clicks = [a for name, a in rig.state.calls if name == "click"]
    assert len(clicks) == 1


async def test_both_or_neither_target_is_refused(rig):
    tool = await _opened(rig)
    await rig.call(tool, action="look")
    assert (await rig.call(tool, action="click"))["ok"] is False
    assert (await rig.call(tool, action="click", element=3, x=1, y=1))["ok"] is False
    assert _actions(rig) == []


def test_extra_arguments_are_invalid():
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        ComputerTool.args_model(action="click", target={"kind": "desktop"})
    with pytest.raises(ValidationError):
        ComputerTool.args_model(action="click", pid=202)
    with pytest.raises(ValidationError):
        ComputerTool.args_model(action="drag")


async def test_type_needs_an_element_and_a_short_text(rig):
    tool = await _opened(rig)
    await rig.call(tool, action="look")
    res = await rig.call(tool, action="type", text="hello")
    assert res["ok"] is False and "element" in res["error"]
    res = await rig.call(tool, action="type", element=4, text="x" * 501)
    assert res["ok"] is False and "500" in res["error"]
    assert _actions(rig) == []
    res = await rig.call(tool, action="type", element=4, text="6*7")
    assert res["ok"], res
    assert _actions(rig)[-1] == ("type_text", {"text": "6*7", "pid": 101, "window_id": 11,
                                               "element_index": 4, "snapshot_id": "s00000001",
                                               "delivery_mode": "background"})


async def test_an_unverifiable_effect_is_reported_as_such(rig):
    tool = await _opened(rig)
    await rig.call(tool, action="look")
    rig.state.effect = "unverifiable"
    res = await rig.call(tool, action="click", element=3)
    # Sent, not failed: acceptance run 2 showed every such click had landed, and reading it as an
    # error sent the model flailing between clicks and keys. It is delivered and unconfirmed.
    assert res["ok"] is True and res["effect"] == "unverifiable" and res["verified"] is False
    assert "error" not in res
    assert "look again" in res["note"] and "foreground" in res["note"]
    assert all(a.get("delivery_mode") != "foreground" for _t, a in rig.state.calls)


async def test_key_scroll_and_menu(rig):
    tool = await _opened(rig)
    assert (await rig.call(tool, action="key", key="7"))["ok"]
    assert _actions(rig)[-1] == ("press_key", {"key": "7", "pid": 101, "window_id": 11,
                                               "delivery_mode": "background"})
    assert (await rig.call(tool, action="key", key="cmd+z"))["ok"]
    assert _actions(rig)[-1][1]["modifiers"] == ["cmd"]
    assert (await rig.call(tool, action="scroll", direction="down", amount=500))["ok"]
    assert _actions(rig)[-1][1]["amount"] == config.COMPUTER_SCROLL_MAX
    assert (await rig.call(tool, action="scroll", direction="up", amount=-4))["ok"]
    assert _actions(rig)[-1][1]["amount"] == 1
    assert (await rig.call(tool, action="scroll"))["ok"] is False
    assert (await rig.call(tool, action="menu", path=["View", "Scientific"]))["ok"]
    assert _actions(rig)[-1] == ("invoke_menu", {"pid": 101, "window_id": 11,
                                                 "path": ["View", "Scientific"]})


async def test_an_action_before_any_open_is_refused(rig):
    tool = rig.tool("s1")
    res = await rig.call(tool, action="look")
    assert res["ok"] is False and "open" in res["error"]
    assert rig.state.calls == [] or all(c[0] not in ACTION_TOOLS for c in rig.state.calls)


# ---- adversarial, end to end -----------------------------------------------------------------

async def test_another_apps_window_is_refused(rig):
    tool = await _opened(rig)
    rig.state.lying_windows = True
    await rig.call(tool, action="look")
    res = await rig.call(tool, action="click", window=22, element=1)
    assert res["ok"] is False
    res = await rig.call(tool, action="look", window=22)
    assert res["ok"] is False
    assert all(a.get("window_id") != 22 and a.get("pid") != 202 for _t, a in rig.state.calls
               if _t != "list_windows")


async def test_a_look_alike_bundle_asks_again_and_nothing_reaches_other_apps(rig):
    tool = await _opened(rig)
    rig.state.apps.append(type(rig.state.apps[0])("Calculator 2", "com.apple.calculator2", 606,
                                                  [{"window_id": 66, "title": "C2"}]))
    res = await rig.open(tool, "com.apple.calculator2", allow=False)
    assert res["ok"] is False and "did not allow" in res["error"]
    assert len(rig.of("app_access_requested")) == 2
    assert all(a.get("pid") not in (202, 303, 606) for _t, a in _actions(rig))


async def test_an_app_switching_key_is_refused(rig):
    tool = await _opened(rig)
    res = await rig.call(tool, action="key", key="tab", modifiers=["cmd"])
    assert res["ok"] is False
    assert _actions(rig) == []


async def test_pid_reuse_is_caught(rig):
    tool = await _opened(rig)
    await rig.call(tool, action="look")
    rig.state.pid_owner[101] = "com.apple.finder"
    res = await rig.call(tool, action="click", element=3)
    assert res["ok"] is False and "Calculator is no longer running" in res["error"]
    assert _actions(rig) == []


async def test_naming_another_app_on_an_action_needs_its_own_grant(rig):
    tool = await _opened(rig)
    res = await rig.call(tool, action="look", app="Finder")
    assert res["ok"] is False and "open" in res["error"]
    assert not any(a.get("pid") == 202 for _t, a in rig.state.calls if _t == "get_window_state")


def test_an_unconfirmed_action_reads_as_sent_not_as_an_error():
    from glyph.agent.loop import _summarize
    from glyph.agent.llm import ToolCall
    tc = ToolCall(id="c1", name="computer", arguments='{"action": "click", "app": "Calculator", "element": 2}')
    line = _summarize({"ok": True, "did": "click element 2 in Calculator", "effect": "unverifiable",
                       "verified": False, "note": "x"}, tc)
    assert line == "click element 2 in Calculator · sent, not confirmed"
    line = _summarize({"ok": True, "did": "click element 2 in Calculator", "effect": "done"}, tc)
    assert line == "click element 2 in Calculator"
