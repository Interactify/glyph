"""The parsers against Cua Driver's REAL shapes (acceptance run 1), and the tool end to end over a
fake that answers exactly those shapes. The first version parsed guessed shapes: every test passed,
and the real driver's Calculator could not be found by its name, its bundle id or its path."""
from __future__ import annotations

import pytest

from glyph.mcp.manager import McpManager
from glyph.plugins.computer import client as C
from glyph.plugins.computer.scope import ScopeError, refused_app, resolve_app
from tests.backend.plugins.computer.fake_cua import (ACTION_TOOLS, FakeState, make_fake_cua,
                                                     real_shape)
from tests.backend.plugins.computer.harness import Rig


def _structured(name: str) -> dict:
    return {"ok": True, "content": "a summary, not the data", "structured": real_shape(name)}


# ---- the parsers ------------------------------------------------------------------------------

def test_list_apps_reads_the_structured_rows_with_installed_but_not_running_apps():
    apps = {a.name: a for a in C.parse_apps(_structured("list_apps"))}
    assert apps["Calculator"] == C.AppRow(51939, "com.apple.calculator", "Calculator", True,
                                          "/System/Applications/Calculator.app")
    # not running: the driver says pid 0 — never an address
    assert apps["TextEdit"].pid is None and apps["TextEdit"].running is False
    assert apps["Notes"].launch_path is None


def test_the_summary_text_alone_is_not_the_data():
    """Acceptance run 1's failure, pinned: the text beside the data is a summary."""
    assert C.parse_apps({"ok": True, "content": "4 apps (2 running)"}) == []


def test_permissions_read_booleans_beside_a_source_object():
    p = C.parse_perms(real_shape("permissions_status"))
    assert (p.accessibility, p.screen_recording) == (True, True)
    assert p.source == "driver-daemon com.trycua.driver"
    p = C.parse_perms({**real_shape("check_permissions"), "screen_recording": False})
    assert p.screen_recording is False


def test_windows_and_launch_read_the_documented_fields():
    (w,) = C.parse_windows(real_shape("list_windows"))
    assert (w.window_id, w.pid, w.title, w.on_screen, w.z_index) == (11, 51939, "Calculator", True, 7)
    launched = real_shape("launch_app")
    assert C.parse_windows(launched)[0].window_id == 11


def test_a_look_reads_the_structured_snapshot_and_the_image_block():
    from tests.backend.plugins.computer.fake_cua import CALC_B64
    look = C.parse_look({**_structured("get_window_state"), "screenshot_b64": CALC_B64})
    assert look.snapshot_id == "s0a1b2c3d" and look.capture_id == "cap-0001"
    assert look.image_size == (400, 600)
    assert "[element_index 4] AXStaticText \"Result\" = 42" in look.elements_md


# ---- name resolution --------------------------------------------------------------------------

APPS = C.parse_apps(_structured("list_apps"))


@pytest.mark.parametrize("wanted", ["Calculator", "calculator", "com.apple.calculator",
                                    "COM.APPLE.CALCULATOR", "/System/Applications/Calculator.app",
                                    "/System/Applications/Calculator.app/"])
def test_calculator_resolves_by_name_bundle_or_path(wanted):
    assert resolve_app(APPS, wanted).bundle_id == "com.apple.calculator"


def test_an_installed_app_that_is_not_running_resolves():
    row = resolve_app(APPS, "TextEdit")
    assert row.bundle_id == "com.apple.TextEdit" and not row.running
    assert resolve_app(APPS, "/System/Applications/TextEdit.app").name == "TextEdit"


@pytest.mark.parametrize("wanted", ["Calc", "/Applications/Calculator.app", "Calculator.app",
                                    "/System/Applications/Calculator", "/System/Applications"])
def test_no_near_miss_resolves(wanted):
    with pytest.raises(ScopeError):
        resolve_app(APPS, wanted)


def test_the_real_driver_bundle_is_refused():
    assert refused_app("com.trycua.driver")


# ---- the fake is as strict as the driver -------------------------------------------------------

async def test_an_argument_the_real_schema_lacks_is_an_error():
    state = FakeState()
    mgr = McpManager.in_memory({"cua-driver": make_fake_cua(state)})
    await mgr.connect_all()
    try:
        res = await mgr.call_tool("cua-driver", "invoke_menu",
                                  {"pid": 101, "window_id": 11, "path": ["View"],
                                   "delivery_mode": "background"})
        assert res["ok"] is False and "delivery_mode" in res["error"]
    finally:
        await mgr.shutdown()


# ---- the tool, end to end over the real shapes -------------------------------------------------

@pytest.fixture
async def rig():
    r = Rig()
    try:
        yield r
    finally:
        await r.close()


async def test_open_by_path_finds_calculator(rig):
    res = await rig.open(rig.tool("s1"), "/System/Applications/Calculator.app")
    assert res["ok"], res
    assert res["app"] == "Calculator" and res["windows"] == [{"window": 11, "title": "Calculator"}]


async def test_open_an_installed_app_launches_it_by_bundle_id_in_the_background(rig):
    res = await rig.open(rig.tool("s1"), "TextEdit")
    assert res["ok"], res
    assert [c for c in rig.state.calls if c[0] in ACTION_TOOLS] == [
        ("launch_app", {"bundle_id": "com.apple.TextEdit"})]
    assert res["windows"] == [{"window": 66, "title": "Untitled"}]


async def test_the_frontmost_window_is_the_highest_z_index(rig):
    calc = rig.state.apps[0]
    back = dict(calc.windows[0], window_id=12, title="Back", z_index=1)
    front = dict(calc.windows[0], window_id=13, title="Front", z_index=9)
    calc.windows = [back, front]
    tool = rig.tool("s1")
    assert (await rig.open(tool, "Calculator"))["ok"]
    assert (await rig.call(tool, action="look"))["window"] == 13


async def test_a_pixel_double_click_stays_in_window_pixels(rig):
    """`double_click`'s x,y are SCREEN coordinates in the real schema — Glyph never sends it pixels;
    a pixel double-click is `click` with count 2, in the window's own picture."""
    tool = rig.tool("s1")
    assert (await rig.open(tool, "Calculator"))["ok"]
    await rig.call(tool, action="look")
    assert (await rig.call(tool, action="double_click", x=5, y=6))["ok"]
    (last,) = [c for c in rig.state.calls if c[0] in ("click", "double_click")]
    assert last == ("click", {"pid": 101, "window_id": 11, "x": 5.0, "y": 6.0,
                              "capture_id": "cap-1", "count": 2, "delivery_mode": "background"})
    assert (await rig.call(tool, action="double_click", element=1))["ok"]
    assert rig.state.calls[-1][0] == "double_click" and "x" not in rig.state.calls[-1][1]


async def test_a_launch_that_took_focus_says_so(rig, monkeypatch):
    import tests.backend.plugins.computer.fake_cua as F
    real = F.real_shape

    def shape(name):
        d = real(name)
        if name == "launch_app":
            d["self_activation_suppressed"] = False
        return d
    monkeypatch.setattr(F, "real_shape", shape)
    res = await rig.open(rig.tool("s1"), "TextEdit")
    assert res["ok"] and "took the focus" in res["note"]


async def test_a_launch_that_kept_focus_says_nothing(rig):
    res = await rig.open(rig.tool("s1"), "TextEdit")
    assert res["ok"] and "note" not in res
