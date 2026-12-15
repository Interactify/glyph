"""The project brief, as a file you can open.

The brief is the goal every task is measured against — on a real six-day run, 6,472 characters of
PROJECT / GOAL / CONTROLS injected into all 95 sub-agents. It lived only in a database row, so the
person whose project it was could not read it, correct it, or tell whether it was being followed.
The content was never the problem; it was not a file.

The database stays the store. This is the face: written whenever the brief is set, and read back in
preference to the row — because a file that differs from the row means a human edited it, and the
human is right. Every failure here is swallowed: the goal must never be the thing that breaks a run.
"""
from __future__ import annotations

import os

BRIEF_FILENAME = "BRIEF.md"

_HEADER = (
    "<!-- Written by Glyph. This is the brief every task is built against.\n"
    "     Edit it freely — your version wins over Glyph's stored copy the next time a task runs. -->\n\n"
)


def _path(work_dir: str | None) -> str | None:
    return os.path.join(str(work_dir), BRIEF_FILENAME) if work_dir else None


def write_brief(work_dir: str | None, text: str) -> None:
    """Put the brief where it can be read. An empty brief leaves an existing file alone — a blank
    row is not an instruction to erase a goal someone may have written by hand."""
    p = _path(work_dir)
    if not p or not (text or "").strip():
        return
    try:
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(_HEADER + text.strip() + "\n")
    except OSError:
        pass          # the face is a convenience; the store is the store


def read_brief(work_dir: str | None, stored: str) -> str:
    """The brief in force: the file when it holds something, else the stored copy.

    A blank or unreadable file falls back rather than winning — a half-saved edit must not delete
    the project's goal for every task that follows it."""
    p = _path(work_dir)
    if not p:
        return stored
    try:
        with open(p, encoding="utf-8") as fh:
            body = fh.read()
    except OSError:
        return stored
    for marker in ("-->\n", "-->"):
        if marker in body:
            body = body.split(marker, 1)[1]
            break
    return body.strip() or stored
