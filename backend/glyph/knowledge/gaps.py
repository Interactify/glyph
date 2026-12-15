"""The gap list: what Glyph could not do on its own, written down by code, in general terms.

A row is never prose a model wrote. Each kind has one fixed sentence (`KINDS`) whose only
placeholders are `{part}` and `{subject}`; `GapStore.record` takes no sentence at all, so a caller
can only say WHICH gap it met and WHERE — the words are the template's. A repeat counts (`times`,
`last_seen`) instead of duplicating, and a gap that stops happening is resolved, never deleted: its
history is part of the record.

Stored per project as `gaps.json` in Glyph's own project dir, with the same atomic write and
corrupt-file quarantine as `ProjectFacts` (a file that fails to parse is kept aside as `.bak`,
`.bak.1`, … and the store reads as empty — never raised, never silently lost).

Layer-pure: no glyph.agent.* imports.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

#: Each kind's one general sentence. Placeholders: `{part}` and `{subject}` only.
KINDS: dict[str, str] = {
    "part_would_not_start":
        "Could not start {part} ({subject}) from its own start instructions.",
    "part_declares_no_start":
        "{part} says nowhere how it starts, so it cannot run with the rest.",
    "service_not_in_test":
        "{part}'s {subject} lives in the person's own containers, so a test run neither starts nor "
        "stops it.",
    "no_address":
        "{part} started but never printed an address, so no test could reach it.",
    "not_carried":
        "{part}'s declaration of how it runs is not committed, so only this checkout has it.",
    "seam_untested":
        "No test crosses the seam {subject}.",
    "seam_test_not_crossing":
        "The test for {subject} passes without {part} running, so it does not prove the seam.",
    "seam_producer_unknown":
        "No part is seen producing {subject}, so its test cannot be proven to cross it.",
    "state_not_measured":
        "Could not measure whether the system works after {subject}.",
    "declaration_ignored":
        "{part}'s declarations in .glyph/ are ignored by git ({subject}), so they cannot be "
        "committed.",
    "live_run_not_allowed":
        "Glyph has no yes to start the project's services in the person's own checkouts, so the "
        "whole system was not tested.",
}

EVIDENCE_LIMIT = 600


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def gap_id(kind: str, part: str, subject: str) -> str:
    return hashlib.sha1(f"{kind}|{part}|{subject}".encode("utf-8")).hexdigest()[:12]


_URL_CREDENTIALS = re.compile(r"(\b[a-z][a-z0-9+.-]*://)([^:/@\s]+):([^@\s]+)@", re.I)
#: A name one of whose `_`-separated segments says it holds a secret: DB_PASSWORD, API_KEY, token.
_SECRET_ASSIGN = re.compile(
    r"\b((?:[A-Za-z0-9]+_)*(?:PASSWORD|PASSWD|PASS|PWD|SECRET|TOKEN|APIKEY|KEY)(?:_[A-Za-z0-9]+)*)"
    r"(\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|[^\s,;]+)", re.I)


def mask_secrets(text: str) -> str:
    """Process output with the credentials in it masked: `scheme://user:pass@` and
    `SOMETHING_KEY=value`-shaped assignments. A dev server that prints its DSN on a failed connect
    must not put a password into the gap list, the Overview, the CLI or a question to the person."""
    text = _URL_CREDENTIALS.sub(lambda m: f"{m.group(1)}{m.group(2)}:***@", text or "")
    return _SECRET_ASSIGN.sub(lambda m: f"{m.group(1)}{m.group(2)}***", text)


def _evidence(text: str) -> str:
    from glyph.tools.captured import shape_tail
    shaped = shape_tail(mask_secrets(str(text or "")), limit=EVIDENCE_LIMIT, line_cap=300)
    return shaped[-EVIDENCE_LIMIT:]


@dataclass
class Gap:
    id: str
    kind: str
    part: str
    subject: str
    sentence: str
    evidence: str
    first_seen: str
    last_seen: str
    times: int
    resolved_at: str
    source: str

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Gap | None":
        try:
            kind = str(d["kind"])
            if kind not in KINDS:
                return None
            part, subject = str(d.get("part") or ""), str(d.get("subject") or "")
            return cls(id=gap_id(kind, part, subject), kind=kind, part=part, subject=subject,
                       # re-rendered from the template, never read back as free text
                       sentence=KINDS[kind].format(part=part, subject=subject),
                       evidence=str(d.get("evidence") or ""),
                       first_seen=str(d.get("first_seen") or ""),
                       last_seen=str(d.get("last_seen") or ""),
                       times=int(d.get("times") or 1),
                       resolved_at=str(d.get("resolved_at") or ""),
                       source=str(d.get("source") or ""))
        except (KeyError, TypeError, ValueError):
            return None


class GapStore:
    """`<project_dir>/gaps.json`: id -> Gap. `on_change` is called after every write that changed a
    row (the server broadcasts `gaps_updated` with it); a listener that raises never loses a row."""

    def __init__(self, project_dir: str | Path, *, on_change: Optional[Callable[[], None]] = None):
        self.on_change = on_change
        self.path = Path(project_dir) / "gaps.json"
        self._bak = self.path.with_name(self.path.name + ".bak")
        self._tmp = self.path.with_name(self.path.name + ".tmp")

    # ---- internals ----------------------------------------------------
    def _quarantine(self) -> None:
        target, n = self._bak, 0
        while target.exists():
            n += 1
            target = self._bak.with_name(f"{self._bak.name}.{n}")
        try:
            self.path.replace(target)
        except OSError:
            pass

    def _load(self) -> dict[str, Gap]:
        if not self.path.is_file():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except OSError:
            return {}
        except ValueError:
            self._quarantine()
            return {}
        if not isinstance(data, dict):
            self._quarantine()
            return {}
        out: dict[str, Gap] = {}
        for raw in data.values():
            gap = Gap.from_dict(raw) if isinstance(raw, dict) else None
            if gap is not None:
                out[gap.id] = gap
        return out

    def _save(self, rows: dict[str, Gap]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._tmp.write_text(json.dumps({k: g.to_dict() for k, g in rows.items()}, indent=2,
                                        ensure_ascii=False), encoding="utf-8")
        self._tmp.replace(self.path)
        if self.on_change is not None:
            try:
                self.on_change()
            except Exception:                      # noqa: BLE001 - the record is written already
                pass

    # ---- public API -----------------------------------------------------
    def record(self, kind: str, *, part: str = "", subject: str = "", evidence: str = "",
               source: str = "") -> Gap:
        """Write down that `kind` happened at `part`/`subject`. The sentence is the kind's
        template; there is deliberately no way to pass one."""
        if kind not in KINDS:
            raise ValueError(f"unknown gap kind: {kind!r}")
        part, subject = str(part or ""), str(subject or "")
        gid = gap_id(kind, part, subject)
        rows = self._load()
        now = _now()
        gap = rows.get(gid)
        if gap is None:
            gap = Gap(id=gid, kind=kind, part=part, subject=subject,
                      sentence=KINDS[kind].format(part=part, subject=subject),
                      evidence=_evidence(evidence), first_seen=now, last_seen=now, times=1,
                      resolved_at="", source=str(source or ""))
        else:
            gap.last_seen = now
            gap.times += 1
            gap.evidence = _evidence(evidence)
            gap.resolved_at = ""
            if source:
                gap.source = str(source)
        rows[gid] = gap
        self._save(rows)
        return gap

    def resolve(self, kind: str, *, part: str = "", subject: str = "", source: str = "") -> bool:
        """Mark an open gap resolved; the row is kept. False when there was nothing open."""
        gid = gap_id(kind, str(part or ""), str(subject or ""))
        rows = self._load()
        gap = rows.get(gid)
        if gap is None or gap.resolved_at:
            return False
        gap.resolved_at = _now()
        if source:
            gap.source = str(source)
        self._save(rows)
        return True

    def open(self) -> list[Gap]:
        rows = [g for g in self._load().values() if not g.resolved_at]
        return sorted(rows, key=lambda g: g.last_seen, reverse=True)

    def resolved(self) -> list[Gap]:
        rows = [g for g in self._load().values() if g.resolved_at]
        return sorted(rows, key=lambda g: g.resolved_at, reverse=True)

    def all(self) -> list[Gap]:
        return self.open() + self.resolved()
