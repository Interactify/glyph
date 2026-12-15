"""Ports the repo DECLARES, recovered from files detection already opens.

No framework→default-port table lives here, or anywhere else in Glyph. Its failure mode is not a
missing URL — it is a *silently green* one: a guessed port most likely lands on a neighbour's dev
server (this repo moved its own frontend off 5173 for that exact reason, `frontend/vite.config.ts`),
the boot smoke returns 200, and the verification gate passes for somebody else's application. So the
only number returned from here is an integer a human wrote down. Everything else is 0."""
from __future__ import annotations

import re
from pathlib import Path

VITE_CONFIGS = ("vite.config.ts", "vite.config.js", "vite.config.mjs", "vite.config.cjs",
                "vite.config.mts", "vite.config.cts")

# `--port 3001`, `--port=3001`, `-p 3001`, `-p=3001`. The flag must be its own word, and what
# follows must be digits — `--port $PORT` is an unresolved variable, not a declaration.
_FLAG = re.compile(r"(?:^|\s)(?:--port|-p)[=\s]\s*(\d{1,5})(?:\s|$)")
_ENV = re.compile(r"(?:^|\s)PORT=(\d{1,5})(?:\s|$)")

_SERVER_KEY = re.compile(r"(?:^|[\s,{])server\s*:\s*\{")
_PORT_KEY = re.compile(r"(?:^|[\s,{])port\s*:\s*(\d{1,5})\b")


def _valid(raw: str) -> int:
    """A port, or 0. `\\d{1,5}` matches 99999, which is not one."""
    n = int(raw)
    return n if 1 <= n <= 65535 else 0


def _digits(raw) -> int:
    text = str(raw if raw is not None else "").strip()
    return _valid(text) if text.isdigit() else 0


def port_from_script(script: str) -> int:
    """The port a `scripts.dev` (or Procfile) command states for itself.

    The flag is asked before the environment assignment because the flag is what the process
    actually receives: `next -p` overrides the `PORT` it would otherwise read, and `vite --port`
    wins by the same check order even though Vite never reads `PORT` at all."""
    for pattern in (_FLAG, _ENV):
        m = pattern.search(script or "")
        if m:
            return _valid(m.group(1))
    return 0


