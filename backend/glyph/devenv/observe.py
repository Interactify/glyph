"""The URL the dev server printed for itself — read, never derived.

`tmux capture-pane -p` (the argv `tmux.capture_argv` builds, with no `-e`) strips ANSI escapes, which
matters more than it looks: Vite colours its banner and makes the port digits BOLD, so escape bytes
sit inside the URL itself. Verified against tmux 3.7c — `test_devenv_tmux.py` pins it.

Nothing here ever produces a URL that was not in the text it was handed. A wrong URL is strictly
worse than no URL (spec §3.1): pointed at nothing it fails every fix's boot smoke forever, and
pointed at a neighbour's dev server it turns the verification gate green for a different
application. That includes a URL that WAS printed by something in the pane but by the wrong thing —
a reverse proxy naming its target, a debugger's own endpoint, a previous run's banner still sitting
in scrollback above the current one. Fix round 1 found `find_url` picking those: see `find_url` for
how a loopback URL is now also required to sit on a line that reads as the app announcing itself.

Fix round 2 adds `find_network_url`. Glyph itself always talks to the dev server over loopback, even
when Glyph is running on a remote host, because it started that server in its own checkout — so
`find_url`'s contract does not change. But a human on a *different* machine who wants to open the
running app cannot use a loopback URL at all; they need whatever LAN-reachable address the server
printed about itself, if it printed one. `find_network_url` observes exactly that, under the same
no-guessing discipline, and never in place of `find_url`."""
from __future__ import annotations

import re

# Loopback only. A `--host` server also prints its LAN address, and that is not reachable-by-
# definition from where Glyph runs; a public URL in a banner is somebody else's server. The path
# charset stops at a closing bracket or quote so `(http://127.0.0.1:8931/)` — which is exactly what
# `python -m http.server` prints — does not carry its paren into the stored value.
#
# `_HOST_END` right after the host alternation is LOAD-BEARING, not decorative — do not "simplify"
# it back out. Without it, `re.search` is free to accept a host that is merely a PREFIX of a longer,
# different one: `localhost.evil.com` (a public domain that only *starts with* the loopback label)
# matched down to `http://localhost`, and `127.0.0.13` (an ordinary loopback bind that just isn't
# exactly `.1`) matched down to `http://127.0.0.1` with its own port dropped in the process, because
# the optional port group never got the chance to run once the truncated host match had already
# ended. Fix round 3 found and closed this — see `_HOST_END`'s own comment for the exact rule.
#
# The port stays `\d{1,5}` rather than a range-checked 1-65535 pattern on purpose: a checked pattern
# that fails to match the full digit run falls back to matching a SHORTER prefix of it (e.g. a
# 5-digit `99999` — already out of range — degrading to a bounded alternative would still need to
# consume *some* digits, and the only way to do that without accepting 99999 is to accept a prefix
# of it, `9999`), which fabricates a different, plausible-looking, wrong port instead of leaving the
# obviously-off one alone. A port above 65535 is harmless either way — nothing is listening there —
# but a silently truncated one is a wrong port that looks right, which is the one thing this module
# exists to never produce.
#
# A host match only counts if what follows it actually ENDS the host: a port (`:`), a path (`/`), a
# genuine boundary (whitespace, end of string), or punctuation a human wrote around the URL (`)`,
# `,`, `"`, `'`, a sentence-final `.`). It must NOT be another label character or digit (rules out
# `localhosts`, `127.0.0.13`, `10.0.0.1234`, `foo.localhost`), and it must NOT be a `.` that leads
# into more host (rules out `localhost.evil.com`, `foo.local.evil.com`) — a `.` followed by anything
# else (whitespace, end of string, closing punctuation) is a sentence-final period, not a domain
# continuing. Two negative lookaheads express exactly that: the first rejects a following identifier
# character, the second rejects a following "." that itself leads into more identifier characters.
_HOST_END = r"(?![A-Za-z0-9-])(?!\.[A-Za-z0-9])"

_URL = re.compile(
    r"https?://(?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\]|\[::\])" + _HOST_END +
    r"(?::\d{1,5})?(?:/[^\s'\"<>)\]]*)?")

# `0.0.0.0` -> `127.0.0.1`, `[::]` -> `[::1]`. This assumes the process printing the wildcard bind
# IS the thing Glyph will connect to, which is true for a host process: binding every interface
# includes loopback. It is NOT necessarily true for an in-container service — `runner.py`'s
# `published_port` (Task 1) exists precisely because the port a container prints about itself and
# the port published to the host can differ, so a container's own `0.0.0.0:8000` does not establish
# that `127.0.0.1:8000` is reachable on the host at all. `find_url` takes no service-kind parameter
# to decide this itself; the caller wiring an in-container service to this function (Task 6) must
# either skip the wildcard-bind case for that service or verify the rewritten URL against the
# published port before trusting it.
_WILDCARD = (("://0.0.0.0", "://127.0.0.1"), ("://[::]", "://[::1]"))

