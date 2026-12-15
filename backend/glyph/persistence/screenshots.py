"""Screenshots persisted to disk (not SQLite — base64 PNGs are too big for the DB).

Each browser screenshot is saved under GLYPH_HOME/screenshots/<session_id>/<tool_id>.png,
keyed by the tool event it belongs to, so a reopened session can re-show it. Files are
removed when their session is deleted.
"""
from __future__ import annotations

import base64
import shutil
from pathlib import Path

from glyph.config import GLYPH_HOME

_ROOT = Path(GLYPH_HOME) / "screenshots"


def _session_dir(session_id: str) -> Path:
    return _ROOT / session_id


def save_screenshot(session_id: str, tool_id: str, b64: str) -> bool:
    """Write a base64 PNG to disk for later rehydration. Returns False on any error
    (persistence is best-effort — a failed save must never break the run)."""
    try:
        d = _session_dir(session_id)
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{tool_id}.png").write_bytes(base64.b64decode(b64))
        return True
    except Exception:
        return False


def screenshot_path(session_id: str, tool_id: str) -> Path | None:
    """Path to a saved screenshot, or None if it isn't on disk. The tool_id is sanitised
    to a bare filename so it can't escape the session directory."""
    safe = Path(tool_id).name
    p = _session_dir(session_id) / f"{safe}.png"
    return p if p.is_file() else None


def delete_session_screenshots(session_id: str) -> None:
    shutil.rmtree(_session_dir(session_id), ignore_errors=True)
