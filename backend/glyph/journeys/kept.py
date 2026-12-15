"""Where an ACCEPTED journey lands — the repository's own `.glyph/journeys/`, the one directory
`journeys/model.load_journeys` reads.

`journeys/draft.py`'s module docstring is right that a drafted journey's destination is "a person's
decision, not this module's" — and that decision is exactly what accepting the offer IS. Until the
offer is accepted nothing is written anywhere: the draft is derived from the session's own
`tool_events` at the moment of acceptance, so a pending offer leaves the person's checkout untouched
whether or not they ever answer it.

Writing it anywhere ELSE, though, is worse than not writing it at all. A journey under
`<project_dir>/journeys/` (Glyph's per-project state) has no reader: `load_journeys` looks in
`<repo>/.glyph/journeys/`, and so a person who said "yes, keep it" got `{"ok": true}` for a file
nothing would ever run. A capability nothing can reach is the defect this whole branch exists to
remove, so acceptance writes where saved journeys live and where the runner finds them.

One file per kept journey, written whole via `draft.to_yaml` — the same renderer a hand-written
`.glyph/journeys/*.yaml` is parsed back out of, so a kept journey reads identically to one a person
wrote themselves."""
from __future__ import annotations

import re
from pathlib import Path

from glyph.journeys.draft import to_yaml
from glyph.journeys.model import Journey

__all__ = ["JOURNEY_DIR", "kept_journey_path", "save_kept_journey"]

#: Relative to a repository root — `load_journeys`' own directory, spelled once here.
JOURNEY_DIR = Path(".glyph") / "journeys"

#: Mirrors `observe/record.py`'s `_NAME`: a kept journey's name becomes a filename, so it is
#: restricted to one plain slug rather than sanitised — silently rewriting a name would let two
#: journeys collide on one file.
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def kept_journey_path(root: str, name: str) -> Path:
    """Where a journey called `name` belongs inside the repository at `root`."""
    if not (root or "").strip():
        raise ValueError("a kept journey needs a repository to be kept in")
    if not _NAME.match(name or ""):
        raise ValueError(f"a kept journey name must be a plain slug, not {name!r}")
    return Path(root) / JOURNEY_DIR / f"{name}.yaml"


def save_kept_journey(root: str, journey: Journey) -> Path:
    """Write `journey` whole into `root`'s `.glyph/journeys/` and return where it landed.

    Never called on an empty journey — see the caller (`keep_journey`'s wiring in engine.py): a
    draft with no recoverable step is refused before this is reached, the same direction
    `observe/record.py` refuses an empty recording."""
    path = kept_journey_path(root, journey.name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(to_yaml(journey), encoding="utf-8")
    return path
