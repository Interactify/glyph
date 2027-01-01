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
