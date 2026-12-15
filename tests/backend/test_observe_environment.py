"""A missing file in an incomplete dev copy is not a defect, and the recorder must say so.

The feature's first real run put nine findings on a board and the person who owns the product said
eight were expected: their dev database is a copy of production, but the image files and the After
Effects projects were never copied because they run to many gigabytes. Eight in nine is exactly the
false-positive rate that gets a feature switched off within a week.

None of these tests asks whether behaviour is CORRECT — that is still not a question this layer can
answer. They separate the cases the evidence itself settles from the cases it does not, and the ones
it does not become `UNVERIFIABLE`: neither a pass nor a failure, the same third state `run.py` uses
for a journey that could not be checked and `ScanRun` uses for a scanner that never answered."""
from glyph.observe.classify import (CHARACTERIZATION, DEFECT, SUSPICIOUS, UNVERIFIABLE, classify)
from glyph.observe.record import lists
from glyph.observe.stable import Fact


def _f(url="/api/x", status=200, kind="response", rt="fetch", messages=()):
    return Fact(method="GET", url_pattern=url, status=status, body_shape="{}",
                kind=kind, resource_type=rt, messages=tuple(messages))


def test_a_missing_image_cannot_be_judged_from_a_partial_data_copy():
    """The eight findings. In production this 404 would be real; here the file was never copied, and
    nothing in a recording can tell those apart. So it is neither filed as a defect nor pinned as
    behaviour — both would be lies in one direction or the other."""
    assert classify(_f("/companies/{}/velux.png", status=404)) == UNVERIFIABLE
    assert classify(_f("/companies/{}/logo.jpg", status=404)) == UNVERIFIABLE
    assert classify(_f("/renders/{}/preview.mp4", status=404)) == UNVERIFIABLE
    assert classify(_f("/projects/{}/master.aep", status=404)) == UNVERIFIABLE


def test_a_missing_script_or_stylesheet_is_still_a_real_finding():
    """The line this rule must not cross, and the reason it is narrow. An image is DATA — it can be
    absent from a copy and present in production. A JS bundle or a stylesheet SHIPS WITH THE CODE,
    so its absence is a broken deployment wherever you find it. Excusing every static file would
    have swallowed that, which is why the extension list is media only."""
    assert classify(_f("/assets/index-abc123.js", status=404)) == SUSPICIOUS
    assert classify(_f("/assets/index-abc123.css", status=404)) == SUSPICIOUS
    assert classify(_f("/fonts/inter.woff2", status=404)) == SUSPICIOUS


def test_a_request_for_a_filename_that_is_literally_null_is_always_a_defect():
    """The one real finding out of the nine, and it survives BECAUSE it is not about a missing file.

    `resources/js/app/pages/root/company-select.js:41` builds
    `/companies/${e.id}/${encodeURI(e.image)}`, so a company whose `image` is null yields the string
    "null" in the path. The request should never have been sent. No data copy, however complete,
    would make it correct — so the environment rule must not reach it."""
    assert classify(_f("/companies/{}/null", status=404)) == DEFECT
    assert classify(_f("/companies/{}/undefined", status=404)) == DEFECT
    assert classify(_f("/companies/{}/NULL", status=404)) == DEFECT


def test_a_malformed_name_is_a_defect_even_with_an_extension_that_would_excuse_it():
    """Order matters, and this is the test that pins it. `null.png` is both a media file and a
    malformed name; if the environment rule ran first it would be excused, and the bug that produced
    it would never be mentioned."""
    assert classify(_f("/companies/{}/null.png", status=404)) == DEFECT


def test_a_console_error_that_only_reports_a_failed_load_cannot_be_judged_either():
    """Measured from the real recording rather than assumed. The console error on /app said exactly
    'Failed to load resource: the server responded with a status of 404 (Not Found)' — it IS the
    missing logos, counted a second time. Filing it as a defect reports the same environment gap
    twice and makes the short list look worse than the product is."""
    f = _f("/app", status=0, kind="console-error",
           messages=["Failed to load resource: the server responded with a status of 404 (Not Found)"])
    assert classify(f) == UNVERIFIABLE


def test_a_real_script_error_is_still_a_defect():
    """The other half of the same rule: only a load failure is excused. An actual exception in the
    app's own code is the app's behaviour whatever is missing from disk."""
    assert classify(_f("/app", status=0, kind="page-error",
                       messages=["TypeError: e.image is undefined"])) == DEFECT
    assert classify(_f("/app", status=0, kind="console-error", messages=[])) == DEFECT


def test_an_error_that_reports_a_failed_load_AND_something_else_stays_a_defect():
    """A mixed message must not be excused by its softest line."""
    assert classify(_f("/app", status=0, kind="console-error", messages=[
        "Failed to load resource: the server responded with a status of 404 (Not Found)",
        "TypeError: cannot read property 'id' of null"])) == DEFECT


def test_a_5xx_on_an_image_is_a_defect_because_no_copy_explains_a_500():
    """The environment rule is about ABSENCE. A server that errors while serving a file it does not
    have is broken in a way a complete data copy would not fix."""
    assert classify(_f("/companies/{}/velux.png", status=500)) == DEFECT


def test_an_unverifiable_finding_is_counted_and_not_quietly_dropped():
    """The rule this whole project keeps relearning: a check that could not be made must not vanish.
    Dropping these would rebuild the exact defect a week was spent closing — an absent finding
    reading as a clean bill of health."""
    out = lists([_f("/companies/{}/velux.png", status=404),
                 _f("/companies/{}/null", status=404),
                 _f("/api/ok", status=200)])
    assert [f.url_pattern for f in out["unverifiable"]] == ["/companies/{}/velux.png"]
    assert [f.url_pattern for f in out["attention"]] == ["/companies/{}/null"]
    assert [f.url_pattern for f in out["tests"]] == ["/api/ok"]


def test_the_nine_real_findings_reduce_to_one_on_the_human_list():
    """End to end, with the nine facts the live recording actually produced."""
    facts = [_f("/app", status=0, kind="console-error",
                messages=["Failed to load resource: the server responded with a status of 404 (Not Found)"])] + [
        _f(f"/companies/{{}}/{n}", status=404) for n in
        ("coloplast.png", "coloplast_atos.png", "eurojackpotlogo.png",
         "kindred-logotype---vertigo-2-black.png", "leopharma.png", "lotto-desktop.png", "velux.png")
    ] + [_f("/companies/{}/null", status=404)]
    out = lists(facts)
    assert [f.url_pattern for f in out["attention"]] == ["/companies/{}/null"]
    assert len(out["unverifiable"]) == 8
