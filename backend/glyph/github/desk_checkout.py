"""The issue desk's own copy of a repository: the newest `origin/<branch>`, fetched fresh for every
investigation, in a folder Glyph owns (`<home>/desk/<slug>`).

Never the person's checkout. An investigation runs the repository's tests and starts its app; in the
person's working tree that writes caches and build output into their work, and a permalink to their
unpushed state points at nothing on GitHub. In a copy Glyph owns, both problems are gone: the copy
is reset to exactly what GitHub has, and every permalink names a commit GitHub has.

Ignored files (node_modules, vendor) are kept between runs (`clean -fd`, not `-fdx`), so a run does
not reinstall the world each time."""
from __future__ import annotations

import os
import re


class DeskCheckoutError(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


async def desk_checkout(manager, repo: dict, branch: str, *, home: str, sub: str = "") -> tuple[str, str]:
    """Return `(path, sha)` of a fresh copy of `origin/<branch>`, or raise DeskCheckoutError.

    `sub` names a copy of its own beside the investigation's (`<slug>--fix-3`): a fix or a test keeps
    its tree while the next investigation resets the shared one — and a folder INSIDE that clone
    would be wiped by its `clean -fd`."""
    if not branch:
        raise DeskCheckoutError("no branch is chosen for this repository")
    path = os.path.join(home, "desk", repo["slug"] + (f"--{sub}" if sub else ""))
    if not os.path.isdir(os.path.join(path, ".git")):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        rc, _out, err = await manager._git_auth(None, "clone", "--no-checkout", repo["url"], path, url=repo["url"])
        if rc != 0:
            raise DeskCheckoutError(f"could not clone {repo['slug']}: {err.strip()}")
    rc, _out, err = await manager._git_auth(path, "fetch", "origin", branch, url=repo["url"])
    if rc != 0:
        raise DeskCheckoutError(f"could not fetch branch {branch!r} of {repo['slug']}: {err.strip()}")
    for args in (("checkout", "--detach", "--force", "FETCH_HEAD"),
                 ("reset", "--hard", "FETCH_HEAD"),
                 ("clean", "-fd")):
        rc, _out, err = await manager._git(path, *args)
        if rc != 0:
            raise DeskCheckoutError(f"could not prepare the copy ({' '.join(args)}): {err.strip()}")
    rc, sha, err = await manager._git(path, "rev-parse", "HEAD")
    if rc != 0 or not sha.strip():
        raise DeskCheckoutError(f"could not read the copy's commit: {err.strip()}")
    return path, sha.strip()


#: (lockfile, the folder it fills, the install command). The repository's own lockfile decides; a
#: fresh copy has no node_modules/vendor, and without them every check fails on "command not found"
#: — which the model could then quote as evidence that the tests fail.
_INSTALLS = (("package-lock.json", "node_modules", "npm ci"),
             ("pnpm-lock.yaml", "node_modules", "pnpm install --frozen-lockfile"),
             ("yarn.lock", "node_modules", "yarn install --frozen-lockfile"),
             ("composer.lock", "vendor", "composer install --no-interaction"))
INSTALL_TIMEOUT_S = 900


async def prepare_dependencies(path: str, *, run=None) -> str:
    """Install the copy's dependencies when their folder is missing; a note for the run ('' = none).

    Once per copy: ignored folders survive between runs (`clean -fd`), so later runs skip it — which is
    why a failed install takes away what it left of the folder, or it would never be tried again.
    npm's strict peer check refuses lockfiles older npm wrote without complaint (ERESOLVE); npm's own
    advice is `--legacy-peer-deps`, tried once, and the note says it was needed."""
    import asyncio
    import shutil
    if run is None:
        from glyph.tools.captured import run_shell_captured as run
    notes = []
    done: set[str] = set()
    for lock, folder, cmd in _INSTALLS:
        if folder in done or not os.path.isfile(os.path.join(path, lock)) \
                or os.path.isdir(os.path.join(path, folder)):
            continue
        done.add(folder)
        attempts = [cmd] + ([f"{cmd} --legacy-peer-deps"] if cmd.startswith("npm ") else [])
        for i, attempt in enumerate(attempts):
            try:
                async with asyncio.timeout(INSTALL_TIMEOUT_S):
                    code, output = await run(attempt, cwd=path)
            except TimeoutError:
                code, output = None, ""
            if code == 0:
                why = " (the lockfile's peer versions conflict under npm's strict check)" if i else ""
                notes.append(f"dependencies installed with `{attempt}`{why}")
                break
            shutil.rmtree(os.path.join(path, folder), ignore_errors=True)
            if code is None:
                notes.append(f"`{attempt}` timed out after {INSTALL_TIMEOUT_S}s")
                break
            if i + 1 < len(attempts) and "ERESOLVE" in (output or ""):
                continue
            notes.append(f"`{attempt}` failed ({failure_line(output)[:200]}) — checks may fail for that "
                         "reason, not the issue's")
            break
    return "; ".join(notes)


_NOISE = re.compile(r"complete log of this run|_logs/|^npm (?:error|ERR!)\s*$|^npm (?:error|ERR!) code\b",
                    re.IGNORECASE)
_ERROR_LINE = re.compile(r"^(?:npm (?:error|ERR!)|error\b|\[[\w\\]*Exception\]|fatal\b|Your requirements)",
                         re.IGNORECASE)


def failure_line(output: str) -> str:
    """The line that says what went wrong — not the pointer to a log file most installers end on."""
    lines = [ln.strip() for ln in (output or "").splitlines() if ln.strip()]
    hits = [ln for ln in lines if _ERROR_LINE.match(ln) and not _NOISE.search(ln)]
    if hits:
        return hits[0]
    return next((ln for ln in reversed(lines) if not _NOISE.search(ln)), "")
