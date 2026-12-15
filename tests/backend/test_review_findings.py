"""Parsing a review run's final message into structured findings."""
from glyph.improve.review_findings import (
    SEVERITIES, parse_findings, worst_severity, format_findings, notification_title,
    REVIEW_OUTPUT_CONTRACT,
)


def test_empty_array_is_clean_not_unparseable():
    status, findings = parse_findings('I read the whole diff and it is sound.\nFINDINGS\n[]')
    assert status == "clean"
    assert findings == []


def test_no_array_at_all_is_unparseable_never_clean():
    """Fail-safe: an answer we cannot read must not be reported as good news."""
    status, findings = parse_findings("Looks fine to me, nothing much to say.")
    assert status == "unparseable"
    assert findings == []


def test_parses_findings_and_sorts_worst_first():
    text = '''Here is what I found.
FINDINGS
[{"severity": "minor", "file": "a.py", "line": 3, "what": "stale comment", "why": "confusing"},
 {"severity": "critical", "file": "b.py", "line": 10, "what": "unawaited coroutine", "why": "silent no-op"}]'''
    status, findings = parse_findings(text)
    assert status == "findings"
    assert [f["severity"] for f in findings] == ["critical", "minor"]
    assert findings[0]["file"] == "b.py"
    assert findings[0]["line"] == 10


def test_last_array_wins_so_an_echoed_example_does_not_count():
    """The directive shows an example array and models echo it. The conclusion is the last one,
    the same rule parse_verdict uses for its verdict line."""
    text = '''The format you asked for was
[{"severity": "minor", "file": "example.py", "line": 1, "what": "EXAMPLE", "why": "EXAMPLE"}]
and my actual answer is
FINDINGS
[]'''
    status, findings = parse_findings(text)
    assert status == "clean"


def test_unknown_severity_is_demoted_never_promoted():
    status, findings = parse_findings('[{"severity": "BLOCKER", "file": "a.py", "what": "x", "why": "y"}]')
    assert status == "findings"
    assert findings[0]["severity"] == "minor"


def test_finding_with_no_what_is_dropped_and_an_all_empty_list_is_clean():
    status, findings = parse_findings('[{"severity": "critical", "file": "a.py", "what": "   "}]')
    assert status == "clean"
    assert findings == []


def test_finding_with_no_file_is_dropped():
    """Spec section 8: a finding nobody can locate cannot be acted on."""
    status, findings = parse_findings('[{"severity": "critical", "what": "the design is wrong"}]')
    assert status == "clean"
    assert findings == []


def test_a_finding_keeps_its_file_when_the_line_is_unusable():
    """line is optional — a file with no line is still locatable, so it survives."""
    status, findings = parse_findings('[{"severity": "minor", "file": "a.py", "line": "somewhere", "what": "x"}]')
    assert status == "findings"
    assert findings[0]["line"] == 0
    assert findings[0]["why"] == ""


def test_worst_severity():
    assert worst_severity([{"severity": "minor"}, {"severity": "important"}]) == "important"
    assert worst_severity([]) == ""


def test_format_findings_names_the_place_and_the_reason():
    out = format_findings([{"severity": "critical", "file": "b.py", "line": 10,
                            "what": "unawaited coroutine", "why": "silent no-op"}])
    assert "b.py:10" in out
    assert "unawaited coroutine" in out
    assert "silent no-op" in out


def test_format_findings_omits_an_unknown_line_rather_than_writing_zero():
    out = format_findings([{"severity": "minor", "file": "a.py", "line": 0, "what": "naming", "why": ""}])
    assert "a.py" in out
    assert ":0" not in out


def test_notification_titles_distinguish_the_three_outcomes():
    clean = notification_title("clean", [], "Bump lodash")
    bad = notification_title("findings", [{"severity": "critical"}], "Bump lodash")
    huh = notification_title("unparseable", [], "Bump lodash")
    assert "Bump lodash" in clean and "Bump lodash" in bad and "Bump lodash" in huh
    assert len({clean, bad, huh}) == 3
    assert "critical" in bad
    assert "1 issue" in bad and "1 issues" not in bad


