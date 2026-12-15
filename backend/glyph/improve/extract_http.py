"""HTTP seams outside Laravel: producers (Python decorator routes, Express registrations) and the
consumer side in TS/JS and Python. Python client calls are read from the AST and marked parsed;
everything else here — decorator routes, Express registrations, all of TS/JS — is regex, and says
so via parsed=False."""
from __future__ import annotations

import ast
import re
from pathlib import Path

from glyph.knowledge.integrations import (MAX_FILE_BYTES, Site, Skip, canon_path, host_of,
                                          is_plausible_host, is_skipped, is_test_path, note_skip)

#: .vue/.svelte are single-file components whose <script> block is the same JS these regexes already
#: read — extract_events has always scanned them, and leaving them out here made a Vue front end's
#: HTTP calls invisible AND unreported.
_TS_EXT = {".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".vue", ".svelte"}
_VERBS = ("get", "post", "put", "patch", "delete", "options", "head")

#: fetch("…"), fetch(`…`), axios.post("…"). Only the CALL OPENING is matched here; the first
#: argument is then read by _first_arg, which is quote-aware. A plain `[^,)]*` capture could not be:
#: it truncated `fetch('/a,b/c')` at the comma inside the literal, turning one real path into a
#: different real path — a fabrication, not an under-report.
_TS_CALL_RE = re.compile(
    r"""(?:axios\.(?P<averb>%s)|(?P<fetch>fetch))\s*\(\s*"""
    % "|".join(_VERBS), re.IGNORECASE)
_TS_METHOD_RE = re.compile(r"""method\s*:\s*['"](?P<m>[a-z]+)['"]""", re.IGNORECASE)
#: Express registrations: app.get(...) / router.post(...). \b keeps "myrouter.get(" from matching —
#: the prefix must not be glued onto a longer identifier. Distinct from _TS_CALL_RE (axios./fetch)
#: by construction, so a producer line can never also read as a consumer.
_TS_ROUTE_RE = re.compile(
    r"""\b(?:app|router)\.(?P<verb>%s)\s*\(\s*['"](?P<uri>[^'"]+)['"]""" % "|".join(_VERBS),
    re.IGNORECASE)
_PY_ROUTE_RE = re.compile(
    r"""@\w+\.(?P<verb>%s)\s*\(\s*['"](?P<uri>[^'"]+)['"]""" % "|".join(_VERBS), re.IGNORECASE)
#: `${…}`, `"…" + expr + "…"` and a trailing `"…" + expr` all mean "a value goes here"
#: axios({ url, method }) — named in spec §8.2 and matched by nothing here. Reported as a gap so the
#: blind spot is visible, rather than dropped as if the file held no calls.
_AXIOS_CONFIG_RE = re.compile(r"""\baxios\s*\(\s*\{""")
_TS_INTERP_RE = re.compile(r"\$\{[^}]*\}")
_TS_CONCAT_RE = re.compile(r"""["'`]\s*\+\s*[^+]+?\s*\+\s*["'`]""")
_TS_TAIL_CONCAT_RE = re.compile(r"""["'`]\s*\+\s*[^+]+$""")


def _walk(root: Path, exts: set[str], part: str = "", skipped: list[Skip] | None = None,
          build_dirs: list[str] | None = None):
    for path in root.rglob("*"):
        if not path.is_file() or path.suffix not in exts:
            continue
        rel = path.relative_to(root)
        if is_skipped(rel, build_dirs) or is_test_path(rel):
            continue
        try:
            size = path.stat().st_size
            if size > MAX_FILE_BYTES:
                note_skip(skipped, part, rel, "size",
                          f"{size} bytes is over the {MAX_FILE_BYTES}-byte read limit")
                continue
            yield path, path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue


def _rel(path: Path, root: Path) -> str:
    return str(path.relative_to(root)).replace("\\", "/")


def _first_arg(line: str, start: int) -> str | None:
    """The first argument of a call whose '(' has already been consumed, read with quote and bracket
    state so a comma inside `'/a,b/c'` or inside a nested `${f(a, b)}` never ends it early.

    Returns None unless the argument actually ENDS on this line — at a top-level comma or the call's
    own ')'. An expression that runs off the end of the line is only half-read (`fetch(` on its own
    line, or a concatenation continued below), and half an expression is not evidence."""
    depth = 0
    quote: str | None = None
    for i in range(start, len(line)):
        ch = line[i]
        if quote:
            if ch == quote and line[i - 1] != "\\":
                quote = None
            continue
        if ch in ("'", '"', "`"):
            quote = ch
        elif ch in "([{":
            depth += 1
        elif ch in "]}":
            depth -= 1
        elif ch == ")":
            if depth == 0:
                return line[start:i]
            depth -= 1
        elif ch == "," and depth == 0:
            return line[start:i]
    return None


def _has_literal(expr: str) -> bool:
    """A URL argument with no quote or backtick anywhere is an identifier or a member expression —
    `fetch(url)`, `axios.get(this.baseUrl)`. Its value is not in this file, so canon_path()ing the
    variable NAME would invent a path ('/url', '/this.baseurl') that no route could ever match.
    Silence is the acceptable direction here; a fabricated canonical is not."""
    return any(q in expr for q in ("'", '"', "`"))


def _collapse(expr: str) -> str:
    """Interpolations and concatenations become a single {} placeholder, and the wrapping quote or
    backtick is stripped — the shared first half of `_template`, kept separate so a real scheme and
    host can survive intact into `canon_path`'s own stripping. `_template`'s last step ("find the
    first slash") is right for a base-url *variable* (`${API}/api/jobs` has no real scheme to
    preserve) but wrong for a written scheme: it would chop `https://host/path` down to
    `//host/path`, one letter short of what `canon_path`'s scheme regex matches, so the host never
    actually comes off."""
    s = expr.strip()
    s = _TS_CONCAT_RE.sub("{}", s)          # "…" + expr + "…"
    s = _TS_TAIL_CONCAT_RE.sub("{}", s)     # "…" + expr
    s = _TS_INTERP_RE.sub("{}", s)          # ${…}
    return s.strip().strip("`\"'")


def _template(expr: str) -> str:
    """Turn a written URL expression into a path template: interpolations and concatenations become
    {}. Both `${API}/api/jobs/${id}` and `"/api/jobs/" + id + "/retire"` must survive this."""
    s = _collapse(expr)
    # a leading base-url expression leaves the path starting at its first slash
    idx = s.find("/")
    return s[idx:] if idx > 0 else s


#: The gap left when a URL's host is computed at runtime. Reported with the collapsed expression so
#: the reader can see WHY it could not be checked, never with a guess about who is on the other end.
_UNKNOWN_HOST_DETAIL = ("the host in {!r} is built at runtime, so it could not be checked against "
                        "this part's own hosts")


def _own_hosts(own_hosts: list[str] | None) -> set[str] | None:
    """The orientation's own hosts, lowercased — or None when it never usefully said what is ours.

    None means "reproduce the pre-orientation reading exactly", so a list that leaves nothing behind
    must come back as None rather than as an empty set: an empty set is the claim "nothing here is
    ours", which would turn every absolute URL into a third party on the strength of a bad entry.
    orientation.json is hand-edited, so a non-string entry is the expected case, not the exotic one —
    it costs that one host, not the extractor."""
    norm = {h.strip().lower() for h in (own_hosts or []) if isinstance(h, str) and h.strip()}
    return norm or None


def _host_is_own(host: str, own_hosts: set[str]) -> bool:
    """`host` may carry a port (`host_of` reads "localhost:8000" as one piece), but an orientation
    usually lists the bare name ("localhost") — a dev config calling its own backend on a port is
    still ours, not a third party. Deliberate reading: accept either the exact host:port or the bare
    host being listed. Both sides must already be lowercased by the caller."""
    return host in own_hosts or host.split(":", 1)[0] in own_hosts


def _ts_sites(part: str, root: Path, skipped: list[Skip] | None = None,
              build_dirs: list[str] | None = None, own_hosts: list[str] | None = None) -> list[Site]:
    #: None here means the orientation never usefully told us what's ours, so nothing can be
    #: recognised as a third party either — reproduce the pre-orientation reading exactly.
    own_hosts_norm = _own_hosts(own_hosts)
    out: list[Site] = []
    for path, text in _walk(root, _TS_EXT, part, skipped, build_dirs):
        lines = text.splitlines()
        for n, line in enumerate(lines, start=1):
            if _AXIOS_CONFIG_RE.search(line):
                note_skip(skipped, part, path.relative_to(root), "no-extractor-for-construct",
                          "axios({ url, method }) config-object call has no extractor", n)
            m = _TS_CALL_RE.search(line)
            url = _first_arg(line, m.end()) if m else None
            if m and url is not None and _has_literal(url):
                verb = (m.group("averb") or "").upper()
                if not verb:
                    window = "\n".join(lines[n - 1:n + 2])   # options object may be on a later line
                    next_call = _TS_CALL_RE.search(window, m.end())
                    if next_call:
                        window = window[:next_call.start()]  # never borrow a later call's options
                    mm = _TS_METHOD_RE.search(window)
                    verb = mm.group("m").upper() if mm else "GET"
                # Read on the COLLAPSED expression, never the raw source text: `${API_HOST}` and
                # `"https://" + host + "/x"` are not hostnames, and host_of on the raw argument
                # reported the interpolation and the concatenation operator as the company being
                # called. Same reasoning as the path half two branches down.
                collapsed = _collapse(url)
                host = host_of(collapsed)
                if own_hosts_norm is None:
                    # No orientation: today's behaviour exactly, host embedded in the path and all.
                    canonical = canon_path(_template(url))
                elif host and not is_plausible_host(host):
                    # The host is in a config value or a variable, not in this file. We cannot say
                    # whose server this is, so we say nothing and read it as an un-oriented call —
                    # and record the gap, because an unmatchable seam that nobody flagged is exactly
                    # the silence the skip list exists to break. Only reported here, under an
                    # orientation: without one this shape is not a gap in anything we claimed.
                    note_skip(skipped, part, path.relative_to(root), "no-extractor-for-construct",
                              _UNKNOWN_HOST_DETAIL.format(collapsed), n)
                    canonical = canon_path(_template(url))
                elif host and not _host_is_own(host, own_hosts_norm):
                    # Somebody else's API. Recorded so it is visible, never matched against this solution's routes.
                    out.append(Site(part=part, role="consumes", kind="external",
                                    canonical=host + canon_path(collapsed),
                                    method=verb, file=_rel(path, root), line=n, parsed=False))
                    continue
                elif host:
                    # A real scheme naming one of our own hosts: the collapse happened FIRST, and
                    # canon_path then strips the still-intact scheme+host — canon_path(url) directly
                    # would embed any "+ expr +" concatenation text verbatim in the canonical.
                    canonical = canon_path(collapsed)
                else:
                    # Relative, or a base-url variable with no scheme at all: ours by definition.
                    canonical = canon_path(_template(url))
                out.append(Site(part=part, role="consumes", kind="http",
                                canonical=canonical,
                                method=verb, file=_rel(path, root), line=n, parsed=False))
            rm = _TS_ROUTE_RE.search(line)
            if rm:
                out.append(Site(part=part, role="produces", kind="http",
                                canonical=canon_path(rm.group("uri")), method=rm.group("verb").upper(),
                                file=_rel(path, root), line=n, parsed=False))
    return out


class _PyVisitor(ast.NodeVisitor):
    """Client calls (httpx/requests/aiohttp) become consumers; nothing else is guessed at."""

    CLIENTS = {"httpx", "requests", "aiohttp", "session", "client"}

    def __init__(self):
        self.found: list[tuple[str, str, int]] = []      # (method, template, line)

    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr.lower() in _VERBS and node.args:
            owner = func.value
            name = owner.id if isinstance(owner, ast.Name) else getattr(owner, "attr", "")
            if str(name).lower() in self.CLIENTS:
                url = _const_url(node.args[0])
                if url:
                    self.found.append((func.attr.upper(), url, node.lineno))
        self.generic_visit(node)


def _const_url(node: ast.AST) -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):                  # f"{BASE}/api/jobs/{job_id}"
        parts = []
        for v in node.values:
            if isinstance(v, ast.Constant) and isinstance(v.value, str):
                parts.append(v.value)
            else:
                parts.append("{}")
        return "".join(parts)
    return ""


