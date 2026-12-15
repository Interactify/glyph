"""The requirements ledger: every concrete thing the person asked for, traceable to a task.

Scope used to be "complete" when eight fixed dimensions each held one value — one question per
dimension whatever the project's size. On the RTS project that meant seven questions, a 12-task
tree, and "AAA … totalt gennemarbejdet", codex sounds and YuE2 music dropped without a trace. The
ledger is what code can check coverage against: ids allocated here, never by a model; a quote from
the person's own messages for every requirement taken from them.

Knowledge-layer (no glyph.agent imports), like scope.py. Stored beside the scope file:
<project_dir>/requirements/<session>.json with a rendered .md."""
from __future__ import annotations

import json
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

KINDS = ("feature", "quality", "constraint")
SOURCES = ("message", "interview", "proposal")


@dataclass
class Requirement:
    id: str
    area: str
    text: str
    kind: str = "feature"
    source: str = "interview"
    quote: str = ""
    status: str = "active"                 # active | dropped
    covered_by_done: list[str] = field(default_factory=list)
    decision: str = ""                     # the decision question that produced it, if any
    dropped_reason: str = ""


@dataclass
class Area:
    id: str
    name: str
    status: str = "open"                   # open | settled
    settled_by: str = ""                   # user | skip


@dataclass
class Decision:
    area: str
    question: str
    options: list[str]
    recommended: str
    answer: str
    took_recommendation: bool
    by: str                                # user | skip | ""


@dataclass
class Ledger:
    areas: list[Area] = field(default_factory=list)
    requirements: list[Requirement] = field(default_factory=list)
    decisions: list[Decision] = field(default_factory=list)
    confirmed: bool = False
    extracted: bool = False                # the extraction pass has run (success or not)
    extraction_note: str = ""              # said once in chat when the pre-fill failed
    mode: str = "new"                      # new | rest
    phase_stops: bool = True
    approved_nodes: list[str] = field(default_factory=list)
    skip_quote: str = ""                   # the person's words when they stopped the interview
    tree_attempts: int = 0                 # consecutive tree-phase re-entries on the same errors
    # Despite the name, this holds a FINGERPRINT of the last review's unresolved errors (see
    # plan_review.error_fingerprint/advance_tree_attempts) — one entry per problem identity
    # ("code|requirement_id|task_id"), not bare problem codes. A bare code set could not tell
    # "the same requirement is still uncovered" apart from "a different requirement happens to
    # carry the same code", so a planner clearing one uncovered requirement per turn would have
    # read as making no progress at all. Kept as `tree_error_codes` for storage compatibility.
    tree_error_codes: list[str] = field(default_factory=list)
    next_id: int = 1


_WS = re.compile(r"\s+")


def normalise(s: str) -> str:
    return _WS.sub(" ", (s or "").strip()).casefold()


def quote_in(quote: str, messages: list[str]) -> bool:
    """Is `quote` (normalised) a substring of ONE of the person's messages (normalised)?"""
    q = normalise(quote)
    if len(q) < 3:
        return False
    return any(q in normalise(m) for m in messages or [])


def area_id(name: str) -> str:
    s = normalise(name)
    s = re.sub(r"[^\w]+", "-", s, flags=re.UNICODE).strip("-")
    return s or "general"


def open_questions(ledger: Ledger, aid: str) -> list[Decision]:
    return [d for d in ledger.decisions if d.area == aid and not (d.answer or "").strip()]


def ledger_complete(ledger: Ledger) -> bool:
    return bool(ledger.confirmed) and all(a.status == "settled" for a in ledger.areas)


def ledger_summary(ledger: Ledger) -> dict:
    active = [r for r in ledger.requirements if r.status == "active"]
    by_area: dict[str, int] = {}
    for r in active:
        by_area[r.area] = by_area.get(r.area, 0) + 1
    return {"requirements": len(active), "areas": len(ledger.areas),
            "by_area": by_area,
            "by_kind": {k: sum(1 for r in active if r.kind == k) for k in KINDS}}


def _from_dict(d: dict) -> Ledger:
    led = Ledger()
    for k in ("confirmed", "extracted", "extraction_note", "mode", "phase_stops", "approved_nodes",
              "skip_quote", "tree_attempts", "tree_error_codes", "next_id"):
        if k in d:
            setattr(led, k, d[k])
    led.areas = [Area(**{k: v for k, v in a.items() if k in Area.__dataclass_fields__})
                 for a in d.get("areas") or [] if isinstance(a, dict)]
    led.requirements = [Requirement(**{k: v for k, v in r.items()
                                       if k in Requirement.__dataclass_fields__})
                        for r in d.get("requirements") or [] if isinstance(r, dict)]
    led.decisions = [Decision(**{k: v for k, v in x.items() if k in Decision.__dataclass_fields__})
                     for x in d.get("decisions") or [] if isinstance(x, dict)]
    return led


