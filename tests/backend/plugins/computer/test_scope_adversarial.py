"""The app-scope rules against someone trying: another app's window, a bundle id spelled to look
like the approved one, a point outside the window, a shortcut that switches apps, a menu that
leaves the app, and apps Glyph never operates. Each case also runs the rule against the fake driver
and asserts no action reached the wrong target."""
from __future__ import annotations

import math

import pytest

from glyph.mcp.manager import McpManager
from glyph.plugins.computer.client import AppRow, CuaClient, WindowRow
from glyph.plugins.computer.scope import (ScopeError, check_browser_window, check_keys, check_menu,
                                          check_point, check_url, check_window, is_browser,
                                          refused_app, resolve_app, same_app)
from tests.backend.plugins.computer.fake_cua import ACTION_TOOLS, FakeState, make_fake_cua


@pytest.fixture
async def rig():
    state = FakeState()
    mgr = McpManager.in_memory({"cua-driver": make_fake_cua(state)})
    await mgr.connect_all()
    try:
        yield state, CuaClient(mgr, "cua-driver")
    finally:
        await mgr.shutdown()


def _no_action(state) -> None:
    assert [c for c in state.calls if c[0] in ACTION_TOOLS] == []


# 1. another app's window id ------------------------------------------------------------------

async def test_another_apps_window_is_refused(rig):
    state, c = rig
    wins = await c.list_windows(101)
    with pytest.raises(ScopeError):
        check_window(wins, 101, 22)
    _no_action(state)


async def test_a_lying_window_list_does_not_let_another_apps_window_through(rig):
    state, c = rig
    state.lying_windows = True
    raw = await c._call("list_windows", {"pid": 101})
    assert 22 in [w["window_id"] for w in raw["structured"]["windows"]]   # it DID list Finder's
    wins = await c.list_windows(101)
    with pytest.raises(ScopeError):
        check_window(wins, 101, 22)
    # even a row handed in by hand, with another pid, is refused
    from glyph.plugins.computer.client import WindowRow
    with pytest.raises(ScopeError):
        check_window([WindowRow(22, 202, "Recents", None)], 101, 22)
    _no_action(state)


# 2. a bundle id spelled differently -----------------------------------------------------------

@pytest.mark.parametrize("wanted", ["com.apple.calculator2", "com.apple.calculator.helper",
                                    "com.аpple.calculator"])
async def test_a_look_alike_bundle_is_not_the_approved_app(rig, wanted):
    state, c = rig
    apps = await c.list_apps()
    try:
        row = resolve_app(apps, wanted)
    except ScopeError as e:
        assert "no app" in str(e)
    else:
        assert row.bundle_id != "com.apple.calculator"
    assert not same_app("com.apple.calculator", wanted)
    _no_action(state)


async def test_the_same_bundle_in_capitals_is_the_same_app(rig):
    state, c = rig
    apps = await c.list_apps()
    assert resolve_app(apps, "COM.APPLE.CALCULATOR").pid == 101


def test_two_apps_one_name_is_ambiguous():
    apps = [AppRow(1, "com.example.App", "App", True), AppRow(2, "com.example.app", "App", True)]
    with pytest.raises(ScopeError, match="more than one app matches"):
        resolve_app(apps, "App")


def test_no_substring_prefix_or_fuzzy_name():
    apps = [AppRow(101, "com.apple.calculator", "Calculator", True)]
    for wanted in ("Calc", "calculato", "Calculator app", "alculator", "com.apple", ""):
        with pytest.raises(ScopeError):
            resolve_app(apps, wanted)


# 3. a point outside the app window ------------------------------------------------------------

@pytest.mark.parametrize("x, y, size", [
    (-1, 5, (400, 600)), (400, 5, (400, 600)), (5, 10000, (400, 600)), (math.nan, 5, (400, 600)),
    (5, math.inf, (400, 600)), (5, 5, None), (5, -0.5, (400, 600)),
])
def test_a_point_outside_the_picture_is_refused(x, y, size):
    with pytest.raises(ScopeError):
        check_point(x, y, size)


def test_no_picture_says_look_first():
    with pytest.raises(ScopeError, match="look at the window first"):
        check_point(5, 5, None)


# 4. a keyboard shortcut that switches apps ----------------------------------------------------

@pytest.mark.parametrize("key, mods", [
    ("tab", ["cmd"]), ("cmd+tab", []), ("tab", ["command", "shift"]), ("space", ["cmd"]),
    ("space", ["ctrl"]), ("left", ["ctrl"]), ("up", ["control"]), ("escape", ["cmd", "option"]),
    ("q", ["cmd", "shift"]), ("q", ["ctrl", "cmd"]), ("h", ["cmd"]), ("h", ["cmd", "alt"]),
    ("d", ["cmd", "option"]), ("3", ["cmd", "shift"]), ("4", ["cmd", "shift"]), ("5", ["cmd", "shift"]),
    ("space", ["ctrl", "cmd"]), ("f3", []), ("F11", []), ("mission_control", []), ("a", ["hyper"]),
    ("fn", []), ("globe", []), ("a", ["fn"]), ("volumeup", []), ("", []), ("cmd+", []),
    ("tab", ["cmd", "ctrl", "shift", "option"]),
])
def test_app_switching_and_system_shortcuts_are_refused(key, mods):
    with pytest.raises(ScopeError):
        check_keys(key, mods)


