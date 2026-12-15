"""What a Glyph-opened PR says about itself.

The body used to be a fixed four-line string ending "Verified by the improvement-loop gate
(regression test + full suite + re-scan)" — a claim, not evidence, and untrue for every category in
at least one clause: the regression test only runs on the subjective tier, the finding re-scan only
on verifiable, and a `build` fix runs neither. A reviewer reads that sentence and trusts it, so the
body must be built from the gate result the fix actually got."""
import re

import pytest

from glyph.improve.issues import format_pr, issue_labels

_REPO_URL = "https://github.com/acme/app"

_BUILD = {
    "id": "b1", "category": "build", "status": "delivered",
    "area": "src/app/blog/[slug]/page.tsx",
    "title": "[npm build] Type error: Cannot find module 'unified' or its corresponding type "
             "declarations. (src/app/blog/[slug]/page.tsx:14)",
    "rationale": "Type error: Cannot find module 'unified' or its corresponding type declarations.",
    "planned_change": "Resolve build npm build in src/app/blog/[slug]/page.tsx without changing "
                      "unrelated behavior.",
    "source": {"tool": "build", "rule_id": "npm build", "file": "src/app/blog/[slug]/page.tsx",
               "line": 14, "severity": "high", "orig_branch": "main",
               "fix_branch": "improve/fix-b1",
               "last_gate": {"reason": "the project builds again",
                             "checks": {"suite": True, "build": True},
                             "scoped_diff": False,
                             "diff_stat": " package.json | 4 +++-\n pnpm-lock.yaml | 43 +++++++\n"}},
}


def _body(proposal=None, **kw):
    return format_pr(proposal or _BUILD, repo_url=_REPO_URL, ref="main", **kw)[1]


def test_the_body_never_claims_a_check_the_gate_did_not_run():
    """The invariant that matters: every verification the PR names must come from `last_gate.checks`.
    This is what the old hardcoded sentence violated."""
    body = _body()
    verification = body.split("### Verification", 1)[1].split("###", 1)[0]
    named = set(re.findall(r"[✅❌] (\w+)", verification))
    assert named == {"suite", "build"}                 # exactly what this gate ran — no more
    assert "regression" not in body.lower()            # never ran here, must not be implied
    assert "re-scan" not in body.lower()


def test_a_gate_that_did_run_a_regression_test_says_so():
    subjective = {**_BUILD, "category": "improvement",
                  "source": {**_BUILD["source"],
                             "last_gate": {"checks": {"suite": True, "build": True,
                                                      "regression_test": True}}}}
    verification = _body(subjective).split("### Verification", 1)[1].split("###", 1)[0]
    assert "✅ regression_test" in verification


def test_a_failed_check_is_shown_as_failed():
    failed = {**_BUILD, "source": {**_BUILD["source"],
                                   "last_gate": {"checks": {"suite": True, "build": False}}}}
    assert "❌ build" in _body(failed)


def test_a_deliberately_broad_diff_is_explained_not_hidden():
    """The title names `page.tsx:14` and the diff touches package.json + the lockfile. That IS right
    for a build fix — a compile error is often fixed in a dependency — but a reviewer who opens the PR
    expecting one file deserves to be told, not left to guess."""
    body = _body()
    assert "package.json" in body                       # the diff stat is shown
    section = body.split("### Verification", 1)[1]
    assert "beyond" in section.lower() or "outside" in section.lower()


def test_a_scoped_fix_gets_no_scope_caveat():
    scoped = {**_BUILD, "source": {**_BUILD["source"],
                                   "last_gate": {"checks": {"suite": True}, "scoped_diff": True}}}
    assert "outside" not in _body(scoped).lower()


def test_where_is_a_clickable_permalink_to_the_line():
    assert (f"[`src/app/blog/[slug]/page.tsx:14`]({_REPO_URL}/blob/main/"
            "src/app/blog/[slug]/page.tsx#L14)") in _body()


def test_evidence_names_the_tool_and_rule():
    evidence = _body().split("### Evidence", 1)[1].split("###", 1)[0]
    assert "build" in evidence and "npm build" in evidence


def test_the_review_checklist_is_the_same_bar_the_gate_applies():
    """A human reviewer and the loop finish to ONE standard — the point of `_done_when`."""
    body = _body()
    assert "- [ ] the full test suite and the build stay green" in body
    assert "`build` no longer reports `npm build` at this location" in body


def test_the_title_is_never_cut_mid_token():
    """PR #72 came out as '…(src/app/blog/[slu'. A path sliced in half helps nobody, and the location
    is in the body as a permalink anyway."""
    title = format_pr(_BUILD, repo_url=_REPO_URL, ref="main")[0]
    assert len(title) <= 120
    assert not title.endswith("[slu")
    assert "(src/app/blog/[slu" not in title
    # whatever was kept ends at a word boundary
    assert title.rstrip("…").rstrip() == title.rstrip("…").rstrip().rstrip("/[(")


def test_a_short_title_is_left_alone():
    small = {**_BUILD, "title": "Remove an unused import"}
    assert format_pr(small)[0] == "Improve: Remove an unused import"


def test_closes_the_linked_issue_and_carries_the_footer():
    linked = {**_BUILD, "source": {**_BUILD["source"], "issue_number": 7}}
    body = _body(linked)
    assert "Closes #7" in body
    assert "Glyph's improve loop" in body


def test_no_issue_means_no_closes_line():
    assert "Closes #" not in _body()


def test_labels_come_from_the_same_helper_issues_use():
    assert issue_labels(_BUILD) == ["glyph", "glyph:build", "severity:high"]


def test_body_survives_a_proposal_with_no_gate_recorded():
    bare = {"id": "x", "category": "bugfix", "title": "t", "rationale": "r", "source": {}}
    body = format_pr(bare)[1]
    assert "### Verification" not in body               # nothing to show → claim nothing
    assert "Glyph's improve loop" in body


def test_the_checklist_does_not_contradict_the_scope_caveat():
    """The body says a build fix legitimately reaches beyond the file in the title — so it must not
    then hand the reviewer a box saying the change stays within it. `_done_when` is meant to BE the
    gate's bar, and the gate treats scope as advisory for build."""
    body = _body()
    assert "reaches beyond the file" in body
    assert "stays within" not in body


def test_a_scoped_category_still_gets_the_scope_criterion():
    scoped = {**_BUILD, "category": "bugfix", "area": "src/a.ts",
              "source": {**_BUILD["source"], "last_gate": {"checks": {"suite": True}}}}
    assert "stays within `src/a.ts`" in format_pr(scoped)[1]


def test_the_title_does_not_end_in_a_full_stop_before_the_ellipsis():
    assert "….." not in format_pr(_BUILD)[0]
    assert not format_pr(_BUILD)[0].endswith(".…")


def test_the_diff_stat_keeps_its_alignment():
    """It is column-aligned output — stripping the leading space off the first line only skews it."""
    block = _body().split("```")[1]
    assert block.splitlines()[1].startswith(" package.json")
