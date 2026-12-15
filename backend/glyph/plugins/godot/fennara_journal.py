"""The record Fennara does not keep: when its daemon went away, and what Glyph was doing.

Investigated 2026-09-06 after the daemon died mid-run. There is no daemon log — Fennara's `logs/`
directory holds only install/update operation records — no macOS crash report (so it exits rather
than crashing), and nothing in the unified log. So the one place in the world that can observe the
daemon going away is Glyph, which sees it on every failing tool call.

One line per observed fault, append-only, in the app dir. Deliberately NOT the sqlite database: the
only caller is `mcp/adapter.py`, which is handed a manager and nothing else — reaching for a
database handle there would widen a narrow seam for a diagnostic.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone

from glyph import config

#: Rewritten down to the newest half once it passes this. A stuck run can hit a dead daemon on
#: every call, so this must not be able to fill a disk; keeping the newest half means the record
#: covering the incident you are diagnosing is the part that survives.
MAX_BYTES = 512 * 1024


def journal_path() -> str:
    return os.path.join(config.GLYPH_HOME, "fennara-faults.jsonl")


def record(problem: str, *, server: str, tool: str, action: str,
           project_id: str | None = None, detail: str = "") -> None:
    """Append one observed binding fault. Never raises: this is a diagnostic, and a diagnostic that
    can break the tool call it is describing is worse than no diagnostic at all. Every failure —
    unwritable path, full disk, a value that will not serialise — is swallowed on purpose."""
    try:
        entry = {
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "problem": problem,
            "server": server,
            "tool": tool,
            "action": action,
            "project_id": project_id,
        }
        if detail:
            entry["detail"] = detail[:400]
        path = journal_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        _trim(path)
    except Exception:
        pass


def _trim(path: str) -> None:
    """Keep the newest half once the file passes `MAX_BYTES`. Read-rewrite rather than rotate: one
    file is what a person greps, and a second .1 file is a thing to explain."""
    try:
        if os.path.getsize(path) <= MAX_BYTES:
            return
        with open(path, "r", encoding="utf-8") as fh:
            lines = fh.readlines()
        with open(path, "w", encoding="utf-8") as fh:
            fh.writelines(lines[len(lines) // 2:])
    except Exception:
        pass


def read(limit: int = 50) -> list[dict]:
    """The newest `limit` entries, oldest first. Unparseable lines are skipped, never raised on."""
    try:
        with open(journal_path(), "r", encoding="utf-8") as fh:
            lines = fh.readlines()[-limit:]
    except Exception:
        return []
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except Exception:
            continue
    return out
