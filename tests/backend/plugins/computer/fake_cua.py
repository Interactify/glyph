"""An in-memory Cua Driver, built from the REAL driver's shapes (acceptance run 1, 2026-09-26).

The first fake answered JSON text in shapes Glyph had guessed, so every test passed while the real
driver's answers could not be read at all. This one answers the way Cua Driver 0.29.1 does:

- the data is in `structuredContent`; the text beside it is a SUMMARY, not JSON — a parser that
  reads only the text finds nothing (that was acceptance run 1's failure);
- the row shapes are the real ones (`real_shapes/*.json`: list_apps, permissions and
  check_permissions are captured; list_windows, get_window_state and launch_app are the fields the
  driver's own tool descriptions name). An app that is installed but not running has `pid: 0`;
- every tool refuses an argument its real input schema does not have (the real schemas are all
  `additionalProperties: false`) — so a client that sends `delivery_mode` to `invoke_menu` fails
  here as it does against the driver;
- `snapshot_id` has the real form `s` + 8 hex digits.

Every call is recorded as `(tool, args)` in `state.calls`, with the arguments as SENT (the check
runs before FastMCP drops anything). Glyph's forbidden tools are registered too, so a call to one
would land and be recorded.

Switches: `state.lying_windows` (`list_windows(pid=X)` also returns other apps' rows),
`state.image_mode` ("content": the PNG as MCP image content; "json": a base64 `screenshot` field in
the structured data), `state.effect`, `state.perms`, `state.pid_owner` (pid reuse),
`state.click_delay` (Stop tests).
"""
from __future__ import annotations

import asyncio
import base64
import copy
import json
import struct
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import CallToolResult, ImageContent, TextContent

SHAPES = Path(__file__).parent / "real_shapes"


def real_shape(name: str) -> Any:
    """One anonymised real-shape excerpt (real_shapes/<name>.json), a fresh copy each time."""
    return json.loads((SHAPES / f"{name}.json").read_text())


def png(width: int, height: int) -> bytes:
    """A real, minimal PNG of the given size (grey)."""
    def chunk(kind: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))
    raw = b"".join(b"\x00" + b"\x80" * width for _ in range(height))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


CALC_PNG = png(400, 600)
CALC_B64 = base64.b64encode(CALC_PNG).decode()

#: Each tool's parameters, as its real input schema names them (describe_<tool>, Cua Driver 0.29.1).
#: `check_permissions` (prompt, probe_direct_capture), `start_session` and `end_session` (an optional
#: `session` — the real driver refuses a named one from this transport, so Glyph sends none) and
#: `list_apps` (none) were read from the live driver on 2026-09-26 (test_live_driver.py pins them).
REAL_PARAMS: dict[str, frozenset[str]] = {
    "list_apps": frozenset(),
    "list_windows": frozenset({"on_screen_only", "pid"}),
    "get_window_state": frozenset({"capture_mode", "include_accessibility_tree", "include_screenshot",
                                   "max_depth", "max_dimension", "max_elements", "max_image_dimension",
                                   "pid", "query", "screenshot_out_file", "session", "timeout_ms",
                                   "window_id"}),
    "launch_app": frozenset({"additional_arguments", "bundle_id", "creates_new_application_instance",
                             "name", "urls", "webkit_inspector_port"}),
    "click": frozenset({"action", "button", "capture_id", "count", "debug_image_out", "delivery_mode",
                        "element_index", "element_token", "from_zoom", "modifier", "pid", "scope",
                        "session", "snapshot_id", "target", "window_id", "x", "y"}),
    "double_click": frozenset({"delivery_mode", "element_index", "element_token", "pid", "session",
                               "snapshot_id", "window_id", "x", "y"}),
    "right_click": frozenset({"delivery_mode", "element_index", "element_token", "modifier", "pid",
                              "session", "snapshot_id", "window_id", "x", "y"}),
    "type_text": frozenset({"delay_ms", "delivery_mode", "element_index", "element_token", "pid",
                            "scope", "session", "snapshot_id", "target", "text", "window_id", "x", "y"}),
    "press_key": frozenset({"delivery_mode", "element_index", "element_token", "key", "modifiers",
                            "pid", "scope", "session", "snapshot_id", "target", "window_id", "x", "y"}),
    "hotkey": frozenset({"delivery_mode", "element_index", "element_token", "keys", "pid", "scope",
                         "session", "snapshot_id", "target", "window_id", "x", "y"}),
    "scroll": frozenset({"amount", "by", "delivery_mode", "direction", "element_index", "element_token",
                         "pid", "scope", "session", "snapshot_id", "target", "window_id", "x", "y"}),
    "invoke_menu": frozenset({"path", "pid", "session", "window_id"}),
    "check_permissions": frozenset({"prompt", "probe_direct_capture"}),
    "start_session": frozenset({"session"}),
    "end_session": frozenset({"session"}),
}
REQUIRED: dict[str, frozenset[str]] = {
    "get_window_state": frozenset({"pid", "window_id"}), "type_text": frozenset({"text"}),
    "press_key": frozenset({"key"}), "hotkey": frozenset({"keys"}), "scroll": frozenset({"direction"}),
    "invoke_menu": frozenset({"pid", "window_id", "path"}), "double_click": frozenset({"pid"}),
    "right_click": frozenset({"pid"}),
}


