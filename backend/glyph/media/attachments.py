"""`attachment:<name>` — a file the person attached in THIS conversation, as a path.

documents/attachments.py keeps them under GLYPH_HOME/attachments/<session>/, outside every project;
the run's session decides the folder, so another conversation's cannot be named, and the name is one
plain file name — no separator, no "..", nothing that leaves the folder. Used by the image and video
tools alike."""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Optional

from glyph import config
from glyph.media import gate

_SAFE_ID = re.compile(r"[A-Za-z0-9_-]+")


def attachment_path(name: str) -> Optional[Path]:
    """The attached file `name` of the run's conversation, or None when it names nothing there."""
    session = gate.run_session.get()
    if not _SAFE_ID.fullmatch(session or "") or not name or name in (".", ".."):
        return None
    if "/" in name or "\\" in name or os.sep in name or "\0" in name:
        return None
    root = os.path.realpath(os.path.join(config.GLYPH_HOME, "attachments", session))
    real = os.path.realpath(os.path.join(root, name))
    return Path(real) if real.startswith(root + os.sep) else None
