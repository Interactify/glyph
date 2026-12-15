"""A vulnerable package is usually vulnerable in more than one way.

`pnpm audit` reported tar-fs FOUR times in one repo: two separate advisories, each hitting two
separately-installed copies — 2.1.2 pulled in through `sharp > prebuild-install`, and 3.0.8 pulled in
by `sharp` directly. The parser deduped by package name and kept whichever advisory came first, so
the issue said "update to >=2.1.4, currently 2.1.2" and described a quarter of the job.

A run then did exactly that, correctly — the lockfile went from {2.1.2, 3.0.8} to {3.0.8} — and the
gate rejected it, because `finding_gone` asks whether the audit still reports `tar-fs` and it does.
We described a quarter of the problem and judged the fix against all of it.

Deduping by package is right for the FIX (one override per package). It is wrong for the
DESCRIPTION. The fixture is real `pnpm audit` output from the repo where this happened."""
import json
from pathlib import Path

from glyph.improve.issues import format_issue
from glyph.improve.scan import _proposal_id, _to_proposal
from glyph.improve.sources import parse_npm_audit, parse_pnpm_audit, parse_yarn_audit

_REAL = (Path(__file__).parent / "fixtures" / "pnpm_audit_tar_fs.json").read_text()


def _finding():
    out = parse_pnpm_audit(_REAL)
    assert len(out) == 1, "still one work item per package — the fix is one override"
    return out[0]


def test_every_installed_version_is_carried_not_just_the_first():
    affected = _finding().meta["affected"]
    assert [a["installed"] for a in affected] == ["2.1.2", "3.0.8"]


def test_each_installed_version_carries_the_strictest_requirement_against_it():
    """3.0.8 is hit by both advisories — one wants >=3.0.9, the other >=3.1.1. Satisfying the looser
    one leaves the package vulnerable, so the finding has to state the stricter."""
    by = {a["installed"]: a["needs"] for a in _finding().meta["affected"]}
    assert by["2.1.2"] == ">=2.1.4"          # stricter of >=2.1.3 and >=2.1.4
    assert by["3.0.8"] == ">=3.1.1"          # stricter of >=3.0.9 and >=3.1.1


def test_each_installed_version_says_who_pulls_it_in():
    by = {a["installed"]: a["via"] for a in _finding().meta["affected"]}
    assert by["2.1.2"] == "sharp@0.32.6 > prebuild-install@7.1.2"
    assert by["3.0.8"] == "sharp@0.32.6"


def test_the_identifiers_are_the_union_across_advisories():
    m = _finding().meta
    assert m["ghsas"] == ["GHSA-8cj5-5rvv-wf4v", "GHSA-vj76-c3g6-qr5v"]
    assert "CVE-2025-59343" in m["cves"]


def test_the_existing_fields_are_untouched():
    f = _finding()
    assert f.category == "dependencies" and f.tool == "pnpm-audit"
    assert f.rule_id == "tar-fs" and f.severity == "high"


def test_an_advisory_missing_everything_optional_still_parses():
    thin = json.dumps({"advisories": {"1": {"module_name": "left-pad", "severity": "low",
                                            "title": "something"}}})
    f = parse_pnpm_audit(thin)[0]
    assert f.rule_id == "left-pad" and f.meta == {}


def test_yarn_gets_the_same_treatment():
    assert len(parse_yarn_audit(_REAL)[0].meta["affected"]) == 2


def test_npm_v7_audit_keeps_what_its_own_shape_offers():
    npm = json.dumps({"vulnerabilities": {"tar-fs": {
        "name": "tar-fs", "severity": "high", "range": ">=2.0.0 <2.1.4",
        "fixAvailable": True,
        "nodes": ["node_modules/sharp/node_modules/tar-fs"],
        "via": [{"title": "symlink validation bypass", "url": "https://github.com/advisories/GHSA-x",
                 "cwe": ["CWE-22"], "severity": "high"}]}}})
    m = parse_npm_audit(npm)[0].meta
    assert m["advisory_urls"] == ["https://github.com/advisories/GHSA-x"]
    assert m["vulnerable_versions"] == ">=2.0.0 <2.1.4"
    assert m["dep_paths"] == ["node_modules/sharp/node_modules/tar-fs"]
    assert m["fix_available"] is True


# --- and all of it has to reach the issue --------------------------------------------------------

def _issue_body():
    f = _finding()
    return format_issue(_to_proposal(_proposal_id(f), f, set()).to_dict(),
                        "https://github.com/acme/app", "main")[1]


