"""Improvement proposals — the read-only surface of the improvement loop. A Proposal is one
concrete, categorized suggestion derived from a deterministic finding. Stored as a JSON ledger per
project (mirrors knowledge/blueprint.py). Layer-pure: no glyph.agent.* imports."""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from dataclasses import dataclass, field
from pathlib import Path

# --- fuzzy title de-duplication (so the same idea isn't proposed twice under different categories, or
# re-proposed across sessions with slightly reworded titles) ---------------------------------------
_STOP = {"a", "an", "the", "to", "of", "for", "and", "with", "via", "in", "on", "into", "by", "from",
         "or", "its", "using", "use", "add", "make"}


def _title_sig(title: str) -> frozenset[str]:
    """A crude content-word signature of a proposal title: lowercase alnum words, minus filler, crudely
    singularised. Used to spot near-duplicate proposals without an embedding model."""
    words = re.findall(r"[a-z0-9]+", (title or "").lower())
    return frozenset(w.rstrip("s") for w in words if len(w) > 2 and w not in _STOP)


def _sig_similar(a: frozenset[str], b: frozenset[str], threshold: float = 0.6) -> bool:
    if not a or not b:
        return a == b
    union = len(a | b)
    return union > 0 and len(a & b) / union >= threshold


@dataclass
class Finding:
    category: str
    tool: str
    rule_id: str
    file: str
    line: int | None
    message: str
    severity: str
    #: Whatever else the tool told us that a reader would want — advisory ids, version ranges, the
    #: dependency path. Merged into the Proposal's `source`, so the issue/PR formatters can use it
    #: without every parser needing its own column here.
    meta: dict = field(default_factory=dict)


@dataclass
class Proposal:
    id: str
    category: str
    area: str
    title: str
    rationale: str
    planned_change: str
    tier: str
    source: dict
    est_risk: str
    status: str = "proposed"
    #: The part (repository) this proposal is about — "" when the project has only one, or for a
    #: proposal stored before this field existed. `dispatch_fix_run` and the merge/PR paths branch
    #: and commit in a repository, and without this they used the project's single root: on a real
    #: four-repo solution 10 of 12 proposals concerned a different part than that root, so Fix would
    #: have edited the wrong checkout.
    part: str = ""
    #: WHO found this — "scanner" (a tool measured it), "audit" (a deterministic rule read the
    #: running product), "model" (an LLM read the code and formed an opinion), "human" (someone
    #: wrote it down, e.g. an adopted GitHub issue). Category says what KIND of work it is; this
    #: says how much the finding itself can be trusted before anyone spends an hour on it, and the
    #: two are not the same axis: `health` is a deterministic audit and `design` is a model's
    #: opinion, yet both are the subjective tier. "" for a proposal stored before this existed.
    found_by: str = ""
    #: Every place this finding was actually seen — `[{"part", "file", "line", "text"}]`, the same
    #: shape `improve/impact.py` produces. `source` remains the single primary citation; this is the
    #: rest of what the review opened, so a promotion to a plan inherits the evidence instead of one
    #: line of it.
    #:
    #: A finding about an ABSENCE ("no repository has CI") has no site, and must be left empty
    #: rather than given a nearby line: a citation demanded by a format is theatre. Empty means "no
    #: place was recorded", never "nothing reads this".
    sites: list[dict] = field(default_factory=list)
    #: Why the person dismissed it, in their own words — "" when they gave none, or for a proposal
    #: dismissed before a reason could be given. A rejection is remembered with its reason, so a
    #: model that would propose the same idea again is told what it has to answer.
    dismissed_reason: str = ""
    #: When it was dismissed (UTC ISO) — "" for a dismissal recorded before this existed.
    dismissed_at: str = ""
    #: When it was first written to the ledger, and when its status last changed (UTC ISO) —
    #: stamped by `ProposalStore.save`, so every writer gets them. "" for a proposal stored before
    #: they existed: undated, and never counted as tonight's.
    created_at: str = ""
    status_at: str = ""

    def to_dict(self) -> dict:
        return {k: getattr(self, k) for k in
                ("id", "category", "area", "title", "rationale", "planned_change",
                 "tier", "source", "est_risk", "status", "part", "found_by", "sites",
                 "dismissed_reason", "dismissed_at", "created_at", "status_at")}

    @staticmethod
    def from_dict(d: dict) -> "Proposal":
        keys = ("id", "category", "area", "title", "rationale", "planned_change",
                "tier", "source", "est_risk", "status")
        # `part` defaults rather than becoming None: a proposal written before the field existed
        # must read as "no part recorded", which the callers treat as "refuse to guess".
        return Proposal(**{k: d.get(k) for k in keys}, part=str(d.get("part") or ""),
                    found_by=str(d.get("found_by") or ""),
                    sites=list(d.get("sites") or []),
                    dismissed_reason=str(d.get("dismissed_reason") or ""),
                    dismissed_at=str(d.get("dismissed_at") or ""),
                    created_at=str(d.get("created_at") or ""),
                    status_at=str(d.get("status_at") or ""))