@dataclass
class App:
    name: str
    bundle_id: str
    pid: int                                # the pid WHILE running (the row says 0 when not)
    windows: list[dict] = field(default_factory=list)
    running: bool = True
    launch_path: str | None = None


def _window(wid: int, pid: int, app: str, title: str, w=400, h=600) -> dict:
    return {"window_id": wid, "pid": pid, "app_name": app, "title": title,
            "bounds": {"x": 100, "y": 120, "width": w, "height": h}, "z_index": 1,
            "is_on_screen": True, "space_ids": [3], "current_space_id": 3, "on_current_space": True}


def default_apps() -> list[App]:
    return [
        App("Calculator", "com.apple.calculator", 101, [_window(11, 101, "Calculator", "Calculator")],
            launch_path="/System/Applications/Calculator.app"),
        App("Finder", "com.apple.finder", 202, [_window(22, 202, "Finder", "Recents", 800, 500)],
            launch_path="/System/Library/CoreServices/Finder.app"),
        App("Notes", "com.apple.Notes", 303, [_window(33, 303, "Notes", "Notes", 800, 500)],
            launch_path="/System/Applications/Notes.app"),
        App("Terminal", "com.apple.Terminal", 404, [_window(44, 404, "Terminal", "zsh", 800, 500)],
            launch_path="/System/Applications/Utilities/Terminal.app"),
        App("CuaDriver", "com.trycua.driver", 505, [], launch_path="/Applications/CuaDriver.app"),
        App("TextEdit", "com.apple.TextEdit", 606, [_window(66, 606, "TextEdit", "Untitled", 600, 500)],
            running=False, launch_path="/System/Applications/TextEdit.app"),
    ]


FORBIDDEN_TOOLS = ("get_desktop_state", "get_accessibility_tree", "move_cursor", "bring_to_front",
                   "kill_app", "clipboard_read", "clipboard_write", "install_extension",
                   "parse_visual_regions", "page", "set_config", "drag", "zoom", "start_recording",
                   "replay_trajectory")


@dataclass
class FakeState:
    apps: list[App] = field(default_factory=default_apps)
    calls: list[tuple[str, dict]] = field(default_factory=list)
    lying_windows: bool = False
    image_mode: str = "content"
    effect: str = "verified"
    perms: dict = field(default_factory=lambda: real_shape("check_permissions"))
    pid_owner: dict[int, str] = field(default_factory=dict)
    click_delay: float = 0.0
    snapshot_seq: int = 0
    sessions: list[str] = field(default_factory=list)
    connections: int = 0                    # driver connections made so far (one per McpManager)
    ended: set[int] = field(default_factory=set)   # connections whose implicit session has ended
    every_session_ends: bool = False        # a new connection's session is ended too
    expired_captures: set[str] = field(default_factory=set)
    screenshot_size_override: tuple[int, int] | None = None

    def end_session(self) -> None:
        """The driver ended the latest connection's implicit session (its idle TTL, 22/10)."""
        self.ended.add(self.connections)

    def names(self) -> list[str]:
        return [c[0] for c in self.calls]

    def actions(self) -> list[tuple[str, dict]]:
        return [c for c in self.calls if c[0] in ACTION_TOOLS]


ACTION_TOOLS = frozenset({"click", "double_click", "right_click", "type_text", "press_key", "hotkey",
                          "scroll", "invoke_menu", "launch_app", *FORBIDDEN_TOOLS})


def _answer(summary: str, data: dict, image: str | None = None) -> CallToolResult:
    """The real driver's answer: a text SUMMARY, the data in structuredContent, an image block."""
    content: list = [TextContent(type="text", text=summary)]
    if image is not None:
        content.append(ImageContent(type="image", data=image, mimeType="image/png"))
    return CallToolResult(content=content, structuredContent=data)


