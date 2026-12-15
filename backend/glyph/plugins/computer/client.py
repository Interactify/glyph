"""The only surface Glyph has over Cua Driver: an allow-listed client over an `McpManager`.

`_call` is the one place that calls the driver, and it refuses any tool outside `ALLOWED`
(decision D3). The methods below are the whole surface: they pass only arguments the driver's real
input schemas take (every schema is `additionalProperties: false` — an extra argument is an error,
not ignored), every action goes `delivery_mode="background"` where the tool takes one (D4 — never
foreground in v1; `invoke_menu` takes none), and nothing ever sends `target`, `scope`, `urls`,
`additional_arguments`, `screenshot_out_file` or `delay_ms`.

The shapes are the REAL driver's (Cua Driver 0.29.1, captured in acceptance run 1 — the first
version of this file parsed guessed shapes and could not find Calculator):
- the data arrives in the result's `structuredContent`; the text beside it is a summary, so every
  read asks the manager for the structured part and falls back to JSON text only when there is none;
- `list_apps` → `{"apps": [{name, bundle_id, pid, running, active, launch_path, kind, last_used,
  windows}]}`, installed-but-not-running apps included with `pid: 0`;
- `permissions status --json` / `check_permissions` → booleans plus `source` as an OBJECT;
- `list_windows` → `{"windows": [{window_id, pid, app_name, title, bounds, z_index, is_on_screen,
  …}], "current_space_id"}`; `launch_app` → `{pid, bundle_id, name, windows, launch_state, …}`;
- `get_window_state` → `{snapshot_id, capture_id, elements[], tree_markdown, screenshot_width/height,
  …}` and the PNG as MCP image content.
A row that cannot be read is dropped, never guessed.
"""
from __future__ import annotations

import base64
import binascii
import json
import os
import struct
from dataclasses import dataclass, field
from typing import Any, Optional

from glyph import config

#: The driver tools Glyph ever calls (decision D3).
ALLOWED = frozenset({
    "list_apps", "list_windows", "get_window_state", "launch_app",
    "click", "double_click", "right_click", "type_text", "press_key", "hotkey", "scroll",
    "invoke_menu", "check_permissions", "start_session", "end_session",
})

#: Driver tools Glyph must never call: whole-desktop views, cursor and window control, the
#: clipboard, the AGPL perception extension, configuration, drag, recording and replay.
FORBIDDEN = frozenset({
    "get_desktop_state", "get_accessibility_tree", "move_cursor", "bring_to_front", "kill_app",
    "clipboard_read", "clipboard_write", "install_extension", "parse_visual_regions", "page",
    "set_config", "drag", "zoom", "start_recording", "replay_trajectory",
    "set_value", "set_window_frame", "stop_recording",
})

BACKGROUND = "background"


class DriverError(RuntimeError):
    """The driver answered with an error, or not at all."""


@dataclass(frozen=True)
class AppRow:
    pid: Optional[int]              # None unless the app is running (the driver says 0 then)
    bundle_id: str
    name: str
    running: bool
    launch_path: Optional[str] = None


@dataclass(frozen=True)
class WindowRow:
    window_id: int
    pid: int
    title: str
    bounds: Optional[dict]
    on_screen: bool = True
    z_index: Optional[int] = None


@dataclass(frozen=True)
class Look:
    elements_md: str
    snapshot_id: Optional[str]
    image_b64: Optional[str]
    image_size: Optional[tuple[int, int]]
    capture_id: Optional[str] = None
    degraded: str = ""              # the driver's `degraded_reason` (e.g. ax_window_unresolved)


@dataclass(frozen=True)
class ActionResult:
    ok: bool
    effect: str
    text: str


@dataclass(frozen=True)
class Perms:
    accessibility: Optional[bool]
    screen_recording: Optional[bool]
    source: str


@dataclass(frozen=True)
class Launched:
    pid: Optional[int]
    windows: list[WindowRow] = field(default_factory=list)
    #: The driver's `self_activation_suppressed`: True = focus stayed where it was, False = the app
    #: took focus despite the background launch, None = the driver did not say.
    focus_kept: Optional[bool] = None


