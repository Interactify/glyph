"""Journey results become advisory health proposals — and a run that reached nothing must not be
able to DELETE the previous ones."""
from glyph.journeys.run import JourneyResult
from glyph.journeys.report import findings_to_proposals, should_write


def test_a_red_journey_becomes_a_health_proposal_with_a_non_empty_area():
    """A subjective proposal with an empty `area` can never be auto-fixed (dispatch.py:208)."""
    r = JourneyResult(name="render", state="red", carrier="4711",
                      reasons=["step 2: part 'render' never saw '4711'"])
    props = findings_to_proposals([r], part="api")
    assert len(props) == 1
    p = props[0]
    assert p.category == "health" and p.tier == "subjective"
    assert p.source["audit_kind"] == "journey"
    assert p.area and p.part == "api"
    assert "4711" in p.rationale


def test_an_unverifiable_journey_files_nothing():
    """It is not evidence of a defect. Filing it would turn every outage into a backlog item."""
    r = JourneyResult(name="render", state="unverifiable", reasons=["could not load"])
    assert findings_to_proposals([r], part="api") == []


def test_a_green_journey_files_nothing():
    assert findings_to_proposals([JourneyResult(name="r", state="green")], part="api") == []


def test_a_run_that_verified_nothing_must_not_overwrite_the_board():
    """replace_audit_kind(kind, []) DELETES that kind's proposed findings. Every existing caller
    guards with an 'any_loaded' flag first; this is that guard, made explicit and testable."""
    assert should_write([JourneyResult(name="r", state="green")]) is True
    assert should_write([JourneyResult(name="r", state="red")]) is True
    assert should_write([JourneyResult(name="r", state="unverifiable")]) is False
    assert should_write([]) is False


def test_two_journeys_that_broke_are_two_separate_findings():
    """Rejects an id derived from the CATEGORY alone: `sha1("health|journey")` would collide, and
    `replace_audit_kind` keys on id — the second journey would silently overwrite the first."""
    props = findings_to_proposals(
        [JourneyResult(name="render", state="red", reasons=["a"]),
         JourneyResult(name="checkout", state="red", reasons=["b"])], part="api")
    assert len({p.id for p in props}) == 2