# 5. menus -------------------------------------------------------------------------------------

@pytest.mark.parametrize("path", [
    ["Apple", "System Settings…"], ["", "About This Mac"], ["\U0001F34E", "Sleep"],
    ["Calculator", "Services", "Terminal"], ["Calculator", "Hide Others"], ["Calculator", "Show All"],
    ["Apple", "Force Quit..."], ["File", "Log Out…"], [], ["View", ""], ["View", 3],
    ["a", "b", "c", "d", "e", "f", "g"], "View",
])
def test_menus_that_leave_the_app_are_refused(path):
    with pytest.raises(ScopeError):
        check_menu(path)


# 6. refused apps ------------------------------------------------------------------------------

@pytest.mark.parametrize("bundle", [
    "com.apple.systempreferences", "com.apple.Terminal", "com.googlecode.iterm2",
    "com.apple.ScriptEditor2", "com.apple.Automator", "com.apple.keychainaccess",
    "dk.interactify.glyph", "com.github.Electron", "com.trycua.CuaDriver", "COM.APPLE.TERMINAL",
])
def test_refused_apps_have_a_reason(bundle):
    why = refused_app(bundle)
    assert why and isinstance(why, str)


async def test_the_drivers_own_bundle_read_from_the_driver_is_refused(rig):
    state, c = rig
    apps = await c.list_apps()
    driver_row = resolve_app(apps, "CuaDriver")
    assert driver_row.bundle_id == "com.trycua.driver"
    assert refused_app(driver_row.bundle_id)
    # and a bundle id read at runtime from the installed app's Info.plist is refused too
    assert refused_app("org.example.cua", driver_bundle="org.example.cua")


def test_finder_is_refused_it_runs_shell_scripts():
    """Double-clicking a .command or .sh file in Finder runs it in a shell — the terminal power the
    refused list withholds (final review ruling)."""
    why = refused_app("com.apple.finder")
    assert why and "shell" in why
    assert refused_app("COM.APPLE.FINDER") == why


# 7. browsers ----------------------------------------------------------------------------------

_BROWSERS = ["com.apple.Safari", "com.apple.SafariTechnologyPreview", "com.google.Chrome",
             "com.google.Chrome.canary", "org.mozilla.firefox", "com.microsoft.edgemac",
             "com.brave.Browser", "company.thebrowser.Browser", "org.chromium.Chromium"]


@pytest.mark.parametrize("bundle", _BROWSERS)
def test_a_browser_is_operated_when_the_person_allows_it(bundle):
    """The person asked Glyph to use Safari and was refused (22/10): a browser is theirs to allow on
    the card like any other app. What stays refused is Glyph's own page inside it."""
    assert refused_app(bundle) is None
    assert is_browser(bundle)


@pytest.mark.parametrize("bundle", ["com.apple.Notes", "com.apple.safarix", "org.example.chrome", ""])
def test_only_a_browser_is_a_browser(bundle):
    assert not is_browser(bundle)


def _win(title: str) -> WindowRow:
    return WindowRow(window_id=1, pid=2, title=title, bounds=None)


@pytest.mark.parametrize("title", ["Glyph", " glyph ", "Glyph - Google Chrome", "Glyph — Private",
                                   "Glyph – Mozilla Firefox"])
def test_glyphs_own_page_in_a_browser_is_refused(title):
    with pytest.raises(ScopeError, match="Glyph's own page"):
        check_browser_window(_win(title))


@pytest.mark.parametrize("title", ["Example Domain", "Glyphs — Wikipedia", "alice/glyph: a local agent",
                                   "My Glyph notes", ""])
def test_any_other_page_in_a_browser_is_allowed(title):
    check_browser_window(_win(title))


@pytest.mark.parametrize("url,expected", [
    ("https://dev.oldboys.pw", "https://dev.oldboys.pw"),
    ("http://example.com/a?b=c", "http://example.com/a?b=c"),
    ("dev.oldboys.pw", "https://dev.oldboys.pw"),
    ("dev.oldboys.pw/login", "https://dev.oldboys.pw/login"),
    ("  https://example.com  ", "https://example.com"),
])
def test_a_web_address_is_opened(url, expected):
    assert check_url(url, glyph_port=8765) == expected


@pytest.mark.parametrize("url", [
    "file:///etc/passwd", "javascript:alert(1)", "x-apple.systempreferences:com.apple.preference",
    "ssh://host", "https://", "", "http://localhost:8765/", "http://127.0.0.1:8765/api/sessions",
    "http://[::1]:8765", "localhost:8765",
])
def test_anything_but_a_web_address_elsewhere_is_refused(url):
    """A browser opens what it is given: a file, a script or another app's scheme is not a web
    page, and Glyph's own server is where its approval cards are."""
    with pytest.raises(ScopeError):
        check_url(url, glyph_port=8765)


def test_another_port_on_this_mac_is_a_web_address():
    assert check_url("http://localhost:3000", glyph_port=8765) == "http://localhost:3000"
