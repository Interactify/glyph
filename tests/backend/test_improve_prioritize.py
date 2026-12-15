"""`value_score` — the autopilot's order within what an item serves.

Phase 6 replaced its business term: it was the priority of a capability covering the item's area
(`build_area_priority`), whose only producer — the capability map — was deleted on 2026-09-23, so
it was permanently 0. It is now what the item SERVES (improve/serves.py), passed in as a rank."""
from pathlib import Path

from glyph.improve.prioritize import value_score


def _p(area="src", category="bugfix", tier="verifiable", severity="med"):
    return {"area": area, "category": category, "tier": tier, "source": {"severity": severity}}


def test_what_it_serves_beats_a_high_severity_lint_nit():
    promise = _p("src/checkout/api.ts", severity="med")
    lint_nit = _p("src/util/format.ts", severity="high")
    assert value_score(promise, 3) > value_score(lint_nit, 0)


def test_severity_orders_within_the_same_serves_rank():
    assert value_score(_p(severity="high"), 3) > value_score(_p(severity="low"), 3)


def test_initiative_gets_a_goal_nudge_over_a_plain_low_item():
    initiative = _p("", category="initiative", tier="subjective", severity="med")
    plain_low = _p("src", category="ui", tier="subjective", severity="low")
    assert value_score(initiative, 0) > value_score(plain_low, 0)


def test_a_broken_build_outranks_even_what_the_person_asked_for():
    """While the build is red nothing else can be honestly verified — every other fix's gate runs
    against a project that doesn't compile. So it jumps the whole queue."""
    asked = {"category": "issue", "area": "", "tier": "verifiable", "source": {"severity": "high"}}
    broken_build = {"category": "build", "area": "", "tier": "verifiable",
                    "source": {"severity": "high"}}
    assert value_score(broken_build, 4) > value_score(asked, 5)


def test_no_caller_of_build_area_priority_remains():
    """Its only producer (the capability map) is gone; a caller left behind would be a term that
    can only ever be 0 — a safeguard described in comments that can never act."""
    root = Path(__file__).resolve().parents[2] / "backend" / "glyph"
    hits = [str(f.relative_to(root)) for f in root.rglob("*.py")
            if "build_area_priority" in f.read_text(encoding="utf-8", errors="replace")
            or "_priority_for_area" in f.read_text(encoding="utf-8", errors="replace")]
    assert hits == []
