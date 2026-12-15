"""The one live check against the REAL Cua Driver — read-only, and only when the person asks for it.

Skipped unless ALL of these hold (checked in this order; the first that fails is the skip reason,
and nothing is run before the opt-in is seen):
- macOS;
- GLYPH_LIVE_COMPUTER=1 in the environment — set by the person, never by an agent's suite run;
- /Applications/CuaDriver.app/Contents/MacOS/cua-driver exists;
- `cua-driver permissions status --json` reports Accessibility AND Screen Recording granted;
- `cua-driver status` says the daemon is running (this test never starts it).

It makes read-only calls only: permissions, the app list, Finder's window list, and the driver's
tool schemas. It never calls `get_window_state` (no pixel of the screen is read), never
`launch_app`, never an action. It pins the driver facts the plan could not confirm from the docs
(the plan's "Needs the person", item 5): the shapes of `list_apps`, `list_windows` and
`check_permissions`, and that every tool Glyph calls takes the parameters Glyph sends.

Run it (the plan's acceptance run, step 3):
    GLYPH_LIVE_COMPUTER=1 PYTHONPATH=$PWD/backend backend/.venv/bin/python -m pytest \
        tests/backend/plugins/computer/test_live_driver.py -v
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REAL_BINARY = Path("/Applications/CuaDriver.app/Contents/MacOS/cua-driver")

#: The parameters Glyph sends to each driver tool (client.py) — each must be in the tool's schema.
#: `invoke_menu` takes no delivery_mode; a pixel double-click is `click` with `count` (the real
#: `double_click` takes SCREEN x,y, so Glyph sends it element targets only); `right_click` takes no
#: capture_id.
SENDS: dict[str, set[str]] = {
    "list_apps": set(),
    "list_windows": {"pid"},
    "get_window_state": {"pid", "window_id", "include_accessibility_tree", "include_screenshot",
                         "max_image_dimension"},
    "launch_app": {"bundle_id"},
    "click": {"pid", "window_id", "element_index", "x", "y", "snapshot_id", "capture_id", "count",
              "delivery_mode"},
    "double_click": {"pid", "window_id", "element_index", "snapshot_id", "delivery_mode"},
    "right_click": {"pid", "window_id", "element_index", "x", "y", "snapshot_id", "delivery_mode"},
    "type_text": {"text", "pid", "window_id", "element_index", "snapshot_id", "delivery_mode"},
    "press_key": {"key", "pid", "window_id", "modifiers", "delivery_mode"},
    "hotkey": {"keys", "pid", "window_id", "delivery_mode"},
    "scroll": {"direction", "pid", "window_id", "amount", "element_index", "snapshot_id",
               "delivery_mode"},
    "invoke_menu": {"pid", "window_id", "path"},
    "check_permissions": {"prompt"},
    "start_session": set(),
    "end_session": set(),
}


def _run(argv: list[str]) -> tuple[int, str]:
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=10,
                           stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, str(exc)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def live_reason() -> str | None:
    """Why the live test does not run, or None when it may. Reads the opt-in BEFORE anything else:
    without it, no process is started and no file outside the repository is looked at."""
    if sys.platform != "darwin":
        return "computer use is macOS only"
    if os.environ.get("GLYPH_LIVE_COMPUTER") != "1":
        return "set GLYPH_LIVE_COMPUTER=1 to run the live Cua Driver check (read-only)"
    if not REAL_BINARY.is_file():
        return f"Cua Driver is not installed ({REAL_BINARY})"
    rc, out = _run([str(REAL_BINARY), "permissions", "status", "--json"])
    try:
        data = json.loads(out[out.find("{"):]) if rc == 0 and "{" in out else None
    except ValueError:
        data = None
    from glyph.plugins.computer.client import parse_perms
    p = parse_perms(data)
    if p.accessibility is not True or p.screen_recording is not True:
        return ("Cua Driver lacks Accessibility or Screen Recording (grant both as Settings → "
                f"Computer use shows): {out.strip()[:200]}")
    rc, out = _run([str(REAL_BINARY), "status"])
    low = out.casefold()
    if rc != 0 or "running" not in low or "not running" in low:
        return "the CuaDriver daemon is not running (this test never starts it)"
    return None


_REASON = live_reason()
pytestmark = pytest.mark.skipif(_REASON is not None, reason=_REASON or "")


@pytest.fixture
def real_driver(monkeypatch):
    """The test net lifted for this module only: the real /Applications, the fence down."""
    from glyph.plugins.computer import driver
    monkeypatch.setattr(driver, "APPLICATIONS", Path("/Applications"))
    monkeypatch.setattr(driver, "ALLOW_REAL_DRIVER", True)
    assert driver.binary_path() == REAL_BINARY
    return driver


async def test_the_real_driver_answers_read_only(real_driver):
    from glyph.plugins.computer import client as C
    from glyph.plugins.computer.client import ALLOWED, FORBIDDEN, CuaClient
    mgr = real_driver.real_manager()
    await mgr.connect_all()
    called: list[str] = []
    try:
        state = next(s for s in mgr.status() if s["name"] == "cua-driver")
        assert state["state"] == "connected", state
        client = CuaClient(mgr, "cua-driver")
        real_call = client._call

        async def spy(tool, args):
            called.append(tool)
            return await real_call(tool, args)
        client._call = spy                                   # type: ignore[method-assign]
        await client.start_session()
        try:
            # 1. permissions parse to both granted — over MCP, and from the CLI's --json
            perms = await client.permissions()
            raw_perms = await real_call("check_permissions", {"prompt": False})
            assert (perms.accessibility, perms.screen_recording) == (True, True), (perms, raw_perms)
            cli = await real_driver.permissions()
            assert (cli["accessibility"], cli["screen_recording"]) == (True, True), cli
            # 2. the app list carries pid, bundle id, name and path; Finder runs, Calculator is found
            #    by its name, its bundle id and its path (acceptance run 1 found it by none of them)
            raw_apps = await real_call("list_apps", {})
            apps = await client.list_apps()
            # the data is the result's structuredContent (the fact the first parser missed)
            assert isinstance(raw_apps.get("structured"), dict) and "apps" in raw_apps["structured"], \
                sorted(raw_apps)
            print("LIVE text-only parse:", len(C.parse_apps({"ok": True, "content": raw_apps.get("content")})),
                  "rows; structured parse:", len(apps), "rows; text head:",
                  repr(str(raw_apps.get("content"))[:60]))
            assert apps, ("list_apps parsed to no rows", sorted(raw_apps), str(raw_apps.get("content"))[:200],
                          type(raw_apps.get("structured")).__name__)
            finder = [a for a in apps if a.bundle_id.casefold() == "com.apple.finder"]
            assert finder and finder[0].pid is not None, apps[:5]
            from glyph.plugins.computer.scope import resolve_app
            calc = resolve_app(apps, "Calculator")
            assert calc.bundle_id.casefold() == "com.apple.calculator"
            assert resolve_app(apps, "com.apple.calculator") == calc
            assert calc.launch_path and resolve_app(apps, calc.launch_path) == calc
            # 3. Finder's windows parse, and every row is Finder's
            wins = await client.list_windows(finder[0].pid)
            raw = await real_call("list_windows", {"pid": finder[0].pid})
            assert raw["ok"], raw
            assert all(w.pid == finder[0].pid for w in wins)
            # 4. every tool Glyph calls exists and takes what Glyph sends
            schemas = {t["name"]: t.get("input_schema") or {} for t in mgr.list_tools("cua-driver")}
            missing = sorted(ALLOWED - set(schemas))
            assert not missing, f"the driver has no {missing}"
            for tool, params in SENDS.items():
                props = set((schemas[tool].get("properties") or {}).keys())
                assert params <= props, f"{tool} does not take {sorted(params - props)}: {sorted(props)}"
        finally:
            await client.end_session()
        # 5. nothing forbidden was ever called
        assert not set(called) & FORBIDDEN, called
        assert set(called) <= ALLOWED
        assert "get_window_state" not in called and "launch_app" not in called
    finally:
        await mgr.shutdown()
