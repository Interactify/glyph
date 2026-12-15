"""The fix session must be told what we already know.

Issue #73 said: update `tar-fs` to `>=2.1.4`, it is at 2.1.2, it is transitive via
`sharp@0.32.6 > prebuild-install@7.1.2`, here is the advisory. The directive the fix session actually
received said none of it — only the advisory headline, twice — so the agent went and searched the web
for a fixed version that was sitting in the proposal all along.

The subjective branch of `build_fix_directive` has always passed `planned_change` through. The
verifiable branch never did."""
import pytest

from glyph.improve.execute import build_fix_directive

_TAR_FS = {
    "id": "d1", "category": "dependencies", "tier": "verifiable", "area": "",
    "title": "[pnpm-audit] tar-fs: tar-fs has a symlink validation bypass if destination directory…",
    "rationale": "tar-fs has a symlink validation bypass if destination directory is predictable "
                 "with a specific tarball",
    "planned_change": "Update `tar-fs` to a version matching `>=2.1.4` (currently 2.1.2). It is not a "
                      "direct dependency — it arrives via `sharp@0.32.6 > prebuild-install@7.1.2`, so "
                      "bump that parent or add a package-manager override rather than depending on "
                      "`tar-fs` directly.",
    # the aggregated shape: one entry per INSTALLED copy, identifiers unioned across advisories
    "source": {"tool": "pnpm-audit", "rule_id": "tar-fs", "file": "", "line": None, "severity": "high",
               "cves": ["CVE-2025-59343"], "ghsas": ["GHSA-vj76-c3g6-qr5v"],
               "advisory_urls": ["https://github.com/advisories/GHSA-vj76-c3g6-qr5v"],
               "affected": [{"installed": "2.1.2", "needs": ">=2.1.4",
                             "via": "sharp@0.32.6 > prebuild-install@7.1.2"}],
               "dep_paths": [". > sharp@0.32.6 > prebuild-install@7.1.2 > tar-fs@2.1.2"]},
}


def _d(**kw):
    return build_fix_directive(_TAR_FS, **kw)


def test_the_directive_names_the_version_to_move_to():
    """The one fact worth a web search, and we already had it."""
    assert ">=2.1.4" in _d()


def test_the_directive_says_what_is_installed_now():
    assert "2.1.2" in _d()


def test_the_directive_says_the_package_is_transitive_and_names_the_parent():
    d = _d()
    assert "sharp@0.32.6" in d
    assert "prebuild-install@7.1.2" in d


def test_the_directive_links_the_advisory():
    assert "https://github.com/advisories/GHSA-vj76-c3g6-qr5v" in _d()
    assert "CVE-2025-59343" in _d()


def test_the_headline_is_not_repeated_twice():
    """The title already ends with the advisory sentence and the rationale IS that sentence, so the
    directive opened by saying the same thing twice in a row."""
    d = _d()
    assert d.count("symlink validation bypass") == 1


def test_the_package_manager_hint_is_still_appended():
    assert "pnpm.overrides" in _d(pkg_manager="pnpm")


def test_a_verifiable_finding_with_no_advisory_detail_is_unchanged_in_shape():
    plain = {"category": "bugfix", "tier": "verifiable", "title": "[F401] unused import",
             "rationale": "os imported but unused",
             "planned_change": "Resolve ruff F401 in a.py without changing unrelated behavior.",
             "source": {"tool": "ruff", "rule_id": "F401", "file": "a.py", "line": 1}}
    d = build_fix_directive(plain)
    assert "a.py:1" in d and "Harden skill" in d
    assert "NEW git branch" in d


def test_the_planned_change_reaches_a_plain_verifiable_finding_too():
    plain = {"category": "bugfix", "tier": "verifiable", "title": "t", "rationale": "r",
             "planned_change": "Delete the unused `os` import.",
             "source": {"tool": "ruff", "rule_id": "F401", "file": "a.py", "line": 1}}
    assert "Delete the unused `os` import." in build_fix_directive(plain)


def test_self_repair_feedback_still_wins_the_last_word():
    retry = {**_TAR_FS, "source": {**_TAR_FS["source"], "repair_feedback": "the build was red"}}
    d = build_fix_directive(retry)
    assert d.rstrip().endswith("the build was red")


# --- an earlier Explore run sharpens the fix directive ----------------------------------------------
# A recommendation from a review often doesn't say how you'd know it worked. Explore is the step that
# produces that — read-only, before anyone commits to Fix — and it is recorded on `source.explore`,
# never by mutating `planned_change` itself (repeated Explore runs would then have to know how to
# undo a previous append). Fix's directive picks the sharpened target up from there.

def test_a_confirmed_premise_hands_the_fix_a_concrete_target():
    plain = {"category": "bugfix", "tier": "verifiable", "title": "t", "rationale": "r",
             "planned_change": "Add the missing auth check.",
             "source": {"tool": "ruff", "rule_id": "F401", "file": "a.py", "line": 1,
                        "explore": {"status": "reported", "premise_holds": True,
                                    "premise_note": "confirmed", "touches": ["a.py", "b.py"],
                                    "success_criteria": "a test hitting the route unauthenticated "
                                                        "expects 401", "recommendation": "proceed"}}}
    d = build_fix_directive(plain)
    assert "a test hitting the route unauthenticated expects 401" in d
    assert "a.py" in d and "b.py" in d


def test_a_premise_that_did_not_hold_contributes_no_guidance():
    """Fixing something an investigation already found not to be real would compound the mistake."""
    plain = {"category": "bugfix", "tier": "verifiable", "title": "t", "rationale": "r",
             "planned_change": "Add the missing auth check.",
             "source": {"tool": "ruff", "rule_id": "F401", "file": "a.py", "line": 1,
                        "explore": {"status": "reported", "premise_holds": False,
                                    "premise_note": "already removed", "touches": [],
                                    "success_criteria": "", "recommendation": "drop"}}}
    d = build_fix_directive(plain)
    assert "already removed" not in d
    assert "an earlier investigation" not in d.lower()


def test_an_unparseable_explore_report_contributes_no_guidance():
    plain = {"category": "bugfix", "tier": "verifiable", "title": "t", "rationale": "r",
             "planned_change": "Add the missing auth check.",
             "source": {"tool": "ruff", "rule_id": "F401", "file": "a.py", "line": 1,
                        "explore": {"status": "unparseable", "premise_holds": None,
                                    "premise_note": "", "touches": [], "success_criteria": "",
                                    "recommendation": ""}}}
    d = build_fix_directive(plain)
    assert "an earlier investigation" not in d.lower()


def test_no_explore_report_at_all_is_unchanged_in_shape():
    d = build_fix_directive({**_TAR_FS})
    assert "an earlier investigation" not in d.lower()


def test_explore_guidance_still_yields_the_last_word_to_repair_feedback():
    retry = {**_TAR_FS, "source": {**_TAR_FS["source"], "repair_feedback": "the build was red",
                                   "explore": {"status": "reported", "premise_holds": True,
                                              "premise_note": "n", "touches": ["tar-fs"],
                                              "success_criteria": "a passing override test",
                                              "recommendation": "proceed"}}}
    d = build_fix_directive(retry)
    assert "a passing override test" in d
    assert d.rstrip().endswith("the build was red")
