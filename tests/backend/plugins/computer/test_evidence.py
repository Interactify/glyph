"""The computer plugin's evidence: the person asks for it in words, or the project holds a native Mac
app. Derived from the message and the files, never configured."""
from __future__ import annotations

import json

import pytest

from glyph.plugins.computer import evidence


@pytest.mark.parametrize("text, names, expected", [
    ("Using the Cua Driver skill, open the installed calculator app, compute 6 × 7", ["Calculator"], True),
    ("open Calculator and compute 6×7", ["Calculator"], True),
    ("update the notes in README", ["Notes"], False),       # no UI verb
    ("the communication layer", ["Music"], False),
    ("åbn Lommeregner", ["Lommeregner"], True),              # Danish
    ("can you do this on my mac", [], True),                 # a phrase alone
    ("click the button in the dialog", ["Calculator"], False),   # a verb and no app
    ("open Calculators", ["Calculator"], False),             # whole words only
    ("open TV", ["TV"], False),                              # names of 3+ characters only
    ("", ["Calculator"], False),
    # Regression (2026-12-18 td-qwen-glm): system plan-approval prompt ("Start ... no placeholder
    # shortcuts ... Use ...") falsely matched /System/Applications/Shortcuts.app.
    (
        "The plan is approved. Start building from milestone `m1` with high craft and "
        "visual/UX cohesion (no placeholder shortcuts unless the plan explicitly asks for them). "
        "Use parallel `delegate` workers where tracks are genuinely independent.",
        ["Shortcuts", "Notes", "Maps", "Preview", "Safari"],
        False,
    ),
    ("Start building the tower defense game and use maps and preview in the browser",
     ["Maps", "Preview", "Notes", "Shortcuts"], False),
    ("open the shortcuts app", ["Shortcuts"], True),
    ("use Preview-appen til at tjekke PDF", ["Preview"], True),
    ("open Notes and write a list", ["Notes"], True),
    ("click the button in Safari", ["Safari"], True),
    ("open safari", ["Safari"], True),
])
def test_asks_for_computer(text, names, expected):
    assert evidence.asks_for_computer(text, names) is expected


def _mk(root, rel, *, file=False):
    p = root / rel
    if file:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x")
    else:
        p.mkdir(parents=True, exist_ok=True)
    return p


def test_an_xcodeproj_at_the_root_is_a_native_mac_app(tmp_path):
    _mk(tmp_path, "Foo.xcodeproj")
    assert evidence.native_mac_app(str(tmp_path)) is True


def test_an_xcodeproj_one_folder_down_is_a_native_mac_app(tmp_path):
    _mk(tmp_path, "ios/Foo.xcodeproj")
    assert evidence.native_mac_app(str(tmp_path)) is True


def test_an_xcworkspace_is_a_native_mac_app(tmp_path):
    _mk(tmp_path, "App.xcworkspace")
    assert evidence.native_mac_app(str(tmp_path)) is True


def test_a_built_app_three_deep_is_a_native_mac_app(tmp_path):
    _mk(tmp_path, "build/Release/Foo.app/Contents")
    assert evidence.native_mac_app(str(tmp_path)) is True


def test_electron_in_node_modules_is_not(tmp_path):
    _mk(tmp_path, "node_modules/electron/dist/Electron.app/Contents")
    assert evidence.native_mac_app(str(tmp_path)) is False


def test_an_xcodeproj_too_deep_is_not(tmp_path):
    _mk(tmp_path, "a/b/c/Foo.xcodeproj")
    assert evidence.native_mac_app(str(tmp_path)) is False


def test_a_file_named_app_is_not(tmp_path):
    _mk(tmp_path, "notes.app", file=True)
    assert evidence.native_mac_app(str(tmp_path)) is False


def test_an_empty_dir_is_not(tmp_path):
    assert evidence.native_mac_app(str(tmp_path)) is False


def test_no_dir_and_a_missing_dir_are_not(tmp_path):
    assert evidence.native_mac_app("") is False
    assert evidence.native_mac_app(str(tmp_path / "missing")) is False


def test_the_walk_is_bounded(tmp_path):
    for i in range(60):
        _mk(tmp_path, f"d{i:02d}", file=False)
        for j in range(100):
            _mk(tmp_path, f"d{i:02d}/f{j}", file=True)
    _mk(tmp_path, "zz/Foo.xcodeproj")          # beyond 5,000 entries in walk order
    assert evidence.native_mac_app(str(tmp_path)) is False


def test_installed_app_names_reads_app_stems_and_is_failure_safe(tmp_path):
    apps = tmp_path / "Applications"
    _mk(apps, "Calculator.app")
    _mk(apps, "Notes.app")
    _mk(apps, "readme.txt", file=True)
    assert set(evidence.installed_app_names((apps, tmp_path / "missing"))) == {"Calculator", "Notes"}


def test_the_net_reads_no_real_application_folder():
    assert evidence.APP_DIRS == ()
    assert evidence.installed_app_names() == ()


# ---- the browser the person allowed ---------------------------------------------------------

def _open(app: str, bundle: str, *, ok: bool = True, delegation: str | None = None) -> dict:
    return {"tool": "computer", "ok": int(ok), "delegation_id": delegation,
            "args_json": json.dumps({"action": "open", "app": app}),
            "result_json": json.dumps({"ok": ok, "app": app, "bundle_id": bundle})}


def test_the_latest_browser_opened_is_the_one_in_use():
    """22/10: the person had Glyph open Safari, then Chrome — and every next message ("go to
    dev.oldboys.pw", "test the site") went to the headless browser tool and curl instead."""
    events = [_open("Safari", "com.apple.Safari"), _open("Notes", "com.apple.Notes"),
              _open("Google Chrome", "com.google.Chrome")]
    assert evidence.browser_in_use(events) == "Google Chrome"


@pytest.mark.parametrize("events", [
    [],
    [_open("Notes", "com.apple.Notes")],
    [_open("Safari", "com.apple.Safari", ok=False)],            # refused, denied or failed
    [_open("Safari", "com.apple.Safari", delegation="d1")],      # a sub-agent's row
    [{"tool": "computer", "ok": 1, "delegation_id": None, "args_json": "{not json",
      "result_json": "[]"}],
    [{"tool": "computer", "ok": 1, "delegation_id": None,
      "args_json": json.dumps({"action": "look", "app": "Safari"}),
      "result_json": json.dumps({"ok": True, "app": "Safari", "bundle_id": "com.apple.Safari"})}],
    [{**_open("Safari", "com.apple.Safari"), "tool": "browser"}],
])
def test_no_browser_in_use(events):
    assert evidence.browser_in_use(events) == ""


async def test_the_store_answers_one_tools_rows(db):
    await db.add_tool_event("e1", "s1", "computer", '{"action": "open"}', "{}", True)
    await db.add_tool_event("e2", "s1", "browser", "{}", "{}", True)
    await db.add_tool_event("e3", "s2", "computer", "{}", "{}", True)
    rows = await db.get_tool_events_of("s1", "computer")
    assert [r["id"] for r in rows] == ["e1"]
