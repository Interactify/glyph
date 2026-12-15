"""Names the code says already cross a part boundary — the cheap half of carrier discovery (§4.1).

These are HINTS. `carrier.find_carrier` decides, and a candidate that fails its run-side test is
discarded: the scan can be stale, and a stale scan must never be able to fabricate a carrier."""
from __future__ import annotations

__all__ = ["candidate_names"]

# `http` canonicals are route SHAPES (`/api/render/{}`, lowercased, params collapsed), so looking
# for one in a service's output matches every request line it ever logs. `external` and `cli` name
# things outside the system. The rest carry real identifiers.
_USEFUL_KINDS = {"table", "event", "queue", "literal"}


def candidate_names(scan_result: dict) -> list[str]:
    edges = (scan_result or {}).get("edges")
    if not isinstance(edges, list):
        return []
    out: list[str] = []
    for e in edges:
        if not isinstance(e, dict):
            continue
        # Only a MATCHED edge has both a producer and a consumer, which is what "threads through
        # several services" means. An orphan consumer or unused producer has one end and cannot.
        # `matched` also carries the part boundary for free: `_join` (integration_scan.py:136)
        # keeps a matched edge only when its ends span more than one part, so there is nothing to
        # re-check here — an edge internal to one part never reaches this list.
        if e.get("state") != "matched" or e.get("kind") not in _USEFUL_KINDS:
            continue
        name = str(e.get("canonical") or "").strip()
        if name and name not in out:
            out.append(name)
    return out
