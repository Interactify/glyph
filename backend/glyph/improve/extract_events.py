"""WebSocket / socket.io event names. Both ends are string literals and no normalisation is
involved, so a match is two independent proofs — but the proofs are read by REGEX, not by a parser,
so every site here is parsed=False. `parsed` means "an AST or the application's own answer", and
claiming otherwise made these the entire confidence:high population of the system on evidence no
stronger than a Laravel Route:: line, which correctly reports False."""
from __future__ import annotations

import re
from pathlib import Path

from glyph.knowledge.integrations import MAX_FILE_BYTES, Site, Skip, is_skipped, is_test_path, note_skip

_EXT = {".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".vue", ".svelte"}
#: Transport lifecycle and stream/process events, not product events — matching them would pair every
#: part with every other, or create false facts from `res.send()` and `process.on()`.
_LIFECYCLE = {"connect", "connection", "disconnect", "disconnecting", "error", "close", "open",
              "message", "reconnect", "ping", "pong", "data", "end", "finish", "drain", "readable",
              "SIGTERM", "SIGINT", "exit", "uncaughtException"}

#: Socket-like receiver identifiers that indicate an event emitter/listener, not HTTP/process/stream calls.
_SOCKET_RECEIVERS = {"socket", "io", "ws", "sock", "channel", "bus", "emitter", "pubsub", "client",
                     "conn", "connection"}

#: Match .emit() and .broadcast() unconditionally — those verbs are unambiguous.
_EMIT_RE = re.compile(r"""(?<![a-zA-Z0-9_$])(?P<receiver>[a-zA-Z_$][a-zA-Z0-9_$]*)\s*\.(?:emit|broadcast)\s*\(\s*['"`](?P<name>[^'"`]+)['"`]""")
#: Match .send() as producer only when the receiver is socket-like (to exclude res.send).
_SEND_RE = re.compile(r"""(?<![a-zA-Z0-9_$])(?P<receiver>[a-zA-Z_$][a-zA-Z0-9_$]*)\s*\.send\s*\(\s*['"`](?P<name>[^'"`]+)['"`]""")
#: Match .on() and .once() as consumers only when the receiver is socket-like.
_ON_RE = re.compile(r"""(?<![a-zA-Z0-9_$])(?P<receiver>[a-zA-Z_$][a-zA-Z0-9_$]*)\s*\.(?:on|once)\s*\(\s*['"`](?P<name>[^'"`]+)['"`]""")


def _is_socket_receiver(identifier: str) -> bool:
    """Is this identifier socket-like: an exact match, or one ending in a socket word at a word
    boundary (jobSocket, job_ws)?

    `identifier` is a single JS identifier and never contains a dot — the regexes capture
    [a-zA-Z_$][a-zA-Z0-9_$]* and their lookbehind lets a preceding '.' through, so `this.socket.on()`
    arrives here as `socket` and passes on the exact match. A member expression therefore needs no
    handling of its own, and the boundary test only has to recognise a camelCase transition or an
    underscore. This is what keeps 'radio' (ends in 'io'), 'audio' and 'flows' (ends in 'ws') out.
    """
    ident_lower = identifier.lower()
    if ident_lower in _SOCKET_RECEIVERS:
        return True
    for word in _SOCKET_RECEIVERS:
        if ident_lower.endswith(word) and len(ident_lower) > len(word):
            char_before = identifier[len(identifier) - len(word) - 1]
            first_char_of_word = identifier[len(identifier) - len(word)]
            # camelCase: lowercase before, uppercase at the start of the word (e.g. jobSocket)
            if char_before.islower() and first_char_of_word.isupper():
                return True
            if char_before == "_":                       # snake_case (e.g. job_socket)
                return True
    return False


def extract(part: str, root: str | Path, *, skipped: list[Skip] | None = None,
            build_dirs: list[str] | None = None) -> list[Site]:
    root = Path(root)
    out: list[Site] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.suffix not in _EXT:
            continue
        relp = path.relative_to(root)
        if is_skipped(relp, build_dirs) or is_test_path(relp):
            continue
        try:
            size = path.stat().st_size
            if size > MAX_FILE_BYTES:
                note_skip(skipped, part, relp, "size",
                          f"{size} bytes is over the {MAX_FILE_BYTES}-byte read limit")
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        rel = str(relp).replace("\\", "/")
        for n, line in enumerate(text.splitlines(), start=1):
            # Producers: .emit() and .broadcast() are unconditional.
            for m in _EMIT_RE.finditer(line):
                if m.group("name") in _LIFECYCLE:
                    continue
                out.append(Site(part=part, role="produces", kind="event",
                                canonical=m.group("name"), file=rel, line=n, parsed=False))
            # Producers: .send() only match socket-like receivers (to exclude res.send, etc).
            for m in _SEND_RE.finditer(line):
                if m.group("name") in _LIFECYCLE:
                    continue
                receiver = m.group("receiver")
                if not _is_socket_receiver(receiver):
                    continue
                out.append(Site(part=part, role="produces", kind="event",
                                canonical=m.group("name"), file=rel, line=n, parsed=False))
            # Consumers: .on() and .once() only match socket-like receivers.
            for m in _ON_RE.finditer(line):
                if m.group("name") in _LIFECYCLE:
                    continue
                receiver = m.group("receiver")
                if not _is_socket_receiver(receiver):
                    continue
                out.append(Site(part=part, role="consumes", kind="event",
                                canonical=m.group("name"), file=rel, line=n, parsed=False))
    return out
