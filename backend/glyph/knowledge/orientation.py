"""What a part's repository actually is — how its paths resolve, where its build output lives, which
hosts are its own — stored per part with the evidence each claim rests on.

The deterministic extractors have no way to know that Laravel prefixes `routes/api*.php` with `/api`,
or that `out/_next/` is build output rather than source. Measured cost of not knowing: 0 of 30 real
HTTP calls matched across four repositories. This is where that knowledge lives.

Layer-pure: no glyph.agent.* import, and no model. A human writes this by hand today; a diagnostic
agent run writes it in sub-project 2, and marks `source="derived"` when it does.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path


@dataclass
class Evidence:
    """A file a claim was derived from, with the content hash it was derived at."""
    path: str                      # part-relative
    sha: str

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Evidence":
        if not isinstance(d, dict):
            raise TypeError(f"Evidence.from_dict expected dict, got {type(d).__name__}")
        return cls(path=d.get("path", ""), sha=d.get("sha", ""))


@dataclass
class Orientation:
    part: str
    #: [{"files": "routes/api*.php", "prefix": "/api"}] — a glob over part-relative paths, and the
    #: prefix the framework serves those declarations under.
    path_prefixes: list[dict] = field(default_factory=list)
    #: Directory names that hold build output rather than source, on top of the shared skip set.
    build_dirs: list[str] = field(default_factory=list)
    #: Hosts belonging to this solution. A call to any other host is a third party, not a broken seam.
    own_hosts: list[str] = field(default_factory=list)
    evidence: list[Evidence] = field(default_factory=list)
    note: str = ""
    #: "declared" (a human wrote it) | "derived" (a diagnostic run produced it)
    source: str = "declared"
    #: False while a diagnostic run is still working through this part. It writes incrementally, so a
    #: run that was stopped, timed out or died mid-way KEEPS what it verified and is retried; only the
    #: run's last call sets this True. Defaults True so every hand-written and pre-existing
    #: orientation counts as explained and never re-qualifies for a run.
    complete: bool = True
    #: `situation_fingerprint` of the signal list this row was written FOR, and empty on every row
    #: that rests on something more durable than one scan's signals.
    #:
    #: It is set on exactly one kind of row: the free "nothing here needed explaining" record that
    #: `maybe_diagnose` writes without spending a run, on the strength of gate 2 reading empty at
    #: that moment. That is a solution-wide measurement, and it moves when a NEIGHBOUR's claim moves
    #: — so what such a row can honestly silence is the SITUATION it was written for, not the part
    #: forever. Gate 1 reopens when the fingerprint no longer matches.
    #:
    #: Deliberately NOT set by `save_orientation`: a run's conclusion rests on files it read in the
    #: repository, not on one scan's signal list, and §1.5 says a run that reaches a conclusion stops
    #: the part firing again. `save_orientation` rebuilds the row field by field, so a row that gains
    #: a real claim drops back to "" — it has stopped being a situation-silencer.
    situation: str = ""

    def to_dict(self) -> dict:
        return {**asdict(self), "evidence": [e.to_dict() for e in self.evidence]}

    @classmethod
    def from_dict(cls, d: dict) -> "Orientation":
        if not isinstance(d, dict):
            raise TypeError(f"Orientation.from_dict expected dict, got {type(d).__name__}")
        return cls(part=d["part"],
                   path_prefixes=list(d.get("path_prefixes") or []),
                   build_dirs=list(d.get("build_dirs") or []),
                   own_hosts=list(d.get("own_hosts") or []),
                   evidence=[Evidence.from_dict(e) for e in (d.get("evidence") or [])],
                   note=d.get("note", ""),
                   source=d.get("source", "declared"),
                   complete=bool(d.get("complete", True)),
                   situation=str(d.get("situation") or ""))


class OrientationStore:
    """JSON in Glyph's own project data dir — an observation about the user's machine, not an
    architectural commitment, so it never dirties their repositories."""

    def __init__(self, project_dir: str):
        self.path = Path(project_dir) / "orientation.json"

    def load(self) -> dict[str, Orientation]:
        if not self.path.is_file():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        # Guard the envelope: data must be a dict
        if not isinstance(data, dict):
            return {}
        # orientations must be a list
        orientations = data.get("orientations")
        if not isinstance(orientations, list):
            return {}
        out: dict[str, Orientation] = {}
        for d in orientations:
            try:
                o = Orientation.from_dict(d)
            except (KeyError, TypeError, AttributeError):
                continue        # a hand-edited entry missing its part shouldn't blank the whole file
            out[o.part] = o
        return out

    def get(self, part: str) -> Orientation | None:
        return self.load().get(part)

    def save(self, orientation: Orientation) -> None:
        current = self.load()
        current[orientation.part] = orientation
        self._write(current)

    def delete(self, part: str) -> None:
        current = self.load()
        current.pop(part, None)
        self._write(current)

    def _write(self, orientations: dict[str, Orientation]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"version": 1,
                   "orientations": [o.to_dict() for o in orientations.values()]}
        self.path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def sha_of(path: str | Path) -> str:
    """Content hash of one file. Empty string when it cannot be read — which `stale_evidence` then
    reads as changed, because a claim whose evidence vanished is exactly what staleness means."""
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return ""


def confine_evidence(root: str | Path, paths: list[str], *,
                     require_readable: bool = False) -> tuple[list[Evidence], str]:
    """Resolve, confine to `root`, and hash the files a claim rests on.

    The caller names the files; this records what they CONTAINED, so staleness is measured against
    what was actually read rather than what was claimed. An evidence path is untrusted input reaching
    the filesystem — Glyph can be reached over the LAN behind a login — so an absolute path (pathlib
    silently discards the left operand when the right is absolute) or a `../` escape refuses the
    WHOLE write rather than being silently dropped: the caller is told, rather than left thinking an
    out-of-repo claim was recorded.

    `require_readable` is the difference between the two callers. A human writing an orientation by
    hand may legitimately name a file that has since moved — `stale_evidence` then reports it, which
    is the point. A DERIVED orientation may not: `sha_of` returns "" for anything it cannot read and
    `stale_evidence` treats "" as stale, so such a row would be unexplained forever and its part
    would be re-diagnosed on every scan.

    Returns (evidence, error). A non-empty error means nothing should be written."""
    base = Path(root).resolve()
    out: list[Evidence] = []
    for raw in paths:
        raw = str(raw or "").strip()
        if not raw:
            continue
        try:
            resolved = (base / raw).resolve()
        except OSError:
            return [], f"unreadable evidence path: {raw!r}"
        if not (resolved == base or base in resolved.parents):
            return [], f"evidence path escapes the repository: {raw!r}"
        sha = sha_of(resolved)
        if require_readable and not sha:
            return [], f"evidence file could not be read: {raw!r}"
        out.append(Evidence(path=raw, sha=sha))
    return out, ""


def stale_evidence(orientation: Orientation, root: str | Path) -> list[Evidence]:
    """Which of this orientation's claims rest on files that have changed or gone.

    Deliberately returns the entries rather than a boolean: a stale orientation stays usable, and the
    point of reporting it is to say WHICH assumption may no longer hold."""
    root = Path(root).resolve()
    stale = []
    for e in orientation.evidence:
        # A claim whose evidence was never verifiable is stale.
        if e.sha == "":
            stale.append(e)
            continue

        # Resolve the evidence path and verify it stays within root.
        try:
            evidence_path = (root / e.path).resolve()
            # Verify the path is within root by checking if we can compute a relative path.
            evidence_path.relative_to(root)
        except ValueError:
            # Path escapes root.
            stale.append(e)
            continue
        except OSError:
            # Path cannot be resolved (permissions, filesystem errors, etc.).
            stale.append(e)
            continue

        # Compare current hash with recorded hash.
        if sha_of(evidence_path) != e.sha:
            stale.append(e)

    return stale
