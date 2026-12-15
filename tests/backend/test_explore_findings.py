"""Parsing an explore run's final message into a structured investigation report."""
from glyph.improve.explore_findings import (
    EXPLORE_OUTPUT_CONTRACT, SENTINEL, notification_title, parse_explore_report,
)


def test_a_confirmed_premise_with_full_report_is_read():
    text = '''I read the code and the finding holds.
EXPLORE_REPORT
{"premise_holds": true, "premise_note": "the endpoint really has no auth check",
 "touches": ["backend/glyph/server.py", "backend/glyph/auth.py"],
 "success_criteria": "a test that hits the endpoint unauthenticated and expects 401",
 "recommendation": "proceed"}'''
    report = parse_explore_report(text)
    assert report["status"] == "reported"
    assert report["premise_holds"] is True
    assert report["premise_note"] == "the endpoint really has no auth check"
    assert report["touches"] == ["backend/glyph/server.py", "backend/glyph/auth.py"]
    assert report["success_criteria"] == "a test that hits the endpoint unauthenticated and expects 401"
    assert report["recommendation"] == "proceed"


def test_a_premise_that_does_not_hold_is_recorded_as_such_not_dropped():
    text = '''EXPLORE_REPORT
{"premise_holds": false, "premise_note": "this file was already deleted last week",
 "touches": [], "success_criteria": "", "recommendation": "drop"}'''
    report = parse_explore_report(text)
    assert report["status"] == "reported"
    assert report["premise_holds"] is False
    assert report["recommendation"] == "drop"


def test_no_object_at_all_is_unparseable_never_a_confirmed_premise():
    """Fail-safe: an answer we cannot read must never be reported as a confirmed premise — that
    would be worse than silence, since it would be handed straight to a fix run as a green light."""
    report = parse_explore_report("Yeah, seems plausible I guess.")
    assert report["status"] == "unparseable"
    assert report["premise_holds"] is None


def test_an_object_missing_the_premise_key_is_unparseable():
    report = parse_explore_report('EXPLORE_REPORT\n{"touches": ["a.py"]}')
    assert report["status"] == "unparseable"


def test_sentinel_prevents_a_trailing_example_from_overwriting():
    text = '''EXPLORE_REPORT
{"premise_holds": true, "premise_note": "real", "touches": ["a.py"],
 "success_criteria": "run the new test", "recommendation": "proceed"}
by the way the shape looks like {"premise_holds": false}'''
    report = parse_explore_report(text)
    assert report["premise_holds"] is True
    assert report["premise_note"] == "real"


def test_last_object_wins_without_a_sentinel_so_an_echoed_example_loses():
    text = '''The format you asked for was
{"premise_holds": false, "premise_note": "EXAMPLE"}
and my real answer is
{"premise_holds": true, "premise_note": "real one", "touches": [], "success_criteria": "", "recommendation": "proceed"}'''
    report = parse_explore_report(text)
    assert report["premise_holds"] is True
    assert report["premise_note"] == "real one"


def test_a_bad_recommendation_value_is_dropped_not_invented():
    text = 'EXPLORE_REPORT\n{"premise_holds": true, "recommendation": "definitely-maybe"}'
    report = parse_explore_report(text)
    assert report["recommendation"] == ""


def test_non_string_touches_are_ignored_not_crashed_on():
    text = 'EXPLORE_REPORT\n{"premise_holds": true, "touches": "not-a-list"}'
    report = parse_explore_report(text)
    assert report["touches"] == []


def test_notification_titles_distinguish_the_three_outcomes():
    holds = notification_title({"status": "reported", "premise_holds": True}, "Bump lodash")
    doesnt = notification_title({"status": "reported", "premise_holds": False}, "Bump lodash")
    huh = notification_title({"status": "unparseable", "premise_holds": None}, "Bump lodash")
    assert "Bump lodash" in holds and "Bump lodash" in doesnt and "Bump lodash" in huh
    assert len({holds, doesnt, huh}) == 3


def test_output_contract_names_the_sentinel_and_every_field():
    assert "EXPLORE_REPORT" in EXPLORE_OUTPUT_CONTRACT
    for field in ("premise_holds", "premise_note", "touches", "success_criteria", "recommendation"):
        assert field in EXPLORE_OUTPUT_CONTRACT


# ---------------------------------------------------------------------------
# HOW the premise was settled, not just whether it holds.
#
# Two claims from a real review: "this async function always returns undefined" and "514 error
# suppressions". The first is false — the library returns a Promise even when given a callback,
# which takes three seconds to settle by RUNNING it and is exactly the kind of thing reasoning gets
# wrong. The second is a real number counting the wrong thing. An investigation that cannot say
# which of the two it did leaves the reader unable to weigh the answer.
# ---------------------------------------------------------------------------

def test_it_records_how_the_premise_was_settled():
    report = parse_explore_report(
        SENTINEL + '\n{"premise_holds": false, "premise_note": "ioredis returns a promise",'
        ' "checked_by": "ran `node -e ...` against the installed ioredis", "touches": [],'
        ' "success_criteria": "", "recommendation": "drop"}')
    assert report["premise_holds"] is False
    assert "node -e" in report["checked_by"]


def test_an_investigation_that_only_reasoned_says_nothing_and_is_not_invented():
    report = parse_explore_report(
        SENTINEL + '\n{"premise_holds": true, "premise_note": "looks right",'
        ' "touches": ["a.js"], "success_criteria": "x", "recommendation": "proceed"}')
    assert report["checked_by"] == ""


def test_an_unparseable_answer_still_carries_the_field():
    assert parse_explore_report("nothing here")["checked_by"] == ""