def _py_sites(part: str, root: Path, skipped: list[Skip] | None = None,
              build_dirs: list[str] | None = None, own_hosts: list[str] | None = None) -> list[Site]:
    own_hosts_norm = _own_hosts(own_hosts)
    out: list[Site] = []
    for path, text in _walk(root, {".py"}, part, skipped, build_dirs):
        for n, line in enumerate(text.splitlines(), start=1):
            m = _PY_ROUTE_RE.search(line)
            if m:
                out.append(Site(part=part, role="produces", kind="http",
                                canonical=canon_path(m.group("uri")), method=m.group("verb").upper(),
                                # regex over raw text, not the AST — same honesty as the TS side
                                file=_rel(path, root), line=n, parsed=False))
        try:
            tree = ast.parse(text)
        except SyntaxError as exc:
            note_skip(skipped, part, path.relative_to(root), "syntax",
                      f"python parse failed: {exc.msg}", exc.lineno or 0)
            continue
        visitor = _PyVisitor()
        visitor.visit(tree)
        for method, url, line in visitor.found:
            # _const_url already resolves an f-string's dynamic parts to {} at the AST level, so a
            # written scheme survives here intact — no textual concatenation to collapse first, unlike
            # the TS side. What it does NOT give is a readable host: f"https://{settings.HOST}/x"
            # arrives as "https://{}/x", which is why the plausibility gate is needed on both sides.
            host = host_of(url)
            if own_hosts_norm is None:
                # No orientation: today's behaviour exactly, host embedded in the path and all.
                canonical = canon_path(_template(url))
            elif host and not is_plausible_host(host):
                # The host lives in a setting, not in this file — unknowable here. Read it as an
                # un-oriented call and report the gap instead of naming a third party after an
                # f-string placeholder. See the TS branch for why this is only reported when
                # oriented.
                note_skip(skipped, part, path.relative_to(root), "no-extractor-for-construct",
                          _UNKNOWN_HOST_DETAIL.format(url), line)
                canonical = canon_path(_template(url))
            elif host and not _host_is_own(host, own_hosts_norm):
                # Somebody else's API. Recorded so it is visible, never matched against this solution's routes.
                out.append(Site(part=part, role="consumes", kind="external",
                                canonical=host + canon_path(url), method=method,
                                file=_rel(path, root), line=line, parsed=True))
                continue
            elif host:
                canonical = canon_path(url)
            else:
                canonical = canon_path(_template(url))
            out.append(Site(part=part, role="consumes", kind="http",
                            canonical=canonical, method=method,
                            file=_rel(path, root), line=line, parsed=True))
    return out


def extract(part: str, root: str | Path, *, own_hosts: list[str] | None = None,
            skipped: list[Skip] | None = None, build_dirs: list[str] | None = None) -> list[Site]:
    root = Path(root)
    return (_ts_sites(part, root, skipped, build_dirs, own_hosts)
            + _py_sites(part, root, skipped, build_dirs, own_hosts))
