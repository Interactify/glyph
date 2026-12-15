"""Browser tool — raw Playwright primitives behind one action-enum tool.

We deliberately expose discrete primitives (navigate/read/click/type/screenshot)
rather than a higher-level browsing agent, so every browser action is an explicit,
loggable step the model chose — which is exactly what the live activity rail needs.

``read`` returns cleaned page text plus an indexed list of interactive elements;
``click``/``type`` reference those elements by index. Indices are re-derived on
every ``read`` so they never go stale.

While it is being driven the browser also WATCHES itself — every same-origin response and every
console error accumulates as a ``Seen``, which a caller collects with ``drain_seen()``. That is a
side channel and deliberately not an action: the model never asks to be observed. (The ``console``
action is the model reading the page's errors for itself, from a separate copy.)
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from dataclasses import asdict, dataclass
from typing import Literal, Optional
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator

from glyph.tools import browser_container
from glyph.tools.base import Tool

#: Where the container's browser opens the project's files. A `file:` address names the HOST's disk,
#: which the container cannot see, so in container mode a project file opens here instead: the
#: context routes this origin to the project folder (`_serve_project_file`) and it is never resolved.
#: A `*.localhost` origin, so Chromium treats it as a secure context, as it does `file:`.
FILES_ORIGIN = "http://project.glyph.localhost"
#: A project file larger than this is not served to the container's browser (413): the route reads it
#: into the Glyph process, and a page asking for a video over and over must not stall the server.
MAX_SERVED_FILE = 50_000_000

#: Told to the MODEL in the next result after its browser went away under it.
RESTARTED_NOTE = ("The browser restarted (its container went away, or it crashed): the open tabs, "
                  "cookies and sign-ins were lost, and element indexes from before no longer apply. "
                  "Navigate again, and read the page before clicking.")

#: Default idle lifetime (seconds) for an open browser between tool calls. A long multi-milestone
#: run that previews a Three.js/WebGL page and then spends 15 minutes coding would otherwise keep
#: software WebGL (SwiftShader) spinning at full CPU the entire time. 0 disables auto-close.
DEFAULT_IDLE_CLOSE_S = 180.0

IDLE_CLOSED_NOTE = ("The browser closed after sitting idle to free CPU: the previous tabs, "
                    "cookies and sign-ins were cleared, and element indexes from before no longer "
                    "apply. Navigate again, and read the page before clicking.")

#: The errors a container browser gives for a host only this machine can reach or trust — a name
#: from its resolver (Valet's *.test, mDNS .local) or a certificate from a CA only its keychain has.
_CONTAINER_BLIND = re.compile(r"net::ERR_(NAME_NOT_RESOLVED|NAME_RESOLUTION_FAILED|CERT_[A-Z_]+)")

MAX_TEXT = 6000
# Observation limits. A recording is buffered in memory and then persisted, so both the number of
# facts and the size of each one are bounded rather than trusted.
MAX_SEEN = 2000
MAX_SEEN_TEXT = 4000


def _origin_of(url: str) -> str:
    """`scheme://host:port`, or "" for anything without one (`about:blank`, a relative URL)."""
    parts = urlsplit(url or "")
    return f"{parts.scheme}://{parts.netloc}" if parts.scheme and parts.netloc else ""


@dataclass(frozen=True)
class Seen:
    """One thing the app did while the browser was being driven.

    Characterization, never correctness: a Seen says what happened today. Nothing here decides
    whether it was right — that question has no mechanical answer at this layer.

    `body_shape` is left empty by the recorder. Reducing a body to a value-free descriptor is the
    job of whoever consumes these; this layer records and does not interpret.

    `resource_type` is Playwright's own word for what issued the request — `document` for a
    navigation (the tester typed a URL or clicked a link), `xhr`/`fetch` for the app asking for
    something itself, plus `image`, `script`, `stylesheet` and the rest. It is recorded RAW and
    uninterpreted for the same reason as everything else here, but it is recorded HERE because this
    is the only place it can be observed at all: the live request object knows, and a downstream
    caller handed a status and a URL would have to guess. Downstream a 404 means opposite things in
    the two cases, so the guess would be the whole answer."""
    kind: str          # "response" | "console-error" | "page-error"
    method: str        # the request's HTTP method for a response; "" for the two error kinds
    url: str
    status: int        # the HTTP status for a response; 0 for the two error kinds
    body_shape: str
    text: str          # a response body (capped, and "" when not captured) or the error message
    at: float
    #: "" for the two error kinds, and for a response whose request would not say — never a guess.
    resource_type: str = ""


def _canon_url(u: str) -> str:
    """Canonical form for allowlist matching: drop the fragment and a trailing slash, so
    a verbatim-copied search URL still matches despite cosmetic differences."""
    u = (u or "").strip()
    if "#" in u:
        u = u.split("#", 1)[0]
    return u.rstrip("/")

# Common "accept cookies" controls — clicked automatically after navigation so the
# real page content isn't hidden behind a consent wall (the #1 reason reads were
# returning only consent boilerplate). Covers OneTrust/Cookiebot + Danish/English text.
CONSENT_SELECTORS = [
    "#onetrust-accept-btn-handler",
    "#CybotCookiebotDialogBodyLevelButtonLevelOptinAllowAll",
    "#CybotCookiebotDialogBodyButtonAccept",
    "button[aria-label*='accept' i]",
    "button:has-text('Accepter alle')",
    "button:has-text('Tillad alle')",
    "button:has-text('Godkend alle')",
    "button:has-text('Acceptér alle')",
    "button:has-text('Accepter')",
    "button:has-text('Accept all')",
    "button:has-text('Jeg accepterer')",
    "button:has-text('OK')",
]

# Interactive elements we surface for the model to click/type into.
INTERACTIVE_SELECTOR = (
    "a, button, input:not([type=hidden]), textarea, select, "
    "[role=button], [role=link], [role=textbox], [onclick]"
)

# Runs in the browser: derive a concise (role, name) for one element — whether something else is on
# top of it, and whether a person could use it at all.
#
# On top: the same test a click makes before it fires (the element's centre must be the element, or
# inside it), asked up front — on a real run the model picked buttons under an open panel seven
# times, and each cost an 8-second timeout, a retry and a turn. Asked of the element's own root, so
# a control inside a web component is not reported as covered by its host.
#
# Usable: Playwright's is_visible() counts opacity 0 as visible, so a closed menu's seventeen buttons
# were all offered and clicked, and each click timed out. An element is left out only when a pointer
# at it would NOT reach it AND it is invisible or takes no pointer. The reach test comes first
# because the widely used pattern of an opacity-0 native input laid over a drawn checkbox (MUI's
# Checkbox and Switch) is exactly what a person's click lands on — and a link with pointer-events
# none whose text re-enables them is clicked through its text. Opacity is multiplied through the
# flat tree (slots and shadow hosts), and an element still fading in (a running animation) counts as
# visible, so a menu read the moment it opens is not reported as closed.
# Only inside the viewport: a click scrolls first, so an element below the fold is neither covered
# nor judged by reach — it falls back to its style.
_NAME_JS = """el => {
  const role = el.getAttribute('role') || el.tagName.toLowerCase();
  const name = (el.innerText || el.getAttribute('aria-label')
    || el.value || el.getAttribute('placeholder') || el.getAttribute('title') || '').trim();
  // `own` is the control's opacity, `around` everything it sits inside. The two are different
  // questions: an opacity-0 input over a drawn checkbox is invisible itself on a visible widget,
  // and a person clicks it; a button inside an opacity-0 panel is invisible because nothing there
  // is drawn at all, and nobody means to click empty space.
  const alpha = (cs) => /opacity\\(\\s*0(\\.0*)?%?\\s*\\)/.test(cs.filter || '') ? 0 : parseFloat(cs.opacity || '1');
  // Only an animation that is on its way somewhere AND moves opacity speaks for a control that is
  // invisible right now — a menu fading in. An endless glow, or a background cycling forever, says
  // nothing about whether the thing is visible, and it used to switch the opacity test off.
  const fading = (n) => !!(n.getAnimations && n.getAnimations().some((a) => {
    if (!(a.playState === 'running' || a.pending) || !a.effect) return false;
    const t = a.effect.getComputedTiming ? a.effect.getComputedTiming() : {};
    if (t.iterations === Infinity) return false;
    const frames = a.effect.getKeyframes ? a.effect.getKeyframes() : [];
    return frames.some((k) => 'opacity' in k || 'filter' in k);
  }));
  const up = (n) => n.assignedSlot || n.parentElement
    || (n.parentNode instanceof ShadowRoot ? n.parentNode.host : null);
  const own = alpha(getComputedStyle(el));
  let around = 1, animating = fading(el);
  for (let n = up(el); n; n = up(n)) {
    if (n.nodeType !== 1) continue;
    around *= alpha(getComputedStyle(n));
    if (!animating && fading(n)) animating = true;
  }
  const op = own * around;
  const pe = getComputedStyle(el).pointerEvents;
  const labelled = !!(el.labels && el.labels.length);
  let covered = '', reachable = false;
  const r = el.getBoundingClientRect();
  const x = r.left + r.width / 2, y = r.top + r.height / 2;
  const inView = r.width > 0 && r.height > 0 && x >= 0 && y >= 0 && x < innerWidth && y < innerHeight;
  if (inView) {
    const root = el.getRootNode();
    const hit = root && root.elementFromPoint ? root.elementFromPoint(x, y) : document.elementFromPoint(x, y);
    const label = hit && hit.closest ? hit.closest('label') : null;
    reachable = !!hit && (hit === el || el.contains(hit) || !!(label && label.control === el));
    if (hit && !reachable) {
      const cls = (typeof hit.className === 'string' ? hit.className : '')
        .trim().split(/\\s+/).filter(Boolean).slice(0, 2);
      covered = hit.tagName.toLowerCase() + (hit.id ? '#' + hit.id : '')
        + cls.map((c) => '.' + c).join('');
    }
  }
  const hidden = op < 0.05 && !animating;
  // A GHOST: nothing of it is drawn, and a click at that spot still lands on it. A person cannot
  // see it, so it is not offered — but it is not harmless either: it is an invisible layer that
  // takes clicks, and on a real game it was a closed menu left over the middle of the map, eating
  // every drag and firing PLAY again when someone clicked the empty-looking centre. It is reported.
  let unseen, ghost = false;
  if (reachable) {
    ghost = around < 0.05 && !animating;
    unseen = ghost;
  } else if (inView) {
    unseen = pe === 'none' || (hidden && !labelled);
  } else {
    // Below the fold nothing can be hit-tested, and a scroll can bring an overlay input into view:
    // judge only what no scrolling changes.
    unseen = pe === 'none' || (around < 0.05 && !animating);
  }
  const invisible = !unseen && hidden;
  const href = el.tagName === 'A' && typeof el.href === 'string' ? el.href : '';
  // An input's type is what tells a file input from a text box: both read as a nameless `input`.
  const type = el.tagName === 'INPUT' ? String(el.type || '').toLowerCase() : '';
  return {role, name, covered, unseen, ghost, invisible, href, type, at: [Math.round(x), Math.round(y)]};
}"""

#: Is this element an <input type=file>?
_IS_FILE_INPUT_JS = "e => e.tagName === 'INPUT' && String(e.type).toLowerCase() === 'file'"

#: The file input an element stands for: itself, the input a <label> is for, the input of the label
#: it sits in, or the one file input a drop zone holds. Null when it stands for none — a styled button
#: that opens the chooser from script, whose input only a click finds.
_FILE_INPUT_OF_JS = """e => {
  const isFile = (n) => !!n && n.tagName === 'INPUT' && String(n.type).toLowerCase() === 'file';
  if (isFile(e)) return e;
  if (isFile(e.control)) return e.control;
  const label = e.closest ? e.closest('label') : null;
  if (label && isFile(label.control)) return label.control;
  const inner = e.querySelectorAll ? e.querySelectorAll('input[type=file i]') : [];
  return inner.length === 1 ? inner[0] : null;
}"""


#: What a small model writes for a key, mapped to what Playwright accepts. Playwright's names are
#: case-sensitive ("Escape", "ArrowLeft"), and "escape", "esc", "enter", "ctrl+s" are what arrives.
_KEY_ALIASES = {
    "esc": "Escape", "escape": "Escape", "enter": "Enter", "return": "Enter", "space": "Space",
    "spacebar": "Space", "tab": "Tab", "backspace": "Backspace", "del": "Delete", "delete": "Delete",
    "insert": "Insert", "home": "Home", "end": "End", "pageup": "PageUp", "pagedown": "PageDown",
    "up": "ArrowUp", "down": "ArrowDown", "left": "ArrowLeft", "right": "ArrowRight",
    "arrowup": "ArrowUp", "arrowdown": "ArrowDown", "arrowleft": "ArrowLeft", "arrowright": "ArrowRight",
    "ctrl": "Control", "control": "Control", "cmd": "Meta", "command": "Meta", "meta": "Meta",
    "super": "Meta", "win": "Meta", "alt": "Alt", "option": "Alt", "opt": "Alt", "shift": "Shift",
    **{f"f{i}": f"F{i}" for i in range(1, 13)},
}


def _chord(key: str) -> list[str]:
    """'Shift+Tab' → ['Shift', 'Tab']; '+' and 'Shift++' keep their plus key."""
    if key == "+":
        return ["+"]
    if key.endswith("++"):
        return [*key[:-2].split("+"), "+"]
    return key.split("+")


def key_name(raw: str) -> str:
    """A key as a person names it, in Playwright's spelling. One character stays as it is — 'w' and
    'W' are different keys."""
    if raw == " ":
        return "Space"
    raw = (raw or "").strip()
    if not raw:
        return ""
    return "+".join(t if len(t) <= 1 else _KEY_ALIASES.get(t.lower(), t) for t in _chord(raw))


def why_not_clicked(exc: BaseException) -> tuple[str, bool]:
    """(what stopped the click, whether trying again could help) — from Playwright's own call log.

    The tool used to report `could not click (TimeoutError)` and nothing else, so a model facing a
    button under an open panel had no way to learn that the panel was the problem, and tried the
    next index. Playwright had already written the answer into the exception:
    `<div data-view="credits" class="gf-menu__view is-active">…</div> subtree intercepts pointer
    events`."""
    text = str(exc)
    if "not attached to the DOM" in text or "detached" in text.lower():
        return "the page re-rendered and the element was replaced", True
    m = re.search(r"(<\w[^<>]*>)(?:…</\w+>)?(?:\s+from\s+(<\w[^<>]*>)(?:…</\w+>)?\s+subtree)?"
                  r"\s+intercepts pointer events", text)
    if m:
        on_top = (m.group(2) or m.group(1))[:160]
        return (f"another element is on top of it: {on_top} — close or dismiss that first, or use an "
                f"element inside it"), False
    if "not stable" in text:
        return "it kept moving (an animation) — wait a moment and read again", False
    if "not visible" in text:
        return "it is not visible", False
    if "not enabled" in text or "disabled" in text:
        return "it is disabled", False
    if "outside of the viewport" in text:
        return "it is outside the viewport — scroll it into view first", False
    if "Timeout" in text or isinstance(exc, asyncio.TimeoutError):
        return "the page did not accept the click in time", False
    return (str(exc).splitlines() or [type(exc).__name__])[0][:160] or type(exc).__name__, True


def _image_size(raw: bytes) -> tuple[int, int] | None:
    """(width, height) of PNG/JPEG/GIF/WebP bytes, or None when it is not a picture."""
    try:
        from PIL import Image
        import io
        with Image.open(io.BytesIO(raw)) as im:
            return int(im.width), int(im.height)
    except Exception:
        return None


def _fit_for_model(raw: bytes, max_pixels: int = 2_500_000) -> bytes:
    """The picture as the model is sent it: PNG or JPEG only (a llama.cpp server has no WebP decoder,
    and an animated GIF is one frame to a model anyway), scaled down past `max_pixels` — a vision
    model charges by the pixel, and a 4K image or a 20,000-px-tall page would fill a context."""
    try:
        from PIL import Image
        import io
        with Image.open(io.BytesIO(raw)) as im:
            fits = im.width * im.height <= max_pixels
            if fits and im.format in ("PNG", "JPEG"):
                return raw
            out = io.BytesIO()
            if fits:
                im.convert("RGBA" if "A" in im.getbands() else "RGB").save(out, "PNG")
                return out.getvalue()
            scale = (max_pixels / float(im.width * im.height)) ** 0.5
            size = (max(1, int(im.width * scale)), max(1, int(im.height * scale)))
            im.convert("RGB").resize(size).save(out, "JPEG", quality=85)
            return out.getvalue()
    except Exception:
        return raw


_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
          ".webp": "image/webp", ".svg": "image/svg+xml", ".pdf": "application/pdf",
          ".txt": "text/plain", ".json": "application/json", ".zip": "application/zip",
          ".csv": "text/csv", ".html": "text/html"}


def _disposition_name(header: str) -> str:
    """The file name in a Content-Disposition header (RFC 6266): filename*= first, then filename=.
    Only the last path part; "" when there is none."""
    from urllib.parse import unquote
    if not header:
        return ""
    name = ""
    m = re.search(r"filename\*\s*=\s*([^';]*)'[^']*'([^;]+)", header, re.IGNORECASE)
    if m:
        try:
            name = unquote(m.group(2).strip().strip('"'), encoding=(m.group(1).strip() or "utf-8"),
                           errors="replace")
        except LookupError:
            name = unquote(m.group(2).strip().strip('"'), errors="replace")
    if not name:
        m = re.search(r'(?<![*\w])filename\s*=\s*(?:"((?:[^"\\]|\\.)*)"|([^;]+))', header, re.IGNORECASE)
        if m:
            name = re.sub(r"\\(.)", r"\1", m.group(1)) if m.group(1) is not None else m.group(2).strip()
    return re.split(r"[/\\]", name)[-1].strip()


def _decode_data_url(url: str) -> tuple[bytes, str]:
    """A data: address's bytes and type, decoded as the fetch standard does: percent-decoding first,
    then a forgiving base64 when it says ;base64."""
    import base64
    from urllib.parse import unquote_to_bytes
    head, sep, data = url[5:].partition(",")
    if not sep:
        raise ValueError("that data address has no ',' before its contents")
    mime = head.strip()
    is_b64 = mime.lower().rstrip().endswith(";base64")
    if is_b64:
        mime = mime[:mime.lower().rstrip().rfind(";base64")]
    ctype = mime.split(";")[0].strip().lower() or "text/plain"
    body = unquote_to_bytes(data)
    if is_b64:
        body = re.sub(rb"[\t\n\f\r ]", b"", body)
        if len(body) % 4 == 0 and body.endswith(b"="):
            body = body[:-2] if body.endswith(b"==") else body[:-1]
        if len(body) % 4 == 1 or re.search(rb"[^A-Za-z0-9+/]", body):
            raise ValueError("that data address is not valid base64")
        body = base64.b64decode(body + b"=" * (-len(body) % 4))
    return body, ctype


def _guess_type(name: str) -> str:
    return _TYPES.get(Path(name).suffix.lower(), "application/octet-stream")


#: What a page's own files are served as. A browser refuses a stylesheet or a module script sent as
#: application/octet-stream, so the files origin needs the web's types, not only the download table's.
_WEB_TYPES = {".css": "text/css", ".js": "text/javascript", ".mjs": "text/javascript",
              ".htm": "text/html", ".wasm": "application/wasm", ".woff": "font/woff",
              ".woff2": "font/woff2", ".ttf": "font/ttf", ".ico": "image/x-icon", ".xml": "text/xml",
              ".mp4": "video/mp4", ".webm": "video/webm", ".mp3": "audio/mpeg", ".map": "application/json"}


def _served_type(name: str) -> str:
    suffix = Path(name).suffix.lower()
    if suffix in _TYPES:
        return _TYPES[suffix]
    if suffix in _WEB_TYPES:
        return _WEB_TYPES[suffix]
    import mimetypes
    return mimetypes.guess_type(name)[0] or "application/octet-stream"


def _extension_for(ctype: str) -> str:
    return next((ext for ext, t in _TYPES.items() if t == ctype), "")


class BrowserArgs(BaseModel):
    # models often pass a number to type() (e.g. text=35) — accept it as a string
    model_config = ConfigDict(coerce_numbers_to_str=True)

    @model_validator(mode="before")
    @classmethod
    def _point_as_pair(cls, data):
        """`coordinate: [x, y]` / `point: [x, y]` — the shape other agent tools taught models — is a
        point. Left alone it validated, was dropped, and the click asked for an element index."""
        if isinstance(data, dict) and data.get("x") is None and data.get("y") is None:
            pair = data.get("coordinate") or data.get("point") or data.get("coordinates")
            if isinstance(pair, (list, tuple)) and len(pair) == 2:
                data = {**data, "x": pair[0], "y": pair[1]}
        return data

    action: Literal["navigate", "read", "click", "type", "scroll", "screenshot", "sign_in",
                    "press", "drag", "wheel", "resize", "wait", "console",
                    "back", "forward", "reload", "tabs", "new_tab", "switch_tab", "close_tab",
                    "hover", "find", "images", "view_image", "download", "upload", "dialog"] = Field(
        ..., description="Which browser action to perform."
    )
    url: Optional[str] = Field(default=None, description=(
        "navigate/new_tab: an address, or plain words to search the web for. view_image/download: "
        "the file's address."))
    account: Optional[str] = Field(
        default=None,
        description=("Name of the account to sign in as, for the 'sign_in' action. You never supply "
                     "or see the password — name the account and the tool fills it in."),
    )
    element_index: Optional[int] = Field(
        default=None,
        description=("Index of an element from the most recent 'read'. Used by click/type, by "
                     "'scroll' to bring it into view, and by 'screenshot' to capture JUST that "
                     "element (tightly cropped) instead of the whole page."),
    )
    text: Optional[str] = Field(default=None, description="Text to type (for 'type').")
    submit: bool = Field(
        default=False, description="Press Enter after typing (for 'type')."
    )
    direction: Literal["down", "up"] = Field(
        default="down", description="Scroll direction for the 'scroll' action."
    )
    key: Optional[str] = Field(
        default=None,
        description=("Key for 'press', as a person would press it: Escape, Enter, Space, Tab, "
                     "ArrowLeft, w, Shift+Tab, Control+s."),
    )
    hold_ms: Optional[int] = Field(
        default=None, description="For 'press': hold the key down this long (e.g. 800 to walk).")
    x: Optional[float] = Field(
        default=None,
        description=("Point on the page in pixels from the top-left, as in the screenshot. For "
                     "'click' on something with no element index (a game canvas, a map), the "
                     "start of a 'drag', and where a 'wheel' scrolls."),
    )
    y: Optional[float] = Field(default=None, description="See x.")
    to_x: Optional[float] = Field(default=None, description="Where a 'drag' ends (pixels).")
    to_y: Optional[float] = Field(default=None, description="Where a 'drag' ends (pixels).")
    button: Literal["left", "right", "middle"] = Field(
        default="left", description="Mouse button for 'click' at a point and for 'drag'.")
    delta_y: Optional[float] = Field(
        default=None, description="For 'wheel' (or 'scroll'): how far — negative is up / zoom in, positive down.")
    width: Optional[int] = Field(default=None, description=(
        "resize: window width in pixels. screenshot: with x, y and height, crops that region of the "
        "current window (a crop, not a resize)."))
    height: Optional[int] = Field(default=None, description="resize: window height in pixels. screenshot: see width.")
    ms: Optional[int] = Field(default=None, description="For 'wait': how long, up to 10000.")
    offset: int = Field(
        default=0,
        description=("read: character offset — when a read is truncated, read again with "
                     "offset=next_offset for the next part. images: where in the list to start "
                     "(next_offset)."),
    )
    tab_index: Optional[int] = Field(default=None, description="For 'switch_tab' / 'close_tab': a tab from 'tabs'.")
    click_count: int = Field(default=1, description="For 'click': 2 for a double-click, 3 for a triple-click.")
    match_index: int = Field(default=0, description="For 'find': which match to go to (0 = the first).")
    image_index: Optional[int] = Field(
        default=None, description="For 'view_image' / 'download': an image from the latest 'images'.")
    path: Optional[str] = Field(default=None, description=(
        "download: a project folder ending in / (keeps the file's name), or a file name with its "
        "extension (default downloads/<name>). upload: the project file to choose."))
    accept: Optional[bool] = Field(default=None, description=(
        "dialog: OK (true)/Cancel (false) for the dialog your next click, key, type, drag, upload or "
        "navigate shows (≤3 s after). A read, scroll or hover between keeps it. text goes into a prompt."))
    full_page: bool = Field(default=False, description="screenshot: the whole scrolling page, not just the window.")



def _origin_of(url: str) -> str:
    """scheme://host[:port] of an absolute URL, lower-cased; '' when it has none."""
    p = urlsplit(url or "")
    if not p.scheme or not p.netloc:
        return ""
    return f"{p.scheme.lower()}://{p.netloc.lower()}"

