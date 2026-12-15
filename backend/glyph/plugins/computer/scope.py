"""The app-scope rules: which app a name means, and whether a window, a point, a key or a menu stays
inside the app the person approved. Pure functions; each refusal raises `ScopeError(reason)`, the
reason in words the model and the person can read.

Identity is what the driver says (decision D2): an app is its bundle id, compared by casefold
equality (LaunchServices treats bundle ids case-insensitively) and nothing looser — a suffix, a
prefix, a look-alike letter or a fuzzy name is a different app.
"""
from __future__ import annotations

import ipaddress
import math
import string
from urllib.parse import urlsplit
from typing import Iterable, Optional, Sequence

from glyph.plugins.computer.client import AppRow, WindowRow, same_path


class ScopeError(ValueError):
    """An action or target outside what the person approved."""


# ---- apps Glyph refuses even when named (decision D5) -----------------------------------------

_SETTINGS = "System Settings holds the Accessibility and Screen Recording grants themselves"
_SHELL = "it runs commands, which would go around Glyph's own approval of shell commands"
_KEYCHAIN = "it holds the person's passwords and keys"
_GLYPH = "it is Glyph itself"
_FINDER = ("double-clicking a .command or .sh file in it runs a shell script, which would go around "
           "Glyph's own approval of shell commands")
_DRIVER = "it is Cua Driver itself"

_EXACT: dict[str, str] = {
    "com.apple.systempreferences": _SETTINGS,
    "com.apple.settings": _SETTINGS,
    "com.apple.terminal": _SHELL,
    "com.googlecode.iterm2": _SHELL,
    "dev.warp.warp-stable": _SHELL,
    "com.mitchellh.ghostty": _SHELL,
    "net.kovidgoyal.kitty": _SHELL,
    "org.alacritty": _SHELL,
    "com.apple.scripteditor2": _SHELL,
    "com.apple.automator": _SHELL,
    "com.apple.shortcuts": _SHELL,
    "com.apple.keychainaccess": _KEYCHAIN,
    "com.apple.finder": _FINDER,
    "dk.interactify.glyph": _GLYPH,
    "com.github.electron": _GLYPH,
}

_PREFIX: dict[str, str] = {
    "com.trycua.": _DRIVER,
}


def refused_app(bundle_id: str, *, driver_bundle: Optional[str] = None) -> Optional[str]:
    """Why Glyph never operates this app, or None. `driver_bundle` is Cua Driver's own bundle id as
    read from the installed app, refused whatever it turns out to be."""
    b = (bundle_id or "").casefold()
    if not b:
        return "the app has no bundle id"
    if driver_bundle and b == driver_bundle.casefold():
        return _DRIVER
    if b in _EXACT:
        return _EXACT[b]
    for prefix, why in _PREFIX.items():
        if b.startswith(prefix):
            return why
    return None


# ---- browsers ---------------------------------------------------------------------------------
# A browser is operated when the person allows it on the card, like any other app (22/10: refusing
# it outright refused what the person asked for). What a browser can hold that no other app can is
# Glyph's own page, with its approval cards: a click there would answer a card as the person. So in
# a browser, the window must not be showing Glyph.

_BROWSER_EXACT = frozenset({"com.apple.safari", "com.apple.safaritechnologypreview"})
#: Browser families, matched by casefold prefix: every channel of one browser is that browser.
_BROWSER_PREFIX = ("com.google.chrome", "org.mozilla.firefox", "com.microsoft.edgemac",
                   "com.brave.browser", "company.thebrowser.", "org.chromium.")

#: Glyph's page title (frontend/index.html), alone or before the browser's own " - Google Chrome".
_GLYPH_TITLE = "glyph"
_TITLE_SEPARATORS = (" - ", " — ", " – ")


def is_browser(bundle_id: str) -> bool:
    b = (bundle_id or "").casefold()
    return bool(b) and (b in _BROWSER_EXACT or b.startswith(_BROWSER_PREFIX))


def check_browser_window(win: WindowRow) -> None:
    """A browser window showing Glyph's own page is refused: its approval cards are on it."""
    t = (win.title or "").strip().casefold()
    if t == _GLYPH_TITLE or any(t.startswith(_GLYPH_TITLE + sep) for sep in _TITLE_SEPARATORS):
        raise ScopeError("this window is showing Glyph's own page, where the person answers Glyph's "
                         "approval cards — Glyph never operates it. Switch to another tab or window "
                         "only if the person asked for it, and never to Glyph")


_LOOPBACK_NAMES = frozenset({"localhost", "localhost.localdomain"})


def _loopback(host: str) -> bool:
    h = host.casefold().rstrip(".")
    if h in _LOOPBACK_NAMES or h.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


