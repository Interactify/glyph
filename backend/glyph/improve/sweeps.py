"""Sweep markers — an operator's explicit "I have dealt with this pile" for a STOCK scan category.

`bugfix` (ruff) and `security` (bandit) scan the WHOLE tree every time and report a finite backlog
that already exists in the code. Without a marker, fixing 25 of 4,000 findings just lets the next 25
through forever — the board looks like it keeps discovering new problems when it is rolling one
static pile forward. A sweep marker records the commit at which an operator declared that pile dealt
with; findings in files unchanged since that commit are then suppressed, and findings in files
touched since are reported normally.

This module is pure: it owns the on-disk marker file and the suppression predicate, nothing else.
It runs no git and does no scanning — the caller (server.py) verifies the marker's commit still
exists and supplies the changed-file set; `is_swept` only ever consults what it is handed.

A project is often several repositories (`glyph.knowledge.improve.Proposal.part`, `scan_solution`'s
`parts`) and a commit sha only ever identifies a state in ONE of them, so a marker is keyed by
`(part, category)`, not category alone — the same reason `_proposal_id` (scan.py) appends `part`:
"two parts of one solution routinely produce the same key". `part == ""` is the single-repository
case, which is also what a marker written before part-keying existed is read as (see `SweepStore.load`).

Storage lives beside proposals.json, in the project's improve/ directory, so deleting that directory
to start over un-sweeps everything along with everything else it resets — there is no separate place
that remembers a sweep once the directory is gone.

The marker is set ONLY by an explicit human action (see server.py's sweep endpoint) — never
automatically, and in particular never because a scan category came back empty. A scanner that
failed to run also returns nothing; auto-marking on an empty result would declare a pile clean that
nobody looked at. Same principle as scan.py's ScanRun.failed: a scan that did not happen is a
refusal to judge, not a pass."""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

#: The two verifiable-tier categories that are a FINITE pile in existing code, as opposed to
#: `dependencies` (npm/pip/yarn advisories) and `build` (does it compile) — those carry genuinely
#: new information from outside on every run and must never be swept. `is_swept` refuses any other
#: category even if a caller mistakenly hands it one, so this restriction holds regardless of what
#: sits in the marker file or in a caller-supplied changed-file map.
STOCK_CATEGORIES = {"bugfix", "security"}


@dataclass
class SweepMarker:
    category: str
    commit: str
    part: str = ""
    swept_at: str = ""


def _parse_marker(part: str, category: str, raw: object) -> SweepMarker | None:
    if not isinstance(raw, dict) or not raw.get("commit"):
        return None
    return SweepMarker(category=category, part=part, commit=str(raw["commit"]),
                       swept_at=str(raw.get("swept_at") or ""))


class SweepStore:
    """Per-project ledger of sweep markers, keyed by (part, category), one JSON file next to
    proposals.json."""

    def __init__(self, project_dir: str):
        self.path = Path(project_dir) / "improve" / "sweeps.json"

    def load(self) -> dict[tuple[str, str], SweepMarker]:
        if not self.path.is_file():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        raw = data.get("markers") if isinstance(data, dict) else None
        if not isinstance(raw, dict):
            return {}
        out: dict[tuple[str, str], SweepMarker] = {}
        # Pre-part-keying shape was flat: {category: {commit, swept_at}} — a value dict carrying
        # "commit" directly (rather than another level of category keys) means this file predates
        # parts, so every marker in it names the single-repository case. Reading it as part == ""
        # rather than discarding it matters: the file is one day old, there may be one on disk, and
        # silently dropping a sweep marker un-suppresses a pile with no explanation.
        if any(isinstance(v, dict) and "commit" in v for v in raw.values()):
            for cat, m in raw.items():
                marker = _parse_marker("", cat, m)
                if marker:
                    out[("", cat)] = marker
            return out
        for part, cats in raw.items():
            if not isinstance(cats, dict):
                continue
            for cat, m in cats.items():
                marker = _parse_marker(part, cat, m)
                if marker:
                    out[(part, cat)] = marker
        return out

    def save(self, markers: dict[tuple[str, str], SweepMarker]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        nested: dict[str, dict[str, dict]] = {}
        for (part, cat), m in markers.items():
            nested.setdefault(part, {})[cat] = {"commit": m.commit, "swept_at": m.swept_at}
        self.path.write_text(json.dumps({"markers": nested}, indent=2), encoding="utf-8")

    def set_marker(self, category: str, commit: str, *, part: str = "",
                   swept_at: str = "") -> dict[tuple[str, str], SweepMarker]:
        """Record that `category`'s pile is dealt with, IN `part` (the single repository, "", when
        the project has none), as of `commit`. Only ever called from the explicit human-action
        endpoint — see the module docstring for why this must never happen on its own."""
        if category not in STOCK_CATEGORIES:
            raise ValueError(f"sweep markers are only for {sorted(STOCK_CATEGORIES)}, not {category!r}")
        if not commit:
            raise ValueError("a sweep marker needs a commit")
        markers = self.load()
        markers[(part, category)] = SweepMarker(category=category, part=part, commit=commit,
                                                 swept_at=swept_at or _now())
        self.save(markers)
        return markers

    def clear_marker(self, category: str, *, part: str = "") -> dict[tuple[str, str], SweepMarker]:
        """Undo a sweep: drop the (part, category) marker so every finding in it reports normally
        again, the same as if it had never been swept. The only way to see a marker exists today is
        this store (and the endpoints built on it) — there is deliberately no "auto-expire"; a
        marker lives until a human clears it or the whole improve/ directory is reset."""
        markers = self.load()
        markers.pop((part, category), None)
        self.save(markers)
        return markers


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def is_swept(category: str, file: str, part: str,
            changed_files: dict[tuple[str, str], set[str]] | None) -> bool:
    """True when a finding in `file`, in `category`, found in `part` (the repository — "" for the
    single-repository case), should be suppressed.

    `changed_files` maps a (part, STOCK category) pair to the set of file paths touched since THAT
    part's marker's commit — built by the caller from `git diff --name-only <marker>`, run in that
    part's own repository, since a marker's commit only ever resolves in the ONE repository it was
    recorded against. A pair is absent from the map whenever there is no marker for it, OR its
    marker named a commit that no longer resolves there (a rebased/GC'd sha, or — for a solution — a
    marker recorded against a DIFFERENT part) — both mean "behave as if unswept", and this function
    treats a missing key and an explicit None identically, so a bad or foreign ref degrades to
    reporting everything rather than a KeyError or, worse, being read as an empty "nothing changed"
    set that would suppress every finding in the category.

    `category not in STOCK_CATEGORIES` is refused outright: `dependencies` and `build` must never be
    suppressed, even if a marker or a changed-file entry exists under one of those names by mistake.

    A finding with no `file` (a whole-project finding) is never suppressed — there is nothing to
    compare against "changed since", so guessing would risk hiding it behind an unrelated marker
    forever."""
    if category not in STOCK_CATEGORIES:
        return False
    if not changed_files:
        return False
    changed = changed_files.get((part, category))
    if changed is None:
        return False
    if not file:
        return False
    # `sources.py`'s `_rel` falls back to the RAW (often absolute) path when a finding's file sits
    # outside the scanned root, because it cannot be expressed relative to it. That fallback path can
    # never appear in `changed` (every entry there is root-relative, by construction), so comparing
    # them would ALWAYS read as "not changed" — suppressing it not because anyone verified nothing
    # changed, but because the two representations can never match. Refuse to guess, the same as an
    # unlocated finding: nothing to genuinely compare against "changed since".
    if file.startswith("/"):
        return False
    return file not in changed
