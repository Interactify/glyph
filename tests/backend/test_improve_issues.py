"""A machine-filed issue has to be as good as one a careful maintainer would write, because the point
of filing it is that SOMEONE ELSE — a teammate, or another agent — can pick it up. That means: what and
why, a clickable link to the exact code, the evidence it's real, and explicit acceptance criteria."""
from glyph.improve.issues import (GLYPH_LABEL, code_link, find_duplicate_issue, format_issue,
                                  issue_labels)

_P = {"title": "Replace hardcoded hex colors with design tokens", "category": "ui",
      "rationale": "consistency + theming", "planned_change": "use the token vars",
      "area": "src", "source": {"severity": "low", "file": "src/App.tsx", "line": 42}}

_SCAN = {"title": "Remove unused import", "category": "bugfix", "rationale": "dead code",
         "planned_change": "delete it", "area": "pkg",
         "source": {"tool": "ruff", "rule_id": "F401", "file": "pkg/a.py", "line": 1,
                    "severity": "low"}}

_HEALTH = {"title": "Fix the broken pricing link", "category": "health", "rationale": "404s",
           "planned_change": "point it at /pricing",
           "source": {"audit_kind": "links", "url": "https://acme.dk/", "severity": "high"}}


def test_the_body_says_what_and_why():
    title, body = format_issue(_P)
    assert title == "Replace hardcoded hex colors with design tokens"
    assert "consistency + theming" in body                   # why, up front
    assert "### Suggested change" in body and "use the token vars" in body
    assert "Glyph's improve loop" in body                    # provenance footer


def test_the_location_is_a_clickable_permalink_when_the_repo_is_known():
    """`src/App.tsx:42` as plain text makes the reader go hunting."""
    _, body = format_issue(_P, repo_url="https://github.com/acme/site", ref="main")
    assert "[`src/App.tsx:42`](https://github.com/acme/site/blob/main/src/App.tsx#L42)" in body


def test_the_location_degrades_to_plain_code_without_repo_info():
    _, body = format_issue(_P)
    assert "`src/App.tsx:42`" in body and "http" not in body.split("### Done when")[0]


def test_code_link_handles_a_missing_line_and_missing_repo():
    assert code_link("a/b.ts", None, "https://github.com/o/r", "main") == \
        "[`a/b.ts`](https://github.com/o/r/blob/main/a/b.ts)"
    assert code_link("a/b.ts", 3) == "`a/b.ts:3`"


def test_a_scanner_finding_carries_its_evidence():
    _, body = format_issue(_SCAN)
    assert "### Evidence" in body
    assert "Reported by `ruff` as `F401`" in body


def test_an_audit_finding_carries_the_page_it_was_found_on():
    _, body = format_issue(_HEALTH)
    assert "https://acme.dk/" in body
    assert "links check of the running site" in body


# --- acceptance criteria: the part that lets someone else finish it -------------------------------

def test_a_scanner_finding_is_done_when_the_finding_is_gone():
    """Deliberately the SAME bar Glyph's own gate applies, so a human and the loop finish alike."""
    _, body = format_issue(_SCAN)
    done = body.split("### Done when")[1]
    assert "- [ ] `ruff` no longer reports `F401`" in done
    assert "- [ ] the change stays within `pkg`" in done
    assert "- [ ] the full test suite and the build stay green" in done


def test_an_audit_finding_is_done_when_the_page_is_clean():
    _, body = format_issue(_HEALTH)
    done = body.split("### Done when")[1]
    assert "re-checked" in done and "https://acme.dk/" in done
    assert "stays within" not in done          # a route isn't a code folder — no scope criterion


def test_an_adopted_github_issue_must_come_with_a_failing_test():
    _, body = format_issue({"title": "t", "category": "issue", "area": "src", "planned_change": "fix",
                            "source": {}})
    assert "fails without the fix" in body.split("### Done when")[1]


def test_every_issue_gets_acceptance_criteria_even_with_a_bare_proposal():
    _, body = format_issue({"title": "t"})
    assert "### Done when" in body and "- [ ]" in body


# --- labels: what GitHub actually filters on -------------------------------------------------------

def test_category_and_severity_become_labels():
    assert issue_labels(_SCAN) == [GLYPH_LABEL, "glyph:bugfix", "severity:low"]


def test_medium_is_normalised_and_junk_severity_is_dropped():
    assert issue_labels({"category": "ui", "source": {"severity": "medium"}}) == \
        [GLYPH_LABEL, "glyph:ui", "severity:med"]
    assert issue_labels({"category": "ui", "source": {"severity": "banana"}}) == [GLYPH_LABEL, "glyph:ui"]
    assert issue_labels({}) == [GLYPH_LABEL]


# --- dedup (unchanged behaviour) -------------------------------------------------------------------

def test_find_duplicate_matches_reworded_title():
    open_issues = [{"number": 3, "title": "Add a contact form"},
                   {"number": 9, "title": "Replace hardcoded hex color values with design tokens"}]
    dup = find_duplicate_issue(_P["title"], open_issues)
    assert dup and dup["number"] == 9                     # fuzzy match to the reworded issue


def test_find_duplicate_none_when_distinct():
    assert find_duplicate_issue(_P["title"], [{"number": 3, "title": "Add a contact form"}]) is None
    assert find_duplicate_issue(_P["title"], []) is None
