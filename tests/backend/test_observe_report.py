"""What a recording's ATTENTION list becomes on the improve board.

`journeys/report.py`'s tests are the model: the function is pure, so what is measured here is the
shape of the work it produces — the fields a fix actually needs, and the ones whose absence makes a
card unworkable rather than merely ugly.

The write DECISION is not here and cannot be: an empty list from this function and an empty list
from a browser that never reached the app are the same object. That distinction is `Saved`'s and
`StableResult`'s, and test_observe_core.py measures the caller keeping it."""
from glyph.observe.classify import CHARACTERIZATION, classify
from glyph.observe.record import lists
from glyph.observe.report import AUDIT_KIND, findings_to_proposals
from glyph.observe.stable import Fact


def _fact(url="/api/report", status=500, kind="response", method="GET", resource_type="xhr",
          messages=()):
    return Fact(method=method, url_pattern=url, status=status, body_shape="{error:str}",
                kind=kind, resource_type=resource_type, messages=tuple(messages))


def test_what_needs_a_person_becomes_a_health_proposal():
    """`health` is already shift-pickable (`_AUTOPILOT_SUBJECTIVE`), and `audit_kind` is what the
    refresh replaces by — a proposal filed under any other kind is never refreshed by a later
    recording and never cleared when the app stops doing it."""
    props = findings_to_proposals([_fact()], journey="pick-a-client")

    assert len(props) == 1
    p = props[0]
    assert (p.category, p.source["audit_kind"], p.tier) == ("health", AUDIT_KIND, "subjective")
    assert p.status == "proposed" and p.found_by == "audit"
    assert "/api/report" in p.title and "500" in p.title


def test_a_behaviour_to_pin_is_never_work():
    """The long list carries no verdict — "this is what happens today" is the whole claim — and it
    is bulk-acceptable precisely because accepting it decides nothing. `classify` is asked again
    here rather than trusted, so handing over a whole recording still cannot file a 200 as a
    defect."""
    facts = [_fact("/api/clients", status=200), _fact("/api/report", status=500)]
    assert [classify(f) for f in facts][0] == CHARACTERIZATION      # the premise, pinned

    props = findings_to_proposals(facts, journey="pick-a-client")

    assert [p.area for p in props] == ["/api/report"]


def test_a_404_the_tester_navigated_to_is_not_a_finding():
    """Who asked is evidence the recorder observed, and it is the whole difference between "the app
    requests something it does not have" and "the test opened a URL that does not exist on
    purpose". Counting the second fills the short list with the noise that gets a capability
    switched off within a week."""
    navigated = _fact("/nope", status=404, resource_type="document")
    by_the_app = _fact("/companies/{}/null", status=404, resource_type="image")

    props = findings_to_proposals(lists([navigated, by_the_app])["attention"], journey="j")

    assert [p.area for p in props] == ["/companies/{}/null"]


def test_every_proposal_can_actually_be_dispatched():
    """An empty `area` is not cosmetic: `dispatch_fix_run` (improve/dispatch.py:208) parks a
    subjective proposal without one as `needs_manual` and refuses to scope a fix, so it can only
    ever be worked by a human reading the ledger by hand. `part` is the same class of defect one
    layer down — a `health` proposal with no part is picked by the shift and then refused with "no
    project directory" — so the caller's part has to arrive on the card."""
    props = findings_to_proposals([_fact(), _fact("/app", status=0, kind="console-error",
                                                  method="", resource_type="")],
                                  journey="pick-a-client", part="frontend")

    assert len(props) == 2
    assert all(p.area.strip() for p in props), [p.area for p in props]
    assert all(p.part == "frontend" for p in props)


def test_the_same_defect_seen_by_two_journeys_is_one_card():
    """One behaviour of the app, not two pieces of work. Two cards would have to be fixed,
    dismissed and swept twice — and `replace_audit_kind` de-dupes by id, so this is also what stops
    a re-recording filing a finding beside the one already being worked."""
    a = findings_to_proposals([_fact()], journey="pick-a-client")[0]
    b = findings_to_proposals([_fact()], journey="checkout")[0]

    assert a.id == b.id
    assert findings_to_proposals([_fact("/api/other")], journey="pick-a-client")[0].id != a.id


def test_the_journey_it_was_seen_in_is_on_the_card():
    """Evidence, not identity. Whoever picks the card has to be able to reproduce it, and "the app
    did this while THIS flow ran" is the only reproduction instruction a recording can give."""
    p = findings_to_proposals([_fact()], journey="pick-a-client")[0]

    assert p.source["journey"] == "pick-a-client"
    assert "pick-a-client" in p.rationale


def test_what_the_error_actually_said_reaches_the_card():
    """A defect card that cannot say what the error was is close to useless to whoever reads it —
    and the message is the one value `stable.py` carries, precisely because nothing else survives
    the recording being written to a file."""
    p = findings_to_proposals([_fact("/app", status=0, kind="console-error", method="",
                                     resource_type="", messages=("x is not a function",))],
                              journey="pick-a-client")[0]

    assert "x is not a function" in p.rationale
    assert p.source["messages"] == ["x is not a function"]


def test_a_defect_with_no_message_says_nothing_rather_than_something_empty():
    """Two runs that threw different errors agree on no message at all (`stable_across` intersects
    them), which is the common case — the card must then be a card about a script error, not one
    quoting an empty string."""
    p = findings_to_proposals([_fact("/app", status=0, kind="console-error", method="",
                                     resource_type="", messages=("", "  "))],
                              journey="pick-a-client")[0]

    assert p.source["messages"] == []
    assert p.rationale.strip() == p.rationale and "\n\n" not in p.rationale


def test_the_evidence_sets_the_severity():
    """Nobody ships a plan to return 500, and a script error is never intended — while a 4xx the app
    fired at itself is evidence worth one person's eye and not proof of anything (a 401 before
    sign-in and a 404 behind a feature flag are both ordinary). Filing all three at one severity
    throws away the only ranking this layer can honestly make."""
    sev = {p.area: p.source["severity"] for p in findings_to_proposals(
        [_fact("/api/report", status=500),
         _fact("/app", status=0, kind="console-error", method="", resource_type=""),
         # NOT `/companies/{}/null`, which this test used to use. A path segment that is the
         # string form of nothing is now a DEFECT in its own right (classify._EMPTY_NAMES): the
         # request should never have been sent, whatever is on disk. This row is about an ORDINARY
         # app-issued 4xx, so it needs an ordinary path.
         _fact("/api/missing", status=404, resource_type="fetch")], journey="j")}

    assert sev == {"/api/report": "high", "/app": "high", "/api/missing": "med"}


def test_the_open_question_is_the_one_the_evidence_raises():
    """A 4xx the app asked for has two honest fixes — make the thing exist, or stop asking — and a
    planned change that assumes the first sends the fixer to create a route nobody wanted. The
    measured case is a logo file literally named `null`, where creating it is the wrong answer."""
    p = findings_to_proposals([_fact("/companies/{}/null", status=404, resource_type="image")],
                              journey="j")[0]

    assert "stop asking" in p.planned_change


def test_nothing_observed_files_nothing():
    """The empty case, and the reason it says nothing about whether a run happened: this answer is
    identical for a clean app and for a browser that never started. The caller carries that
    difference (see the module docstring)."""
    assert findings_to_proposals([], journey="pick-a-client") == []
    assert findings_to_proposals(None, journey="pick-a-client") == []
