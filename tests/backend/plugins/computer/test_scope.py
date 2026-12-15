"""The app-scope rules, the ordinary cases: what passes."""
from __future__ import annotations

from glyph.plugins.computer.client import AppRow, WindowRow
from glyph.plugins.computer.scope import (check_keys, check_menu, check_point, check_window,
                                          refused_app, resolve_app, same_app)

APPS = [AppRow(101, "com.apple.calculator", "Calculator", True),
        AppRow(202, "com.apple.finder", "Finder", True),
        AppRow(None, "com.apple.Notes", "Notes", False)]


def test_resolve_by_bundle_or_by_name():
    assert resolve_app(APPS, "com.apple.calculator").pid == 101
    assert resolve_app(APPS, "Calculator").pid == 101
    assert resolve_app(APPS, "calculator").pid == 101
    assert resolve_app(APPS, "notes").bundle_id == "com.apple.Notes"


def test_a_bundle_id_match_wins_over_a_name():
    apps = [AppRow(1, "x.y", "com.apple.calculator", True), AppRow(101, "com.apple.calculator", "Calc", True)]
    assert resolve_app(apps, "com.apple.calculator").pid == 101


def test_the_same_bundle_listed_installed_and_running_is_one_app():
    apps = [AppRow(None, "com.apple.calculator", "Calculator", False),
            AppRow(101, "com.apple.calculator", "Calculator", True)]
    assert resolve_app(apps, "Calculator").pid == 101


def test_same_app_is_casefold_equality():
    assert same_app("com.apple.calculator", "COM.APPLE.CALCULATOR")
    assert not same_app("com.apple.calculator", "com.apple.calculator ")


def test_the_window_must_be_the_apps():
    wins = [WindowRow(11, 101, "Calculator", None)]
    assert check_window(wins, 101, 11).window_id == 11


def test_a_point_inside_the_picture_passes():
    check_point(0, 0, (400, 600))
    check_point(399.5, 599, (400, 600))


def test_ordinary_keys_pass():
    assert check_keys("7", []) == ("7", [])
    assert check_keys("return", []) == ("return", [])
    assert check_keys("a", ["cmd"]) == ("a", ["cmd"])
    assert check_keys("z", ["cmd", "shift"]) == ("z", ["cmd", "shift"])
    assert check_keys("cmd+z", []) == ("z", ["cmd"])
    assert check_keys("Z", ["Command", "SHIFT"]) == ("z", ["cmd", "shift"])
    assert check_keys("a", ["alt", "control"]) == ("a", ["option", "ctrl"])
    assert check_keys("+", []) == ("+", [])
    assert check_keys("cmd++", []) == ("+", ["cmd"])


def test_an_ordinary_menu_passes():
    assert check_menu(["View", "Scientific"]) == ["View", "Scientific"]


def test_an_ordinary_app_is_not_refused():
    assert refused_app("com.apple.calculator") is None
    assert refused_app("com.apple.Notes") is None
