from glyph.improve.issues import (LEASE_LABEL, NEEDS_HUMAN_LABEL, blocked_comment, delivered_comment,
                                  format_issue, is_glyph_authored, issue_proposal_id, issue_to_proposal)
from glyph.knowledge.improve import Proposal, ProposalStore


# --- outward: Glyph's own work is recognisable so it's never re-adopted ----------------------------

def test_glyph_authored_issues_are_recognised():
    _, body = format_issue({"title": "Fix the thing", "category": "bugfix", "rationale": "because"})
    assert is_glyph_authored(body)                       # our own filed work carries the footer
    assert not is_glyph_authored("A human wrote this one by hand.")
    assert not is_glyph_authored("")


# --- outward: the evidence posted back on the issue ------------------------------------------------

def test_delivered_comment_carries_the_gate_evidence():
    p = {"title": "t", "source": {"last_gate": {"checks": {"tests": {"ok": True}, "build": {"ok": True}}},
                                  "summary": "Rewrote the parser."}}
    c = delivered_comment(p, "improve/autopilot")
    assert "improve/autopilot" in c
    assert "✅ tests" in c and "✅ build" in c
    assert "Rewrote the parser." in c


def test_blocked_comment_says_why_the_gate_refused():
    p = {"title": "t", "source": {"last_gate": {"checks": {"tests": {"ok": False}, "build": {"ok": True}}},
                                  "manual_reason": "the suite went red"}}
    c = blocked_comment(p)
    assert "❌ tests" in c and "✅ build" in c
    assert "the suite went red" in c


def test_comments_survive_a_proposal_with_no_gate_info():
    assert delivered_comment({"title": "t", "source": {}})          # no crash, still says something
    assert blocked_comment({"title": "t"})


# --- inward: a human-filed issue becomes a work item ----------------------------------------------

def test_issue_to_proposal_adopts_a_human_issue():
    p = issue_to_proposal({"number": 42, "title": "Signup button does nothing on mobile",
                           "body": "Tapping it just scrolls.", "labels": [{"name": "bug"}]},
                          "acme/site", "https://github.com/acme/site/issues/42", area="src")
    assert p is not None
    assert p.category == "issue" and p.tier == "subjective"        # no oracle → human judges "fixed"
    assert p.source["issue_number"] == 42 and p.source["from_github"] is True
    assert p.source["severity"] == "high"                          # a 'bug' label raises severity
    assert "Tapping it just scrolls." in p.rationale
    assert p.id == issue_proposal_id("acme/site", 42)              # stable, slug+number scoped


def test_issue_to_proposal_requires_a_real_area():
    """A subjective proposal with no area is refused outright by dispatch_fix_run — adopting one would
    park it as needs_manual forever AND consume the issue. Decline instead."""
    iss = {"number": 42, "title": "Something is broken", "body": "..."}
    assert issue_to_proposal(iss, "a/b", area="") is None
    assert issue_to_proposal(iss, "a/b", area="   ") is None
    assert issue_to_proposal(iss, "a/b", area="src") is not None
    assert issue_to_proposal(iss, "a/b", area="src").area == "src"


def test_issue_to_proposal_rejects_unusable_issues():
    assert issue_to_proposal({"number": 1, "title": "   "}, "a/b", area="src") is None    # no title
    assert issue_to_proposal({"title": "no number"}, "a/b", area="src") is None


def test_issue_proposal_id_is_stable_and_scoped():
    assert issue_proposal_id("a/b", 7) == issue_proposal_id("a/b", 7)
    assert issue_proposal_id("a/b", 7) != issue_proposal_id("a/b", 8)
    assert issue_proposal_id("a/b", 7) != issue_proposal_id("c/d", 7)


# --- the ledger: adopting an issue must never resurrect handled work ------------------------------

def test_add_new_is_purely_additive(tmp_path):
    store = ProposalStore(str(tmp_path))
    def ip(pid, status="proposed"):
        return Proposal(id=pid, category="issue", area="", title=pid, rationale="", planned_change="",
                        tier="subjective", source={"issue_number": int(pid[-1])}, est_risk="med", status=status)
    store.save([ip("issue1", status="dismissed"), ip("issue2", status="in_progress")])

    # a re-poll returns the same two issues plus a new one
    result = store.add_new([ip("issue1"), ip("issue2"), ip("issue3")])
    by_id = {p.id: p for p in result}

    assert by_id["issue1"].status == "dismissed"      # a dismissed issue is NOT resurrected as proposed
    assert by_id["issue2"].status == "in_progress"    # in-flight work is not clobbered
    assert by_id["issue3"].status == "proposed"       # the genuinely new one is added
    assert len(result) == 3


def test_labels_are_distinct_constants():
    assert LEASE_LABEL != NEEDS_HUMAN_LABEL
    assert LEASE_LABEL.startswith("glyph:") and NEEDS_HUMAN_LABEL.startswith("glyph:")


def test_label_names_handles_both_shapes():
    from glyph.improve.issues import label_names
    assert label_names({"labels": [{"name": "bug"}, "glyph", None]}) == ["bug", "glyph"]
    assert label_names({}) == []


async def test_an_adopted_issue_actually_passes_the_dispatch_scope_guard(tmp_path):
    """The regression that made the whole inward half dead on arrival: dispatch_fix_run refuses a
    subjective proposal with no area, so an unscoped adopted issue was parked as needs_manual forever.
    Guard the contract at the seam — an adopted issue must clear that specific check."""
    from glyph.improve.dispatch import dispatch_fix_run
    store = ProposalStore(str(tmp_path))
    p = issue_to_proposal({"number": 9, "title": "Checkout fails", "body": "boom"}, "a/b", area="src")
    store.save([p])

    class _DB:                       # dispatch must get PAST the scope guard before touching these
        async def list_parts(self, project_id):
            return []          # these doubles model a single-repository project

        async def get_project(self, pid): return {"root_dir": str(tmp_path)}
    res = await dispatch_fix_run(_DB(), None, str(tmp_path), p.id, run_command=None)

    # It must get PAST the scope guard. (It then stops on the next guard — this bare tmp dir has no
    # test/build script — which is the correct, unrelated refusal.)
    assert "auto-scoped" not in (res.get("error") or ""), res
    assert "no way to verify" in (res.get("error") or ""), res


def test_human_issues_are_not_ranked_below_everything(tmp_path):
    """A human asking for something is the strongest value signal — it must not sort under machine finds."""
    from glyph.improve.prioritize import value_score
    issue = {"category": "issue", "area": "src", "tier": "subjective", "source": {"severity": "med"}}
    lint = {"category": "improvement", "area": "src", "tier": "verifiable", "source": {"severity": "med"}}
    # The same serves rank for both (phase 6 passes it in): the goal bonus alone must lift the issue.
    assert value_score(issue, 0, None) > value_score(lint, 0, None)
