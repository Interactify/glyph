"""The driver client: the only surface over Cua Driver, allow-listed, always background."""
from __future__ import annotations

import ast
import inspect

import pytest

from glyph.mcp.manager import McpManager
from glyph.plugins.computer import client as client_mod
from glyph.plugins.computer.client import ALLOWED, FORBIDDEN, CuaClient
from tests.backend.plugins.computer.fake_cua import (ACTION_TOOLS, CALC_B64, FORBIDDEN_TOOLS, FakeState,
                                                     make_fake_cua)


@pytest.fixture
async def rig():
    state = FakeState()
    mgr = McpManager.in_memory({"cua-driver": make_fake_cua(state)})
    await mgr.connect_all()
    try:
        yield state, CuaClient(mgr, "cua-driver")
    finally:
        await mgr.shutdown()


async def test_list_apps_parses_rows(rig):
    state, c = rig
    apps = await c.list_apps()
    calc = next(a for a in apps if a.name == "Calculator")
    assert (calc.pid, calc.bundle_id, calc.running) == (101, "com.apple.calculator", True)


async def test_list_windows_always_sends_pid_and_drops_other_pids(rig):
    state, c = rig
    state.lying_windows = True
    wins = await c.list_windows(101)
    assert [w.window_id for w in wins] == [11]
    assert all(w.pid == 101 for w in wins)
    sent = [a for t, a in state.calls if t == "list_windows"]
    assert sent == [{"pid": 101}]


@pytest.mark.parametrize("mode", ["content", "json"])
async def test_window_state_parses_in_both_image_modes(rig, mode):
    state, c = rig
    state.image_mode = mode
    look = await c.window_state(101, 11, screenshot=True)
    assert look.image_b64 == CALC_B64
    assert look.image_size == (400, 600)
    assert look.snapshot_id == "s00000001"
    assert "AXButton" in look.elements_md
    args = next(a for t, a in state.calls if t == "get_window_state")
    assert args == {"pid": 101, "window_id": 11, "include_accessibility_tree": True,
                    "include_screenshot": True, "max_image_dimension": 1280}


async def test_window_state_without_a_screenshot(rig):
    state, c = rig
    look = await c.window_state(101, 11, screenshot=False)
    assert look.image_b64 is None and look.image_size is None


async def _every_action(c: CuaClient):
    return [
        await c.click(101, 11, element=3, snapshot_id="s00000001"),
        await c.click(101, 11, x=5, y=6, snapshot_id="s00000001", kind="double_click"),
        await c.click(101, 11, element=2, kind="right_click"),
        await c.type_text(101, 11, 4, "hello", "s00000001"),
        await c.press_key(101, 11, "a", ["cmd"]),
        await c.hotkey(101, 11, ["cmd", "z"]),
        await c.scroll(101, 11, "down", 3),
        await c.invoke_menu(101, 11, ["View", "Scientific"]),
    ]


async def test_every_action_is_background_and_sends_nothing_forbidden(rig):
    state, c = rig
    results = await _every_action(c)
    assert all(r.ok and r.effect == "verified" for r in results)
    acts = [(t, a) for t, a in state.calls if t in ACTION_TOOLS]
    assert len(acts) == 8
    for tool, args in acts:
        if tool == "invoke_menu":            # its real schema has no delivery_mode (it is AX only)
            assert "delivery_mode" not in args
        else:
            assert args.get("delivery_mode") == "background", tool
        for bad in ("target", "scope", "urls", "screenshot_out_file", "delay_ms"):
            assert bad not in args, (tool, bad)


async def test_click_by_element_sends_the_element_and_snapshot(rig):
    state, c = rig
    await c.click(101, 11, element=3, snapshot_id="s00000001")
    assert state.calls[-1] == ("click", {"pid": 101, "window_id": 11, "element_index": 3,
                                         "snapshot_id": "s00000001", "delivery_mode": "background"})


async def test_launch_sends_the_bundle_id_only(rig):
    state, c = rig
    launched = await c.launch("com.apple.calculator")
    assert launched.pid == 101 and [w.window_id for w in launched.windows] == [11]
    assert state.calls[-1] == ("launch_app", {"bundle_id": "com.apple.calculator"})


async def test_permissions_never_prompt_and_read_unknown_as_none(rig):
    state, c = rig
    p = await c.permissions()
    assert (p.accessibility, p.screen_recording) == (True, True)
    assert state.calls[-1] == ("check_permissions", {"prompt": False})
    state.perms = {"something": "else"}
    p = await c.permissions()
    assert (p.accessibility, p.screen_recording) == (None, None)


async def test_an_unverifiable_effect_is_not_ok(rig):
    state, c = rig
    state.effect = "unverifiable"
    r = await c.click(101, 11, element=3)
    assert r.ok is False and r.effect == "unverifiable"


async def test_a_tool_outside_the_allow_list_raises(rig):
    state, c = rig
    with pytest.raises(AssertionError):
        await c._call("get_desktop_state", {})
    assert state.calls == []


async def test_run_over_every_method_no_forbidden_name_is_ever_called(rig):
    state, c = rig
    await c.list_apps()
    await c.list_windows(101)
    await c.window_state(101, 11, screenshot=True)
    await c.launch("com.apple.calculator")
    await _every_action(c)
    await c.permissions()
    await c.start_session()
    await c.end_session()
    assert not set(state.names()) & set(FORBIDDEN)
    assert set(state.names()) <= set(ALLOWED)


def test_the_allow_list_is_what_the_source_calls():
    src = inspect.getsource(client_mod)
    tree = ast.parse(src)
    literals = set()
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr in ("_call", "_read", "_act") and node.args
                and isinstance(node.args[0], ast.Constant)):
            literals.add(node.args[0].value)
    assert len(literals) >= 12, literals
    assert literals <= ALLOWED, literals - ALLOWED
    assert not ALLOWED & FORBIDDEN
    assert set(FORBIDDEN_TOOLS) <= FORBIDDEN
    assert ALLOWED == frozenset({"list_apps", "list_windows", "get_window_state", "launch_app",
                                 "click", "double_click", "right_click", "type_text", "press_key",
                                 "hotkey", "scroll", "invoke_menu", "check_permissions",
                                 "start_session", "end_session"})


def test_png_size_reads_the_header():
    assert client_mod.png_size(CALC_B64) == (400, 600)
    assert client_mod.png_size("bm90IGEgcG5n") is None
    assert client_mod.png_size("%%%") is None


def test_parsing_is_tolerant_and_drops_what_it_cannot_read():
    rows = client_mod.parse_apps({"ok": True, "content": '[{"process_id": 7, "bundleIdentifier": "a.b", '
                                                         '"localizedName": "AB"}, {"garbage": 1}, 5]'})
    assert [(r.pid, r.bundle_id, r.name, r.running) for r in rows] == [(7, "a.b", "AB", True)]
    wins = client_mod.parse_windows({"windows": [{"id": 3, "pid": 7, "title": "t"}, {"pid": 7},
                                                 {"id": "x", "pid": 7}]})
    assert [(w.window_id, w.pid, w.title) for w in wins] == [(3, 7, "t")]