# ---- tolerant parsing -------------------------------------------------------------------------

def _json_text(text: Any) -> Any:
    if not isinstance(text, str) or not text.strip():
        return None
    try:
        return json.loads(text)
    except ValueError:
        pass
    for i, ch in enumerate(text):
        if ch in "[{":
            try:
                return json.JSONDecoder().raw_decode(text[i:])[0]
            except ValueError:
                continue
    return None


def _data(res: dict) -> Any:
    """The data a result carries: its structuredContent (the driver's own), else JSON in its text."""
    res = res or {}
    if res.get("structured") is not None:
        return res["structured"]
    return _json_text(res.get("content"))


def _first(d: dict, *keys: str) -> Any:
    for k in keys:
        if k in d and d[k] is not None:
            return d[k]
    return None


def _int(v: Any) -> Optional[int]:
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, str) and v.strip().lstrip("-").isdigit():
        return int(v.strip())
    return None


def _rows(data: Any, *keys: str) -> list:
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for k in keys:
            if isinstance(data.get(k), list):
                return data[k]
    return []


def parse_apps(res: dict) -> list[AppRow]:
    out: list[AppRow] = []
    for r in _rows(_data(res), "apps"):
        if not isinstance(r, dict):
            continue
        bundle = _first(r, "bundle_id", "bundleIdentifier")
        name = _first(r, "name", "localizedName")
        if not isinstance(bundle, str) or not bundle or not isinstance(name, str) or not name:
            continue
        pid = _int(_first(r, "pid", "process_id"))
        running = r.get("running")
        running = bool(running) if running is not None else bool(pid)
        # A pid of 0 is the driver's "not running" (acceptance run 1): never an address.
        pid = pid if (running and pid and pid > 0) else None
        path = r.get("launch_path")
        out.append(AppRow(pid=pid, bundle_id=bundle, name=name, running=running and pid is not None,
                          launch_path=path if isinstance(path, str) and path else None))
    return out


def parse_windows(data: Any) -> list[WindowRow]:
    out: list[WindowRow] = []
    for r in _rows(data, "windows"):
        if not isinstance(r, dict):
            continue
        wid = _int(_first(r, "window_id", "id"))
        pid = _int(_first(r, "pid", "owner_pid"))
        if wid is None or pid is None:
            continue
        on = _first(r, "is_on_screen", "on_screen")
        bounds = r.get("bounds") if isinstance(r.get("bounds"), dict) else None
        out.append(WindowRow(window_id=wid, pid=pid, title=str(r.get("title") or ""), bounds=bounds,
                             on_screen=True if on is None else bool(on), z_index=_int(r.get("z_index"))))
    return out


def png_size(b64: str) -> Optional[tuple[int, int]]:
    """(width, height) from a base64 PNG's IHDR header, or None when it is not a PNG."""
    try:
        head = base64.b64decode(b64[:48] + "=" * (-len(b64[:48]) % 4), validate=False)
    except (binascii.Error, ValueError, TypeError):
        return None
    if len(head) < 24 or head[:8] != b"\x89PNG\r\n\x1a\n" or head[12:16] != b"IHDR":
        return None
    w, h = struct.unpack(">II", head[16:24])
    return (w, h) if w > 0 and h > 0 else None


def _elements_md(data: dict) -> str:
    md = data.get("tree_markdown")
    if isinstance(md, str) and md.strip():
        return md
    lines = []
    for e in _rows(data, "elements"):
        if not isinstance(e, dict):
            continue
        idx = _int(e.get("element_index"))
        if idx is None:
            continue
        label = e.get("label") or e.get("title") or ""
        value = e.get("value")
        line = f"- [element_index {idx}] {e.get('role') or ''}" + (f' "{label}"' if label else "")
        if value not in (None, ""):
            line += f" = {value}"
        lines.append(line)
    return "\n".join(lines)


