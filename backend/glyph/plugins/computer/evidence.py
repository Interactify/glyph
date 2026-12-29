"""The computer plugin's evidence — derived, never configured ("nothing the person maintains").

Three kinds, and any is enough: the person's message asks for it (`asks_for_computer`), the
project holds a native Mac app (`native_mac_app`), or the person allowed a browser earlier in the
conversation (`browser_in_use`). Both work on any repository and any message; no
list of the person's apps is kept anywhere. Every read here is local, bounded and failure-safe:
something that cannot be read reads as "no evidence".
"""
from __future__ import annotations

import json
import os
import re
import time
from collections import deque
from pathlib import Path
from typing import Iterable, Mapping

APP_DIRS: tuple[Path, ...] = (Path("/Applications"), Path("/System/Applications"),
                              Path("/System/Applications/Utilities"), Path.home() / "Applications")

_NAMES_TTL = 60.0
_names_cache: dict[tuple[str, ...], tuple[float, tuple[str, ...]]] = {}


def _forget_app_names() -> None:
    _names_cache.clear()


def installed_app_names(dirs: Iterable[Path] | None = None) -> tuple[str, ...]:
    """The `*.app` names in the application folders (their stems), cached for 60 s. An unreadable
    folder gives no names."""
    folders = tuple(APP_DIRS if dirs is None else dirs)
    key = tuple(str(d) for d in folders)
    hit = _names_cache.get(key)
    now = time.monotonic()
    if hit is not None and now - hit[0] < _NAMES_TTL:
        return hit[1]
    names: list[str] = []
    for d in folders:
        try:
            with os.scandir(d) as it:
                for e in it:
                    if e.name.endswith(".app") and e.is_dir():
                        names.append(e.name[:-4])
        except OSError:
            continue
    out = tuple(dict.fromkeys(names))
    _names_cache[key] = (now, out)
    return out


#: Words that ask for computer use by themselves (English and Danish, the person's languages).
_PHRASES = re.compile(r"\b(computer use|cua|on my mac|på min mac|native app|mac app|desktop app)\b",
                      re.IGNORECASE)
#: A verb that operates a UI — needed beside an app's name, so "the notes in README" is not a Notes
#: request.
_UI_VERBS = re.compile(r"\b(open|click|press|type|tap|operate|drive|use|launch|compute|read|"
                       r"åbn|klik|tryk|skriv|brug|betjen|start)\b", re.IGNORECASE)
#: Verbs that directly take an app as their object ("open Calculator", "åbn Lommeregner",
#: "use the Notes app") — allowed up to three short determiners/modifiers before the app name.
_APP_VERBS = (
    r"\b(?:open|click|press|type|tap|operate|drive|use|launch|"
    r"åbn|klik|tryk|skriv|brug|betjen|start)\s+"
    r"(?:(?:the|a|an|my|your|din|min|den|det|installed|mac|macos|native|apple)\s+){0,3}"
)
#: Preposition + app name ("click the button in Safari", "type hello in Notes").
_IN_APP = r"\b(?:in|into|on|from|i|på|fra)\s+(?:(?:the|my|your|min|din|den|det)\s+)?"
#: Common English/Danish words that collide with macOS built-in `/System/Applications/*.app` stems.
#: Matching these case-insensitively anywhere beside an unrelated UI verb caused system prompts like
#: "Start building … (no placeholder shortcuts …)" to expose `computer` on `/System/Applications/Shortcuts.app`.
#: For these names, require either an explicit `<name> app` / `<name>-appen` qualifier or a
#: capitalized proper-noun occurrence directly targeted by a UI verb / preposition.
_COMMON_APP_WORDS = frozenset({
    "books", "calendar", "chess", "clock", "console", "contacts", "dictionary", "finder",
    "freeform", "games", "grapher", "home", "journal", "mail", "maps", "messages", "music",
    "news", "notes", "numbers", "pages", "passwords", "photos", "podcasts", "preview",
    "reminders", "screenshot", "shortcuts", "stickies", "stocks", "terminal", "tips",
    "translate", "weather",
})