class BrowserTool(Tool):
    name = "browser"
    description = (
        "Control a real web browser. Actions: navigate (open a url — returns the page's full "
        "text + a semantic 'outline' of headings/sections/links + indexed interactive elements, "
        "so you do NOT need a separate 'read' afterwards), read (re-fetch that same content for "
        "the current page), scroll (down/up — or pass element_index to bring it into view — "
        "returns the fresh view), click (an element by index), type (into an element by index), "
        "screenshot (the whole page, or pass element_index to crop tightly to ONE element — "
        "ideal for a before/after of exactly the thing you changed). Long pages come back in "
        "windows: when a read/navigate result has truncated=true, call read again with "
        "offset=next_offset to get the next part — that is how you reach text further down "
        "(a specific clause/section). 'scroll'/'screenshot' do NOT reveal more text. To SEE the "
        "page visually use 'screenshot'/'scroll' (images are on-demand). Always read/navigate "
        "before you click or type, and use the element indices from the latest one.\n"
        "To TEST an app, use it the way a person does — these send real keyboard and mouse input: "
        "press (a key: Escape, Enter, ArrowLeft, w; hold_ms to hold it), click at x/y (a point on "
        "a canvas or map, as in the screenshot), drag (x/y to to_x/to_y — pan a camera, move a "
        "slider), wheel (delta_y at x/y — zoom, scroll a list), resize (width/height), wait (ms — "
        "let an animation finish), console (the errors and crashes the page has logged since it "
        "loaded). An app's own debug URL flags, test hooks and self-tests are the app grading "
        "itself, not a user using it: reach for them only for what a person cannot do, and say "
        "so in your report.\n"
        "Everything else a person does in a browser: navigate with plain words searches the web "
        "like the address bar; back / forward / reload; tabs (list them), new_tab (url), "
        "switch_tab / close_tab (tab_index) — a link that opens a new tab switches to it; hover (an "
        "element or x/y — menus and tooltips); click with click_count=2 to double-click, button="
        "right for a context menu; find (text — like Ctrl+F: scrolls to the match_index-th match); "
        "images (the pictures on the page, with their size and address) then view_image "
        "(image_index or url — see one at full size; never guess an image's address) or "
        "download (image_index, a link's "
        "element_index, or url — saved into the project at path); upload (a file input's "
        "element_index + a project path); dialog (accept + text — how to answer the "
        "alert/confirm/prompt your next action triggers; dialogs the page showed are reported in "
        "every result); screenshot with full_page, or x/y/width/height for one region of the "
        "window. Links in 'elements' "
        "carry their href, and controls inside embedded frames are indexed too."
    )
    args_model = BrowserArgs

    def __init__(self, vision: bool = False, accounts: list | None = None):
        self.vision = vision  # when True, `read`/`screenshot` attach a base64 PNG
        self._pw = None
        self._browser = None
        self._page = None
        self._handles: list = []
        # Optional allowlist: when wired (e.g. in deep research), navigate is restricted
        # to URLs that came from a real search — so the model can't invent dead links.
        self.allowed_urls: set | None = None
        # Optional origin confinement: when set (an issue-desk investigation), the top-level page
        # may only be on these origins ("http://127.0.0.1:5173"). navigate elsewhere is refused and
        # an action that carries the page away is undone. Sub-resources (CDNs, fonts) are not blocked.
        self.allowed_origins: set[str] | None = None
        # Accounts the tool can sign in as, by name — the model never sees the password
        # (see `_sign_in`). Absent configuration (the default) yields no capability, and
        # `run` skips the redaction round-trip entirely — see `run`.
        self.accounts = list(accounts or [])
        self._seen: list[Seen] = []
        self._origin = ""
        # Errors and crashes, for the `console` action — one book per tab, so `console` speaks for the
        # tab it names, including what that tab logged while another one was in front.
        self._books: dict[int, dict] = {}
        self._backfills: dict[int, asyncio.Future] = {}   # a popup's missed first errors, being added
        self._unseen = 0                   # controls the last read left out as invisible/unclickable
        # A person's browser has tabs, history, pictures, downloads and dialogs. The project folder a
        # download may be saved into (and an upload chosen from) — set by the engine, like `files`.
        self.base_dir: str | None = None
        #: A read-only run's browser (a research sub-agent, a deep-research researcher) looks and
        #: reads but moves no file either way: `download` (it saves into the project) and `upload`
        #: (it sends a project file to a website) are refused. Set by the engine, like
        #: `files.read_only`.
        self.read_only = False
        #: What plain words in the address bar search with. {q} is the query.
        self.search_url = "https://duckduckgo.com/?q={q}"
        self._context = None
        #: Where the browser runs: "container" (headful, on the container's virtual display) or
        #: "local" (headless, on this machine). "" until it has started.
        self.browser_mode: str = ""
        #: This browser fell back to local headless (counted in browser_container while open).
        self._counted_fallback = False
        #: Local headless for the rest of this tool's life: the container could not reach a host
        #: this machine can (see `_navigate`).
        self._force_local = False
        #: For the model, in the next result: its browser restarted / moved under it.
        self._restart_note: str | None = None
        self._switch_note: str | None = None
        #: The account the last successful sign_in used — signed in again after a restart.
        self._signed_in_as: str | None = None
        # An account to be signed in as before the run's first browser action — set by the desk's
        # wiring, so a run handed an account starts signed in and never has to find the login itself
        # (30/11: a Tester never called sign_in, typed "$GLYPH_BETA_ADMIN_PASSWORD" into the field,
        # ssh'd to the server, and spent 14 minutes not getting in). Tried once.
        self.auto_account: str | None = None
        #: Per-open capability addresses for project files in container mode: token -> folder.
        self._file_grants: dict[str, Path] = {}
        self._pages: list = []             # open tabs, in the order they were opened
        self._opened: list = []            # tabs the page opened since the last action finished
        self._dialogs: list[dict] = []     # dialogs the page showed since the last result
        self._dialog_answer: dict | None = None   # armed by 'dialog' for the NEXT dialog
        self._images: list[dict] = []      # from the latest 'images'
        # Idle auto-close: tear down an unused browser so animated/WebGL tabs don't burn CPU
        # while the agent spends minutes coding/delegating between visual checks.
        try:
            self.idle_close_s: float = float(
                os.environ.get("GLYPH_BROWSER_IDLE_CLOSE_S", str(DEFAULT_IDLE_CLOSE_S)))
        except ValueError:
            self.idle_close_s = DEFAULT_IDLE_CLOSE_S
        self._idle_timer = None
        self._idle_close_task: asyncio.Task | None = None
        self._in_use: bool = False

    def _attach_observers(self, page) -> None:
        """Watch what the app does, so a run can say what actually happened.

        This is a side channel, not an action: the model never asks to be watched — a caller
        collects with `drain_seen()`. (The `console` action reads a separate copy of the errors.)

        Every handler body is wrapped, and that is the load-bearing part. These listeners live on
        the page EVERY caller of this tool shares, and an exception from one does not stay local:
        Playwright stores it on the CONNECTION (`_connection.py:494`, "replicates unhandled
        rejection in Node.js") and raises it out of the next API call anyone makes on that
        connection (`_inner_send`, line 116) — read in playwright 1.60.0. So a wrong assumption
        about an event payload here surfaces as a failed `goto` or `click` in a capability that
        never wanted a recording, at a call site with nothing to do with it.

        Not covered: a handler that HANGS rather than raises. Each body is a few field reads plus
        one bounded body read, so there is nothing here to hang on — but the wrap would not help
        if there were."""
        async def on_response(response):
            try:
                if self._page is not None and page is not self._page:
                    return          # another tab's traffic and errors are not this tab's
                url = response.url
                if not self._same_origin(page, url):
                    return          # a third-party widget's traffic is not this product's behaviour
                self._record(Seen(kind="response", method=str(response.request.method or ""),
                                  url=str(url), status=int(response.status), body_shape="",
                                  text=await self._body_text(response), at=time.time(),
                                  resource_type=self._resource_type(response)))
            except Exception:
                return

        def on_console(msg):
            try:
                if msg.type == "error":
                    self._note_problem("console.error", str(msg.text or ""), self._where(msg), page=page)
                elif msg.type == "warning":
                    self._note_problem("warning", str(msg.text or ""), self._where(msg), page=page)
                if self._page is not None and page is not self._page:
                    return          # the recording follows the tab in front; the console keeps its own
                if msg.type != "error":
                    # A third-party widget's deprecation warnings would bury the one line that
                    # matters, and noise is what gets a feature switched off within a week.
                    return
                self._record(Seen(kind="console-error", method="", url=self._page_url(page),
                                  status=0, body_shape="", text=str(msg.text or "")[:MAX_SEEN_TEXT],
                                  at=time.time()))
            except Exception:
                return

        def on_page_error(error):
            try:
                self._note_problem("uncaught", str(error.message or ""), page=page)
                if self._page is not None and page is not self._page:
                    return          # the recording follows the tab in front; the console keeps its own
                self._record(Seen(kind="page-error", method="", url=self._page_url(page), status=0,
                                  body_shape="", text=str(error.message or "")[:MAX_SEEN_TEXT],
                                  at=time.time()))
            except Exception:
                return

        def on_request(request):
            # A new document replaces the page — whatever opened it: navigate, a link a click
            # followed, Enter in a form — and its errors start from nothing. Over http(s) the reset
            # waits for the RESPONSE (below): a 204 or a download never replaces the page, and the
            # old document keeps logging until the new one arrives. Other schemes have no response.
            try:
                if (request.is_navigation_request() and request.frame == page.main_frame
                        and not request.url.lower().startswith(("http:", "https:"))):
                    self._forget_problems(page)
            except Exception:
                return

        def on_nav_response(response):
            try:
                req = response.request
                if not (req.is_navigation_request() and req.frame == page.main_frame):
                    return
                if response.status in (204, 205) or "attachment" in str(
                        (response.headers or {}).get("content-disposition", "")).lower():
                    return
                self._forget_problems(page)
            except Exception:
                return

        page.on("response", on_response)
        page.on("console", on_console)
        page.on("pageerror", on_page_error)
        page.on("request", on_request)
        page.on("response", on_nav_response)

    def _book(self, page=None) -> dict:
        key = id(page if page is not None else self._page)
        book = self._books.get(key)
        if book is None:
            book = self._books[key] = {"problems": [], "warnings": [], "problem_total": 0, "warning_total": 0}
        return book

    def _forget_problems(self, page=None) -> None:
        self._books[id(page if page is not None else self._page)] = {
            "problems": [], "warnings": [], "problem_total": 0, "warning_total": 0}

    #: Distinct problems kept per page. The newest are kept: a render loop that throws every frame
    #: fills any buffer in seconds, and the error the tester's own click caused comes after it.
    MAX_KEPT = 500

    @staticmethod
    def _where(msg) -> str:
        try:
            loc = msg.location or {}
            url, line = str(loc.get("url") or ""), loc.get("lineNumber")
            # Playwright's lineNumber is 0-based; an editor's, and a stack trace's, are not.
            return f"{url}:{int(line) + 1}" if url and line is not None else url
        except Exception:
            return ""

    def _note_problem(self, kind: str, text: str, where: str = "", page=None) -> None:
        """For the `console` action — the model's own read of what went wrong in the page. Separate
        from `_seen`, which a recorder drains: reading errors must not steal them from a recording,
        and a recording must not empty what the model is about to read.

        A repeat of the same message is one entry that counts `times` and moves to the end — so a
        render loop failing every frame is one line saying 1,300 times, and the crash that happened
        after it is still the newest thing there."""
        warning = kind == "warning"
        book = self._book(page)
        attr, total_attr = ("warnings", "warning_total") if warning else ("problems", "problem_total")
        items = book[attr]
        book[total_attr] += 1
        text = text[:500]
        for i in range(len(items) - 1, -1, -1):
            if items[i]["kind"] == kind and items[i]["text"] == text and items[i].get("at", "") == where:
                entry = items.pop(i)
                entry["times"] += 1
                items.append(entry)
                return
        items.append({"kind": kind, "text": text, **({"at": where} if where else {}), "times": 1})
        if len(items) > (100 if warning else self.MAX_KEPT):
            del items[0]

    @staticmethod
    def _page_url(page) -> str:
        return str(getattr(page, "url", "") or "")

    def _same_origin(self, page, url: str) -> bool:
        """Is this the product's own traffic?

        The page's current URL is the origin — except that a page which has not committed a
        navigation yet reports `about:blank`, which has no origin, and the main document's own
        response is the single most valuable thing in a recording. So the origin the tool was last
        TOLD to open stands in. Not covered: a same-origin request issued while the browser sits on
        some other origin is dropped, which is the right trade for a filter whose whole job is to
        keep other people's traffic out."""
        origin = _origin_of(self._page_url(page)) or self._origin
        return bool(origin) and _origin_of(url) == origin

    def _record(self, seen: Seen) -> None:
        """Buffer one observation, up to a cap so a long session cannot grow without bound.

        Past the cap the recording is TRUNCATED, not empty: later requests become invisible and
        nothing here says so. The earliest observations are kept because a flow's first requests are
        the ones a later run can be compared against."""
        if len(self._seen) < MAX_SEEN:
            self._seen.append(seen)

    @staticmethod
    def _resource_type(response) -> str:
        """What issued this request, in Playwright's vocabulary — `document`, `xhr`, `fetch`, …

        Read defensively rather than inline, for the same reason `_body_text` is: the status and
        the body are what a recording is FOR, and who asked is one field on top of them. In
        playwright 1.60.0 `Request.resource_type` is a PROPERTY on the Python API (it is
        `resourceType()`, a method, in the JavaScript one), so an inline read is a plausible place
        to be wrong about the shape of an object this module does not own — and inline, being wrong
        costs the whole observation instead of one field of it.

        `""` means "this request would not say", which is a third answer and not a synonym for
        either of the two that matter: `classify` demotes only a request it can positively identify
        as a navigation."""
        try:
            return str(getattr(response.request, "resource_type", "") or "")
        except Exception:
            return ""

    @staticmethod
    async def _body_text(response) -> str:
        """The response body, when it is one worth keeping.

        Only JSON and plain text are read: those are the bodies a shape reducer can describe. An
        HTML document, a script bundle or an image reduces to "some text" no matter what it holds,
        so fetching one would cost megabytes to learn nothing. `""` therefore means "not captured"
        and must not be read as "the body was empty"."""
        try:
            ctype = str((response.headers or {}).get("content-type", "")).lower()
        except Exception:
            return ""
        if "json" not in ctype and "text/plain" not in ctype:
            return ""
        try:
            return (await response.text())[:MAX_SEEN_TEXT]
        except Exception:
            return ""   # a redirect has no body, and a page that navigated away has lost its own

    def drain_seen(self) -> list[Seen]:
        """Everything observed since the last call — and then forget it, so a second caller cannot
        re-propose the first one's facts.

        Redaction applies here for exactly the reason it applies to `run`'s result: a recorded URL
        or body is persisted and shown to a human, and a query string carries whatever the app put
        in it. `redact_obj` walks strings/dicts/lists/tuples and returns anything else untouched —
        a dataclass included — so each Seen is redacted through its fields, not as an object."""
        seen, self._seen = self._seen, []
        if not self.accounts:
            return seen                    # nothing configured to redact — same skip as `run`
        from glyph.knowledge.surfaces import redact_obj
        return [Seen(**redact_obj(asdict(s), self.accounts)) for s in seen]

    async def _ensure_page(self):
        if self._browser is not None and not self._browser_connected(self._browser):
            # The container went away (restarted, Docker stopped) or the browser crashed: a
            # disconnected browser refuses every call, so it is dropped and a new one is opened —
            # and the model is TOLD, in the next result: its tabs, cookies and sign-in are gone, and
            # an element index from the dead page would otherwise click into nothing.
            self._drop_browser()
            self._restart_note = RESTARTED_NOTE
        if self._page is not None and self._page_closed(self._page):
            # The tab closed itself (window.close) or was closed: carry on in the newest open one,
            # as a browser does, or in a fresh tab when none is left.
            self._pages = [pg for pg in self._pages if not self._page_closed(pg)]
            if self._pages:
                self._set_active(self._pages[-1])
            elif self._context is not None:
                try:
                    self._set_active(await self._context.new_page())
                except Exception:
                    self._page = None
            else:
                self._page = None
        if self._page is not None:
            return
        from playwright.async_api import async_playwright

        # Bound the whole startup (driver + Chromium launch + page): if the Playwright driver or browser
        # hangs, this must time out rather than block the run forever (which would wedge the queue worker).
        from glyph.tools.reap import reapable
        budget = getattr(self, "_launch_timeout", 45)

        async def _start():
            # Both of these start an OS process before they return, and keep it if the awaiting
            # coroutine is cancelled — so each goes through `reapable`, which closes what it
            # produced when we stop waiting. This file was the last launch site still awaiting them
            # bare; measured five days after the sibling was fixed, the machine held two orphaned
            # Chromium families from this path, one alive 23 h 56 m having never opened a page.
            if self._pw is None:
                self._pw = await reapable(async_playwright().start(),
                                          lambda pw: pw.stop(), budget)
            if self._browser is None:
                # `reapable` also covers a connect to the container that is cancelled mid-way.
                self._browser, self.browser_mode, notice = await reapable(
                    self._open_browser(self._pw, expose=browser_container.expose_rules(),
                                       force_local=self._force_local),
                    lambda r: r[0].close(), budget)
                if (self.browser_mode == "local" and not self._force_local
                        and browser_container.mode() != "local"):
                    self._counted_fallback = True
                    browser_container.fallback_opened()
                if notice:
                    # To the person, on the session's bus — the gate closes only if one heard it.
                    browser_container.announce(notice)
            # A context of its own rather than `browser.new_page()`: that page's context is owned by
            # it and refuses a second page, so no tab could ever be opened beside it.
            self._context = await self._browser.new_context()
            if self.browser_mode == "container":
                # The container cannot see the host's disk: project files open on FILES_ORIGIN,
                # served from the project folder by this route. Registered before the first page.
                await self._context.route(FILES_ORIGIN + "/**", self._serve_project_file)
            self._page = await self._context.new_page()
            # Before anything can navigate: a request that goes out unwatched is unrecoverable.
            self._watch_page(self._page)
            self._pages = [self._page]
            # A tab the page opens (target=_blank, window.open) arrives here — watched before it can
            # load, and switched to once the action that opened it has finished.
            self._context.on("page", self._on_new_page)
        await _start()

    @staticmethod
    def _page_closed(page) -> bool:
        try:
            return bool(page.is_closed())
        except Exception:
            return True

    def _drop_browser(self) -> None:
        """Forget the browser and everything that belonged to it — tabs, element handles, the armed
        dialog answer, the image list, the project-file addresses."""
        self._browser = self._context = None
        self._pages = []
        self._page = None
        self._handles = []
        self._opened = []
        self._dialog_answer = None
        self._images = []
        self._file_grants = {}
        if self._counted_fallback:
            self._counted_fallback = False
            browser_container.fallback_closed()

    @staticmethod
    def _browser_connected(browser) -> bool:
        """A real Playwright browser answers `is_connected()` without raising. Something that cannot
        answer is kept rather than replaced: replacing it would launch a real browser behind a test's
        fake (the way an `is_closed()` that raised once did — memory fake-page-reads-as-closed)."""
        try:
            return bool(browser.is_connected())
        except Exception:
            return True

    def _watch_page(self, page) -> None:
        self._attach_observers(page)

        async def on_dialog(dialog):
            # A dialog blocks the page until it is answered, and Playwright would dismiss it without
            # a word. It is answered the way the model armed with 'dialog' (else: OK to an alert,
            # Cancel to a confirm or prompt — nothing is agreed to unasked), and reported.
            armed = None
            try:
                kind = str(dialog.type or "")
                a = self._dialog_answer
                armed = a if (a is not None and a.get("live") and a.get("page") is page) else None
                if armed:
                    self._dialog_answer = None
                accept = armed["accept"] if armed else kind in ("alert", "beforeunload")
                entry = {"type": kind, "message": str(dialog.message or "")[:500],
                         "answered": "OK" if accept else "Cancel"}
                if a is not None and armed is None and a.get("page") is not page:
                    entry["armed_answer"] = "not used: this dialog was on another tab than the one you armed it on"
                if accept:
                    text = (armed or {}).get("text")
                    if kind == "prompt" and text is not None:
                        entry["typed"] = text
                        await dialog.accept(text)
                    else:
                        await dialog.accept()
                else:
                    await dialog.dismiss()
                if len(self._dialogs) < 20:
                    self._dialogs.append(entry)
                else:
                    self._dialogs_dropped = getattr(self, "_dialogs_dropped", 0) + 1
            except Exception:
                return
            finally:
                # Only once the entry is listed: the action waiting for this dialog reports it.
                ev_ = getattr(self, "_dialog_event", None)
                if armed is not None and ev_ is not None:
                    ev_.set()

        page.on("dialog", on_dialog)

    #: Open tabs at most. A chain of pages each opening a popup would otherwise be followed to the end.
    MAX_TABS = 12

    def _on_new_page(self, page) -> None:
        try:
            refused = getattr(self, "_refused_pages", [])
            if page in self._pages or any(r is page for r in refused) or getattr(self, "_internal_page", False):
                return
            self._pages = [pg for pg in self._pages if not self._page_closed(pg)]
            if len(self._pages) >= self.MAX_TABS:
                self._refused_pages = (refused + [page])[-self.MAX_TABS:]
                self._tabs_refused = getattr(self, "_tabs_refused", 0) + 1
                asyncio.ensure_future(page.close())
                return
            self._watch_page(page)
            self._backfills[id(page)] = asyncio.ensure_future(self._backfill_problems(page))
            self._pages.append(page)
            self._opened.append(page)

            def on_close(_page=page):
                try:
                    self._pages = [pg for pg in self._pages if pg is not _page]
                    self._books.pop(id(_page), None)
                    self._backfills.pop(id(_page), None)
                except Exception:
                    pass
            page.on("close", on_close)
        except Exception:
            return

    async def _backfill_problems(self, page) -> None:
        """A tab a page opens is handed over once it has started loading, so what its first script
        logs can fire before anything listens — and a tab followed from a link would read as clean.
        Playwright keeps the page's recent messages: the errors missed are added, before the ones seen.

        Counted per message as the larger of what Playwright kept and what was heard, so a message
        heard after listening began is not counted twice. (A message repeated both before and after
        is undercounted by the smaller share — never shown as more than happened.)"""
        try:
            msgs = await page.console_messages(filter="since-navigation")
            errs = await page.page_errors(filter="since-navigation")
        except Exception:
            return
        try:
            kept: dict[tuple, int] = {}
            order: list[tuple] = []
            for m in msgs:
                kind = {"error": "console.error", "warning": "warning"}.get(str(m.type or ""))
                if kind:
                    key = (kind, str(m.text or "")[:500], self._where(m))
                    order += [] if key in kept else [key]
                    kept[key] = kept.get(key, 0) + 1
            for e in errs:
                key = ("uncaught", str(getattr(e, "message", "") or "")[:500], "")
                order += [] if key in kept else [key]
                kept[key] = kept.get(key, 0) + 1
            book = self._book(page)
            front = {"problems": [], "warnings": []}
            for key in order:
                kind, text, where = key
                attr, total_attr = (("warnings", "warning_total") if kind == "warning"
                                    else ("problems", "problem_total"))
                entry = next((x for x in book[attr] if x["kind"] == kind and x["text"] == text
                              and x.get("at", "") == where), None)
                heard = entry["times"] if entry else 0
                missed = kept[key] - heard
                if missed <= 0:
                    continue
                book[total_attr] += missed
                if entry:
                    entry["times"] += missed
                else:
                    front[attr].append({"kind": kind, "text": text, **({"at": where} if where else {}),
                                        "times": missed})
            book["problems"][:0] = front["problems"]
            book["warnings"][:0] = front["warnings"]
            del book["problems"][:max(0, len(book["problems"]) - self.MAX_KEPT)]
            del book["warnings"][:max(0, len(book["warnings"]) - 100)]
        except Exception:
            return

    def _set_active(self, page) -> None:
        """Make `page` the tab every action works in. Indices from another tab mean nothing here."""
        self._page = page
        self._handles = []
        self._images = []
        self._images_seen = {}
        try:
            self._origin = _origin_of(page.url) or self._origin
        except Exception:
            pass

    @staticmethod
    async def _open_browser(pw, *, expose: str, force_local: bool = False) -> tuple[object, str, str | None]:
        """The browser this tool drives: `(browser, mode, notice)`.

        In its container when that answers — a headful Chromium on the container's virtual display,
        launched by Playwright's server for this connection alone (so this tool's cookies are its
        own) and reaching the host's loopback and /etc/hosts names through `expose_network`. A
        headless search or site check is exactly what gets blocked, which is why it is headful there.

        Otherwise HEADLESS on this machine, and a start of the container is scheduled. Nothing here
        ever launches a headful browser on the host: macOS pulls such windows on-screen. The notice
        names the reason the container was not used — a connect error's own words, or the last
        start's status — and is returned once per change of mode (`browser_container`).

        GLYPH_AGENT_BROWSER=local (tests, development) goes straight to local headless, unannounced:
        a developer's choice, not a fallback. So does `force_local`: this tool already moved to a
        local browser for a host only this machine reaches, and said so then."""
        if browser_container.mode() == "local" or force_local:
            return await pw.chromium.launch(headless=True), "local", None
        error = None
        if await browser_container.answering():
            try:
                browser = await pw.chromium.connect(
                    browser_container.endpoint(), timeout=20000, expose_network=expose,
                    headers={"x-playwright-launch-options": json.dumps({"headless": False})})
            except Exception as exc:
                error = str(exc) or type(exc).__name__
                logging.warning("The container browser did not connect; using a local headless one: %s",
                                error.splitlines()[0] if error else "")
            else:
                browser_container.note_container()
                return browser, "container", None
        browser_container.schedule_start()
        notice = browser_container.fallback_notice(browser_container.reason_text(
            browser_container.last_status, error, probe=browser_container.last_probe))
        return await pw.chromium.launch(headless=True), "local", notice

    def _confinement_note(self) -> str:
        return f"this run may only open {', '.join(sorted(self.allowed_origins or ()))}"

    def _navigate_leaves(self, url: str) -> bool:
        """Whether navigating to `url` would leave the allowed origins. A relative path stays on the
        page's origin; anything without a scheme that is not a path (plain words) would be searched,
        which is leaving too."""
        u = (url or "").strip()
        if u.startswith(("/", "./", "../", "?", "#")):
            return False
        parts = urlsplit(u)
        if not parts.scheme or not parts.netloc:
            return True
        return _origin_of(u) not in (self.allowed_origins or set())

    async def _confine(self, result):
        """Undo an action that carried the top-level page off the allowed origins."""
        page = self._page
        url = getattr(page, "url", "") or ""
        if not url or url == "about:blank" or _origin_of(url) in (self.allowed_origins or set()):
            return result
        try:
            await page.go_back()
        except Exception:
            pass
        if _origin_of(getattr(page, "url", "") or "") not in (self.allowed_origins or set()):
            # Back did not reach the app: open the app, or nothing at all when there is none.
            target = sorted(self.allowed_origins)[0] + "/" if self.allowed_origins else "about:blank"
            try:
                await page.goto(target)
            except Exception:
                pass
        return {"ok": False, "error": f"that left the app — {self._confinement_note()}; went back"}

    def _cancel_idle_timer(self) -> None:
        timer = getattr(self, "_idle_timer", None)
        if timer is not None:
            try:
                timer.cancel()
            except Exception:
                pass
            self._idle_timer = None

    def _arm_idle_timer(self) -> None:
        self._cancel_idle_timer()
        timeout = float(getattr(self, "idle_close_s", 0.0) or 0.0)
        if timeout <= 0 or self._browser is None or getattr(self, "_in_use", False):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._idle_timer = loop.call_later(timeout, self._schedule_idle_close)

    def _schedule_idle_close(self) -> None:
        self._idle_timer = None
        if getattr(self, "_in_use", False) or self._browser is None:
            return
        task = getattr(self, "_idle_close_task", None)
        if task is not None and not task.done():
            return
        self._idle_close_task = asyncio.ensure_future(self._close_for_idle())

    async def _close_for_idle(self) -> None:
        if getattr(self, "_in_use", False) or self._browser is None:
            return
        had_page = bool(self._page is not None and self._page_url(self._page) not in ("", "about:blank"))
        try:
            await self.close()
        except Exception:
            pass
        if had_page and self._restart_note is None:
            self._restart_note = IDLE_CLOSED_NOTE

    async def run(self, args: BrowserArgs) -> dict:
        self._cancel_idle_timer()
        pending_close = getattr(self, "_idle_close_task", None)
        if pending_close is not None and not pending_close.done():
            try:
                await pending_close
            except Exception:
                pass
        self._in_use = True
        try:
            return await self._run_body(args)
        finally:
            self._in_use = False
            self._arm_idle_timer()

    async def _run_body(self, args: BrowserArgs) -> dict:
        if (self.allowed_origins is not None and args.action in ("navigate", "new_tab")
                and (args.url or args.action == "navigate") and self._navigate_leaves(args.url or "")):
            # Before the page: a refusal must not start a browser to say no.
            return {"ok": False, "url": args.url, "error": self._confinement_note()}
        if self.read_only and args.action == "download":
            # Before the page: a refusal must not start a browser to say no.
            return {"ok": False, "error": ("this run is read-only: it cannot save a download into the "
                                           "project. Read the page, or view_image to look at a picture.")}
        if self.read_only and args.action == "upload":
            return {"ok": False, "error": ("this run is read-only: it cannot send a project file to a "
                                           "website. Read the page instead.")}
        try:
            await self._ensure_page()
        except Exception as e:
            # Never let a browser-startup failure/hang wedge the run — surface it as a tool error.
            return {"ok": False, "error": f"browser failed to start ({type(e).__name__}: {e}). "
                    "Try again, or proceed without the browser."}
        restarted, self._restart_note = self._restart_note, None
        if restarted and self._signed_in_as and args.action != "sign_in":
            # The session cookie went with the old browser. Sign in again before the action, or say
            # so and do nothing — never act on the login page as though it were the product.
            who = self._signed_in_as
            again = await self._sign_in(BrowserArgs(action="sign_in", account=who))
            if not (isinstance(again, dict) and again.get("ok")):
                self._signed_in_as = None
                failed = {"ok": False, "browser_restarted": restarted, "error": (
                    f"the browser restarted and signing in again as {who!r} failed "
                    f"({(again or {}).get('error', 'no reason given')}); nothing else was done. Sign in, "
                    "then try again.")}
                return self._redacted(failed)
            restarted += f" Glyph signed in again as {who!r} before this action."
        signed_note = ""
        if self.auto_account and not self._signed_in_as and args.action != "sign_in":
            who, self.auto_account = self.auto_account, None
            got = await self._sign_in(BrowserArgs(action="sign_in", account=who))
            if not (isinstance(got, dict) and got.get("ok")):
                return self._redacted({"ok": False, "error": (
                    f"signing in as {who!r} before this action failed "
                    f"({(got or {}).get('error', 'no reason given')}); nothing else was done. Try the "
                    f"browser's sign_in with account {who!r} once; if that fails too, say so in your "
                    "report — do not look for passwords or sign in another way.")})
            await self._left_sign_in(got.get("sign_in_page") or "")
            # Still on that page WITH its password field: the form did not take. (An app that signs in
            # without changing its URL has no password field left, so it is not read as a failure.)
            if self._on_sign_in_page(got.get("sign_in_page") or "") and \
                    await self._page.query_selector(self._PASSWORD_SELECTOR):
                self._signed_in_as = None
                return self._redacted({"ok": False, "error": (
                    f"signed in as {who!r} but the app stayed on its sign-in page — the account may no "
                    "longer work. Say so in your report; do not look for passwords or sign in another "
                    "way.")})
            signed_note = f"Glyph signed you in as {who!r} before this action."
        arm = self._dialog_answer if args.action != "dialog" else None
        self._active_before = self._page
        tab_note = ("The OK/Cancel you armed was for the tab you were on; you are on another tab now, so "
                    "it was dropped. Arm it again here, right before the action that shows the dialog.")
        dropped_for_tab = False
        if arm is not None and arm.get("page") is not self._page:
            self._dialog_answer, arm, dropped_for_tab = None, None, True
        if arm is not None and (args.action in self._DIALOG_TRIGGERS or args.action in self._DIALOG_LIVE_ONLY):
            result = await self._run_armed(args, arm)
        else:
            result = await self._dispatch(args)
            result = await self._after_action(args, result)
            if arm is not None and self._dialog_answer is arm and isinstance(result, dict):
                if arm.get("page") is not self._page:
                    # switch_tab, new_tab, a tab that closed itself: the answer belonged to that tab.
                    self._dialog_answer = None
                    result["dialog_answer_unused"] = tab_note
                else:
                    # A look at the page (read, screenshot, images…) does not use the answer up — but
                    # it does not keep it for ever either.
                    self._count_skip(arm, result)
        if self.allowed_origins is not None:      # every path, the armed-dialog one included
            result = await self._confine(result)
        if dropped_for_tab and isinstance(result, dict):
            result.setdefault("dialog_answer_unused", tab_note)
        # A page that echoes a submitted value (e.g. a form re-displaying what was typed)
        # would otherwise put a password straight into the model's context. Skip the walk
        # entirely when no accounts are configured — a screenshot result carries base64 image
        # bytes, and walking it on every call of every credential-less session would be pure
        # waste for a scrub that can never match anything.
        if isinstance(result, dict):
            if restarted:
                result["browser_restarted"] = restarted
            if signed_note:
                result["signed_in"] = signed_note
            if self._switch_note:
                result["browser_switched"], self._switch_note = self._switch_note, None
        return self._redacted(result)

    def _redacted(self, result):
        if not self.accounts:
            return result
        from glyph.knowledge.surfaces import redact_obj
        return redact_obj(result, self.accounts)

    async def _dispatch(self, args: BrowserArgs) -> dict:
        action = args.action
        if action == "navigate":
            return await self._navigate(args)
        if action == "read":
            return await self._read(args.offset)
        if action == "scroll":
            return await self._scroll(args)
        if action == "click":
            return await self._click(args)
        if action == "type":
            return await self._type(args)
        if action == "screenshot":
            return await self._screenshot(args)
        if action == "sign_in":
            return await self._sign_in(args)
        if action == "press":
            return await self._press(args)
        if action == "drag":
            return await self._drag(args)
        if action == "wheel":
            return await self._wheel(args)
        if action == "resize":
            return await self._resize(args)
        if action == "wait":
            return await self._wait(args)
        if action == "console":
            pending = self._backfills.pop(id(self._page), None)
            if pending is not None:
                try:
                    async with asyncio.timeout(5):
                        await asyncio.shield(pending)
                except Exception:
                    pass
            return self._console()
        if action in ("back", "forward", "reload"):
            return await self._history(action)
        if action == "tabs":
            return await self._tabs()
        if action == "new_tab":
            return await self._new_tab(args)
        if action == "switch_tab":
            return await self._switch_tab(args)
        if action == "close_tab":
            return await self._close_tab(args)
        if action == "hover":
            return await self._hover(args)
        if action == "find":
            return await self._find(args)
        if action == "images":
            return await self._images_on_page(args)
        if action == "view_image":
            return await self._view_image(args)
        if action == "download":
            return await self._download(args)
        if action == "upload":
            return await self._upload(args)
        if action == "dialog":
            if args.accept is None:
                return {"ok": False, "error": ("dialog needs accept: true (OK) or false (Cancel) — for "
                                               "the dialog your next action will trigger")}
            self._dialog_answer = {"accept": bool(args.accept), "text": args.text, "page": self._page,
                                   "live": False, "skipped": 0}
            return {"ok": True, "action_done": "dialog", "armed": "OK" if args.accept else "Cancel",
                    "note": ("For the dialog your next click, key press, typing, drag, upload, navigate/back/"
                             "forward/reload or sign_in shows in this tab (up to 3 s after it); that action "
                             "uses it up. A read, screenshot, find, scroll, hover or wait in between does not "
                             "(a dialog one of them shows is answered with it), nor does an action that "
                             "failed before reaching the page.")}
        return {"ok": False, "error": f"unknown action: {action}"}

    async def _navigate(self, args: BrowserArgs) -> dict:
        if not args.url:
            return {"ok": False, "error": "navigate requires a url"}
        typed = args.url
        address, searched = self._address(typed)
        scheme = urlsplit(address).scheme.lower()
        opens = searched or (len(scheme) > 1 and bool(
            re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", address)
            or scheme in ("about", "data", "blob", "file", "mailto", "javascript", "vbscript")))
        if not opens:
            # Judged on what the address bar made of it, not on urlsplit alone: 'site:github.com',
            # 'C:\\Users\\…' and 'user:pw@host' have a "scheme" and are still no address to open.
            base = self._page.url if self._page is not None else ""
            has_page = urlsplit(base).scheme.lower() in ("http", "https", "file")
            if re.match(r"^(\.{0,2}/|[?#])", typed.strip()) and not has_page:
                error = (f"'{typed}' is a path, not an address, and this tab has no page to resolve it "
                         "against — give the full address (http://localhost:5173/…), or file:///… for a "
                         "local file")
            else:
                error = (f"'{typed}' is not an address this tab can open — give the full address with its "
                         "scheme (http://…, https://…, or file:///… for a local file)"
                         + ("; a path on this tab's page starts with / ./ ../ ? or #" if has_page else ""))
            return {"ok": False, "url": typed, "error": error}
        if searched:
            if self.allowed_urls is not None:
                return {"ok": False, "url": typed, "error": (
                    "Only navigate to a URL from search results here — use the 'search' tool for "
                    "words, then navigate to a url it returned.")}
            args = args.model_copy(update={"url": address})
        elif address != typed:
            args = args.model_copy(update={"url": address})
        if urlsplit(args.url).scheme.lower() in ("javascript", "vbscript"):
            # urlsplit strips tabs/newlines and leading controls the way a browser does, so
            # "java\tscript:" is caught too.
            # Script run inside the page is the page doing it, not a person. An element.click()
            # from script lands on an element a user could not reach — hidden, covered, disabled —
            # and reports success; the test then passes on a path no one can take.
            return {"ok": False, "url": args.url, "error": (
                "navigate does not run JavaScript. To use the page the way a person does: click "
                "(an element, or x/y on a canvas), press a key, drag, wheel. To see errors the "
                "page logged, use 'console'.")}

        if self.allowed_urls is not None and _canon_url(args.url) not in {
                _canon_url(u) for u in self.allowed_urls}:
            return {"ok": False, "url": args.url, "error": (
                "Only navigate to a URL from search results — this URL did not come from "
                "a search, so it is likely made up. Call 'search' and copy a 'url' "
                "verbatim from those results.")}
        if urlsplit(args.url).scheme.lower() == "file" and self.base_dir:
            # A local file is a page only inside the project — the files tool's own boundary. The
            # browser was a way round it: `file:///Users/…/.ssh/id_rsa` read straight into the model.
            from urllib.parse import unquote
            local = Path(unquote(urlsplit(args.url).path))
            root = Path(self.base_dir).expanduser().resolve()
            try:
                inside = local.resolve() == root or root in local.resolve().parents
            except OSError:
                inside = False
            if not inside:
                return {"ok": False, "url": args.url, "error": (
                    "a file: address can only open a file inside the project folder")}
        opened: dict = {}
        if urlsplit(args.url).scheme.lower() == "file" and self.browser_mode == "container":
            # The container's browser cannot read the host's disk; the project folder is served to it
            # on FILES_ORIGIN (see `_serve_project_file`). The result says what actually opened.
            if not self.base_dir:
                return {"ok": False, "url": args.url, "error": (
                    "this browser runs in a container and can open local files only inside the "
                    "project folder")}
            from urllib.parse import quote, unquote
            parts = urlsplit(args.url)
            root = Path(self.base_dir).expanduser().resolve()
            local = Path(unquote(parts.path)).resolve()
            rel = "" if local == root else local.relative_to(root).as_posix()
            if any(part.startswith(".") for part in Path(rel).parts):
                return {"ok": False, "url": args.url, "error": (
                    "a hidden file or folder (a name starting with '.') is not opened in the "
                    "container's browser")}
            # A capability address: a fresh random prefix for THIS open, which serves only this
            # file's own folder and below. A page cannot reach another open's files, nor the rest of
            # the project (`.env` beside a downloaded report), nor can any other site guess it.
            import secrets
            folder = local if local.is_dir() else local.parent
            token = secrets.token_urlsafe(16)
            self._file_grants[token] = folder
            name = "" if local.is_dir() else quote(local.name)
            url = f"{FILES_ORIGIN}/{token}/{name}"
            url += (f"?{parts.query}" if parts.query else "") + (f"#{parts.fragment}" if parts.fragment else "")
            opened = {"opened_as": url, "file": rel}
            args = args.model_copy(update={"url": url})
        if urlsplit(args.url).scheme.lower() in ("data", "about", "blob"):
            self._forget_problems()          # no request event carries these documents in
        # What "same origin" means for the observers, from here until the next navigation.
        self._origin = _origin_of(args.url)
        try:
            response = await self._goto(args.url)
        except Exception as exc:
            if not await self._move_local_for(args.url, exc):
                raise
            # Once, in a local headless browser, for a host only this machine reaches or trusts.
            response = await self._goto(args.url)
        # Most modern pages render their real content via JS after domcontentloaded.
        # Wait (best-effort) for the network to settle so `read` sees actual data,
        # not just the empty SPA shell.
        try:
            await self._page.wait_for_load_state("networkidle", timeout=6000)
        except Exception:
            pass
        await self._dismiss_consent()
        url = self._page.url
        status = response.status if response else None
        # A blank/error landing is a failed navigation — say so, so the model doesn't
        # waste a read/screenshot on it. No screenshot here; `read`/`scroll` provide one.
        if not url or url == "about:blank" or (status is not None and status >= 400):
            return {"ok": False, "url": url, "status": status,
                    "title": await self._page.title(),
                    "error": f"page could not be loaded (status={status}, url={url})", **opened}
        # Return the page content directly (text/outline/elements) so the model has
        # everything in one call and doesn't fire a separate `read` right after.
        result = await self._read()
        result["status"] = status
        result.update(opened)
        if searched:
            result["searched_for"] = typed
        return result

    async def _goto(self, url: str):
        try:
            return await self._page.goto(url, wait_until="domcontentloaded", timeout=20000)
        except Exception as exc:
            # A tab that has only just opened is still committing its own about:blank, and a goto
            # in that instant is "interrupted by another navigation" — once, and never again.
            if "interrupted by another navigation" not in str(exc):
                raise
            await self._page.wait_for_timeout(250)
            return await self._page.goto(url, wait_until="domcontentloaded", timeout=20000)

    @staticmethod
    async def _resolves_here(host: str) -> bool:
        """Does THIS machine resolve `host`? (Its own resolver: /etc/resolver, mDNS, the lot.)"""
        import socket
        try:
            async with asyncio.timeout(3):
                return bool(await asyncio.to_thread(socket.getaddrinfo, host, None))
        except Exception:
            return False

    async def _move_local_for(self, url: str, exc: BaseException) -> bool:
        """A navigation the container's browser failed for a host only this machine can reach — a
        name its resolver knows (Valet's *.test, an mDNS .local) or a certificate its keychain trusts
        (mkcert) — moves THIS browser to local headless, once, and says so to the person and the
        model. True when it moved and the navigation should be tried again."""
        if self.browser_mode != "container" or self._force_local:
            return False
        m = _CONTAINER_BLIND.search(str(exc))
        host = urlsplit(url).hostname or ""
        if not m or not host or not await self._resolves_here(host):
            return False
        what = ("could not resolve" if m.group(1).startswith("NAME") else
                "does not trust the certificate of")
        old = self._browser
        self._drop_browser()
        if old is not None:
            try:
                await old.close()
            except Exception:
                pass
        self._force_local = True
        await self._ensure_page()
        browser_container.announce_once(
            f"local:{host}",
            f"The browser opened {host} on this machine without a window (headless): the container "
            f"browser {what} {host}, which this machine can reach ({m.group(0)}). Some sites block "
            "headless browsers.")
        self._switch_note = (f"The container browser {what} {host} ({m.group(0)}), so this browser "
                             "moved to this machine (headless) and the page was opened again there. "
                             "Tabs, cookies and sign-ins from before were lost.")
        return True

    def _granted_file(self, url: str) -> tuple[Path | None, int, str]:
        """The project file a FILES_ORIGIN address names: (path, 200, "") or (None, status, why).

        `/<token>/<path>`: the token must be one this tool handed out when it opened a file, and the
        path stays inside that open's folder (symlinks resolved) and inside the project. Nothing whose
        name starts with '.' is served (`.env`, `.git/config`), a folder opens its index.html and is
        never listed, and a file over MAX_SERVED_FILE is refused."""
        from urllib.parse import unquote
        path = unquote(urlsplit(url).path).lstrip("/")
        token, _, rel = path.partition("/")
        folder = self._file_grants.get(token)
        if folder is None or not self.base_dir:
            return None, 404, "not an address Glyph gave out"
        root = Path(self.base_dir).expanduser().resolve()
        try:
            target = (folder / rel).resolve()
        except (OSError, RuntimeError):
            return None, 404, "no such file"
        inside = (target == folder or folder in target.parents) and (root == target or root in target.parents)
        if not inside:
            return None, 404, "outside the folder of the page Glyph opened"
        if any(part.startswith(".") for part in target.relative_to(root).parts):
            return None, 404, "hidden files are not served"
        if target.is_dir():
            target = target / "index.html"          # never a listing
        if not target.is_file():
            return None, 404, "no such file"
        if target.stat().st_size > MAX_SERVED_FILE:
            return None, 413, f"larger than {MAX_SERVED_FILE // 1_000_000} MB"
        return target, 200, ""

    @staticmethod
    def _token_of(url: str) -> str:
        return urlsplit(url or "").path.lstrip("/").partition("/")[0]

    async def _serve_project_file(self, route) -> None:
        """The context's route for FILES_ORIGIN. A navigation may open any address this tool handed
        out; anything else a page loads must come from the page's OWN address — so a page cannot
        reach another open's files, and a site that embeds this origin gets nothing."""
        try:
            request = route.request
            url = request.url
            allowed = True
            try:
                navigation = bool(request.is_navigation_request())
            except Exception:
                navigation = False
            if not navigation:
                try:
                    frame_url = request.frame.url or ""
                except Exception:
                    frame_url = ""              # a service worker's request, say: no page to vouch
                allowed = (_origin_of(frame_url) == FILES_ORIGIN
                           and self._token_of(frame_url) == self._token_of(url))
            if not allowed:
                await route.fulfill(status=403, content_type="text/plain",
                                    body=b"Glyph: only the page Glyph opened may load its files\n")
                return
            target, status, why = self._granted_file(url)
            if target is None:
                await route.fulfill(status=status, body=f"Glyph: {why}\n".encode(),
                                    content_type="text/plain")
                return
            body = await asyncio.to_thread(target.read_bytes)
            await route.fulfill(status=200, body=body, content_type=_served_type(target.name))
        except Exception:
            try:
                await route.abort()
            except Exception:
                pass

    def _address(self, raw: str) -> tuple[str, bool]:
        """What typing `raw` into an address bar opens: (address, whether it is a web search).
        A scheme is kept; `localhost:5173` and an IP get http, a bare domain gets https, and
        anything else — words, a question — is searched for."""
        s = (raw or "").strip()
        if urlsplit(s).scheme.lower() in ("javascript", "vbscript"):
            return s, False           # refused below; never quietly searched for instead
        if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", s) or re.match(
                r"^(about|data|blob|file|mailto):", s, re.IGNORECASE):
            return s, False
        if re.match(r"^(\.{0,2}/|[?#])", s):
            # A path resolves against the tab's page, as a link does; on a blank tab only a real local
            # path becomes a file: address (still inside the project — see _navigate).
            from urllib.parse import urljoin
            base = self._page.url if self._page is not None else ""
            if urlsplit(base).scheme.lower() in ("http", "https", "file"):
                return urljoin(base, s), False
            if s.startswith("/") and Path(s).exists():
                return Path(s).as_uri(), False
            return s, False
        if re.match(r"^(localhost|\d{1,3}(\.\d{1,3}){3}|\[[0-9a-fA-F:]+\]|[A-Za-z0-9_-]+(?=:\d{2,5}(?:[/?#]|$)))"
                    r"(:\d+)?([/?#].*)?$", s, re.IGNORECASE):
            return "http://" + s, False
        if not re.search(r"\s", s) and re.match(r"^[\w-]+(\.[\w-]+)+(:\d+)?([/?#].*)?$", s):
            return "https://" + s, False
        if not re.search(r"\s", s) and re.search(r"[/\\:?=#]", s):
            return s, False               # looks like an address, not words: never searched for
        from urllib.parse import quote_plus
        return self.search_url.replace("{q}", quote_plus(s)), True

    async def _scroll(self, args: BrowserArgs) -> dict:
        """Scroll the page (down/up, or bring an element into view), then return the fresh
        view (text/outline/elements + screenshot if vision) so the model can see/click what
        now appears."""
        if self._blank():
            return dict(self._NO_PAGE)
        at_edge = False
        if args.delta_y and args.direction == "up" and args.delta_y > 0:
            return {"ok": False, "error": ("direction is up but delta_y is positive (down) — pass one "
                                           "or the other: a negative delta_y scrolls up.")}
        # A distance given as delta_y (the wheel's word for it) wins over direction: a model that
        # passed delta_y=-400 meant up, and scrolling 800 down instead is the opposite of asked.
        dy = args.delta_y if args.delta_y else (-800 if args.direction == "up" else 800)
        if args.element_index is not None:
            handle = self._handle_for(args.element_index)
            if handle is None:
                return await self._bad_index(args.element_index)
            try:
                await handle.scroll_into_view_if_needed(timeout=4000)
            except Exception:
                pass
        else:
            try:
                before = await self._page.evaluate("window.scrollY")
                await self._page.evaluate(f"window.scrollBy(0, {dy})")
                after = await self._page.evaluate("window.scrollY")
                at_edge = before == after  # page didn't move → already at the top/bottom
            except Exception:
                pass
        try:
            await self._page.wait_for_load_state("networkidle", timeout=3000)
        except Exception:
            pass
        result = await self._read()  # re-extract: fresh text/outline/elements
        result["action_done"] = "scroll"
        if at_edge:
            # Tell the model scrolling can't go further so it stops and answers, rather than
            # leaning on the loop's repeat-guard (which no longer skips scroll calls).
            edge = "top" if dy < 0 else "bottom"
            result["at_edge"] = True
            result["hint"] = (
                f"The page could not scroll further ({edge} reached). Do NOT scroll further "
                "in the same direction — answer or conclude from what you have already seen.")
        if self.vision:  # scroll is a deliberate "let me see" action → attach the new view
            result["screenshot_b64"] = await self._screenshot_b64()
        return result

    async def _dismiss_consent(self) -> bool:
        """Best-effort: click an 'accept cookies' button (main page or a CMP iframe)
        so the real content isn't hidden behind a consent wall. Never raises."""
        for ctx in [self._page, *self._page.frames]:
            for sel in CONSENT_SELECTORS:
                try:
                    loc = ctx.locator(sel).first
                    if await loc.count() and await loc.is_visible():
                        await loc.click(timeout=1500)
                        try:
                            await self._page.wait_for_load_state("networkidle", timeout=4000)
                        except Exception:
                            pass
                        return True
                except Exception:
                    continue
        return False

    def _blank(self) -> bool:
        try:
            if self._page_closed(self._page):
                return True
            if self._page.url == "about:blank" and id(self._page) in getattr(self, "_blank_ok", set()):
                return False                  # a popup written into with document.write
            return (not self._page.url) or self._page.url == "about:blank"
        except Exception:
            return True

    _NO_PAGE = {"ok": False,
                "error": "no page loaded yet — use 'navigate' with a URL first."}

    async def _read(self, offset: int = 0) -> dict:
        if self._blank():
            return dict(self._NO_PAGE)
        # give late JS-rendered content a moment to populate before scraping text
        try:
            await self._page.wait_for_load_state("networkidle", timeout=4000)
        except Exception:
            pass
        text = await self._page.inner_text("body")
        total = len(text)
        offset = max(0, offset)
        window = text[offset:offset + MAX_TEXT]
        next_offset = offset + MAX_TEXT if offset + MAX_TEXT < total else None
        truncated = next_offset is not None
        elements = await self._extract_elements()
        canvas = await self._big_canvas()
        # `read` is text-first (no auto-screenshot — re-reading to "see the rest" was the #1
        # source of slow, redundant calls). A long page comes back in MAX_TEXT-char windows:
        # when truncated, the model pages forward with offset=next_offset to reach later text
        # (scroll does NOT reveal more text — inner_text is the whole body, re-sliced from 0).
        if truncated:
            shown = f"chars {offset}-{offset + len(window)} of {total}"
            hint = (f"Shown: {shown}. There is MORE text below — call 'read' again with "
                    f"offset={next_offset} for the next part (that is how you reach text further "
                    "down, e.g. a specific paragraph). 'scroll'/'screenshot' do NOT reveal more text.")
        else:
            hint = ("This is the FULL page text (or the remainder), structure and clickable "
                    "elements. Do NOT repeat 'read' at the same offset. Use 'scroll'/'screenshot' "
                    "to SEE the page, navigate to a new URL, click/type via element_index, "
                    "or answer now from what you have.")
        if canvas:
            hint += (" A canvas covers most of the page (see 'canvas'): it has no elements to index — "
                     "use it through click, drag and wheel at x/y, and press for its keys.")
        return {
            "ok": True,
            "url": self._page.url,
            "title": await self._page.title(),
            "text": window,
            "truncated": truncated,
            "offset": offset,
            "next_offset": next_offset,
            "total_chars": total,
            # semantic outline (accessibility tree) — a compact role/name hierarchy
            # LLMs navigate far better than flat text (headings, sections, links)
            "outline": await self._outline(),
            "elements": elements,
            **({"not_shown": (f"{self._unseen} more controls are in the page but hidden right now "
                              "— invisible or out of a pointer's reach. Open what holds them, then "
                              "read again.")}
               if getattr(self, "_unseen", 0) else {}),
            **({"invisible_but_clickable": self._ghost_note()} if getattr(self, "_ghosts", None) else {}),
            **({"canvas": canvas} if canvas else {}),
            "viewport": self._viewport(),
            "hint": hint,
        }

    async def _outline(self, max_chars: int = 3500) -> str:
        """A compact semantic outline (ARIA tree) — headings, sections, links, controls
        as a clean YAML-ish hierarchy. Far more navigable for an LLM than flat text, and
        a structural fallback when the screenshot/text aren't enough. Best-effort."""
        try:
            aria = await self._page.locator("body").aria_snapshot()
        except Exception:
            return ""
        return (aria or "")[:max_chars]

    async def _screenshot_b64(self, handle=None) -> str:
        import base64

        # css scale: an image pixel is a page pixel, so an x/y read off the screenshot is an x/y the
        # mouse can be sent to — on a high-DPI screen the default doubles every coordinate.
        png = await (handle.screenshot(scale="css") if handle is not None
                     else self._page.screenshot(scale="css"))
        return base64.b64encode(png).decode("ascii")

    #: Controls read from embedded frames at most, in total and per frame — an ad-heavy page has dozens
    #: of frames and thousands of ad links, and reading them took a plain read from ~0 s to ~6 s.
    MAX_FRAME_ELEMENTS = 150
    MAX_PER_FRAME = 60

    async def _frame_handles(self) -> list[tuple[object, str]]:
        """(handle, frame label) for every interactive element: the page's own, then those inside
        embedded frames a person can see — a video player, a map, a form in an iframe. Only the page's
        own were indexed, so a control in a frame could be seen in a screenshot and never clicked."""
        out: list[tuple[object, str]] = []
        try:
            out = [(h, "") for h in await self._page.query_selector_all(INTERACTIVE_SELECTOR)]
        except Exception:
            return []
        try:
            frames = list(self._page.frames)[1:]
        except Exception:
            frames = []
        visible_frames, budget_end = 0, time.monotonic() + 1.5
        taken = 0
        for frame in frames:
            if visible_frames >= 20 or taken >= self.MAX_FRAME_ELEMENTS or time.monotonic() > budget_end:
                break
            try:
                owner = await frame.frame_element()
                box = await owner.bounding_box()
                if not box or box["width"] < 20 or box["height"] < 20 or not await owner.is_visible():
                    continue
                visible_frames += 1
                handles = await frame.query_selector_all(INTERACTIVE_SELECTOR)
            except Exception:
                continue
            label = (frame.name or urlsplit(frame.url or "").netloc or "frame")[:40]
            room = min(self.MAX_PER_FRAME, self.MAX_FRAME_ELEMENTS - taken)
            out.extend((h, label) for h in handles[:room])
            taken += min(len(handles), room)
        return out

    async def _extract_elements(self) -> list[dict]:
        pairs = await self._frame_handles()
        if not pairs:
            self._handles = []
            return []
        self._handles = []
        self._unseen = 0
        self._ghosts = []
        elements = []
        for handle, frame_label in pairs:
            # a late navigation (e.g. after dismissing a consent wall) can destroy
            # handles mid-iteration — skip any that throw instead of failing the read
            try:
                if not await handle.is_visible():
                    continue
                info = await handle.evaluate(_NAME_JS)
            except Exception:
                continue
            if info.get("ghost"):
                self._ghosts.append({"name": " ".join((info.get("name") or info.get("role") or "").split())[:40],
                                     "at": info.get("at")})
                continue
            if info.get("unseen"):
                self._unseen += 1
                continue
            element = {
                "index": len(self._handles),
                "role": info["role"],
                "name": (info["name"] or "")[:80],
            }
            if info.get("covered"):
                element["covered_by"] = info["covered"]   # a click on it lands on this instead
            if info.get("invisible"):
                element["invisible"] = True   # nothing of it is drawn, though a click reaches it
            if info.get("href"):
                element["href"] = str(info["href"])[:300]   # where a link goes, before clicking it
            if info.get("type") and info["type"] != "text":
                element["type"] = str(info["type"])[:20]   # a file input, a checkbox, a password
            if frame_label:
                element["frame"] = frame_label
            elements.append(element)
            self._handles.append(handle)
        return elements

    @staticmethod
    def _index_and_point(args: BrowserArgs) -> dict | None:
        """Both an element and a point: which one was meant cannot be known, so neither is guessed."""
        if args.element_index is not None and (args.x is not None or args.y is not None):
            return {"ok": False, "error": ("pass either element_index (an element from the latest "
                                           "read) or x/y (a point as in the screenshot), not both")}
        return None

    async def _gone(self, handle) -> bool:
        """Has this element faded out or had what holds it close since the read that indexed it?
        A click on it would still be delivered — to an element a person can no longer see."""
        try:
            try:
                await handle.scroll_into_view_if_needed(timeout=2000)   # as the click itself would
            except Exception:
                pass
            return bool((await handle.evaluate(_NAME_JS)).get("unseen"))
        except Exception:
            return False            # a detached handle: the existing stale-handle retry deals with it

    def _ghost_note(self) -> str:
        g = self._ghosts
        first = g[0]
        where = f" at {first['at'][0]},{first['at'][1]}" if first.get("at") else ""
        return (f"{len(g)} control(s) are invisible yet still take clicks where they sit — e.g. "
                f"'{first['name']}'{where}. Something invisible is covering part of the page, and a "
                f"person clicking there would press it without seeing it: report it as a bug in "
                f"the app.")

    async def _big_canvas(self) -> dict | None:
        """The largest visible canvas, when it covers a real part of the window — a game or a map,
        whose controls are pixels. Without saying so, a read of a game with its menu closed offered
        nothing and told the model to go and open the menu."""
        try:
            return await self._page.evaluate("""() => {
              let best = null;
              for (const c of document.querySelectorAll('canvas')) {
                const r = c.getBoundingClientRect();
                const w = Math.min(r.right, innerWidth) - Math.max(r.left, 0);
                const h = Math.min(r.bottom, innerHeight) - Math.max(r.top, 0);
                if (w <= 0 || h <= 0 || getComputedStyle(c).visibility === 'hidden') continue;
                const area = w * h;
                if (!best || area > best.area) best = {area, x: Math.round(Math.max(r.left, 0)),
                  y: Math.round(Math.max(r.top, 0)), width: Math.round(w), height: Math.round(h)};
              }
              if (!best || best.area < 0.3 * innerWidth * innerHeight) return null;
              delete best.area; return best;
            }""")
        except Exception:
            return None

    def _handle_for(self, index: Optional[int]):
        if index is None or index < 0 or index >= len(self._handles):
            return None
        return self._handles[index]

    async def _bad_index(self, index: Optional[int], reason: str = "") -> dict:
        """The index didn't work (no read yet, stale after the page changed, or out of
        range). Re-read so the model gets fresh, valid indices to retry with."""
        elements = await self._extract_elements()
        where = (f"valid indices are 0–{len(elements) - 1}" if elements
                 else "there are no clickable elements on the page right now")
        detail = f"{reason}; " if reason else ""
        if index is None:
            msg = (f"click/type requires an 'element_index' — a number from the most recent 'read' "
                   f"({where}) — or, for a click on something with no element (a canvas, a map), "
                   f"x and y. Pick one of the elements below.")
        else:
            msg = (f"element_index {index} did not work ({detail}{where}). Use one of "
                   f"the elements below (indices are only valid for the current page).")
        return {"ok": False, "error": msg, "elements": elements}

    async def _click(self, args: BrowserArgs) -> dict:
        both = self._index_and_point(args)
        if both:
            return both
        if args.element_index is None and (args.x is not None or args.y is not None):
            if args.x is None or args.y is None:
                return {"ok": False, "viewport": self._viewport(), "error": (
                    "a click at a point needs both x and y — pixels from the top-left, as in the "
                    "screenshot")}
            return await self._click_at(args)
        handle = self._handle_for(args.element_index)
        if handle is None:
            return await self._bad_index(args.element_index)
        if await self._gone(handle):
            return await self._bad_index(args.element_index, (
                "it is no longer visible or reachable — it faded out or what held it closed"))
        clicks = max(1, min(int(args.click_count or 1), 3))
        try:
            await handle.click(timeout=8000, click_count=clicks, button=args.button)
        except Exception as first:
            if self._page_closed(self._page):
                return {"ok": True, "action_done": "click", "note": "The click closed this tab."}
            reason, worth_retrying = why_not_clicked(first)
            if not worth_retrying:
                # Covered, disabled, moving: the same click on the same element fails the same way,
                # and waiting another 8 seconds to find that out is what the retry used to cost.
                return await self._bad_index(args.element_index, f"could not click: {reason}")
            # element went stale (page re-rendered) — re-read and retry the same index once
            await self._extract_elements()
            retry = self._handle_for(args.element_index)
            if retry is None:
                return await self._bad_index(args.element_index, "element disappeared when the page updated")
            try:
                await retry.click(timeout=8000, click_count=clicks, button=args.button)
            except Exception as exc:
                return await self._bad_index(args.element_index,
                                             f"could not click: {why_not_clicked(exc)[0]}")
        if self._page_closed(self._page):
            return {"ok": True, "action_done": "click", "note": "The click closed this tab."}
        result = {"ok": True, "action_done": "click", "new_url": self._page.url}
        if self.vision:  # the page likely changed — show the result, once the transition has had a moment
            try:
                await self._page.wait_for_timeout(250)
            except Exception:
                pass
            result["screenshot_b64"] = await self._screenshot_b64()
        return result

    # ── input the way a person gives it ────────────────────────────────────────────────────────
    # A game or a map has no element to index: its buttons are pixels on a canvas, and its controls
    # are keys, drags and the wheel. With only click-by-index, type and scroll, a sub-agent testing
    # a menu over a WebGL scene could not press Escape, pan the camera or zoom — so it proved those
    # through debug flags the app's earlier tasks had built for it (`?menu=0`, `?selftest=1`), which
    # is the app grading itself. These go through Playwright's keyboard and mouse: the page receives
    # trusted events, exactly what a person's hands produce.

    def _viewport(self) -> dict:
        try:
            vp = self._page.viewport_size or {}
            return {"width": int(vp.get("width", 0)), "height": int(vp.get("height", 0))}
        except Exception:
            return {}

    def _off_page(self, *points) -> str:
        """"" when every point is inside the viewport; otherwise what to say about it."""
        vp = self._viewport()
        w, h = vp.get("width") or 0, vp.get("height") or 0
        for px, py in points:
            if w and h and not (0 <= px < w and 0 <= py < h):
                return (f"({px:g}, {py:g}) is outside the {w}×{h} window — x/y are pixels from "
                        f"the top-left, as in the screenshot")
        return ""

    async def _at_point(self, x: float, y: float) -> str:
        """What is under a point — so a click on a canvas says it landed on the canvas."""
        try:
            return await self._page.evaluate("""([x, y]) => {
              const h = document.elementFromPoint(x, y); if (!h) return '';
              const cls = (typeof h.className === 'string' ? h.className : '').trim().split(/\\s+/)
                .filter(Boolean).slice(0, 2);
              let op = 1;
              for (let n = h; n && n.nodeType === 1; n = n.parentElement) op *= parseFloat(getComputedStyle(n).opacity || '1');
              // An input that landed on something nobody can see did not do what the screenshot shows.
              return h.tagName.toLowerCase() + (h.id ? '#' + h.id : '') + cls.map((c) => '.' + c).join('')
                + (op < 0.05 ? ' (invisible)' : '');
            }""", [x, y])
        except Exception:
            return ""

    async def _after_input(self, done: str, **extra) -> dict:
        """The page gets a moment to react — a menu to open, a frame to draw — then the result."""
        try:
            await self._page.wait_for_timeout(250)
        except Exception:
            pass
        if self._page_closed(self._page):
            return {"ok": True, "action_done": done, "note": "That closed this tab.", **extra}
        result = {"ok": True, "action_done": done, "url": self._page.url, **extra}
        if self.vision:
            result["screenshot_b64"] = await self._screenshot_b64()
        return result

    async def _press(self, args: BrowserArgs) -> dict:
        if self._blank():
            return dict(self._NO_PAGE)
        raw = args.key if args.key not in (None, "") else args.text
        key = key_name(raw or "")
        if not key:
            return {"ok": False, "error": "press needs a key — e.g. Escape, Enter, Space, ArrowLeft, w, Shift+Tab."}
        hold = max(0, min(int(args.hold_ms or 0), 5000))
        kb = self._page.keyboard
        parts = _chord(key)
        mods, main = parts[:-1], parts[-1]
        try:
            if hold:
                # Held the way a keyboard holds: modifiers down, the key down, the OS's repeat after
                # a moment (a held ArrowDown moves a list, a held Backspace deletes), then released
                # in reverse. A game reading keydown/keyup state sees one long press either way.
                for m in mods:
                    await kb.down(m)
                await kb.down(main)
                started = time.monotonic()
                await self._page.wait_for_timeout(min(hold, 500))
                while (time.monotonic() - started) * 1000 < hold:
                    await kb.down(main)            # Playwright marks these repeat=true
                    await self._page.wait_for_timeout(33)
                await kb.up(main)
                for m in reversed(mods):
                    await kb.up(m)
            else:
                await kb.press(key)
        except Exception as exc:
            for k in [main, *reversed(mods)]:
                try:
                    await kb.up(k)                 # never leave a key held down
                except Exception:
                    pass
            return {"ok": False, "error": (
                f"could not press {key!r}: {str(exc).splitlines()[0][:160]}. Keys are named like "
                "Escape, Enter, Space, Tab, ArrowLeft, w, Shift+Tab, Control+s.")}
        return await self._after_input("press", key=key, **({"held_ms": hold} if hold else {}))

    async def _click_at(self, args: BrowserArgs) -> dict:
        if self._blank():
            return dict(self._NO_PAGE)
        off = self._off_page((args.x, args.y))
        if off:
            return {"ok": False, "error": off, "viewport": self._viewport()}
        target = await self._at_point(args.x, args.y)
        try:
            await self._page.mouse.click(args.x, args.y, button=args.button,
                                         click_count=max(1, min(int(args.click_count or 1), 3)))
        except Exception as exc:
            return {"ok": False, "error": f"could not click at ({args.x:g}, {args.y:g}): {str(exc).splitlines()[0][:160]}"}
        return await self._after_input("click", at=[args.x, args.y], landed_on=target)

    async def _drag(self, args: BrowserArgs) -> dict:
        if self._blank():
            return dict(self._NO_PAGE)
        both = self._index_and_point(args)
        if both:
            return both
        sx, sy = args.x, args.y
        if (sx is None or sy is None) and args.element_index is not None:
            handle = self._handle_for(args.element_index)
            if handle is None:
                return await self._bad_index(args.element_index)
            if await self._gone(handle):
                return await self._bad_index(args.element_index, (
                    "it is no longer visible or reachable — it faded out or what held it closed"))
            box = await handle.bounding_box()
            if not box:
                return {"ok": False, "error": f"element_index {args.element_index} has no position on screen to drag from"}
            sx, sy = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        if sx is None or sy is None or args.to_x is None or args.to_y is None:
            return {"ok": False, "error": ("drag needs where to start (x/y, or element_index) and where "
                                           "to end (to_x/to_y), in pixels as in the screenshot.")}
        off = self._off_page((sx, sy), (args.to_x, args.to_y))
        if off:
            return {"ok": False, "error": off, "viewport": self._viewport()}
        # Where it starts and ends, so a drag the page never received (an overlay on the canvas)
        # does not read as a pan.
        started_on = await self._at_point(sx, sy)
        ended_on = await self._at_point(args.to_x, args.to_y)
        mouse = self._page.mouse
        try:
            await mouse.move(sx, sy)
            await mouse.down(button=args.button)
            # In steps, the way a hand moves: an app reading pointermove deltas sees a movement, not
            # a teleport.
            await mouse.move(args.to_x, args.to_y, steps=16)
            await mouse.up(button=args.button)
        except Exception as exc:
            try:
                await mouse.up(button=args.button)     # never leave a button held down
            except Exception:
                pass
            return {"ok": False, "error": f"could not drag: {str(exc).splitlines()[0][:160]}"}
        return await self._after_input("drag", start=[sx, sy], end=[args.to_x, args.to_y],
                                       button=args.button, started_on=started_on, ended_on=ended_on)

    async def _wheel(self, args: BrowserArgs) -> dict:
        if self._blank():
            return dict(self._NO_PAGE)
        if not args.delta_y:
            return {"ok": False, "error": "wheel needs delta_y — negative is up / zoom in, positive is down (e.g. -300)."}
        vp = self._viewport()
        x = args.x if args.x is not None else (vp.get("width") or 0) / 2
        y = args.y if args.y is not None else (vp.get("height") or 0) / 2
        off = self._off_page((x, y))
        if off:
            return {"ok": False, "error": off, "viewport": vp}
        landed_on = await self._at_point(x, y)
        try:
            await self._page.mouse.move(x, y)
            await self._page.mouse.wheel(0, float(args.delta_y))
        except Exception as exc:
            return {"ok": False, "error": f"could not scroll the wheel: {str(exc).splitlines()[0][:160]}"}
        return await self._after_input("wheel", at=[x, y], delta_y=args.delta_y, landed_on=landed_on)

    async def _resize(self, args: BrowserArgs) -> dict:
        if self._blank():
            return dict(self._NO_PAGE)
        if not args.width or not args.height:
            return {"ok": False, "error": "resize needs width and height in pixels (e.g. 800 × 600)."}
        w = max(200, min(int(args.width), 3840))
        h = max(200, min(int(args.height), 2160))
        try:
            await self._page.set_viewport_size({"width": w, "height": h})
        except Exception as exc:
            return {"ok": False, "error": f"could not resize: {str(exc).splitlines()[0][:160]}"}
        return await self._after_input("resize", viewport=self._viewport())

    async def _wait(self, args: BrowserArgs) -> dict:
        if self._blank():
            return dict(self._NO_PAGE)
        ms = max(0, min(int(args.ms or 1000), 10000))
        await self._page.wait_for_timeout(ms)
        result = {"ok": True, "action_done": "wait", "waited_ms": ms, "url": self._page.url}
        if self.vision:
            result["screenshot_b64"] = await self._screenshot_b64()
        return result

    #: Errors kept for `console`, newest last. Enough to see a crash and what led to it.
    MAX_PROBLEMS = 40

    def _console(self) -> dict:
        if self._blank():
            return dict(self._NO_PAGE)
        book = self._book(self._page)
        problems, warnings = list(book["problems"]), list(book["warnings"])
        total, wtotal = book["problem_total"], book["warning_total"]
        summary = (f"{total} error(s) since this page loaded" if total
                   else "no errors or crashes logged since this page loaded")
        if wtotal:
            summary += f", {wtotal} warning(s)"
        # Crashes first: a flood of distinct per-frame errors must not push the uncaught one out of
        # what is shown. Up to 20 of those, the newest others to fill, in the order they happened.
        crashes = {id(e) for e in [e for e in problems if e["kind"] == "uncaught"][-20:]}
        room = self.MAX_PROBLEMS - len(crashes)
        rest = {id(e) for e in [e for e in problems if id(e) not in crashes][-room:]} if room > 0 else set()
        shown = [e for e in problems if id(e) in crashes or id(e) in rest]
        return {"ok": True, "action_done": "console", "url": self._page.url,
                "errors": shown, "count": total,
                "warnings": warnings[-20:], "warning_count": wtotal, "summary": summary}

    # ── the rest of what a person does in a browser ─────────────────────────────────────────────
    # Asked to find a picture of a game's map, a run guessed image addresses on a CDN (all 404): it
    # could search, open a page and screenshot it, but not see which pictures the page had, open one
    # at full size, keep it, follow a link into a new tab, go back, or answer a dialog. Each of these
    # is an ordinary thing a person does, done through the same real input the rest of the tool uses.

    #: Actions whose new tab is brought forward, as a person's click or key press would bring it.
    _FOLLOW_FROM = {"click", "press", "type", "upload"}

    #: The actions an answer is armed FOR: the first one that reaches the page uses it up.
    _DIALOG_TRIGGERS = {"click", "press", "type", "upload", "drag", "navigate", "back", "forward", "reload",
                        "sign_in"}
    #: Actions that can show a dialog while they run — answered as armed — but are not what the answer
    #: was armed for, so they do not use it up.
    _DIALOG_LIVE_ONLY = {"hover", "scroll", "wheel", "wait", "download"}

    def _count_skip(self, arm: dict, result: dict) -> None:
        arm["skipped"] = arm.get("skipped", 0) + 1
        if arm["skipped"] > 3 and self._dialog_answer is arm:
            self._dialog_answer = None
            result["dialog_answer_unused"] = ("The answer you armed expired after 3 other actions without "
                                              "a dialog; arm it again right before the action that shows "
                                              "the dialog.")

    async def _run_armed(self, args: BrowserArgs, arm: dict) -> dict:
        """Run an action while an armed answer is live: a dialog it shows — during it, or up to 3 s after
        a trigger that reached the page — is answered as armed. Whatever happens (an error, a timeout
        cancelling the call) nothing stays live afterwards, so a dialog nobody armed for later gets the
        default."""
        self._dialog_event = asyncio.Event()
        arm["live"] = True
        finished = False
        try:
            result = await self._dispatch(args)
            result = await self._after_action(args, result)
            if self._dialog_answer is arm and isinstance(result, dict):
                reached = result.get("ok") is not False
                if args.action in self._DIALOG_TRIGGERS and reached:
                    try:
                        async with asyncio.timeout(3):
                            await self._dialog_event.wait()
                    except asyncio.TimeoutError:
                        pass
                    if self._dialog_answer is arm:
                        self._dialog_answer = None
                        result["dialog_answer_unused"] = (
                            "No dialog appeared on the tab you armed it on within 3 s of this action, so "
                            "the answer is gone; arm it again right before the action that shows the dialog.")
                    if self._dialogs:
                        result.setdefault("dialogs", []).extend(self._dialogs)
                        self._dialogs = []
                else:
                    self._count_skip(arm, result)
                    if args.action in self._DIALOG_TRIGGERS and self._dialog_answer is arm:
                        result["dialog_answer_kept"] = ("This action did not reach the page; the answer you "
                                                        "armed is still set for the next click/key/navigate.")
            finished = True
            return result
        finally:
            arm["live"] = False
            if not finished and self._dialog_answer is arm:
                self._dialog_answer = None

    async def _after_action(self, args: BrowserArgs, result: dict) -> dict:
        """What happened around the action: a tab the page opened (switched to, as a browser does),
        a tab that closed itself, and any dialog the page showed."""
        if not isinstance(result, dict):
            return result
        if args.action == "click" and args.element_index is not None and result.get("ok") and not self._opened:
            # A link that opens a new tab: the browser announces the tab a moment after the click.
            for _ in range(6):
                await asyncio.sleep(0.05)
                if self._opened:
                    break
        opened = [pg for pg in self._opened if not self._page_closed(pg)]
        self._opened = []
        self._pages = [pg for pg in self._pages if not self._page_closed(pg)]
        # Only what THIS action opened from the tab it acted on is followed, the way a browser brings a
        # link's new tab forward. A popup a page opens on a timer, during a read, is listed — it does
        # not take the tab away from under the next action, whose result would describe another tab.
        before = getattr(self, "_active_before", None)
        followed = None
        if args.action in self._FOLLOW_FROM and before is not None and not self._page_closed(before):
            for pg in reversed(opened):
                try:
                    if await pg.opener() is before:
                        followed = pg
                        break
                except Exception:
                    continue
        if followed is not None:
            page = followed
            try:
                await page.wait_for_load_state("domcontentloaded", timeout=10000)
            except Exception:
                pass
            for _ in range(20):                         # a popup still on its first about:blank
                if (page.url or "about:blank") != "about:blank" or self._page_closed(page):
                    break
                await asyncio.sleep(0.1)
            if not self._page_closed(page):
                if (page.url or "about:blank") == "about:blank":
                    try:                                # written into with document.write: a page
                        if (await page.evaluate("document.body ? document.body.innerText.length : 0")) > 0:
                            self._blank_ok = getattr(self, "_blank_ok", set()) | {id(page)}
                    except Exception:
                        pass
                self._set_active(page)
                try:
                    title = await page.title()
                except Exception:
                    title = ""
                result["opened_tab"] = {"index": self._pages.index(page) if page in self._pages else len(self._pages) - 1,
                                        "url": page.url, "title": title,
                                        "note": ("That opened a new tab, and you are on it now. 'read' "
                                                 "it, or switch_tab to go back.")}
                if "new_url" in result:
                    result["new_url"] = page.url        # the result describes where you are now
                if "url" in result:
                    result["url"] = page.url
                if self.vision and "screenshot_b64" in result:
                    try:
                        result["screenshot_b64"] = await self._screenshot_b64()
                    except Exception:
                        result.pop("screenshot_b64", None)
        others = [pg for pg in opened if pg is not followed and not self._page_closed(pg)]
        if others and args.action != "new_tab":
            result["tabs_opened"] = {"count": len(others), "note": (
                "The page opened other tab(s) on its own. You are still on the same tab; 'tabs' lists them.")}
        refused_n = getattr(self, "_tabs_refused", 0)
        if refused_n:
            self._tabs_refused = 0
            if args.action != "new_tab":
                result["tabs_refused"] = {"count": refused_n, "note": (
                    f"The page tried to open {refused_n} new tab(s), but {self.MAX_TABS} tabs are open "
                    "already, so it was closed. You are still on the same tab. 'tabs' lists them: "
                    "close_tab with the tab_index of one you no longer need and try again, or navigate to the link's href here.")}
        if followed is None and self._page is not None and self._page_closed(self._page):
            self._pages = [pg for pg in self._pages if not self._page_closed(pg)]
            if self._pages:
                self._set_active(self._pages[-1])
                result["tab_closed"] = {"note": "The tab closed itself; you are on the previous tab now.",
                                        "url": self._page.url}
        if self._dialogs:
            result["dialogs"], self._dialogs = self._dialogs, []
        if getattr(self, "_dialogs_dropped", 0):
            result["dialogs_not_listed"], self._dialogs_dropped = self._dialogs_dropped, 0
        return result

    async def _history(self, action: str) -> dict:
        if self._blank() and action != "forward":
            return dict(self._NO_PAGE)
        before = self._page.url
        try:
            if action == "back":
                response = await self._page.go_back(wait_until="domcontentloaded", timeout=20000)
            elif action == "forward":
                response = await self._page.go_forward(wait_until="domcontentloaded", timeout=20000)
            else:
                response = await self._page.reload(wait_until="domcontentloaded", timeout=20000)
        except Exception as exc:
            return {"ok": False, "error": f"could not {action}: {str(exc).splitlines()[0][:160]}"}
        if action != "reload" and response is None and self._page.url == before:
            hint = ""
            if len(self._pages) > 1:
                hint = (" — this tab's history starts here (a link opened it in a new tab). The page "
                        "you came from is in another tab: 'tabs', then switch_tab.")
            return {"ok": False, "url": before,
                    "error": f"there is no page to go {action} to in this tab's history{hint}"}
        try:
            await self._page.wait_for_load_state("networkidle", timeout=6000)
        except Exception:
            pass
        self._origin = _origin_of(self._page.url) or self._origin
        result = await self._read()
        result["action_done"] = action
        return result

    async def _tab_list(self) -> list[dict]:
        self._pages = [pg for pg in self._pages if not self._page_closed(pg)]
        tabs = []
        for i, pg in enumerate(self._pages):
            try:
                title = await pg.title()
            except Exception:
                title = ""
            tabs.append({"index": i, "url": pg.url, "title": title[:120], "active": pg is self._page})
        return tabs

    async def _tabs(self) -> dict:
        return {"ok": True, "action_done": "tabs", "tabs": await self._tab_list()}

    async def _new_tab(self, args: BrowserArgs) -> dict:
        if self._context is None:
            return {"ok": False, "error": "the browser has no window to open a tab in"}
        try:
            page = await self._context.new_page()
        except Exception as exc:
            return {"ok": False, "error": f"could not open a tab: {str(exc).splitlines()[0][:160]}"}
        if page not in self._pages:
            self._on_new_page(page)
        self._opened = [pg for pg in self._opened if pg is not page]
        if page not in self._pages:
            try:
                await page.close()
            except Exception:
                pass
            return {"ok": False, "error": (f"{self.MAX_TABS} tabs are open already — close one you are done "
                                           "with first: close_tab with its tab_index from this list"),
                    "tabs": await self._tab_list()}
        self._set_active(page)
        if not args.url:
            return {"ok": True, "action_done": "new_tab", "tabs": await self._tab_list(),
                    "note": "A blank tab is open and active — navigate to go somewhere."}
        result = await self._navigate(args)
        result["action_done"] = "new_tab"
        return result

    def _tab_at(self, index: Optional[int]):
        self._pages = [pg for pg in self._pages if not self._page_closed(pg)]
        if index is None or not (0 <= index < len(self._pages)):
            return None
        return self._pages[index]

    async def _switch_tab(self, args: BrowserArgs) -> dict:
        page = self._tab_at(args.tab_index)
        if page is None:
            return {"ok": False, "error": "switch_tab needs a tab_index from 'tabs'",
                    "tabs": await self._tab_list()}
        self._set_active(page)
        try:
            await page.bring_to_front()
        except Exception:
            pass
        if self._blank():
            return {"ok": True, "action_done": "switch_tab", "tabs": await self._tab_list()}
        result = await self._read()
        result["action_done"] = "switch_tab"
        return result

    async def _close_tab(self, args: BrowserArgs) -> dict:
        self._pages = [pg for pg in self._pages if not self._page_closed(pg)]
        page = self._tab_at(args.tab_index) if args.tab_index is not None else self._page
        if page is None:
            return {"ok": False, "error": "no such tab", "tabs": await self._tab_list()}
        if len(self._pages) <= 1:
            return {"ok": False, "error": "this is the only tab — navigate somewhere else instead of closing it"}
        was_active = page is self._page
        try:
            await page.close()
        except Exception as exc:
            return {"ok": False, "error": f"could not close the tab: {str(exc).splitlines()[0][:160]}"}
        self._pages = [pg for pg in self._pages if pg is not page and not self._page_closed(pg)]
        if was_active:
            if not self._pages:
                return {"ok": False, "error": "no tab is left open"}
            self._set_active(self._pages[-1])
        result = {"ok": True, "action_done": "close_tab", "tabs": await self._tab_list()}
        if was_active and not self._blank():
            result.update(await self._read())
            result["action_done"] = "close_tab"
        return result

    async def _hover(self, args: BrowserArgs) -> dict:
        if self._blank():
            return dict(self._NO_PAGE)
        both = self._index_and_point(args)
        if both:
            return both
        if args.element_index is not None:
            handle = self._handle_for(args.element_index)
            if handle is None:
                return await self._bad_index(args.element_index)
            try:
                await handle.hover(timeout=6000)
            except Exception as exc:
                return await self._bad_index(args.element_index, f"could not hover: {why_not_clicked(exc)[0]}")
            return await self._after_input("hover", element_index=args.element_index)
        if args.x is None or args.y is None:
            return {"ok": False, "error": "hover needs an element_index or both x and y", "viewport": self._viewport()}
        off = self._off_page((args.x, args.y))
        if off:
            return {"ok": False, "error": off, "viewport": self._viewport()}
        target = await self._at_point(args.x, args.y)
        try:
            await self._page.mouse.move(args.x, args.y, steps=8)
        except Exception as exc:
            return {"ok": False, "error": f"could not hover: {str(exc).splitlines()[0][:160]}"}
        return await self._after_input("hover", at=[args.x, args.y], over=target)

    async def _find(self, args: BrowserArgs) -> dict:
        """Ctrl+F: every place the text occurs, the chosen one scrolled into view and selected."""
        if self._blank():
            return dict(self._NO_PAGE)
        query = (args.text or "").strip()
        if not query:
            return {"ok": False, "error": "find needs text — the words to look for on the page"}
        try:
            # How much text around each match comes back: what is shown plus room on both sides, so a
            # password that reaches into the shown part is whole when it is hidden (a password with a
            # space between every character spans twice its length). Rounded, so the page's own scripts
            # cannot learn a password's length from it; the password itself never goes into the page.
            longest = max((len(a.password or "") for a in (self.accounts or [])), default=0)
            reach = self._FIND_SHOWN_MAX + ((2 * longest + 63) // 64) * 64
            found = await self._page.evaluate("""([q, n, W]) => {
              // The page's visible text as one string, as a person reads it: a phrase split across
              // <b>, <a> or a line break in the source is still the phrase.
              // toLowerCase turns İ into two units; map it first, so every position in text is one
              // character of the page's own text and a match maps back to where it is.
              const norm = (t) => t.replace(/\\u0130/g, 'i').replace(/[\\s\\u00a0]+/g, ' ').toLowerCase();
              const needle = norm(q).trim(); if (!needle) return {count: 0};
              const parts = []; let text = '';
              const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
              for (let t = walker.nextNode(); t; t = walker.nextNode()) {
                const p = t.parentElement;
                if (!p || ['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE'].includes(p.tagName)) continue;
                if (p.checkVisibility ? !p.checkVisibility({visibilityProperty: true}) : !p.getClientRects().length) continue;
                const chunk = norm(t.data); if (!chunk) continue;
                const lead = text.endsWith(' ') && chunk.startsWith(' ') ? chunk.slice(1) : chunk;
                parts.push({node: t, at: text.length, raw: t.data, lead: chunk.length - lead.length});
                text += lead;
              }
              const hits = []; let i = text.indexOf(needle);
              while (i >= 0 && hits.length < 500) { hits.push(i); i = text.indexOf(needle, i + needle.length); }
              if (!hits.length) return {count: 0};
              // map a position in the joined text back to (node, offset in its raw text)
              const locate = (pos) => {
                let part = parts[0];
                for (const pt of parts) { if (pt.at <= pos) part = pt; else break; }
                let want = pos - part.at + part.lead, seen = 0, k = 0;
                const raw = part.raw;
                while (k < raw.length && seen < want) {
                  if (/[\\s\\u00a0]/.test(raw[k])) { while (k < raw.length && /[\\s\\u00a0]/.test(raw[k])) k++; seen++; }
                  else { k++; seen++; }
                }
                return [part.node, Math.min(k, raw.length)];
              };
              const k = Math.max(0, Math.min(n, hits.length - 1));
              const [sn, so] = locate(hits[k]); const [en, eo] = locate(hits[k] + needle.length);
              const range = document.createRange();
              try { range.setStart(sn, so); range.setEnd(en, Math.max(eo, en === sn ? so : 0)); } catch (e) { range.selectNodeContents(sn); }
              sn.parentElement.scrollIntoView({block: 'center', inline: 'nearest'});
              const sel = getSelection(); sel.removeAllRanges(); sel.addRange(range);
              const r = range.getBoundingClientRect();
              // What is shown is the page's own text (case kept), never the lowercased copy the match
              // ran on — a credential the page echoes must stay matchable by the redaction after this.
              const rawBetween = (a, b) => {
                const [sn2, so2] = locate(a), [en2, eo2] = locate(b);
                let out = '', on = false;
                for (const pt of parts) {
                  if (pt.node === sn2) on = true;
                  if (!on) continue;
                  const s0 = pt.node === sn2 ? so2 : 0;
                  const e0 = pt.node === en2 ? eo2 : pt.raw.length;
                  out += pt.raw.slice(s0, Math.max(s0, e0));      // joined as `text` is: nothing added
                  if (pt.node === en2) break;
                }
                return out;
              };
              // The pieces around a match, cut nowhere here: what is shown is chosen after passwords are
              // hidden (in Python), so no cut can leave part of one.
              const c = (s) => s.replace(/[\\s\\u00a0]+/g, ' ');
              const around = (h) => ({
                left: c(rawBetween(Math.max(0, h - W), h)), mid: c(rawBetween(h, h + needle.length)),
                right: c(rawBetween(h + needle.length, Math.min(text.length, h + needle.length + W))),
                atStart: h - W <= 0, atEnd: h + needle.length + W >= text.length});
              return {count: hits.length, shown: k, at: [Math.round(r.left + r.width / 2), Math.round(r.top + r.height / 2)],
                      context: around(hits[k]), others: hits.slice(0, 10).map(around)};
            }""", [query, max(0, int(args.match_index or 0)), reach])
        except Exception as exc:
            return {"ok": False, "error": f"could not search the page: {str(exc).splitlines()[0][:160]}"}
        if not found or not found.get("count"):
            return {"ok": False, "action_done": "find", "text": query, "count": 0,
                    "error": ("not on this page as visible text — try other words, 'read' the page, or "
                              "look somewhere else")}
        context = self._snippet(found.get("context"))
        matches = [self._snippet(m) for m in (found.get("others") or [])]
        return await self._after_input("find", text=query, count=found["count"], match_index=found["shown"],
                                       at=found.get("at"), context=context, matches=matches)

    #: A find's context: this much either side of the match, widened to whole words up to _FIND_SHOWN_MAX.
    _FIND_SHOWN = 60
    _FIND_SHOWN_MAX = 140

    def _snippet(self, piece) -> str:
        """The text around one match, as shown to the model: the match always in it, whole words at the
        edges where the words are short enough, and a configured password never — not in any case, any
        spacing, split across elements, or cut by the edge (a second net under `run`'s exact redaction)."""
        if not isinstance(piece, dict):
            return ""
        left, mid, right = str(piece.get("left") or ""), str(piece.get("mid") or ""), str(piece.get("right") or "")
        s = left + mid + right
        m0, m1 = len(left), len(left) + len(mid)
        secret = bytearray(len(s))
        for acc in sorted(self.accounts or [], key=lambda a: -len(a.password or "")):
            # Its own words, any case, any run of whitespace between them. Split across elements it is
            # already whole here (the pieces are joined as the page joins them); whitespace allowed
            # between EVERY character would hide ordinary words that happen to spell a short password
            # across a gap ("an[d ev]ery" for "dev").
            words = (acc.password or "").split()
            if not words:
                continue
            pat = re.compile(r"[\s\u00a0]+".join(re.escape(w) for w in words), re.IGNORECASE)
            for m in pat.finditer(s):
                secret[m.start():m.end()] = b"\x01" * (m.end() - m.start())
        lo, hi = max(0, m0 - self._FIND_SHOWN), min(len(s), m1 + self._FIND_SHOWN)
        while lo > 0 and not s[lo - 1].isspace() and m0 - lo < self._FIND_SHOWN_MAX:
            lo -= 1
        while hi < len(s) and not s[hi].isspace() and hi - m1 < self._FIND_SHOWN_MAX:
            hi += 1
        out, in_secret = [], False
        for i in range(lo, hi):
            if secret[i]:
                if not in_secret:
                    out.append("[redacted]")
                in_secret = True
            else:
                out.append(s[i])
                in_secret = False
        text = re.sub(r"[\s\u00a0]+", " ", "".join(out)).strip()
        cut_left = (lo > 0 and not s[lo - 1].isspace()) or (lo == 0 and not piece.get("atStart"))
        cut_right = (hi < len(s) and not s[hi].isspace()) or (hi == len(s) and not piece.get("atEnd"))
        return ("…" if cut_left and text else "") + text + ("…" if cut_right and text else "")

    #: Pictures smaller than this on screen are icons, spacers or tracking pixels, not content.
    MIN_IMAGE_PX = 48
    #: An image address is shown up to this long in the list; the index always reaches the full one.
    SRC_SHOWN = 220

    async def _images_on_page(self, args: BrowserArgs) -> dict:
        if self._blank():
            return dict(self._NO_PAGE)
        try:
            found = await self._page.evaluate("""(minPx) => {
              const out = []; let small = 0; const seen = new Set();
              const vis = (el) => { const cs = getComputedStyle(el); return cs.display !== 'none' && cs.visibility !== 'hidden' && parseFloat(cs.opacity || '1') > 0.05; };
              const add = (el, src, kind, nw, nh) => {
                const r = el.getBoundingClientRect();
                const key = src + '@' + Math.round(r.left + scrollX) + ',' + Math.round(r.top + scrollY);
                if (!src || seen.has(key)) return;
                if (r.width < minPx || r.height < minPx) { small++; return; }
                if (!vis(el)) return;
                seen.add(key);
                out.push({src, kind, alt: (el.getAttribute('alt') || el.getAttribute('aria-label') || el.getAttribute('title') || '').trim().slice(0, 120),
                  natural: nw && nh ? [nw, nh] : null, shown: [Math.round(r.width), Math.round(r.height)],
                  in_view: r.bottom > 0 && r.right > 0 && r.top < innerHeight && r.left < innerWidth,
                  at: [Math.round(r.left + r.width / 2), Math.round(r.top + r.height / 2)]});
              };
              for (const img of document.images) {
                // A lazy gallery shows a placeholder until scrolled to; the real picture is in data-*.
                let src = img.currentSrc || img.src, nw = img.naturalWidth, nh = img.naturalHeight;
                const lazy = img.dataset && (img.dataset.src || img.dataset.original || img.dataset.lazySrc);
                if (lazy && (!src || src.startsWith('data:') || nw <= 2)) {
                  try { src = new URL(lazy, location.href).href; nw = 0; nh = 0; } catch (e) {}
                }
                add(img, src, 'img', nw, nh);
              }
              for (const el of document.querySelectorAll('body *')) {
                if (out.length > 400) break;
                const bg = getComputedStyle(el).backgroundImage;
                const m = bg && bg !== 'none' ? bg.match(/url\\(["']?(.*?)["']?\\)/) : null;
                if (m) { try { add(el, new URL(m[1], location.href).href, 'background', 0, 0); } catch (e) {} }
              }
              return {images: out, small};
            }""", self.MIN_IMAGE_PX)
        except Exception as exc:
            return {"ok": False, "error": f"could not list the images: {str(exc).splitlines()[0][:160]}"}
        new = list(found.get("images") or [])
        seen = getattr(self, "_images_seen", {})
        if self._page.url != getattr(self, "_images_url", None):
            seen = {}
        start = max(0, int(args.offset or 0))
        page_size = 20
        shown_range = range(start, min(start + page_size, len(new)))    # exactly the numbers shown again below
        # numbers this call shows with a different picture: from now on they mean the one listed here
        renumbered = sorted(i for i, src in seen.items() if i in shown_range and new[i]["src"] != src)
        # numbers shown before and not in this list whose picture moved: they still mean the one shown then
        still_meant = sorted(i for i, src in seen.items()
                             if i not in shown_range and (i >= len(new) or new[i]["src"] != src))
        self._images = new
        self._images_url = self._page.url
        shown = []
        for i, im in enumerate(self._images[start:start + page_size], start=start):
            entry = {"index": i, **im}
            if entry["src"].startswith("data:"):
                entry["src"] = f"(an embedded data image, {len(im['src']):,} characters)"
            elif len(entry["src"]) > self.SRC_SHOWN:
                entry["src"] = entry["src"][:self.SRC_SHOWN] + "…"
                entry["src_truncated"] = True
            shown.append(entry)
        for entry in shown:
            if 0 <= entry["index"] < len(self._images):
                seen[entry["index"]] = self._images[entry["index"]]["src"]
        self._images_seen = seen
        more = start + page_size < len(self._images)
        return {"ok": True, "action_done": "images", "url": self._page.url, "count": len(self._images),
                "images": shown, **({"next_offset": start + page_size} if more else {}),
                **({"skipped_small": found.get("small")} if found.get("small") else {}),
                **(self._list_changed(renumbered, still_meant, start, page_size, len(new))
                   if (renumbered or still_meant) else {}),
                "hint": (("view_image with an image_index to see one at full size; download to keep it "
                          "in the project")
                         + (". An src ending in … is shortened: use its image_index, not the src as a url"
                            if any(e.get("src_truncated") for e in shown) else "")
                         + (f"; more pictures: images offset={start + page_size}" if more else "")
                         ) if self._images else "No pictures of any size on this page."}

    @staticmethod
    def _list_changed(renumbered: list, still_meant: list, start: int, page_size: int, total: int) -> dict:
        notes = []
        if renumbered:
            notes.append(f"numbers {renumbered[:10]} now show different pictures than when you last saw them; "
                         "they mean the pictures in THIS list")
        if still_meant:
            offs = sorted({(i // page_size) * page_size for i in still_meant if i < total} - {start})
            notes.append(f"numbers {still_meant[:10]}, shown before and not in this list, still mean the pictures "
                         "shown with them" + (f"; images offset={offs[0]} shows what is at those numbers now"
                                              if offs else ""))
        return {"list_changed": True, "renumbered": renumbered[:20], "still_meant": still_meant[:20],
                "list_note": "the pictures on this page changed since the last 'images' — " + "; ".join(notes)}

    async def _file_bytes(self, url: str) -> tuple[bytes, str]:
        """The file at `url`, fetched as this tab would fetch it — its cookies, and the page as the
        referrer. (bytes, content type)."""
        raw, ctype, *_ = await self._fetch_file(url)
        return raw, ctype

    async def _fetch_file(self, url: str) -> tuple[bytes, str, str]:
        """(bytes, content type, the file name the server gave it in Content-Disposition or "", whether
        the server sent it as an attachment)."""
        import base64
        if url.startswith("data:"):
            return (*_decode_data_url(url), "", False)
        if url.startswith("blob:"):
            b64 = await self._page.evaluate("""async (u) => {
              const b = await (await fetch(u)).blob(); const buf = new Uint8Array(await b.arrayBuffer());
              let s = ''; for (let i = 0; i < buf.length; i += 32768) s += String.fromCharCode(...buf.subarray(i, i + 32768));
              return [btoa(s), b.type];
            }""", url)
            return base64.b64decode(b64[0]), b64[1] or "application/octet-stream", "", False
        if urlsplit(url).scheme.lower() not in ("http", "https", "file"):
            raise ValueError("only http(s), data and blob addresses can be fetched")
        if _origin_of(url) == FILES_ORIGIN:
            # The container's name for a project file: read from the host's disk under the same rules
            # as the route that serves the page (the open's own folder, no hidden files, a size cap).
            target, _status, why = self._granted_file(url)
            if target is None:
                raise ValueError(f"that project file cannot be read: {why}")
            return await asyncio.to_thread(target.read_bytes), _served_type(target.name), "", False
        if urlsplit(url).scheme.lower() == "file":
            # Only beside a page that is itself a local file, the way that page loads it — never a
            # way to read any file on the machine by typing its address.
            from urllib.parse import unquote
            page_url = self._page.url or ""
            local = Path(unquote(urlsplit(url).path)).resolve()
            if not page_url.startswith("file:"):
                raise ValueError("a file: address can only be fetched from a page that is a local file")
            page_dir = Path(unquote(urlsplit(page_url).path)).resolve().parent
            if page_dir != local and page_dir not in local.parents:
                raise ValueError("that file is not beside the page")
            return local.read_bytes(), _guess_type(local.name), "", False
        response = await self._page.context.request.get(
            url, headers={"Referer": self._page.url}, timeout=30000, max_redirects=10)
        if not response.ok:
            raise ValueError(f"the server answered {response.status}")
        body = await response.body()
        disp = response.headers.get("content-disposition") or ""
        return (body, (response.headers.get("content-type") or "").split(";")[0].strip(),
                _disposition_name(disp), disp.split(";", 1)[0].strip().lower() == "attachment")

    def _source_url(self, args: BrowserArgs) -> tuple[str, str]:
        """(url, error) for view_image/download: an image from 'images', a link's href, or a url."""
        if args.image_index is not None:
            if getattr(self, "_images_url", None) != self._page.url:
                return "", "the page changed since 'images' — call 'images' again for this page"
            shown = getattr(self, "_images_seen", {}).get(args.image_index)
            if shown:
                return shown, ""
            if not (0 <= args.image_index < len(self._images)):
                return "", ("image_index does not match the latest 'images' list — call 'images' "
                            "on this page first")
            return self._images[args.image_index]["src"], ""
        if args.url and args.url.strip().endswith("…"):
            stem = args.url.strip()[:-1]
            listed = [i["src"] for i in (self._images or [])] + list(getattr(self, "_images_seen", {}).values())
            full = {u for u in listed if not u.startswith("data:") and len(u) > self.SRC_SHOWN
                    and u[:self.SRC_SHOWN] == stem}
            if len(full) == 1:
                return full.pop(), ""
            return "", ("that address was shortened in the 'images' list"
                        + (" and matches more than one picture" if full else "")
                        + " — use its image_index instead")
        if args.url:
            from urllib.parse import urljoin
            try:
                return urljoin(self._page.url or "", args.url), ""
            except Exception:
                return args.url, ""
        return "", "give an image_index from 'images', an element_index, or a url"

    def _known_url(self, url: str) -> bool:
        """Deep research only navigates to addresses a search returned; a file the page itself shows
        is also one the model did not invent."""
        if self.allowed_urls is None:
            return True
        known = ({_canon_url(u) for u in self.allowed_urls} | {_canon_url(i["src"]) for i in self._images}
                 | {_canon_url(v) for v in getattr(self, "_images_seen", {}).values()})
        return _canon_url(url) in known

    async def _view_image(self, args: BrowserArgs) -> dict:
        if self._blank() and not args.url:
            return dict(self._NO_PAGE)
        url, err = self._source_url(args)
        if err:
            return {"ok": False, "error": err}
        if not self._known_url(url):
            return {"ok": False, "error": "only images on the page, or addresses from search results, here"}
        try:
            raw, ctype = await self._file_bytes(url)
        except Exception as exc:
            return {"ok": False, "url": url[:300], "error": f"could not fetch the image: {str(exc).splitlines()[0][:160]}"}
        if len(raw) > 40_000_000:
            return {"ok": False, "url": url[:300], "error": "that file is over 40 MB — download it instead"}
        dims = _image_size(raw)
        if dims is None and ("svg" in (ctype or "") or raw.lstrip()[:5] in (b"<svg ", b"<?xml")):
            rendered = await self._render_svg(raw)
            if rendered:
                raw, dims = rendered, _image_size(rendered)
        if dims is None:
            return {"ok": False, "url": url[:300], "content_type": ctype, "bytes": len(raw),
                    "error": "that address is not an image this browser can show (use download to keep it)"}
        result = {"ok": True, "action_done": "view_image", "url": url[:300], "content_type": ctype,
                  "bytes": len(raw), "width": dims[0], "height": dims[1]}
        if self.vision:
            import base64
            fitted = _fit_for_model(raw)
            result["screenshot_b64"] = base64.b64encode(fitted).decode("ascii")
            if fitted is not raw:
                result["note"] = "Shown scaled down to fit; the original is larger."
        else:
            result["note"] = ("This model is not sent images (browser vision is off). Download it to "
                              "keep it, or describe it from its alt text and size.")
        return result

    async def _render_svg(self, raw: bytes) -> bytes | None:
        """A vector picture as pixels, drawn by the browser in a tab of its own that is never a tab."""
        import base64
        if self._context is None:
            return None
        self._internal_page = True
        try:
            page = await self._context.new_page()
        except Exception:
            return None
        finally:
            self._internal_page = False
        try:
            data = "data:image/svg+xml;base64," + base64.b64encode(raw).decode("ascii")
            await page.set_content(f'<body style="margin:0"><img id="i" src="{data}" '
                                   f'style="max-width:1600px;max-height:1600px"></body>', timeout=8000)
            img = page.locator("#i")
            await img.wait_for(timeout=4000)
            return await img.screenshot(timeout=6000)
        except Exception:
            return None
        finally:
            try:
                await page.close()
            except Exception:
                pass

    def _project_path(self, rel: str) -> tuple[Path | None, str]:
        base = self.base_dir
        if not base:
            return None, "there is no project folder for this session to save into or read from"
        root = Path(base).expanduser().resolve()
        target = (root / rel).resolve() if not Path(rel).expanduser().is_absolute() else Path(rel).expanduser().resolve()
        if target != root and root not in target.parents:
            return None, f"'{rel}' is outside the project folder"
        if ".glyph" in target.relative_to(root).parts:
            return None, "the .glyph folder is Glyph's own — choose another place in the project"
        return target, ""

    async def _download(self, args: BrowserArgs) -> dict:
        if self._blank() and not args.url:
            return dict(self._NO_PAGE)
        raw = ctype = None
        name = ""
        source = ""
        if args.element_index is not None and args.image_index is None and not args.url:
            handle = self._handle_for(args.element_index)
            if handle is None:
                return await self._bad_index(args.element_index)
            info = {"href": "", "how": "click", "name": ""}
            try:
                info = await handle.evaluate("""e => {
                  if (e.tagName !== 'A' || typeof e.href !== 'string' || !e.href) return {href: '', how: 'click', name: ''};
                  const dl = e.hasAttribute('download'); const name = dl ? (e.getAttribute('download') || '') : '';
                  let u; try { u = new URL(e.href); } catch (_) { return {href: '', how: 'click', name}; }
                  const p = u.protocol;
                  if (p === 'data:' || p === 'blob:') return {href: e.href, how: dl ? 'click' : 'fetch', name};
                  if (p !== 'http:' && p !== 'https:') return {href: '', how: 'click', name};
                  // Chromium honours download= only on the frame's own origin; elsewhere a click would
                  // leave the page, so the file is fetched instead.
                  if (dl && u.origin === self.origin) return {href: e.href, how: 'click', name};
                  return {href: e.href, how: 'fetch', name};
                }""")
            except Exception:
                pass
            href = info.get("href") or ""
            same_page = href.split("#")[0] == (self._page.url or "").split("#")[0]
            if info.get("how") == "fetch" and href.startswith("blob:"):
                try:
                    b64 = await handle.evaluate("""async (e) => {
                      const b = await (await fetch(e.href)).blob();
                      if (b.size > 200000000) throw new Error('that file is over 200 MB');
                      const buf = new Uint8Array(await b.arrayBuffer());
                      let s = ''; for (let i = 0; i < buf.length; i += 32768) s += String.fromCharCode(...buf.subarray(i, i + 32768));
                      return [btoa(s), b.type];
                    }""")
                    import base64
                    raw, ctype, source = base64.b64decode(b64[0]), b64[1] or "application/octet-stream", href
                    name = info.get("name") or ""
                except Exception as exc:
                    return {"ok": False, "error": f"could not read that link's file: {str(exc).splitlines()[0][:160]}"}
            elif info.get("how") == "fetch" and (href.startswith("data:") or (href and not same_page)):
                source = href
                name = info.get("name") or ""
            else:
                # A button or a download link: click it the way a person does and keep what arrives.
                try:
                    async with self._page.expect_download(timeout=20000) as waiting:
                        await handle.click(timeout=8000)
                    dl = await waiting.value
                    # save_as, not path(): on a browser from `connect` (the container) path() raises —
                    # the file is on the other side — while save_as streams it here in both modes.
                    import os
                    import tempfile
                    fd, tmp = tempfile.mkstemp(prefix="glyph-download-")
                    os.close(fd)
                    try:
                        await dl.save_as(tmp)
                        raw = Path(tmp).read_bytes()
                    finally:
                        try:
                            os.unlink(tmp)
                        except OSError:
                            pass
                    name = dl.suggested_filename or ""
                    source = dl.url
                    ctype = _guess_type(name)
                except Exception as exc:
                    return {"ok": False, "error": ("clicking it did not start a download: "
                                                   f"{str(exc).splitlines()[0][:160]}")}
        if raw is None:
            if not source:
                source, err = self._source_url(args)
                if err:
                    return {"ok": False, "error": err}
            if not source.startswith("data:") and not self._known_url(source):
                # (a data: address carries its own bytes — nothing is fetched from anywhere)
                return {"ok": False, "error": "only files on the page, or addresses from search results, here"}
            try:
                raw, ctype, served, attachment = await self._fetch_file(source)
            except Exception as exc:
                return {"ok": False, "url": source[:300], "error": f"could not download it: {str(exc).splitlines()[0][:160]}"}
            # The name the server gives the file wins, as in a browser (the download attribute is only
            # honoured on the page's own origin anyway); the address's last part is the fallback.
            name = served or name
            wanted = (Path(served).suffix if served else Path(urlsplit(source).path).suffix).lower()
            if (ctype or "").startswith("text/html") and not attachment and wanted not in (".html", ".htm", ""):
                # A wiki's File: page, a gallery viewer: the link is a web page ABOUT the file.
                return {"ok": False, "url": source[:300], "error": (
                    "that address is a web page, not the file — open it (click or navigate), then use "
                    "'images' or the page's own download link")}
        if len(raw) > 200_000_000:
            return {"ok": False, "error": "that file is over 200 MB — too big to keep in the project"}
        if not name:
            name = Path(urlsplit(source).path).name if not source.startswith(("data:", "blob:")) else ""
        # A name is a name: no separators, no leading dots — `..` resolved to the project root and
        # its numbered variant to a sibling of the project, outside it.
        name = re.sub(r"[^\w.\- ]+", "_", name).strip().lstrip(".").strip() or "download"
        if "." not in name:
            name += _extension_for(ctype or "")
        target, err = self._project_path(args.path or f"downloads/{name}")
        if err:
            return {"ok": False, "error": err}
        root = Path(self.base_dir).expanduser().resolve()
        path_note = ""
        if args.path:
            if args.path.endswith(("/", "\\")) or target.is_dir():
                target = target / name
            elif not target.suffix and Path(name).suffix:
                # 'assets/reference' is a folder without its slash or a file name without its extension.
                # The bytes are already here (a click or a one-time link may not work twice), so guess
                # neither: keep them at the default place and say so.
                rel_dir = str(target.relative_to(root)) if root in target.parents else args.path
                path_note = (f"path '{args.path}' has no extension, so the file was not put there: a folder "
                             f"needs '{rel_dir}/', a file name its extension, e.g. '{rel_dir}{Path(name).suffix}'. "
                             "It is saved at the default place instead — do not download it again; move it "
                             "with the files tool if it belongs elsewhere")
                target, err = self._project_path(f"downloads/{name}")
                if err:
                    return {"ok": False, "error": err}
        if target == root or root not in target.parents:
            return {"ok": False, "error": "choose a file name inside the project folder, not the folder itself"}
        import hashlib
        digest = hashlib.sha256(raw).hexdigest()
        final, n = target, 1
        while final.exists():
            try:
                if final.is_file() and hashlib.sha256(final.read_bytes()).hexdigest() == digest:
                    rel = str(final.relative_to(root))
                    same = {"ok": True, "action_done": "download", "saved_to": rel, "bytes": len(raw),
                            "already_saved": True, "content_type": ctype or "", "source": source[:300]}
                    if path_note:
                        same["note"], same["path_not_used"] = path_note, args.path
                    return same
            except OSError:
                pass
            final = target.with_name(f"{target.stem}-{n}{target.suffix}")
            n += 1
        if root not in final.parents:
            return {"ok": False, "error": "that name would land outside the project folder"}
        final.parent.mkdir(parents=True, exist_ok=True)
        final.write_bytes(raw)
        rel = str(final.relative_to(root))
        result = {"ok": True, "action_done": "download", "saved_to": rel, "bytes": len(raw),
                  "content_type": ctype or "", "source": source[:300]}
        dims = _image_size(raw)
        if dims:
            result["width"], result["height"] = dims
        if path_note:
            result["note"], result["path_not_used"] = path_note, args.path
        return result

    async def _upload(self, args: BrowserArgs) -> dict:
        if self._blank():
            return dict(self._NO_PAGE)
        if not args.path:
            return {"ok": False, "error": "upload needs path — the project file to choose"}
        target, err = self._project_path(args.path)
        if err:
            return {"ok": False, "error": err}
        if not target.is_file():
            return {"ok": False, "error": f"no such file in the project: {args.path}"}
        handle = self._handle_for(args.element_index)
        if handle is None:
            return await self._bad_index(args.element_index)
        # The file input itself, or the one a label or drop zone stands for, gets the file directly:
        # Playwright sends the bytes to the page, to a remote browser as well, and nothing waits on
        # a chooser event.
        field = await self._file_input_of(handle)
        try:
            if field is not None:
                await field.set_input_files(str(target), timeout=8000)
            else:
                # A styled "Upload" button opens the file chooser, as it does for a person.
                async with self._page.expect_file_chooser(timeout=8000) as chooser:
                    await handle.click(timeout=8000)
                await (await chooser.value).set_files(str(target))
        except Exception as exc:
            error = f"could not choose the file: {str(exc).splitlines()[0][:160]}"
            if field is None:
                inputs = [i for i in await self._file_input_indices() if i != args.element_index]
                if inputs:
                    which = ", ".join(str(i) for i in inputs[:5])
                    error += (f". Element {args.element_index} opened no file chooser; the page's file "
                              f"input is element {which} — upload to that")
            return {"ok": False, "error": error}
        return await self._after_input("upload", file=args.path)

    @staticmethod
    async def _file_input_of(handle):
        """The <input type=file> this element stands for, or None (see _FILE_INPUT_OF_JS)."""
        try:
            found = await handle.evaluate_handle(_FILE_INPUT_OF_JS)
        except Exception:
            return None
        element = found.as_element()
        if element is None:
            try:
                await found.dispose()
            except Exception:
                pass
        return element

    async def _file_input_indices(self) -> list[int]:
        """The indices, from the latest read, of the page's file inputs."""
        out = []
        for i, h in enumerate(self._handles):
            try:
                if await h.evaluate(_IS_FILE_INPUT_JS):
                    out.append(i)
            except Exception:
                continue
        return out

    async def _type(self, args: BrowserArgs) -> dict:
        handle = self._handle_for(args.element_index)
        if handle is None:
            return await self._bad_index(args.element_index)
        if await self._gone(handle):
            return await self._bad_index(args.element_index, (
                "it is no longer visible or reachable — it faded out or what held it closed"))
        try:
            is_select = (await handle.evaluate("e => e.tagName")) == "SELECT"
        except Exception:
            is_select = False
        if is_select:
            return await self._choose(handle, args)
        try:
            await handle.fill(args.text or "", timeout=8000)
            if args.submit:
                await handle.press("Enter")
        except Exception:
            await self._extract_elements()
            retry = self._handle_for(args.element_index)
            if retry is None:
                return await self._bad_index(args.element_index, "element disappeared when the page updated")
            try:
                await retry.fill(args.text or "", timeout=8000)
                if args.submit:
                    await retry.press("Enter")
            except Exception as exc:
                return await self._bad_index(args.element_index,
                                             f"could not type: {why_not_clicked(exc)[0]}")
        result = {"ok": True, "action_done": "type", "new_url": self._page.url}
        if self.vision:  # the page likely changed — show the result, once the transition has had a moment
            try:
                await self._page.wait_for_timeout(250)
            except Exception:
                pass
            result["screenshot_b64"] = await self._screenshot_b64()
        return result

    async def _choose(self, handle, args: BrowserArgs) -> dict:
        """`type` into a <select> picks the option — by its visible label, else its value. A select
        was offered as a control and nothing could change it: `fill` refuses a select, and a key
        press on a closed one does nothing a test can see."""
        want = (args.text or "").strip()
        for how in ("label", "value"):
            try:
                picked = await handle.select_option(**{how: want}, timeout=4000)
                if picked:
                    return await self._after_input("type", chose=want)
            except Exception:
                continue
        try:
            options = await handle.evaluate("e => [...e.options].map((o) => o.label || o.value)")
        except Exception:
            options = []
        return {"ok": False, "error": f"no option {want!r} in this select", "options": options[:40]}

    async def _screenshot(self, args: BrowserArgs) -> dict:
        if self._blank():
            return dict(self._NO_PAGE)
        import tempfile

        # element_index → crop tightly to that one element (for a clean before/after of exactly
        # what changed); otherwise the whole page. A detached/zero-size element falls back to full.
        handle = None
        if args.element_index is not None:
            handle = self._handle_for(args.element_index)
            if handle is None:
                return await self._bad_index(args.element_index)
            try:
                await handle.scroll_into_view_if_needed(timeout=4000)
            except Exception:
                pass
        path = tempfile.mktemp(suffix=".png", prefix="glyph-shot-")
        region = None
        if handle is None and None not in (args.x, args.y, args.width, args.height):
            # One region of the window, as in the screenshot — sent on its own, so it is not shrunk
            # with the rest of the window. Clipped to the window: what is below the fold is scrolled
            # to first, as a person would.
            vp = self._viewport()
            vw, vh = vp.get("width") or 0, vp.get("height") or 0
            x0, y0 = max(0.0, float(args.x)), max(0.0, float(args.y))
            x1 = min(float(args.x) + max(1, args.width), vw or float(args.x) + args.width)
            y1 = min(float(args.y) + max(1, args.height), vh or float(args.y) + args.height)
            if x1 - x0 < 1 or y1 - y0 < 1:
                return {"ok": False, "viewport": vp, "error": (
                    "that region is outside the window — x/y/width/height are window pixels as in the "
                    "screenshot; scroll it into view first")}
            region = {"x": x0, "y": y0, "width": x1 - x0, "height": y1 - y0}
        if region is not None:
            try:
                png = await self._page.screenshot(clip=region, scale="css")
            except Exception as exc:
                return {"ok": False, "error": f"could not capture that region: {str(exc).splitlines()[0][:160]}",
                        "viewport": self._viewport()}
            Path(path).write_bytes(png)
            result = {"ok": True, "path": path, "scope": "region", "region": region, "viewport": vp}
            if (float(args.x) < 0 or float(args.y) < 0 or region["width"] < args.width
                    or region["height"] < args.height):
                result["note"] = (f"a crop of the {vw}×{vh} window, clipped to it — x/y/width/height crop "
                                  "the current window, they do not resize it")
            if self.vision:
                import base64
                result["screenshot_b64"] = base64.b64encode(png).decode("ascii")
            return result
        full = bool(args.full_page) and handle is None
        try:
            await (handle.screenshot(path=path) if handle is not None
                   else self._page.screenshot(path=path, full_page=full))
        except Exception:
            handle = None
            await self._page.screenshot(path=path)
        result = {"ok": True, "path": path, "viewport": self._viewport(),
                  "scope": "element" if handle is not None else ("full_page" if full else "page")}
        if handle is None and region is None and (args.width or args.height):
            vp = self._viewport()
            want_w = max(200, min(int(args.width), 3840)) if args.width else vp.get("width")
            want_h = max(200, min(int(args.height), 2160)) if args.height else vp.get("height")
            if (want_w, want_h) != (vp.get("width"), vp.get("height")):
                result["note"] = (f"width/height were not used: this is the current {vp.get('width')}×"
                                  f"{vp.get('height')} window. To see the page at {want_w}×{want_h}, resize "
                                  "first; x, y, width and height together crop one region.")
        if self.vision:
            if full:
                import base64
                result["screenshot_b64"] = base64.b64encode(_fit_for_model(Path(path).read_bytes())).decode("ascii")
            else:
                result["screenshot_b64"] = await self._screenshot_b64(handle)
        return result

    #: Where a password lives, and the candidates for the field beside it. Ordered: the first match
    #: wins, so the specific types are tried before a bare text input.
    #: how long a client-rendered sign-in form gets to appear before we call it absent
    _FORM_TIMEOUT = 10000
    _PASSWORD_SELECTOR = "input[type=password]"
    _USERNAME_SELECTORS = ("input[type=email]", "input[name=email]", "input[name=username]",
                           "input[name=login]", "input[type=text]")

    async def _sign_in(self, args: BrowserArgs) -> dict:
        """Sign in as a named account. The credential is looked up HERE, from the accounts the tool
        was constructed with, so it never passes through the model's context — which is both the
        security property and the simpler design."""
        name = (args.account or "").strip()
        account = next((a for a in (self.accounts or []) if a.name == name), None)
        if account is None:
            known = ", ".join(a.name for a in (self.accounts or [])) or "none configured"
            return {"ok": False, "error": f"no account named {name!r} (known: {known})"}
        if not account.sign_in_url:
            return {"ok": False, "error": (
                f"account {account.name!r} has no sign_in_url — set one so the credential is only "
                "ever typed into a page this account declares. Signing in on whatever page happens "
                "to be open would put the password wherever the browser had wandered.")}
        self._origin = _origin_of(account.sign_in_url)      # as in `_navigate`
        await self._page.goto(account.sign_in_url, wait_until="domcontentloaded", timeout=20000)
        # WAIT for the field rather than ask once. `domcontentloaded` fires when the document is
        # parsed, which on a client-rendered app is before the framework has painted anything — so a
        # single `query_selector` here sees an empty page and reports "no password field", which
        # reads like a wrong URL and is not one. Measured against a real Vue app: absent at
        # `domcontentloaded` on both the entry path and the login path it redirects to, present
        # about a second later. A server-rendered page has its form in the HTML and resolves on the
        # first poll, so this costs it nothing and is why the defect stayed invisible.
        try:
            await self._page.wait_for_selector(self._PASSWORD_SELECTOR, timeout=self._FORM_TIMEOUT)
        except Exception:
            return {"ok": False, "error": (
                f"no password field appeared on {self._page.url} within "
                f"{self._FORM_TIMEOUT // 1000}s — is this the sign-in page? Set the account's "
                "sign_in_url, or navigate there first.")}
        # The page the credential is actually typed into, which is NOT `account.sign_in_url` when
        # that URL redirects — Acme's is `/app` and the form is on `/app/login`. Reported
        # because it is the only place it can be observed: by the time this returns the app may have
        # routed away, and a caller that wants to know when the sign-in flow is behind it (see
        # `_left_sign_in_page`, server.py) has nothing else to compare against.
        sign_in_page = self._page.url
        user_selector = None
        for selector in self._USERNAME_SELECTORS:
            if await self._page.query_selector(selector):
                user_selector = selector
                break
        if user_selector is None:
            return {"ok": False, "error": f"found a password field on {self._page.url} but no "
                                          "username field beside it"}
        await self._page.fill(user_selector, account.username)
        await self._page.fill(self._PASSWORD_SELECTOR, account.password)
        await self._page.press(self._PASSWORD_SELECTOR, "Enter")
        # NOT "the sign-in is over": on a client-rendered app the document never reloads, so this
        # resolves at once and `url` below is still the login page. MEASURED against Acme,
        # which returns here reporting `.../app/login` and routes to `/app` about half a second
        # later. Waiting for more than this would be wrong in the other direction — an app that
        # signs in without leaving the page would hang — so the fact is reported and the judgement
        # is the caller's.
        await self._page.wait_for_load_state("domcontentloaded")
        self._signed_in_as = account.name
        return {"ok": True, "signed_in_as": account.name, "sign_in_page": sign_in_page,
                "url": self._page.url}

    #: How long a client-rendered app gets to route away from its sign-in page after the form is sent.
    #: Measured ~0.5s on Acme (server.py `_left_sign_in_page`); this is an order of magnitude more.
    _LEAVE_SIGN_IN_S = 8.0

    def _on_sign_in_page(self, sign_in_page: str) -> bool:
        return bool(sign_in_page) and (self._page.url or "").split("#")[0].rstrip("/") == \
            sign_in_page.split("#")[0].rstrip("/")

    async def _left_sign_in(self, sign_in_page: str) -> None:
        """Bounded wait until the app has left the page the credential was typed into: `_sign_in`
        returns at `domcontentloaded`, before a client-rendered app has stored its token and routed."""
        import time as _t
        end = _t.monotonic() + self._LEAVE_SIGN_IN_S
        while self._on_sign_in_page(sign_in_page) and _t.monotonic() < end:
            await asyncio.sleep(0.1)

    async def close(self):
        self._cancel_idle_timer()
        if self._counted_fallback:
            self._counted_fallback = False
            browser_container.fallback_closed()
        # try/finally on each step: a browser that refuses to close used to strand the driver node
        # process with it — roughly 140 MB, and the leaked families measured here were 278 MB and
        # 973 MB. The sibling path got this treatment; this one did not.
        try:
            if self._browser is not None:
                try:
                    await self._browser.close()
                finally:
                    self._browser = None
        finally:
            if self._pw is not None:
                try:
                    await self._pw.stop()
                except Exception:
                    pass
                finally:
                    self._pw = None
            self._drop_browser()