def parse_look(res: dict) -> Look:
    data = _data(res)
    data = data if isinstance(data, dict) else {}
    image = res.get("screenshot_b64") or _first(data, "screenshot", "screenshot_b64", "image")
    image = image if isinstance(image, str) and image else None
    size = png_size(image) if image else None
    if image and size is None:
        w, h = _int(data.get("screenshot_width")), _int(data.get("screenshot_height"))
        size = (w, h) if w and h else None
    snap, cap = data.get("snapshot_id"), data.get("capture_id")
    return Look(elements_md=_elements_md(data), snapshot_id=str(snap) if snap else None,
                image_b64=image, image_size=size, capture_id=str(cap) if cap else None,
                degraded=str(data.get("degraded_reason") or ""))


def _bool_or_none(v: Any) -> Optional[bool]:
    if isinstance(v, bool):
        return v
    if isinstance(v, str):
        s = v.strip().casefold()
        if s in ("granted", "true", "yes", "authorized"):
            return True
        if s in ("denied", "false", "no", "not_granted", "not granted", "missing"):
            return False
    return None


def parse_perms(data: Any) -> Perms:
    """Two booleans and a `source` OBJECT (the driver's own TCC identity). An answer Glyph cannot
    read is None ("unknown") for each — never granted."""
    if not isinstance(data, dict):
        return Perms(None, None, "")
    src = data.get("source")
    if isinstance(src, dict):
        source = " ".join(str(src[k]) for k in ("attribution", "bundle_id") if src.get(k))
    else:
        source = str(src or "")
    return Perms(accessibility=_bool_or_none(data.get("accessibility")),
                 screen_recording=_bool_or_none(data.get("screen_recording")), source=source)


def parse_action(res: dict) -> ActionResult:
    data = _data(res)
    data = data if isinstance(data, dict) else {}
    text = (res or {}).get("error") or (res or {}).get("content") or ""
    if not (res or {}).get("ok"):
        return ActionResult(ok=False, effect=str(data.get("effect") or "failed"), text=str(text)[:500])
    effect = str(data.get("effect") or "")
    ok = data.get("ok") is not False and effect != "unverifiable"
    return ActionResult(ok=ok, effect=effect, text=str(text)[:500])


def same_path(a: Optional[str], b: Optional[str]) -> bool:
    """Two app bundle paths name the same bundle (a trailing slash aside; APFS is case-insensitive
    by default, so case is ignored as the bundle id's is)."""
    if not a or not b:
        return False
    norm = lambda p: os.path.normpath(os.path.expanduser(p.strip())).casefold()   # noqa: E731
    return norm(a) == norm(b)


# ---- the client ------------------------------------------------------------------------------

