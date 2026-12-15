"""The split that keeps a human's list short. Nothing here asks whether behaviour is CORRECT — that
question has no mechanical answer, and a model asked it invents one. These are the cases where the
evidence itself settles it."""
from glyph.observe.classify import classify
from glyph.observe.stable import Fact


def _f(status=200, kind="response", resource_type="xhr"):
    return Fact(method="GET", url_pattern="/api/x", status=status,
                body_shape="{id:int}", kind=kind, resource_type=resource_type)


def test_a_5xx_is_a_defect_and_never_a_test_to_pin():
    """Not a judgment: no product intends a 500. Pinning it as a characterization test would
    enshrine an outage as the contract."""
    assert classify(_f(status=500)) == "defect"


def test_a_console_error_is_a_defect():
    assert classify(_f(kind="console-error")) == "defect"
    assert classify(_f(kind="page-error")) == "defect"


def test_a_4xx_the_app_asked_for_itself_is_suspicious():
    """The app requested something it does not have. That is worth a human's eye — it is what we
    actually saw on this project: a 404 fired by the app right after a client was selected."""
    assert classify(_f(status=404, resource_type="xhr")) == "suspicious"
    assert classify(_f(status=404, resource_type="fetch")) == "suspicious"


def test_a_4xx_the_tester_navigated_to_is_ordinary():
    """Opening a URL that does not exist is a thing the user test does ON PURPOSE. A 404 there is
    the app behaving correctly, and must not fill the human list with noise.

    The evidence is the recorder's, not a caller's opinion: a `document` request is a navigation —
    somebody typed it or clicked a link — which is a fact about who issued the request rather than
    a judgment about whether the answer was right."""
    assert classify(_f(status=404, resource_type="document")) == "characterization"


def test_a_4xx_whose_issuer_was_not_recorded_is_still_suspicious():
    """The demotion happens only for a request positively identified as a navigation. A recording
    made before this field existed, or one whose request would not answer, says nothing about who
    asked — and the failure direction of "nothing" has to be one extra line for a human to read
    rather than a real 404 going unmentioned."""
    assert classify(_f(status=404, resource_type="")) == "suspicious"


def test_an_ordinary_response_carries_no_verdict_at_all():
    assert classify(_f(status=200)) == "characterization"
    assert classify(_f(status=302)) == "characterization"


def test_who_asked_never_excuses_a_5xx_or_an_error():
    """The resource type separates a 4xx the app fired from one the tester navigated to, and that
    is ALL it does. A server that failed, and a script that threw in the page, are the app's own
    behaviour no matter which of the two put the browser there."""
    assert classify(_f(status=500, resource_type="document")) == "defect"
    assert classify(_f(kind="console-error", resource_type="document")) == "defect"


def test_the_edges_of_each_band_are_where_they_are_written():
    """Off by one in either direction moves a real 500 into the maybe-list or a 400 out of it."""
    assert classify(_f(status=399)) == "characterization"
    assert classify(_f(status=400)) == "suspicious"
    assert classify(_f(status=499)) == "suspicious"
    assert classify(_f(status=500)) == "defect"


def test_a_kind_this_table_does_not_know_is_not_condemned_for_being_unfamiliar():
    """"Anything that is not a response is a defect" is the short way to write the error rule, and
    it convicts on no evidence: the next kind added to the recorder — a download, a navigation —
    would arrive already guilty. Only the two kinds that ARE errors are read as errors."""
    assert classify(_f(status=200, kind="download")) == "characterization"


def test_a_resource_type_this_table_does_not_know_is_not_excused_for_being_unfamiliar():
    """The mirror of the rule above, and the reason the navigation test is a membership test rather
    than `resource_type != "xhr"`: an image, a stylesheet or a font that 404s was asked for by the
    app itself, and the short way to write this clause would quietly excuse every one of them."""
    for issued_by_the_app in ("image", "stylesheet", "font", "script", "eventsource", "other"):
        assert classify(_f(status=404, resource_type=issued_by_the_app)) == "suspicious"


def test_nothing_returns_a_verdict_outside_the_three_the_caller_can_handle():
    """The two lists downstream are built by string comparison, so a fourth answer would silently
    fall out of both of them."""
    for status in (0, 100, 200, 204, 301, 400, 404, 418, 500, 503, 599, 999):
        for kind in ("response", "console-error", "page-error", "something-new"):
            for issuer in ("document", "xhr", "fetch", "", "something-new"):
                assert classify(_f(status=status, kind=kind, resource_type=issuer)) in (
                    "defect", "suspicious", "characterization")