# A line the server wrote to say "I am up," as distinct from a line that merely happens to contain a
# loopback URL — a proxy's stated target, a debugger's attach endpoint, a docs link. `\blocal\b`
# cannot match inside "localhost" itself: there is no word boundary between "local" and "host" in
# that string, so a bare hostname can never satisfy this on its own — the surrounding prose has to.
#
# `find_url`'s behaviour is fixed (Tasks 5 and 6 already build on it), so this pattern's text must
# not change. `find_network_url` below needs one more qualifying word ("network") that would be
# meaningless here — no loopback banner is ever labelled "Network:" — so it gets its own pattern
# built from the same word list rather than a mutation of this one.
_READY_WORDS = r"local|ready|listen(?:ing)?|running|serv(?:e|es|er|ing)?|start(?:ed|ing)?"
_READY_LINE = re.compile(rf"\b(?:{_READY_WORDS})\b", re.I)


def _normalize(raw: str) -> str:
    url = raw.rstrip(".,;")
    for wildcard, loopback in _WILDCARD:
        url = url.replace(wildcard, loopback)
    return url


def find_url(pane_text: str) -> str:
    """The URL the app announced for itself, or "".

    What this establishes: among loopback URLs that sit on a line reading like a server's own
    readiness announcement (`_READY_LINE` — "Local:", "ready", "listening", "running", "serving",
    "started"/"starting"), the LAST one wins. Last, not first: a watch-mode restart leaves the dying
    banner above the new one in the same pane, and the new one is the one still running. This is
    exactly what keeps a proxy's target line (`Proxy created: ... -> target: http://localhost:8080`)
    or a debugger's own endpoint (`visit http://localhost:9229/json/list`) from winning even when
    either sits above the real banner: neither reads as a readiness line, so neither is a candidate
    to begin with — this is a filter, not a lower-priority match.

    What this does NOT establish: that two different loopback URLs, both on readiness-looking
    lines, belong to the same server. A monorepo running two services under `concurrently` can
    genuinely print two real "Local:" banners into one pane, and there is no signal here that says
    which one is the process Glyph itself started. That case is resolved the same way as a restart
    — last wins — which is a tie-breaker for ambiguity, not proof of identity.

    If no line in the pane reads as a readiness announcement at all, there is no ordering signal to
    apply. This falls back to reporting the single candidate — a bare mention ("see
    http://localhost:3000.") is still worth reporting — but ONLY when it is the sole candidate on
    the whole pane. With two or more, and no readiness line to choose between them, nothing here
    says which one is the app: a tooling link (a debugger's own endpoint, a Swagger UI, a proxy's
    target) sits in the same pane exactly as often as the app's own bare mention does, so reporting
    "the first one" is the leftmost-wins heuristic Fix round 1 removed, wearing a different hat. This
    returns "" instead. Under-reporting stays preferred over asserting more than the evidence shows;
    this fallback only fires when there is no readiness-line evidence to weigh in the first place."""
    candidates: list[tuple[bool, str]] = []
    for line in (pane_text or "").splitlines():
        # EVERY url on the line, not the first: the fallback below counts candidates to decide
        # whether the pane is ambiguous, so a line holding two urls must contribute two. With a
        # per-line `search` they collapsed into one and `forwarding A -> B` — an ordinary proxy-log
        # shape — reported the forwarding source as though the app had announced it.
        announced = bool(_READY_LINE.search(line))
        for m in _URL.finditer(line):
            candidates.append((announced, _normalize(m.group(0))))
    if not candidates:
        return ""
    announced = [url for is_announced, url in candidates if is_announced]
    if announced:
        return announced[-1]
    return candidates[0][1] if len(candidates) == 1 else ""