def test_output_contract_names_every_severity_and_the_empty_case():
    for s in SEVERITIES:
        assert s in REVIEW_OUTPUT_CONTRACT
    assert "[]" in REVIEW_OUTPUT_CONTRACT


def test_sentinel_prevents_trailing_prose_from_overwriting():
    """Real defect repro: a critical finding followed by trailing prose containing brackets
    was silently reported as clean. The FINDINGS sentinel filters out prose."""
    text = '''FINDINGS
[{"severity": "critical", "file": "z.py", "what": "real one", "why": "r"}]
by the way the format looks like [[1,2],[3,4]]'''
    status, findings = parse_findings(text)
    assert status == "findings"
    assert len(findings) == 1
    assert findings[0]["severity"] == "critical"
    assert findings[0]["file"] == "z.py"
    assert findings[0]["what"] == "real one"


def test_sentinel_empty_array_followed_by_trailing_brackets():
    """Sentinel followed by [] means clean, even with trailing prose containing arrays."""
    text = '''FINDINGS
[]
by the way the format looks like [1,2]'''
    status, findings = parse_findings(text)
    assert status == "clean"
    assert findings == []


def test_no_sentinel_echoed_example_then_real_answer_wins():
    """Without FINDINGS sentinel, the last findings-shaped array wins.
    Keeps the existing echoed-example test passing."""
    text = '''The format you asked for was
[{"severity": "minor", "file": "example.py", "line": 1, "what": "EXAMPLE", "why": "EXAMPLE"}]
and my actual answer is
[{"severity": "critical", "file": "real.py", "line": 10, "what": "real", "why": "critical"}]'''
    status, findings = parse_findings(text)
    assert status == "findings"
    assert findings[0]["file"] == "real.py"


def test_no_sentinel_only_non_dict_arrays_unparseable():
    """Without FINDINGS sentinel, arrays like [[1,2],[3,4]] are not findings-shaped
    (not empty and not all dicts), so they are skipped. Pure non-dict arrays → unparseable."""
    text = '''Some discussion about data structures:
[[1,2],[3,4]]
Another mention of arrays: [1,2,3]
End of analysis.'''
    status, findings = parse_findings(text)
    assert status == "unparseable"
    assert findings == []


def test_notification_titles_plural_findings():
    """Assert plural grammar with 2+ findings."""
    multi = notification_title("findings", [{"severity": "critical"}, {"severity": "important"}], "Big refactor")
    assert "2 issues" in multi
    assert "2 issue" not in multi or "2 issues" in multi  # covers "2 issues" but not "2 issue"


def test_sentinel_with_non_shaped_array_then_real_findings():
    """FINDINGS followed by non-shaped array then real findings.
    The sentinel should skip non-shaped and find the real findings-shaped array."""
    text = '''FINDINGS
by the way here is an example shape [1,2,3] and the real answer is
[{"severity": "critical", "file": "z.py", "line": 5, "what": "real bug", "why": "bad"}]'''
    status, findings = parse_findings(text)
    assert status == "findings"
    assert len(findings) == 1
    assert findings[0]["severity"] == "critical"
    assert findings[0]["file"] == "z.py"
    assert findings[0]["what"] == "real bug"


def test_sentinel_with_non_shaped_on_both_sides_of_real_answer():
    """Non-shaped arrays before and after the real findings-shaped array.
    Sentinel should skip non-shaped and find the first findings-shaped."""
    text = '''[1,2,3]
FINDINGS
[4,5,6]
[{"severity": "important", "file": "app.py", "line": 20, "what": "issue", "why": "problem"}]
[7,8,9]'''
    status, findings = parse_findings(text)
    assert status == "findings"
    assert len(findings) == 1
    assert findings[0]["file"] == "app.py"


def test_findings_sentinel_only_non_shaped_real_findings_earlier():
    """FINDINGS sentinel exists but post-sentinel has only non-shaped arrays.
    Real findings-shaped array sits earlier. Should fall through and find it."""
    text = '''[{"severity": "critical", "file": "z.py", "what": "bug"}]
FINDINGS
[1,2,3]
[4,5,6]'''
    status, findings = parse_findings(text)
    assert status == "findings"
    assert len(findings) == 1
    assert findings[0]["file"] == "z.py"