def check_url(url: str, *, glyph_port: int) -> str:
    """The web address a browser is opened at, as it is sent: http(s) only (a file, a script or
    another app's scheme is not a web page), a bare host gets https://, and never Glyph's own server
    on this Mac — its approval cards are there."""
    u = (url or "").strip()
    if not u:
        raise ScopeError("name the web address to open")
    if "://" not in u and not u.casefold().startswith(("javascript:", "data:", "file:", "about:")):
        head = u.split("/", 1)[0]
        if ":" not in head or head.rsplit(":", 1)[1].isdigit():
            u = "https://" + u
    try:
        parts = urlsplit(u)
        port = parts.port
    except ValueError:
        raise ScopeError(f"{url!r} is not a web address") from None
    if parts.scheme.casefold() not in ("http", "https") or not parts.hostname:
        raise ScopeError(f"{url!r} is not a web address: only http:// and https:// are opened")
    if _loopback(parts.hostname) and (port or (443 if parts.scheme == "https" else 80)) == glyph_port:
        raise ScopeError("that is Glyph's own page, where the person answers Glyph's approval "
                         "cards — Glyph never opens it")
    return u


def same_app(a_bundle: str, b_bundle: str) -> bool:
    return (a_bundle or "").casefold() == (b_bundle or "").casefold() and bool(a_bundle)


def resolve_app(apps: Iterable[AppRow], wanted: str) -> AppRow:
    """The one app `wanted` names: an exact (casefold) bundle id, else an exact (casefold) display
    name, else the app's own bundle path (`launch_path`, e.g. /System/Applications/Calculator.app).
    Installed apps that are not running are candidates too (the driver lists them). Never a
    substring, prefix or fuzzy match. The same bundle id listed twice (installed, and running) is one
    app — its running row is used."""
    w = (wanted or "").strip()
    if not w:
        raise ScopeError("name the app to operate")
    rows = list(apps)
    wf = w.casefold()
    hits = [r for r in rows if r.bundle_id.casefold() == wf]
    if not hits:
        hits = [r for r in rows if r.name.casefold() == wf]
    if not hits and ("/" in w or wf.endswith(".app")):
        hits = [r for r in rows if same_path(r.launch_path, w)]
    if not hits:
        # An app built in the project is not in the list until something launches it: the shell
        # starts it (`open path/X.app` is allowed for a bundle inside the project), then `open`
        # here finds it among the running apps (Waine, 26/9: seven tries at names, then stuck).
        raise ScopeError(f"no app named {w!r} — name it as the app list shows it, or by bundle id. "
                         "An app you built in the project is started with the shell first "
                         "(`open path/to/App.app`); then open it here by its name.")
    by_bundle: dict[str, AppRow] = {}
    for r in hits:
        held = by_bundle.get(r.bundle_id)
        if held is None or (r.running and r.pid is not None and not (held.running and held.pid is not None)):
            by_bundle[r.bundle_id] = r
        elif held.running and r.running and held.pid != r.pid and r.pid is not None:
            raise ScopeError(f"more than one app matches {w!r} (two running copies); name it by bundle id")
    if len(by_bundle) > 1:
        raise ScopeError(f"more than one app matches {w!r} "
                         f"({', '.join(sorted(by_bundle))}); name it by bundle id")
    return next(iter(by_bundle.values()))


def check_window(windows: Iterable[WindowRow], pid: int, window_id: int) -> WindowRow:
    """The window must be one the driver listed for this pid AND say this pid itself."""
    for w in windows:
        if w.window_id == window_id and w.pid == pid:
            return w
    raise ScopeError(f"window {window_id} is not one of this app's windows")


def check_point(x: float, y: float, image_size: Optional[Sequence[int]]) -> None:
    """A point in the pixels of the latest picture of the window, inside it."""
    if not image_size:
        raise ScopeError("look at the window first: x,y are pixels of the latest picture")
    try:
        fx, fy = float(x), float(y)
    except (TypeError, ValueError):
        raise ScopeError("x and y must be numbers") from None
    if not (math.isfinite(fx) and math.isfinite(fy)):
        raise ScopeError("x and y must be finite numbers")
    w, h = int(image_size[0]), int(image_size[1])
    if not (0 <= fx < w and 0 <= fy < h):
        raise ScopeError(f"({fx:g}, {fy:g}) is outside the window's picture ({w}×{h})")


# ---- keys -------------------------------------------------------------------------------------

_MODIFIERS = {"cmd": "cmd", "command": "cmd", "shift": "shift", "option": "option", "alt": "option",
              "opt": "option", "ctrl": "ctrl", "control": "ctrl"}
