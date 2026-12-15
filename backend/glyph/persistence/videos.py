"""A session's own copies of its videos, GLYPH_HOME/videos/<session>/<tool call id>.mp4, written by
plugins/video/tool.py beside the screenshots. Ids are checked to a bare name so nothing here can
name a parent directory."""
from __future__ import annotations

import re
import shutil
from pathlib import Path

from glyph import config

#: The ids tool.py writes under (its own _SAFE_ID).
_SAFE_ID = re.compile(r"[A-Za-z0-9_-]+")


def video_path(session_id: str, tool_id: str) -> Path | None:
    if not _SAFE_ID.fullmatch(session_id) or not _SAFE_ID.fullmatch(tool_id):
        return None
    p = Path(config.GLYPH_HOME) / "videos" / session_id / f"{tool_id}.mp4"
    return p if p.is_file() else None


def delete_session_videos(session_id: str) -> None:
    """A deleted conversation takes its clips with it: they are tens of MB each and nothing else
    would ever remove them."""
    if _SAFE_ID.fullmatch(session_id or ""):
        shutil.rmtree(Path(config.GLYPH_HOME) / "videos" / session_id, ignore_errors=True)
