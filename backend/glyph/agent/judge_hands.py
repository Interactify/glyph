"""What a verifier changed in the work it judged — read from the work's bytes, before and after.

`VERIFIER_DISABLED` has said "a judge does not make files" since the verifier existed; it removed
`image` and `video` and nothing else. On the verify bench (2026-11-15) Qwen3.8-Flash-Next met a
delivery that broke three tests and one that only marked the bug with a comment, fixed both itself,
and APPROVED its own fix. The worker's report was still false; the person would have read "approved".

The verifier's `files` is locked (engine: `lock_report_only`); this is for the shell, which it keeps
because its playbook runs the tests and stashes the work for a baseline. So the comparison is of
content, never of timestamps — a `git stash push -u` and `pop` puts the same bytes back with new ones
— and a file that is new and untracked is not the verifier's change: running tests makes caches
(`__pycache__`, `.pytest_cache`). What is watched: every tracked file that is uncommitted, every file
the run itself wrote, and HEAD. A clean tracked file that becomes uncommitted shows up in the second
picture, so nothing tracked escapes.

It names; it never puts anything back. A background sub-agent can write in the same checkout while the
verifier runs, and putting the work back would overwrite its work. Outside a git repository nothing is
known and nothing is said.
"""
from __future__ import annotations

import hashlib
import os
from typing import Iterable

from glyph.agent.repo_state import _git, _toplevel

#: Most entries one repository's picture reads (beyond it the rest are not watched).
_ENTRY_CAP = 2000
#: A file larger than this is compared by size and mtime, not read.
_READ_CAP = 8 * 1024 * 1024


def _digest(path: str) -> str:
    try:
        st = os.stat(path)
    except OSError:
        return "gone"
    if not os.path.isfile(path):
        return "not-a-file"
    if st.st_size > _READ_CAP:
        return f"big:{st.st_size}:{st.st_mtime_ns}"
    h = hashlib.sha1()
    try:
        with open(path, "rb") as f:
            for block in iter(lambda: f.read(1 << 20), b""):
                h.update(block)
    except OSError:
        return "unreadable"
    return h.hexdigest()


def _tracked_uncommitted(top: str) -> list[str] | None:
    out = _git(top, "status", "--porcelain", "-z", "--untracked-files=no")
    if out is None:
        return None
    entries = out.split("\0")
    paths: list[str] = []
    i = 0
    while i < len(entries):
        entry = entries[i]
        i += 1
        if len(entry) < 4:
            continue
        xy, path = entry[:2], entry[3:]
        if xy[0] in "RC" or xy[1] in "RC":
            i += 1                                  # a rename's original name follows
        paths.append(path)
    return paths


def picture(roots: Iterable[str], written: Iterable[str] = (),
            keep: dict[str, dict] | None = None) -> dict[str, dict]:
    """`{top: {"head": sha, "files": {relative path: digest}}}` for every repository among `roots`
    and among the run's own written files' folders. `keep` (an earlier picture): its paths are read
    again too, so a file that left the uncommitted set — committed, or put back — is compared by
    its bytes like any other."""
    written = [os.path.realpath(p) for p in written if p]
    state: dict[str, dict] = {}
    for root in [*roots, *(os.path.dirname(p) for p in written)]:
        top = _toplevel(root or "") if root else None
        if not top or top in state:
            continue
        paths = _tracked_uncommitted(top)
        if paths is None:
            continue
        real_top = os.path.realpath(top)
        paths += [os.path.relpath(p, real_top) for p in written
                  if p.startswith(real_top + os.sep)]
        paths += list(((keep or {}).get(top) or {}).get("files") or {})
        paths = list(dict.fromkeys(paths))[:_ENTRY_CAP]
        head = (_git(top, "rev-parse", "HEAD") or "").strip() or None
        state[top] = {"head": head,
                      "files": {p: _digest(os.path.join(top, p)) for p in paths}}
    return state


def since(before: dict[str, dict], roots: Iterable[str], written: Iterable[str] = ()) -> list[str]:
    """What moved in the work since `before` was taken."""
    return moved(before, picture(roots, written, keep=before))


def moved(before: dict[str, dict], after: dict[str, dict]) -> list[str]:
    """What changed between two pictures, as `<repository>/<path>` lines (and one line per
    repository whose HEAD moved). `after` is taken with `keep=before`, so every path of `before` is
    in it; a path only in `after` was a clean tracked file then and is uncommitted now: an edit."""
    lines: list[str] = []
    for top in list(dict.fromkeys([*before, *after])):
        was, now = before.get(top), after.get(top)
        if was is None or now is None:
            continue
        name = os.path.basename(top.rstrip(os.sep)) or top
        if was["head"] != now["head"]:
            lines.append(f"{name}: a new commit (HEAD moved)")
        old, new = was["files"], now["files"]
        for path in list(dict.fromkeys([*old, *new])):
            if old.get(path) != new.get(path):
                lines.append(f"{name}/{path}")
    return lines


def _listed(lines: list[str]) -> str:
    shown = ", ".join(lines[:6])
    return shown + (f" and {len(lines) - 6} more" if len(lines) > 6 else "")


def void_line(model: str, lines: list[str]) -> str:
    """What the person is told when a verifier approved after changing the work."""
    who = f"the verifier ({model})" if model else "the verifier"
    return (f"Verification does not count — {who} changed the work it was judging "
            f"({_listed(lines)}), so its approval was of its own edit, not of the work that was "
            f"handed over. Those changes are still in the workspace.")


def note(lines: list[str]) -> str:
    """The line beside a rejection from a verifier that changed the work."""
    return (f"Note: the verifier itself changed the work while judging it ({_listed(lines)}); those "
            f"changes are still in the workspace.")