class LedgerStore:
    def __init__(self, project_dir: str):
        self.root = Path(project_dir) / "requirements"

    def path(self, slug: str) -> Path:
        return self.root / f"{slug}.json"

    def exists(self, slug: str) -> bool:
        return self.path(slug).is_file()

    def load(self, slug: str) -> Ledger:
        p = self.path(slug)
        if not p.is_file():
            return Ledger()
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except ValueError:
            # Parse failure: quarantine the file before returning empty ledger
            self._quarantine_file(p)
            return Ledger()
        except OSError:
            # Read error (e.g. permission): just return empty ledger, don't rename
            return Ledger()
        # JSON not a dict: quarantine before returning empty ledger
        if not isinstance(data, dict):
            self._quarantine_file(p)
            return Ledger()
        return _from_dict(data)

    def _quarantine_file(self, path: Path) -> None:
        """Rename a corrupted file to .json.corrupt-<timestamp> for inspection.

        If the timestamp-based name already exists, append a counter (-1, -2, ..., -100).
        This prevents silently overwriting previously quarantined files.
        """
        if not path.is_file():
            return
        try:
            timestamp = int(time.time())
            quarantine = path.with_suffix(f".json.corrupt-{timestamp}")

            # If the base quarantine name exists, try appending a counter
            if quarantine.is_file():
                for counter in range(1, 101):
                    quarantine = path.with_suffix(f".json.corrupt-{timestamp}-{counter}")
                    if not quarantine.is_file():
                        break
                else:
                    # All 100 counter slots are taken; give up and leave the file
                    return

            path.rename(quarantine)
        except OSError:
            # Best-effort: if rename fails, silently continue
            pass

    def save(self, slug: str, ledger: Ledger) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self.path(slug).with_suffix(".json.tmp")
        tmp.write_text(json.dumps(asdict(ledger), indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path(slug))
        self.path(slug).with_suffix(".md").write_text(render_md(ledger), encoding="utf-8")

    def _ensure_area(self, ledger: Ledger, name: str) -> str:
        aid = area_id(name)
        if not any(a.id == aid for a in ledger.areas):
            ledger.areas.append(Area(id=aid, name=(name or "General").strip() or "General"))
        return aid

    def add(self, slug: str, items: list[dict]) -> list[Requirement]:
        """What was newly stored. See `add_reporting_duplicates` for what was skipped."""
        return self.add_reporting_duplicates(slug, items)[0]

    def add_reporting_duplicates(self, slug: str,
                                 items: list[dict]) -> tuple[list[Requirement], list[Requirement]]:
        """(added, duplicates). `duplicates` are the EXISTING requirements a candidate matched, so
        a caller can say "already stored as R7" instead of leaving the model to read a silent
        omission as a failure to store.

        Idempotent: a candidate whose area matches and whose text (whitespace-normalised,
        case-folded) matches an ACTIVE requirement already in the ledger is skipped rather than
        allocating a new id. This is what makes re-running extraction safe — Task 9's
        `plan_project(mode="rest")` resets `extracted=False` on an existing ledger so a paused
        plan can pick up requirements added to the conversation since, and without this the same
        candidates came back as duplicates every time. A DROPPED requirement does not block
        re-adding the same text: a person who dropped it and later restated it means it now."""
        ledger = self.load(slug)
        out: list[Requirement] = []
        dupes: list[Requirement] = []
        for it in items:
            aid = self._ensure_area(ledger, str(it.get("area") or "General"))
            text = str(it.get("text") or "").strip()
            norm_text = normalise(text)
            hit = next((r for r in ledger.requirements
                        if r.area == aid and r.status == "active"
                        and normalise(r.text) == norm_text), None)
            if hit is not None:
                dupes.append(hit)
                continue
            kind = it.get("kind") if it.get("kind") in KINDS else "feature"
            source = it.get("source") if it.get("source") in SOURCES else "interview"
            r = Requirement(id=f"R{ledger.next_id}", area=aid, text=text,
                            kind=kind, source=source, quote=str(it.get("quote") or "").strip(),
                            decision=str(it.get("decision") or ""),
                            covered_by_done=[str(x) for x in it.get("covered_by_done") or []])
            ledger.next_id += 1
            ledger.requirements.append(r)
            out.append(r)
        self.save(slug, ledger)
        return out, dupes

    def update(self, slug: str, rid: str, **fields) -> Requirement | None:
        ledger = self.load(slug)
        for r in ledger.requirements:
            if r.id == rid:
                if "area" in fields and fields["area"]:
                    fields["area"] = self._ensure_area(ledger, fields["area"])
                if "kind" in fields and fields["kind"] not in KINDS:
                    fields.pop("kind")
                for k, v in fields.items():
                    if v is not None and k in ("text", "kind", "area"):
                        setattr(r, k, v)
                self.save(slug, ledger)
                return r
        return None

    def drop(self, slug: str, rid: str, reason: str) -> bool:
        ledger = self.load(slug)
        for r in ledger.requirements:
            if r.id == rid and r.status == "active":
                r.status, r.dropped_reason = "dropped", reason
                self.save(slug, ledger)
                return True
        return False


def render_md(ledger: Ledger) -> str:
    lines = ["# Requirements\n"]
    names = {a.id: a.name for a in ledger.areas}
    for a in ledger.areas:
        lines.append(f"## {a.name} ({a.status}{', defaults taken on skip' if a.settled_by == 'skip' else ''})")
        for r in ledger.requirements:
            if r.area != a.id:
                continue
            mark = "~~" if r.status == "dropped" else ""
            src = f" — “{r.quote}”" if r.quote else f" — ({r.source})"
            lines.append(f"- {mark}**{r.id}** [{r.kind}] {r.text}{mark}{src}")
        lines.append("")
    skipped = [d for d in ledger.decisions if d.by == "skip"]
    if skipped:
        lines.append("## Defaults taken when you skipped the rest of the questions")
        lines += [f"- {names.get(d.area, d.area)}: {d.question} → {d.answer}" for d in skipped]
    return "\n".join(lines) + "\n"