def _now_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _set_status(p: Proposal, status: str) -> None:
    """Change a proposal's status; the moment it BECOMES dismissed is recorded, so a rejection
    can later be named with its date. Re-dismissing keeps the first date."""
    if status == "dismissed" and p.status != "dismissed":
        p.dismissed_at = _now_utc()
    p.status = status


class ProposalStore:
    def __init__(self, project_dir: str):
        self.path = Path(project_dir) / "improve" / "proposals.json"

    def load(self) -> list[Proposal]:
        if not self.path.is_file():
            return []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        return [Proposal.from_dict(d) for d in data.get("proposals", [])]

    def save(self, proposals: list[Proposal]) -> None:
        """Write the ledger. Stamps `created_at` on an id the file on disk does not hold, and
        `status_at` on any proposal whose status differs from the file's — here, so no writer can
        forget to. A stamp already set is kept (a copy re-saved keeps its own dates)."""
        on_disk = {p.id: p.status for p in self.load()}
        now = _now_utc()
        for p in proposals:
            if p.id not in on_disk:
                p.created_at = p.created_at or now
                p.status_at = now if not p.status_at else p.status_at
            elif on_disk[p.id] != p.status:
                p.status_at = now
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({"proposals": [p.to_dict() for p in proposals]}, indent=2),
                             encoding="utf-8")

    def replace_for_categories(self, cats: set[str], fresh: list[Proposal]) -> list[Proposal]:
        existing = self.load()
        # Only the fresh scan REPLACES `proposed` findings in these categories. Any non-proposed
        # proposal (dismissed / in_progress / delivered / failed / merged / needs_manual) is KEPT — so a
        # re-scan never re-surfaces a dismissed finding, never clobbers an in-flight fix's captured
        # branch info, and (via auto-on-scan) never re-dispatches something already being handled.
        def _key(p):
            # `part` is in the key for the same reason it is in the proposal id: the other four
            # fields are relative to one repository, and two parts of a solution routinely share
            # them. Empty for a single-repository project, so its keys are unchanged.
            src = p.source or {}
            k = (src.get("tool"), src.get("rule_id"), src.get("file"), src.get("line"))
            # A producer that records its evidence some other way (component splits/merges carry
            # counts and ids, not a rule at a line) has none of those four, and every such proposal
            # would collapse onto one all-empty key — so dismissing ONE of them would silently
            # suppress every later finding in that category, with nothing on the board to say why.
            # `part` does not save it: it only splits the collapse per repository. Fall back to the
            # proposal's own stable id, which is what every other de-dup in this store already uses.
            return (*k, p.part) if any(k) else ("id", p.id)
        kept = [p for p in existing if p.category not in cats or p.status != "proposed"]
        known = {_key(p) for p in existing if p.category in cats and p.status != "proposed"}
        fresh_new = [p for p in fresh if _key(p) not in known]
        result = kept + fresh_new
        self.save(result)
        return result

    def replace_area(self, area: str, cats: set, fresh: list, visual: bool | None = None,
                     part: str | None = None) -> list:
        """Area-scoped variant for subjective (LLM-review) proposals: replace only the `proposed`
        proposals for THIS area in these categories; keep non-proposed (in-flight/delivered/etc.) and
        suppress fresh duplicates of them (dedup by area+category+title).

        `part` narrows all of that to ONE repository, for the same reason it is in the id and in the
        scanner dedup key (see `_key` above): two parts of a solution routinely share a folder name,
        so matching on the area string alone let one repository's refill delete another's proposals
        for "the same" area — and the fuzzy title guard below suppress fresh items against a
        different repository's titles. None means "any part", which is what a single-repository
        project has always got.

        `visual` namespaces the two subjective finding-sources so they never clobber each other:
        None replaces regardless (legacy), False replaces only code-review (non-visual) proposals, True
        only visual design-review proposals (source.visual). So a Design review keeps a prior Review
        area's suggestions for the same area, and vice-versa."""
        existing = self.load()
        def _here(p) -> bool:
            return part is None or (p.part or "") == part

        def _replaceable(p):
            if not (_here(p) and p.area == area and p.category in cats and p.status == "proposed"):
                return False
            return visual is None or bool(p.source.get("visual")) == visual
        kept = [p for p in existing if not _replaceable(p)]
        result = kept + novel_for_area(kept, area, fresh, part)
        self.save(result)
        return result

    def clear_area(self, area: str, cats: set, visual: bool | None = None,
                   part: str | None = None) -> list:
        """`replace_area` with nothing fresh: the area's `proposed` items in these categories are
        cleared (saved), and the ledger that remains is returned — for a caller that adds the new
        items itself, through the check and the cap (improve/finding_check.py, attention.admit)."""
        return self.replace_area(area, cats, [], visual=visual, part=part)

    def replace_initiatives(self, fresh: list, cap: int = 6) -> list:
        """Goal-gap `initiative` proposals: replace only the `proposed` initiatives (keep any that are
        building/awaiting review/accepted/etc. so a re-analysis never clobbers in-flight work), suppress
        fresh duplicates of a known initiative (dedup by title), and cap the number of fresh proposed
        ones so the board can't be flooded."""
        existing = self.load()
        kept = [p for p in existing if not (p.category == "initiative" and p.status == "proposed")]
        result = kept + novel_initiatives(existing, fresh, cap)
        self.save(result)
        return result

    #: 'health' finding kinds produced by the STATIC site audit (vs interactive user-test 'flow'
    #: findings). Only these are refreshed by a re-audit.
    _STATIC_AUDIT_KINDS = {"links", "seo", "a11y", "performance"}

    def replace_health(self, fresh: list) -> list:
        """Refresh the STATIC audit findings (category 'health', audit_kind links/seo/a11y/performance):
        replace only the `proposed` static ones, keep in-flight/delivered ones AND interactive user-test
        'flow' findings, and suppress a fresh finding whose stable id is already known — so a re-audit
        never clobbers work in progress, user-test results, or a finding already being handled."""
        existing = self.load()
        def _static(p):
            return (p.source or {}).get("audit_kind") in self._STATIC_AUDIT_KINDS
        kept = [p for p in existing if not (p.category == "health" and p.status == "proposed" and _static(p))]
        known = {p.id for p in existing if p.category == "health" and p.status != "proposed"}
        result = kept + [p for p in fresh if p.id not in known]
        self.save(result)
        return result

    def replace_audit_kind(self, kind: str, fresh: list) -> list:
        """Refresh ONE non-static health sense kind (e.g. 'ux' from the multi-route UX-walk): replace only
        the `proposed` health proposals with this audit_kind, keep everything else (the static audit
        findings, interactive user-test 'flow' findings, other kinds, and any in-flight/delivered health
        proposal), and suppress a fresh finding whose id is already known or duplicated in this batch — so
        a re-walk never clobbers the static audit, other senses, or work already in progress."""
        existing = self.load()
        kept = [p for p in existing if not (p.category == "health" and p.status == "proposed"
                                            and (p.source or {}).get("audit_kind") == kind)]
        result, seen = list(kept), {p.id for p in kept}   # never re-add an id already kept or seen this batch
        for p in fresh:
            if p.id in seen:
                continue
            seen.add(p.id)
            result.append(p)
        self.save(result)
        return result

    def add_new(self, fresh: list) -> list:
        """Purely ADDITIVE ingest (used for GitHub-issue work items): add only proposals whose id isn't
        already in the ledger. An adopted issue must never be replaced by a re-poll — its status is the
        record of what Glyph did with it (in_progress / delivered / dismissed), and re-adding it would
        resurrect work already handled."""
        existing = self.load()
        known = {p.id for p in existing}
        result = list(existing)
        for p in fresh:
            if p.id in known:
                continue
            known.add(p.id)
            result.append(p)
        if len(result) != len(existing):
            self.save(result)
        return result

    def update(self, proposal_id: str, *, status: str | None = None,
               source: dict | None = None, drop: tuple[str, ...] = (), **fields) -> list[Proposal]:
        """Re-read, change ONE proposal, write back — with no awaits in between.

        Callers used to `load()` the whole ledger, await for minutes (a baseline build), then `save()`
        their stale list. Four overlapping dispatches meant the last save won and the others' branch
        bookkeeping vanished. Narrowing the read-modify-write to this method is what makes concurrent
        dispatches safe; `source` is merged, not replaced, so nothing another writer added is lost.

        Merging cannot express a deletion, and some keys are meant to be CONSUMED — `last_gate` is fed
        back into one retry and must not linger to be replayed on the next. `drop` names those."""
        proposals = self.load()
        for p in proposals:
            if p.id == proposal_id:
                if status is not None:
                    _set_status(p, status)
                if source is not None:
                    p.source = {**(p.source or {}), **source}
                for key in drop:
                    p.source.pop(key, None)
                for k, v in fields.items():
                    setattr(p, k, v)
        self.save(proposals)
        return proposals

    def set_status(self, proposal_id: str, status: str) -> list[Proposal]:
        proposals = self.load()
        for p in proposals:
            if p.id == proposal_id:
                _set_status(p, status)
        self.save(proposals)
        return proposals


def novel_for_area(kept: list, area: str, fresh: list, part: str | None = None) -> list:
    """Fuzzy de-dup: drop a fresh proposal if its title signature is close to ANY proposal already in
    this area (any status, any category) or to one already kept from this batch. This collapses the
    same idea proposed under two categories (ui vs design) and re-worded near-duplicates across
    sessions — the main source of board redundancy."""
    def _here(p) -> bool:
        return part is None or (p.part or "") == part
    seen_sigs = [_title_sig(p.title) for p in kept if p.area == area and _here(p)]
    fresh_new: list = []
    for p in fresh:
        sig = _title_sig(p.title)
        if any(_sig_similar(sig, s) for s in seen_sigs):
            continue
        seen_sigs.append(sig)
        fresh_new.append(p)
    return fresh_new


def novel_initiatives(existing: list, fresh: list, cap: int = 6) -> list:
    """Fresh initiatives whose title no in-flight/decided initiative has, at most `cap`."""
    known_titles = {p.title for p in existing if p.category == "initiative" and p.status != "proposed"}
    return [p for p in fresh if p.title not in known_titles][:max(0, cap)]