def _balanced_block(text: str, open_at: int) -> str:
    """The body between `text[open_at] == '{'` and its matching close brace.

    Plain brace counting — safe here because its only caller passes `_mask_noncode`'s output, where
    a brace that was really inside a string or a comment has already been blanked out and can't
    desync the count. Handed raw, unmasked text instead, this is naive about both: the worst case is
    a block read too long or too short, and the port is then not found — never fabricated. A config
    that defeats it declares nothing as far as this is concerned, which is the safe answer."""
    depth = 0
    for i in range(open_at, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return text[open_at + 1:i]
    return ""


def _mask_noncode(text: str) -> str:
    """`text`, same length, with every character inside a `//` line comment, a `/* */` block
    comment, or a quoted string literal (`'`, `"`, or a template string) replaced by a space —
    so a commented-out `port: 3000` can never outrank the live `port: 5273` below it, and a
    positive match's index still lines up with the original text.

    `extract_schema.py`'s `_code_braces` was built for the identical trap and this mirrors its
    rule: comment-detection only runs when not already inside a quote, and quote-detection only
    runs when not already inside a comment — so a `//` inside a string (a proxy target URL) is
    never read as opening a comment, and a quote inside a comment (an English contraction, "this
    project's old port") is never read as opening a string that swallows everything after it. A
    backslash-escaped quote (`'it\\'s fine'`) does not close its string early, checked against the
    ORIGINAL text at `i - 1`, not the masked output being built — masking in place first and then
    consulting the mutated buffer for that same lookup is what would break the escape check."""
    text = text or ""
    n = len(text)
    out: list[str] = []
    quote: str | None = None
    in_comment = False
    i = 0
    while i < n:
        ch = text[i]
        if in_comment:
            if ch == "*" and text[i + 1:i + 2] == "/":
                out.append("  ")
                in_comment = False
                i += 2
            else:
                out.append(ch if ch == "\n" else " ")
                i += 1
            continue
        if quote:
            if ch == quote and text[i - 1:i] != "\\":
                quote = None
            out.append(ch if ch == "\n" else " ")
            i += 1
            continue
        if ch == "/" and text[i + 1:i + 2] == "/":
            end = text.find("\n", i)
            end = end if end != -1 else n
            out.append(" " * (end - i))
            i = end
            continue
        if ch == "/" and text[i + 1:i + 2] == "*":
            in_comment = True
            out.append("  ")
            i += 2
            continue
        if ch in ("'", '"', "`"):
            quote = ch
            out.append(" ")
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _direct_child_port_values(block: str) -> list[str]:
    """The `port:` values in `block` (already comment/string-masked) that sit at brace depth 0
    relative to `block` itself — a DIRECT child of the object `block` is the contents of, not one
    buried inside a nested object such as `hmr: { port: 24678 }`. `server.hmr.port` is a real,
    separate Vite option (the HMR websocket's own port, commonly proxied on its own), so a `port`
    key one or more braces deeper than `server`'s own body is a different setting, however
    plausible the number looks — reading it as the dev server's port is exactly the wrong-but-
    plausible answer the no-guessing rule exists to refuse.

    `depth_at[i]` is how many `{` opened strictly before index `i` remain unclosed at `i` — the
    nesting depth of whatever sits AT `i`, computed in one pass since `block` is already brace-safe
    (comments and strings were already blanked by `_mask_noncode`). A `_PORT_KEY` match may consume
    one leading delimiter character (a space, comma, or `{`) as part of matching `port` itself, so
    the depth is read at the position of the literal word `port`, not at the match's own start —
    `m.start()` when the match begins with `port` itself (the zero-width `^` branch fired), one
    character later otherwise (the single-character `[\\s,{]` branch consumed a delimiter)."""
    depth_at = [0] * len(block)
    depth = 0
    for i, ch in enumerate(block):
        depth_at[i] = depth
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth = max(depth - 1, 0)
    out = []
    for m in _PORT_KEY.finditer(block):
        word_start = m.start() if m.group(0)[:4] == "port" else m.start() + 1
        if word_start < len(depth_at) and depth_at[word_start] == 0:
            out.append(m.group(1))
    return out


def port_from_vite_config(text: str) -> int:
    """`server: { port: 5273 }`, and only that.

    Scoping to the `server` block is what keeps `preview: { port: 4173 }` — a different server —
    out. `port: Number(process.env.PORT)` is not a literal and yields 0. The scan runs on
    `_mask_noncode`'s output, not the raw text, so a commented-out or quoted `port:` is invisible
    to it. Only a DIRECT-CHILD `port` key counts (`_direct_child_port_values`) — one nested inside
    `hmr`, `proxy`, or any other sub-object is a different setting, not this one. Among direct
    children, a duplicate `port` key resolves to its LAST occurrence, matching how JS itself
    resolves a duplicate object-literal key — the earlier one is a value the running server never
    uses."""
    masked = _mask_noncode(text or "")
    m = _SERVER_KEY.search(masked)
    if not m:
        return 0
    matches = _direct_child_port_values(_balanced_block(masked, m.end() - 1))
    return _valid(matches[-1]) if matches else 0


def published_port(ports) -> int:
    """The HOST port a compose service publishes, from either syntax.

    `"8080:80"` and `"127.0.0.1:8080:80"` publish 8080. `{published: 8080, target: 80}` does too.
    An unquoted `- 8080:80` is still a STRING to YAML — `"8080:80"` — because nothing follows its
    colon but a digit; PyYAML only turns `key: value` into a mapping when a space (or line end)
    follows the colon, which docker-compose's own ports syntax never writes. So that case is read
    by the same `str(entry).split(":")` branch as the quoted forms below, not by any dict-shaped
    path. A dict entry with no `published` key declares nothing — there is no compose-valid `ports`
    object without one, and treating a bare, unrecognized key as an implied port would be a guess.
    A bare `"3000"` publishes an EPHEMERAL host port chosen by docker — not 3000 — so it declares
    nothing, and a range names no single port."""
    for entry in (ports or []):
        if isinstance(entry, dict):
            found = _digits(entry.get("published"))
        else:
            parts = str(entry).split(":")
            found = _digits(parts[0]) if len(parts) == 2 else (
                _digits(parts[1]) if len(parts) == 3 else 0)
        if found:
            return found
    return 0


def declared_port(working_dir: str, dev_script: str) -> int:
    """What this repo says its dev server listens on: the `dev` script's own flag first, then the
    first `vite.config.*` present. 0 when neither states a literal port — and 0 is the honest
    answer, not a prompt to guess one.

    The config is decoded leniently on purpose, unlike `devenv/readme.py`: nothing here is ever
    written back, so a byte we cannot decode costs at most the port, never the user's file."""
    port = port_from_script(dev_script)
    if port:
        return port
    base = Path(working_dir or ".")
    for name in VITE_CONFIGS:
        path = base / name
        if path.is_file():
            try:
                return port_from_vite_config(path.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                return 0
    return 0