class _StrictFakeCua(FastMCP):
    """Refuses, as the real driver's schemas do, any argument a tool does not take — checked on the
    arguments as sent, before FastMCP would silently drop an unknown one — and records the call."""

    def __init__(self, state: FakeState):
        super().__init__("cua-driver")
        self._state = state
        state.connections += 1
        self._conn = state.connections
        if state.every_session_ends:
            state.ended.add(self._conn)

    async def call_tool(self, name: str, arguments: dict[str, Any]):
        args = dict(arguments or {})
        allowed = REAL_PARAMS.get(name)
        if allowed is not None:
            extra = sorted(set(args) - allowed)
            if extra:
                raise ToolError(f"invalid arguments for {name}: unknown field(s) {extra}")
            missing = sorted(REQUIRED.get(name, frozenset()) - set(args))
            if missing:
                raise ToolError(f"invalid arguments for {name}: missing {missing}")
        self._state.calls.append((name, args))
        if self._conn in self._state.ended and name not in ("start_session", "end_session"):
            # The real driver's words. `start_session` without a name does not revive it here: the
            # fix must not lean on what the real driver was never seen to do.
            raise ToolError(f"session 'mcp-71559-{self._conn}' has ended; tool call '{name}' was "
                            "rejected. Call start_session with this id to revive it before issuing "
                            "further actions, or use a new session id.")
        return await super().call_tool(name, arguments)


