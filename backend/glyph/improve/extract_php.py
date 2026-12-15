"""Laravel route producers. `php artisan route:list --json` is the application's OWN answer, so it is
authoritative and marked parsed=True; parsing routes/*.php is the fallback for a checkout whose PHP
environment will not run, and says so by marking parsed=False.

Running artisan BOOTS the user's Laravel application — service providers, .env, database
connections. That is a side effect nobody asked for when they clicked "Scan", so it never happens
implicitly: extract() with no `artisan` callable reads files only. The caller must pass one, and
`default_artisan` is the one that shells out. The gate is in code, not in a habit."""
from __future__ import annotations

import fnmatch
import json
import re
import subprocess
from pathlib import Path

from glyph.knowledge.integrations import Site, Skip, canon_path, note_skip

_ROUTE_RE = re.compile(
    r"""Route::(?P<verb>get|post|put|patch|delete|options)\s*\(\s*['"](?P<uri>[^'"]+)['"]""",
    re.IGNORECASE)
_ARTISAN_TIMEOUT = 20


def _prefix_for(rel: str, path_prefixes: list[dict] | None) -> str:
    """The prefix a framework serves this declaring file under, or "" when none applies.

    Laravel declares `Route::get('rendernode/get-queue/{id}')` in routes/api*.php and
    RouteServiceProvider serves it at /api/rendernode/get-queue/{id}. Nothing in the file says so,
    which is why this comes from the orientation rather than from a regex."""
    for rule in (path_prefixes or []):
        if not isinstance(rule, dict):
            continue
        for glob in _globs(rule.get("files")):
            if fnmatch.fnmatch(rel, glob):
                return str(rule.get("prefix") or "")
    return ""


def _globs(files) -> list[str]:
    """The patterns a `files` value names — one, or several.

    `files` is documented to the model as a single glob, and a model that reads
    `RouteServiceProvider` answers just as naturally with the LIST of route files it found there.
    Both are honest answers to the question asked, so both are accepted here.

    This is deliberately liberal because the failure is SILENT and expensive. A rule that matches
    nothing is indistinguishable from a repository that has no prefix, so nothing surfaces — while
    on a real solution it stripped `/api` from 20 producers, turned the 20 callers of those routes
    into "used but nothing serves it", and hid 20 genuine seams. Refusing the list at the tool
    boundary would only move the loss earlier; reading it is what recovers the fact."""
    if isinstance(files, (list, tuple)):
        return [str(f) for f in files if str(f)]
    text = str(files or "").strip()
    if not text:
        return []
    if text.startswith("["):
        try:
            parsed = json.loads(text)
        except ValueError:
            return [text]        # looked like a list, is not one — treat as the literal glob
        if isinstance(parsed, list):
            return [str(f) for f in parsed if str(f)]
    return [text]


def default_artisan(root: Path) -> str | None:
    """Ask the application itself for its routes. Opt-in only — see the module docstring.

    An argument list (never a shell string), cwd scoped to the part, output captured, a hard
    timeout, and stdin closed so a command that decides to prompt fails fast instead of hanging
    until the timeout. Every failure returns None, which puts the caller back on file parsing."""
    if not (root / "artisan").is_file():
        return None
    try:
        proc = subprocess.run(["php", "artisan", "route:list", "--json"], cwd=str(root),
                              capture_output=True, stdin=subprocess.DEVNULL,
                              timeout=_ARTISAN_TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        return None
    return proc.stdout.decode(errors="replace") if proc.returncode == 0 else None


def _from_artisan(part: str, payload: str, skipped: list[Skip] | None = None) -> list[Site]:
    try:
        rows = json.loads(payload)
    except (json.JSONDecodeError, TypeError) as exc:
        note_skip(skipped, part, "artisan route:list", "syntax",
                  f"the application's own route list did not parse as JSON: {exc}")
        return []
    out: list[Site] = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):     # a malformed payload must not take the whole scan down
            note_skip(skipped, part, "artisan route:list", "syntax",
                      f"a route entry was {type(row).__name__}, not an object")
            continue
        uri = str(row.get("uri") or "")
        for verb in str(row.get("method") or "").split("|"):
            verb = verb.strip().upper()
            if not verb or verb == "HEAD":          # HEAD is Laravel's echo of GET, not a route
                continue
            out.append(Site(part=part, role="produces", kind="http", canonical=canon_path(uri),
                            method=verb, file="artisan route:list", line=0, parsed=True))
    return out


def _from_files(part: str, root: Path, path_prefixes: list[dict] | None = None) -> list[Site]:
    out: list[Site] = []
    for path in sorted((root / "routes").glob("*.php")) if (root / "routes").is_dir() else []:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        rel = str(path.relative_to(root)).replace("\\", "/")
        prefix = _prefix_for(rel, path_prefixes)
        for n, line in enumerate(text.splitlines(), start=1):
            m = _ROUTE_RE.search(line)
            if m:
                uri = m.group("uri")
                canonical = canon_path(prefix.rstrip("/") + "/" + uri.lstrip("/")) if prefix else canon_path(uri)
                out.append(Site(part=part, role="produces", kind="http",
                                canonical=canonical,
                                method=m.group("verb").upper(),
                                file=rel,
                                line=n, parsed=False))
    return out


def extract(part: str, root: str | Path, *, artisan=None,
            skipped: list[Skip] | None = None, path_prefixes: list[dict] | None = None) -> list[Site]:
    root = Path(root)
    # No callable means no subprocess. Booting the user's app is opt-in, never a default.
    payload = artisan(root) if artisan else None
    if payload:
        sites = _from_artisan(part, payload, skipped)
        if sites:
            return sites
    return _from_files(part, root, path_prefixes)
