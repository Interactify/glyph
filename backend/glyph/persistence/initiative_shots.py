"""Before/after screenshots for a built initiative, persisted to disk (base64 PNGs are too big for
SQLite). Keyed by (proposal_id, label) under GLYPH_HOME/initiative_shots/<proposal_id>/<label>.png so
the review presentation can show what the feature looks like. Best-effort — a failed save never breaks
the autopilot loop."""
from __future__ import annotations

import base64
import re
import shutil
from pathlib import Path

from glyph.config import GLYPH_HOME

_ROOT = Path(GLYPH_HOME) / "initiative_shots"
_SAFE = re.compile(r"[^a-zA-Z0-9_.-]")


def _dir(proposal_id: str) -> Path:
    return _ROOT / _SAFE.sub("_", proposal_id)


def save_shot(proposal_id: str, label: str, b64: str) -> bool:
    try:
        d = _dir(proposal_id)
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{_SAFE.sub('_', label)}.png").write_bytes(base64.b64decode(b64))
        return True
    except Exception:
        return False


def shot_path(proposal_id: str, label: str) -> Path | None:
    p = _dir(proposal_id) / f"{_SAFE.sub('_', label)}.png"
    return p if p.is_file() else None


def list_shots(proposal_id: str) -> list[str]:
    """Labels stored for this id, sorted. Used to load a set back INTO a model prompt (the gauntlet's
    reference bar), not just to serve one to the browser."""
    try:
        return sorted(p.stem for p in _dir(proposal_id).glob("*.png"))
    except OSError:
        return []


def read_shot_b64(proposal_id: str, label: str) -> str:
    p = shot_path(proposal_id, label)
    if not p:
        return ""
    try:
        return base64.b64encode(p.read_bytes()).decode("ascii")
    except OSError:
        return ""


def delete_shots(proposal_id: str) -> None:
    shutil.rmtree(_dir(proposal_id), ignore_errors=True)