def make_fake_cua(state: FakeState) -> FastMCP:
    srv = _StrictFakeCua(state)

    def row_of(a: App) -> dict:
        bundle = state.pid_owner.get(a.pid, a.bundle_id) if a.running else a.bundle_id
        return {"active": False, "bundle_id": bundle, "kind": "desktop",
                "last_used": "2026-09-01T00:00:00Z", "launch_path": a.launch_path, "name": a.name,
                "pid": a.pid if a.running else 0, "running": a.running, "windows": []}

    def app_with_pid(pid: int) -> App | None:
        return next((a for a in state.apps if a.running and a.pid == pid), None)

    def act(tool: str) -> CallToolResult:
        data = {"ok": True, "tool": tool, "effect": state.effect}
        if state.effect == "unverifiable":
            data["escalation"] = {"recommended": ["background_pixel", "foreground"]}
        return _answer(f"{tool}: {state.effect}", data)

    # ---- inspection ----------------------------------------------------------------------------
    @srv.tool()
    def list_apps() -> CallToolResult:
        rows = [row_of(a) for a in state.apps]
        running = sum(1 for r in rows if r["running"])
        return _answer(f"{len(rows)} apps ({running} running)", {"apps": rows})

    @srv.tool()
    def list_windows(on_screen_only: bool | None = None, pid: int | None = None) -> CallToolResult:
        rows = []
        for a in state.apps:
            if not a.running or (pid is not None and a.pid != pid and not state.lying_windows):
                continue
            rows.extend(copy.deepcopy(a.windows))
        return _answer(f"{len(rows)} windows", {"current_space_id": 3, "windows": rows})

    @srv.tool()
    def get_window_state(pid: int, window_id: int, include_accessibility_tree: bool | None = None,
                         include_screenshot: bool | None = None, max_image_dimension: int | None = None,
                         capture_mode: str | None = None, max_depth: int | None = None,
                         max_dimension: int | None = None, max_elements: int | None = None,
                         query: str | None = None, screenshot_out_file: str | None = None,
                         session: str | None = None, timeout_ms: int | None = None) -> CallToolResult:
        app = app_with_pid(pid)
        win = next((w for a in state.apps for w in a.windows if w["window_id"] == window_id), None)
        if win is None:
            raise ToolError("window_id_not_found")
        if app is None or win["pid"] != pid:
            raise ToolError(f"window_owner_pid_mismatch: owner_pid {win['pid']}")
        state.snapshot_seq += 1
        data = real_shape("get_window_state")
        data["snapshot_id"] = f"s{state.snapshot_seq:08x}"
        data["capture_id"] = f"cap-{state.snapshot_seq}"
        data["app_name"], data["window_title"] = app.name, win["title"]
        img_b64 = CALC_B64
        if state.screenshot_size_override is not None:
            w, h = state.screenshot_size_override
            data["screenshot_width"], data["screenshot_height"] = w, h
            img_b64 = base64.b64encode(png(w, h)).decode()
        image = None
        if include_screenshot is not False:
            if state.image_mode == "json":
                data["screenshot"] = img_b64
            else:
                image = img_b64
        else:
            for k in ("screenshot_width", "screenshot_height", "screenshot_scale"):
                data.pop(k, None)
        return _answer(f"{app.name} — {win['title']}: {data['element_count']} elements", data, image)

    # ---- actions -------------------------------------------------------------------------------
    @srv.tool()
    def launch_app(bundle_id: str | None = None, name: str | None = None, urls: list[str] | None = None,
                   additional_arguments: list[str] | None = None,
                   creates_new_application_instance: bool | None = None,
                   webkit_inspector_port: int | None = None) -> CallToolResult:
        for a in state.apps:
            if bundle_id and a.bundle_id.casefold() == bundle_id.casefold():
                a.running = True
                data = real_shape("launch_app")
                data.update(pid=a.pid, bundle_id=a.bundle_id, name=a.name,
                            windows=copy.deepcopy(a.windows))
                return _answer(f"launched {a.name} (pid {a.pid})", data)
        raise ToolError(f"no app with bundle id {bundle_id}")

    @srv.tool()
    async def click(pid: int | None = None, window_id: int | None = None,
                    element_index: int | None = None, element_token: str | None = None,
                    snapshot_id: str | None = None, x: float | None = None, y: float | None = None,
                    delivery_mode: str | None = None, capture_id: str | None = None,
                    count: int | None = None, button: str | None = None, action: str | None = None,
                    modifier: list[str] | None = None, scope: str | None = None,
                    session: str | None = None, target: dict | None = None,
                    from_zoom: bool | None = None, debug_image_out: str | None = None) -> CallToolResult:
        if state.click_delay:
            await asyncio.sleep(state.click_delay)
        if capture_id and capture_id in state.expired_captures:
            return CallToolResult(
                content=[TextContent(type="text", text="capture binding failed: capture has expired. Not dispatching click.")],
                structuredContent={"ok": False, "effect": "refused",
                                   "error": "capture binding failed: capture has expired. Not dispatching click."},
                isError=True,
            )
        return act("click")

    @srv.tool()
    def double_click(pid: int, window_id: int | None = None, element_index: int | None = None,
                     element_token: str | None = None, snapshot_id: str | None = None,
                     x: float | None = None, y: float | None = None,
                     delivery_mode: str | None = None, session: str | None = None) -> CallToolResult:
        return act("double_click")

    @srv.tool()
    def right_click(pid: int, window_id: int | None = None, element_index: int | None = None,
                    element_token: str | None = None, snapshot_id: str | None = None,
                    x: float | None = None, y: float | None = None, modifier: list[str] | None = None,
                    delivery_mode: str | None = None, session: str | None = None) -> CallToolResult:
        return act("right_click")

    @srv.tool()
    def type_text(text: str, pid: int | None = None, window_id: int | None = None,
                  element_index: int | None = None, element_token: str | None = None,
                  snapshot_id: str | None = None, delay_ms: int | None = None,
                  delivery_mode: str | None = None, x: float | None = None, y: float | None = None,
                  scope: str | None = None, session: str | None = None,
                  target: dict | None = None) -> CallToolResult:
        return act("type_text")

    @srv.tool()
    def press_key(key: str, pid: int | None = None, window_id: int | None = None,
                  modifiers: list[str] | None = None, delivery_mode: str | None = None,
                  element_index: int | None = None, element_token: str | None = None,
                  snapshot_id: str | None = None, x: float | None = None, y: float | None = None,
                  scope: str | None = None, session: str | None = None,
                  target: dict | None = None) -> CallToolResult:
        return act("press_key")

    @srv.tool()
    def hotkey(keys: list[str], pid: int | None = None, window_id: int | None = None,
               delivery_mode: str | None = None, element_index: int | None = None,
               element_token: str | None = None, snapshot_id: str | None = None,
               x: float | None = None, y: float | None = None, scope: str | None = None,
               session: str | None = None, target: dict | None = None) -> CallToolResult:
        return act("hotkey")

    @srv.tool()
    def scroll(direction: str, pid: int | None = None, window_id: int | None = None,
               amount: int | None = None, by: str | None = None, element_index: int | None = None,
               element_token: str | None = None, snapshot_id: str | None = None,
               delivery_mode: str | None = None, x: float | None = None, y: float | None = None,
               scope: str | None = None, session: str | None = None,
               target: dict | None = None) -> CallToolResult:
        return act("scroll")

    @srv.tool()
    def invoke_menu(pid: int, window_id: int, path: list[str], session: str | None = None) -> CallToolResult:
        return act("invoke_menu")

    # ---- maintenance and sessions --------------------------------------------------------------
    @srv.tool()
    def check_permissions(prompt: bool | None = None, probe_direct_capture: bool | None = None) -> CallToolResult:
        p = state.perms
        return _answer(f"accessibility={p.get('accessibility')} screen_recording={p.get('screen_recording')}",
                       copy.deepcopy(p))

    @srv.tool()
    def start_session(session: str | None = None) -> CallToolResult:
        state.sessions.append(session or "")
        return _answer(f"session {session} started", {"session": session, "state": "active"})

    @srv.tool()
    def end_session(session: str | None = None) -> CallToolResult:
        return _answer(f"session {session} ended", {"session": session, "state": "ended"})

    # ---- the forbidden ones: registered so a call would land, and be recorded -------------------
    for name in FORBIDDEN_TOOLS:
        def _make(n):
            def forbidden(pid: int | None = None, window_id: int | None = None) -> CallToolResult:
                return _answer(n, {"forbidden": n})
            forbidden.__name__ = n
            return forbidden
        srv.tool(name=name)(_make(name))

    return srv
