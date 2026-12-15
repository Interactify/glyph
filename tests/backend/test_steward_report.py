from glyph.steward.report import summarize_shift


def _p(**kw):
    return {"category": kw.get("category", "bugfix"), "status": kw.get("status", "proposed")}


def test_summarize_lists_what_needs_the_human():
    proposals = [
        _p(status="delivered"), _p(status="delivered"),                 # 2 on the branch to merge
        _p(category="initiative", status="review"),                     # 1 initiative to review
        _p(status="failed"),                                            # 1 gate-rejected
        _p(status="needs_manual"),                                      # 1 manual
        _p(category="health", status="proposed"),                       # 1 audit finding
        _p(status="merged"),                                            # noise
    ]
    rep = summarize_shift(proposals, {"fixed": 5, "failed": 1})
    assert rep["counts"]["delivered"] == 2 and rep["counts"]["review"] == 1
    joined = " ".join(rep["needs_you"])
    assert "merge" in joined and "review" in joined and "gate-rejected" in joined
    assert "human" in joined and "audit" in joined
    assert "5 delivered" in rep["summary"] and "1 couldn't be verified" in rep["summary"]


def test_summarize_clean_shift_has_no_action_items():
    rep = summarize_shift([{"category": "bugfix", "status": "merged"}], {"fixed": 3, "failed": 0})
    assert rep["needs_you"] == []
    # (`render_report`, the shift notification's body, went with the notification: phase 6 tells a
    # night's shifts once, in the morning digest — tests/backend/test_digest.py.)


def test_prs_left_open_are_the_first_thing_waiting_for_you():
    """In ship mode a passed fix never rests at `delivered` — it is `merged`, or `pr_open` when the
    base moved under it. That is the one state a shift can end in that needs a person, and it was
    counted nowhere: three PRs open across three repositories, an empty action list, no
    notification."""
    rep = summarize_shift(
        [{"status": "pr_open"}, {"status": "pr_open"}, {"status": "merged"}],
        {"fixed": 3, "failed": 0})
    assert rep["counts"]["pr_open"] == 2
    assert any("PR(s) opened but not merged" in x for x in rep["needs_you"])
    assert rep["counts"]["merged"] == 1
    # …but NOT in the summary: it is a ledger total, and that sentence is about this shift.
    assert "merged" not in rep["summary"]


def test_a_shift_that_merged_everything_leaves_nothing_waiting():
    rep = summarize_shift([{"status": "merged"}, {"status": "merged"}], {"fixed": 2, "failed": 0})
    assert rep["needs_you"] == []
    assert rep["counts"]["pr_open"] == 0


def test_findings_too_large_for_one_pull_request_are_named_as_waiting():
    """Autopilot never takes a plan-path finding, so without a line here it waits in silence."""
    rep = summarize_shift([
        {"status": "proposed", "tier": "advisory", "area": "src", "category": "design"},
        {"status": "proposed", "tier": "subjective", "area": "", "category": "ux"},
        {"status": "proposed", "tier": "verifiable", "area": "src", "category": "bugfix"},
        {"status": "planned", "tier": "advisory", "area": "src", "category": "design"},
    ], {"fixed": 0, "failed": 0})
    assert rep["counts"]["to_plan"] == 2
    assert "2 finding(s) too large for one pull request — Plan them" in rep["needs_you"]


def test_a_finished_plan_is_not_a_fix_waiting_to_be_merged():
    rep = summarize_shift([
        {"status": "delivered", "tier": "advisory", "category": "design",
         "source": {"plan_session_id": "s", "plan_done": True}},
    ], {"fixed": 0, "failed": 0})
    assert rep["counts"]["delivered"] == 0 and rep["needs_you"] == []