def _proper_noun_pattern(name: str) -> str:
    """Regex fragment matching `name` with its first letter capitalized (proper noun)."""
    first, rest = name[0], name[1:]
    if first.upper() == first.lower():
        return re.escape(name)
    return re.escape(first.upper()) + re.escape(rest)


def asks_for_computer(text: str, app_names: Iterable[str]) -> bool:
    """Does the message ask Glyph to operate a Mac app? A phrase that says so, or an installed app's
    name (a whole word, 3+ characters) syntactically linked to a UI verb or explicit `app` noun."""
    text = text or ""
    if not text.strip():
        return False
    if _PHRASES.search(text):
        return True
    if not _UI_VERBS.search(text):
        return False
    for name in app_names:
        n = (name or "").strip()
        if len(n) < 3:
            continue
        esc = re.escape(n)
        # Explicit "<App> app" / "<App>-appen" (e.g. "open the installed calculator app", "use the shortcuts app").
        if re.search(rf"(?<!\w){esc}[\s-]app(?:en)?\b", text, re.IGNORECASE):
            return True
        if n.casefold() in _COMMON_APP_WORDS:
            # Generic English/Danish words (Shortcuts, Notes, Maps, Preview, ...) must appear
            # capitalized directly after a UI verb or preposition so prose like "no placeholder
            # shortcuts" or "use maps in map.js" does not falsely activate computer use.
            prop = _proper_noun_pattern(n)
            if re.search(rf"(?i:{_APP_VERBS}){prop}(?!\w)", text):
                return True
            if re.search(rf"(?i:{_IN_APP}){prop}(?!\w)", text):
                return True
        else:
            if re.search(rf"{_APP_VERBS}{esc}(?!\w)", text, re.IGNORECASE):
                return True
            if re.search(rf"{_IN_APP}{esc}(?!\w)", text, re.IGNORECASE):
                return True
    return False


_SKIP_DIRS = frozenset({"node_modules", ".git", ".venv", "venv", "Pods"})
_MAX_ENTRIES = 5000


def native_mac_app(work_dir: str) -> bool:
    """Does the working directory hold a native Mac app? An `.xcodeproj` or `.xcworkspace` at most
    two levels deep (`Foo.xcodeproj`, `ios/Foo.xcodeproj`), or a built `.app` folder at most three
    (`build/Release/Foo.app`). Skips dependency and VCS folders, and reads at most 5,000 entries."""
    if not work_dir:
        return False
    root = Path(work_dir)
    seen = 0
    queue: deque[tuple[Path, int]] = deque([(root, 0)])
    while queue:
        folder, depth = queue.popleft()
        try:
            with os.scandir(folder) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError:
            continue
        for e in entries:
            seen += 1
            if seen > _MAX_ENTRIES:
                return False
            try:
                is_dir = e.is_dir(follow_symlinks=False)
            except OSError:
                continue
            if not is_dir:
                continue
            level = depth + 1                  # path components of this entry, from the root
            name = e.name
            if name.endswith((".xcodeproj", ".xcworkspace")):
                if level <= 2:
                    return True
                continue
            if name.endswith(".app"):
                if level <= 3:
                    return True
                continue
            if name in _SKIP_DIRS:
                continue
            if name == "checkouts" and folder.name == ".build":
                continue
            if level < 3:
                queue.append((Path(e.path), level))
    return False


def browser_in_use(events: Iterable[Mapping]) -> str:
    """The browser the person allowed the `computer` tool to open in this conversation — the latest
    one, by name — or "". Read from the conversation's own top-level `computer` rows: a successful
    `open` whose app the driver reported as a browser. A sub-agent's row, a failed or refused open
    and an unreadable row are not evidence."""
    from glyph.plugins.computer.scope import is_browser
    name = ""
    for e in events:
        if e.get("tool") != "computer" or not e.get("ok") or e.get("delegation_id"):
            continue
        try:
            args = json.loads(e.get("args_json") or "{}")
            result = json.loads(e.get("result_json") or "{}")
        except (TypeError, ValueError):
            continue
        if not (isinstance(args, dict) and isinstance(result, dict)) or args.get("action") != "open":
            continue
        if result.get("ok") and is_browser(str(result.get("bundle_id") or "")):
            name = str(result.get("app") or "") or name
    return name
