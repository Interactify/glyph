"""Journey results as advisory `health` proposals (audit_kind='journey').

`health` is already in `_AUTOPILOT_SUBJECTIVE` (server.py:2620), so these are shift-pickable with no
further wiring. Nothing here gates anything — Phase A observes and reports."""
from __future__ import annotations

import hashlib

from glyph.knowledge.improve import Proposal

__all__ = ["findings_to_proposals", "should_write"]


def should_write(results) -> bool:
    """`replace_audit_kind(kind, [])` DELETES that kind's proposed findings, so a run that verified
    nothing must not be allowed to write. Mirrors `run_audit`'s and `_uxwalk_core`'s `any_loaded`.

    `unverifiable` is the whole reason this is a separate question from "did it find anything": a
    journey that could not be checked produces no proposals AND no permission to remove the ones
    already there, while a green one produces no proposals and every right to clear a stale red."""
    return any(r.state in ("green", "red") for r in results or [])


def findings_to_proposals(results, *, part: str = "") -> list[Proposal]:
    out: list[Proposal] = []
    for r in results or []:
        if r.state != "red":
            continue                      # green is nothing to do; unverifiable is not evidence
        area = f"/journeys/{r.name}"      # never empty: an empty area sends it to Plan (path_for)
        pid = hashlib.sha1(f"health|journey|{r.name}|{area}".encode("utf-8")).hexdigest()[:16]
        out.append(Proposal(
            id=pid, category="health", area=area,
            title=f"the {r.name} journey broke between services"[:120],
            rationale="\n".join(r.reasons),
            planned_change="Make the journey work end to end again.",
            tier="subjective",
            source={"audit_kind": "journey", "severity": "high", "url": area,
                    "journey": r.name, "carrier": r.carrier or "",
                    "timeline": r.timeline[:200]},
            est_risk="med", status="proposed", part=part, found_by="audit"))
    return out