class CuaClient:
    def __init__(self, manager, server: str) -> None:
        self._manager = manager
        self._server = server

    async def _call(self, tool: str, args: dict) -> dict:
        """The ONLY place Glyph calls the driver (`_read` and `_act` go through it). A tool outside
        the allow-list is a bug in Glyph, never something to send."""
        if tool not in ALLOWED:
            raise AssertionError(f"Glyph never calls the driver's {tool!r}")
        payload = {k: v for k, v in args.items() if v is not None}
        return await self._manager.call_tool(self._server, tool, payload, structured=True)

    async def _read(self, tool: str, args: dict) -> dict:
        res = await self._call(tool, args)
        if not res.get("ok"):
            raise DriverError(str(res.get("error") or res.get("content") or f"{tool} failed")[:500])
        return res

    # ---- inspection ----
    async def list_apps(self) -> list[AppRow]:
        return parse_apps(await self._read("list_apps", {}))

    async def list_windows(self, pid: int) -> list[WindowRow]:
        """Always asks for one pid, and drops any row the driver answers for another."""
        rows = parse_windows(_data(await self._read("list_windows", {"pid": pid})))
        return [r for r in rows if r.pid == pid]

    async def window_state(self, pid: int, window_id: int, *, screenshot: bool) -> Look:
        return parse_look(await self._read("get_window_state", {
            "pid": pid, "window_id": window_id, "include_accessibility_tree": True,
            "include_screenshot": bool(screenshot),
            "max_image_dimension": config.COMPUTER_MAX_IMAGE_DIMENSION}))

    async def launch(self, bundle_id: str, *, url: Optional[str] = None) -> Launched:
        """Start an app by its bundle id — no name or arguments. `url` is a web address the caller
        checked (scope.check_url) for a browser: the driver opens it in that app, running or not.
        The driver launches in the background and answers its pid and windows."""
        args: dict = {"bundle_id": bundle_id}
        if url:
            args["urls"] = [url]
        data = _data(await self._read("launch_app", args))
        data = data if isinstance(data, dict) else {}
        pid = _int(data.get("pid"))
        kept = data.get("self_activation_suppressed")
        return Launched(pid=pid if pid and pid > 0 else None, windows=parse_windows(data),
                        focus_kept=kept if isinstance(kept, bool) else None)

    async def permissions(self) -> Perms:
        """Never asks macOS to prompt (`prompt: False`): that is the person's button, in Settings."""
        return parse_perms(_data(await self._read("check_permissions", {"prompt": False})))

    async def start_session(self) -> None:
        """The connection's implicit driver session (no label: the real driver refuses a named one
        from this transport)."""
        await self._read("start_session", {})

    async def end_session(self) -> None:
        await self._read("end_session", {})

    # ---- actions: always background ----
    async def _act(self, tool: str, args: dict) -> ActionResult:
        return parse_action(await self._call(tool, {**args, "delivery_mode": BACKGROUND}))

    async def click(self, pid: int, window_id: int, *, element: Optional[int] = None,
                    x: Optional[float] = None, y: Optional[float] = None,
                    snapshot_id: Optional[str] = None, capture_id: Optional[str] = None,
                    kind: str = "click") -> ActionResult:
        if kind not in ("click", "double_click", "right_click"):
            raise ValueError(kind)
        base: dict[str, Any] = {"pid": pid, "window_id": window_id}
        if element is not None:
            args = {**base, "element_index": element, "snapshot_id": snapshot_id}
            if kind == "click":
                return await self._act("click", args)
            if kind == "double_click":
                return await self._act("double_click", args)
            return await self._act("right_click", args)
        # Pixels. `double_click`'s x,y are SCREEN coordinates (its schema says so), which could land
        # on any app — so a pixel double-click is `click` with count 2, in the window's own pixels.
        px = {**base, "x": x, "y": y}
        if kind == "click":
            return await self._act("click", {**px, "capture_id": capture_id})
        if kind == "double_click":
            return await self._act("click", {**px, "capture_id": capture_id, "count": 2})
        return await self._act("right_click", px)          # takes no capture_id

    async def type_text(self, pid: int, window_id: int, element: int, text: str,
                        snapshot_id: Optional[str]) -> ActionResult:
        return await self._act("type_text", {"text": text, "pid": pid, "window_id": window_id,
                                             "element_index": element, "snapshot_id": snapshot_id})

    async def press_key(self, pid: int, window_id: int, key: str, modifiers: list[str]) -> ActionResult:
        return await self._act("press_key", {"key": key, "pid": pid, "window_id": window_id,
                                             "modifiers": list(modifiers) or None})

    async def hotkey(self, pid: int, window_id: int, keys: list[str]) -> ActionResult:
        return await self._act("hotkey", {"keys": list(keys), "pid": pid, "window_id": window_id})

    async def scroll(self, pid: int, window_id: int, direction: str, amount: int,
                     element: Optional[int] = None, snapshot_id: Optional[str] = None) -> ActionResult:
        return await self._act("scroll", {"direction": direction, "pid": pid, "window_id": window_id,
                                          "amount": amount, "element_index": element,
                                          "snapshot_id": snapshot_id if element is not None else None})

    async def invoke_menu(self, pid: int, window_id: int, path: list[str]) -> ActionResult:
        """No `delivery_mode`: the tool does not take one (an accessibility action, never pixels)."""
        return parse_action(await self._call("invoke_menu", {"pid": pid, "window_id": window_id,
                                                             "path": list(path)}))