# RFC 1918 private ranges plus mDNS `.local` hostnames — the address shapes a LAN client can
# actually route to. Anything outside these (a public domain, a loopback address on its own) is not
# this accessor's concern: loopback already has `find_url`, and a public host is somebody else's
# server exactly as it is for `find_url`.
#
# Shares `_HOST_END` with `_URL` for the same reason and to the same effect: without it,
# `192.168.1.5.evil.com` (a public DNS name) matched down to `http://192.168.1.5` — a real, generic
# private address that could belong to a stranger's router on the remote human's own LAN — and
# `foo.localhost` (a loopback-equivalent host per RFC 6761, not an mDNS name) matched down to
# `http://foo.local`. This is the exact same class of bug `_URL` had, and the exact same fix: reject
# the whole match rather than accept a shorter, different one.
_PRIVATE_HOST = (
    r"(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}"
    r"|172\.(?:1[6-9]|2\d|3[0-1])\.\d{1,3}\.\d{1,3}"
    r"|192\.168\.\d{1,3}\.\d{1,3}"
    r"|[A-Za-z0-9-]+\.local)"
)
_NETWORK_URL = re.compile(
    r"https?://" + _PRIVATE_HOST + _HOST_END + r"(?::\d{1,5})?(?:/[^\s'\"<>)\]]*)?")

# Same discipline as `_READY_LINE`, plus "network" itself: Vite's own line is literally labelled
# `➜  Network:` and carries none of `_READY_WORDS` on it, so without this addition the canonical
# case this function exists for would never qualify.
_NETWORK_READY_LINE = re.compile(rf"\b(?:network|{_READY_WORDS})\b", re.I)


def find_network_url(pane_text: str) -> str:
    """The LAN-reachable URL the app announced for itself, or "" — separate from `find_url`, never
    a substitute for it.

    Glyph's own consumers (`http_boot_smoke`, `_capture_design`) run on the Glyph server and always
    want `find_url`'s loopback answer, even when Glyph itself is reached remotely over the network —
    they are asking "can the machine running the dev server reach it," which loopback answers
    directly. This function answers a different question — "can a human on some OTHER machine open
    it" — for the one consumer that needs that instead: a person at a browser elsewhere on the LAN.

    A non-empty result means the server printed a line that both reads as a readiness/network
    announcement and names a private-range address (`10.x`, `172.16-31.x`, `192.168.x`) or a
    `.local` hostname — Vite's `➜  Network:   http://192.168.1.5:5273/` is the canonical shape. That
    line only exists because the server was told to bind beyond loopback (Vite's `--host`, for
    example); its presence is the server's own evidence that a remote client can reach it.

    An EMPTY result is not "unknown" — it is the observed fact that the server bound to loopback
    only. Nothing here reconstructs a LAN address from a loopback one, and nothing looks up the
    host's own network interfaces: if the pane never showed a network line, there is nothing for a
    remote human to connect to, and that absence is exactly what a caller should render (a "loopback
    only — not reachable from here" state), not retry or guess around.

    Follows `find_url`'s ordering rule for consistency (last qualifying line wins, so a restart's
    stale Network line does not win over the current one), but has no bare-mention fallback: an
    unlabelled LAN address is not evidence of reachability the way an unlabelled loopback address is
    at least evidence of a local process, so a LAN mention outside a qualifying line is discarded
    rather than reported."""
    candidates: list[str] = []
    for line in (pane_text or "").splitlines():
        if not _NETWORK_READY_LINE.search(line):
            continue
        m = _NETWORK_URL.search(line)
        if not m:
            continue
        candidates.append(_normalize(m.group(0)))
    return candidates[-1] if candidates else ""


async def adopt_preview_url(db, project_id: str, url: str) -> dict:
    """Record an OBSERVED preview URL, and only into an empty field.

    Two refusals, both deliberate. A URL that was never seen is never written: `preview_url` is the
    one input that is worse wrong than absent — `has_verification` (`improve/execute.py:212-216`) is
    a bare truthiness check, so any non-empty string makes a test-less repository look verified. And
    a value already in the field is a human's answer: the field stays editable, and Glyph fills it in
    rather than arguing with it.

    Returns `{"written", "url", "reason"}` so the caller can SAY what happened — a silent database
    write the user never sees is not the feature.

    Both sides are stripped, and symmetrically. A blank string is TRUTHY, so an unstripped one would
    pass the guard below, be written, and then read back by `has_verification` as proof the project
    can be verified — the precise failure this function exists to prevent. `find_url` cannot return
    blanks, so this is unreachable from today's only caller; it is guarded because the next caller
    is the one it would catch."""
    url = (url or "").strip()
    if not url:
        return {"written": False, "url": "", "reason": "no URL appeared in the output"}
    proj = await db.get_project(project_id)
    if proj is None:
        return {"written": False, "url": url, "reason": "no such project"}
    if ((proj.get("preview_url") or "").strip()):
        return {"written": False, "url": url,
                "reason": "a preview URL is already set — a hand-entered value is never overwritten"}
    await db.set_project_preview_url(project_id, url)
    return {"written": True, "url": url, "reason": f"observed at {url}"}
