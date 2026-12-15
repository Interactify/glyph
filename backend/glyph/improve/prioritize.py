"""Value-based prioritisation for the autopilot: pick what serves the business first, not just
"verifiable-first, by severity". Pure + deterministic so the pick is testable and the feed can
explain WHY an item was chosen.

What an item serves (improve/serves.py — asked > defect > promise/requirement > cost > idea >
nothing) is the business term; `pick()` computes it once per item and passes its rank in."""
from __future__ import annotations

_SEV_ORDER = {"high": 0, "med": 1, "medium": 1, "low": 2}


def value_score(proposal: dict, serves_rank: int = 0, outcome_bias: dict | None = None) -> float:
    """Higher = work on it sooner. What it serves dominates (so a promise the website makes beats
    a verifiable lint nit), then a goal-aligned nudge, then severity, a learned outcome bias
    (categories the human keeps accepting rise; keeps rejecting sink), then a small verifiable
    tie-breaker."""
    src = proposal.get("source", {}) or {}
    sev = _SEV_ORDER.get(str(src.get("severity", "med")).lower(), 1)
    # initiatives + research are the goal-anchored sources → a modest nudge so they aren't buried.
    # An adopted GitHub issue is a HUMAN asking for something — the strongest value signal there is,
    # so it ranks with them rather than falling to the bottom on severity alone.
    goal_bonus = 15 if proposal.get("category") in ("initiative", "research", "issue") else 0
    learned = (outcome_bias or {}).get(proposal.get("category", ""), 0)
    tier_bonus = 2 if proposal.get("tier") == "verifiable" else 0     # tiny: only breaks ties
    # A broken build blocks everything behind it: while the project does not compile, no other fix can
    # be honestly verified — its gate would be judging a tree that was already red. So it jumps the
    # whole queue instead of competing on what it serves.
    blocking = 1000 if proposal.get("category") == "build" else 0
    return blocking + int(serves_rank) * 100 + goal_bonus + (2 - sev) * 10 + learned + tier_bonus
