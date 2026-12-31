"""Screenshots persisted to disk (not SQLite — base64 PNGs are too big for the DB).

Each browser screenshot is saved under GLYPH_HOME/screenshots/<session_id>/<tool_id>.png,
keyed by the tool event it belongs to, so a reopened session can re-show it. Files are
removed when their session is deleted.
"""
from __future__ import annotations

import base64
import re
import shutil
from pathlib import Path

from glyph.config import GLYPH_HOME

_ROOT = Path(GLYPH_HOME) / "screenshots"
_SAFE_ID = re.compile(r"[A-Za-z0-9_-]+")


def _session_dir(session_id: str) -> Path | None:
    # Session ids are generated as UUID hex, but keep the same single-component
    # rule as the video store: never let an id name a parent or another path.
    if not _SAFE_ID.fullmatch(session_id or ""):
        return None
    return _ROOT / session_id


def save_screenshot(session_id: str, tool_id: str, b64: str) -> bool:
    """Write a base64 PNG to disk for later rehydration. Returns False on any error
    (persistence is best-effort — a failed save must never break the run)."""
    try:
        d = _session_dir(session_id)
        if d is None:
            return False
        d.mkdir(parents=True, exist_ok=True)
        safe = Path(tool_id).name
        (d / f"{safe}.png").write_bytes(base64.b64decode(b64))
        return True
    except Exception:
        return False


def screenshot_path(session_id: str, tool_id: str) -> Path | None:
    """Path to a saved screenshot, or None if it isn't on disk. The tool_id is sanitised
    to a bare filename so it can't escape the session directory."""
    safe = Path(tool_id).name
    d = _session_dir(session_id)
    if d is None:
        return None
    p = d / f"{safe}.png"
    return p if p.is_file() else None


def delete_session_screenshots(session_id: str) -> None:
    d = _session_dir(session_id)
    if d is not None:
        shutil.rmtree(d, ignore_errors=True)