def test_the_issue_names_both_installed_versions_and_both_targets():
    body = _issue_body()
    for token in ("2.1.2", ">=2.1.4", "3.0.8", ">=3.1.1"):
        assert token in body, token


def test_the_issue_shows_both_paths_under_where():
    where = _issue_body().split("### Where", 1)[1].split("###", 1)[0]
    assert "prebuild-install@7.1.2" in where
    assert "sharp@0.32.6 > tar-fs@3.0.8" in where


def test_the_issue_lists_every_advisory():
    evidence = _issue_body().split("### Evidence", 1)[1].split("###", 1)[0]
    assert "GHSA-vj76-c3g6-qr5v" in evidence and "GHSA-8cj5-5rvv-wf4v" in evidence


def test_a_transitive_package_is_not_described_as_directly_upgradable():
    suggested = _issue_body().split("### Suggested change", 1)[1].split("###", 1)[0]
    assert "sharp" in suggested or "override" in suggested.lower()


def test_done_when_does_not_talk_about_a_location_there_isnt_one():
    body = _issue_body()
    assert "at this location" not in body
    assert "no longer reports `tar-fs`" in body


def test_a_finding_with_a_real_file_still_says_at_this_location():
    from glyph.knowledge.improve import Finding
    f = Finding(category="bugfix", tool="ruff", rule_id="F401", file="a.py", line=1,
                message="unused", severity="low")
    body = format_issue(_to_proposal("x", f, set()).to_dict())[1]
    assert "at this location" in body


def test_the_issue_title_is_not_cut_mid_word():
    f = _finding()
    title = format_issue(_to_proposal(_proposal_id(f), f, set()).to_dict())[0]
    assert not title.rstrip("…").rstrip().endswith(" w")


# --- the fix directive has to carry it too -------------------------------------------------------

def test_the_directive_tells_the_run_about_every_affected_copy():
    from glyph.improve.execute import build_fix_directive
    f = _finding()
    d = build_fix_directive(_to_proposal(_proposal_id(f), f, set()).to_dict(), pkg_manager="pnpm")
    for token in ("2.1.2", ">=2.1.4", "3.0.8", ">=3.1.1", "prebuild-install@7.1.2"):
        assert token in d, token


# --- one route is not the whole story -------------------------------------------------------------

_TWO_ROUTES = json.dumps({"advisories": {"1": {
    "module_name": "tar-fs", "severity": "high", "title": "t",
    "github_advisory_id": "GHSA-x", "patched_versions": ">=3.1.1",
    "findings": [{"version": "3.0.8",
                  "paths": [". > sharp@0.32.6 > prebuild-install@7.1.2 > tar-fs@3.0.8",
                            ". > sharp@0.32.6 > tar-fs@3.0.8"]}]}}})


def test_every_route_into_a_version_is_kept():
    """The same copy can arrive by more than one chain. The previous fix set a scoped override for one
    route (`prebuild-install>tar-fs`) and the copy reachable by the other survived — which is exactly
    how a correct-looking fix left the package still reported."""
    a = parse_pnpm_audit(_TWO_ROUTES)[0].meta["affected"][0]
    assert a["vias"] == ["sharp@0.32.6", "sharp@0.32.6 > prebuild-install@7.1.2"]
    assert a["via"] == "sharp@0.32.6"          # the shortest — the most direct route


def test_multiple_routes_are_called_out_where_someone_will_read_it():
    from glyph.improve.scan import _proposal_id, _to_proposal
    f = parse_pnpm_audit(_TWO_ROUTES)[0]
    p = _to_proposal(_proposal_id(f), f, set()).to_dict()
    assert "2 routes" in p["planned_change"]
    assert "scoped override" in p["planned_change"]


def test_a_single_route_says_nothing_about_routes():
    f = _finding()
    from glyph.improve.scan import _proposal_id, _to_proposal
    p = _to_proposal(_proposal_id(f), f, set()).to_dict()
    assert "routes" not in p["planned_change"]


def test_a_version_with_no_path_reported_degrades_quietly():
    """pnpm's `paths` is not always populated — it came back empty for one version between two runs
    of the same audit. Say what we know and nothing more."""
    thin = json.dumps({"advisories": {"1": {
        "module_name": "tar-fs", "severity": "high", "title": "t", "patched_versions": ">=2.1.4",
        "findings": [{"version": "2.1.2", "paths": []}]}}})
    a = parse_pnpm_audit(thin)[0].meta["affected"][0]
    assert a["installed"] == "2.1.2" and a["needs"] == ">=2.1.4"
    assert a["via"] == "" and a["vias"] == []