_MOD_ORDER = ("cmd", "shift", "option", "ctrl")
_NAMED_KEYS = frozenset({"return", "enter", "tab", "escape", "delete", "forwarddelete", "space",
                         "up", "down", "left", "right", "home", "end", "pageup", "pagedown"})
_KEYS = (frozenset(string.ascii_lowercase) | frozenset(string.digits)
         | frozenset(string.punctuation) | _NAMED_KEYS)

#: (key, modifiers) that leave the app or reach the system — refused with ANY extra modifiers too.
_DENIED: tuple[tuple[str, frozenset[str]], ...] = (
    ("tab", frozenset({"cmd"})),                   # app switcher (cmd+shift+tab too)
    ("space", frozenset({"cmd"})),                 # Spotlight (ctrl+cmd+space too)
    ("space", frozenset({"ctrl"})),                # input source
    ("escape", frozenset({"cmd", "option"})),      # Force Quit
    ("up", frozenset({"ctrl"})), ("down", frozenset({"ctrl"})),      # Mission Control, App Exposé
    ("left", frozenset({"ctrl"})), ("right", frozenset({"ctrl"})),   # switch Space
    ("q", frozenset({"ctrl", "cmd"})),             # lock the screen
    ("q", frozenset({"cmd", "shift"})),            # log out
    ("h", frozenset({"cmd"})),                     # hide (cmd+option+h hides the others)
    ("d", frozenset({"cmd", "option"})),           # the Dock
    ("3", frozenset({"cmd", "shift"})), ("4", frozenset({"cmd", "shift"})),
    ("5", frozenset({"cmd", "shift"})),            # screenshots of the whole screen
)


def check_keys(key: str, modifiers: Iterable[str] = ()) -> tuple[str, list[str]]:
    """Normalise and check one key press. `key` may carry its modifiers ("cmd+z"); the last part is
    the key. Returns (key, modifiers) in a fixed order."""
    raw = (key or "").strip()
    if not raw:
        raise ScopeError("name the key to press")
    if raw == "+":
        parts = ["+"]
    elif raw.endswith("+"):
        head = raw[:-1].rstrip("+")
        parts = ([p for p in head.split("+")] if head else []) + ["+"]
        if head and raw[:-1] == head:               # "cmd+" — a modifier and no key
            raise ScopeError("name the key to press, not only its modifiers")
    else:
        parts = raw.split("+")
    k = parts[-1].strip().casefold()
    mods_in = [p.strip() for p in parts[:-1]] + [str(m).strip() for m in (modifiers or ())]
    mods: set[str] = set()
    for m in mods_in:
        mf = m.casefold()
        if not mf:
            continue
        if mf not in _MODIFIERS:
            raise ScopeError(f"{m!r} is not a modifier Glyph presses (cmd, shift, option, ctrl)")
        mods.add(_MODIFIERS[mf])
    if not k:
        raise ScopeError("name the key to press")
    if k in ("fn", "globe") or (k.startswith("f") and k[1:].isdigit()):
        raise ScopeError(f"{k!r} reaches the system, not the app")
    if k not in _KEYS:
        raise ScopeError(f"{k!r} is not a key Glyph presses (letters, digits, punctuation, "
                         "return, tab, escape, delete, space, arrows, home/end, page up/down)")
    for dk, dmods in _DENIED:
        if k == dk and dmods <= mods:
            raise ScopeError(f"{'+'.join(sorted(dmods))}+{dk} leaves the app or reaches the system")
    return k, [m for m in _MOD_ORDER if m in mods]


# ---- menus ------------------------------------------------------------------------------------

_APPLE_MENU = frozenset({"apple", "", "\U0001F34E"})
_MENU_REFUSED = frozenset({"services", "hide others", "show all", "force quit…", "log out…"})


def _menu_word(s: str) -> str:
    return s.strip().replace("...", "…").casefold()


def check_menu(path) -> list[str]:
    """A path in the app's own menus: never the Apple menu, Services, the hide/show-all items,
    Force Quit or Log Out, and at most six levels."""
    if not isinstance(path, (list, tuple)) or not path:
        raise ScopeError("give the menu path as a list, e.g. [\"View\", \"Scientific\"]")
    if len(path) > 6:
        raise ScopeError("a menu path has at most six levels")
    out: list[str] = []
    for item in path:
        if not isinstance(item, str) or not item.strip():
            raise ScopeError("every menu item must be a non-empty name")
        out.append(item)
    if _menu_word(out[0]) in _APPLE_MENU:
        raise ScopeError("the Apple menu reaches the system, not the app")
    for item in out:
        w = _menu_word(item)
        if w in _MENU_REFUSED or w.startswith("log out") or w.startswith("force quit"):
            raise ScopeError(f"the {item!r} menu item leaves the app")
    return out
