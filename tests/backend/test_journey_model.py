"""The journey file, and the closed assertion vocabulary that keeps a journey from coupling to a
log format. `saw: carrier` is the load-bearing idea: reformatting a log line must not break it."""
from glyph.journeys.model import load_journeys

_GOOD = """
name: render-a-project
parts: [api, socket, render]
as: internal-admin
steps:
  - goto: /projects
  - click: "Render"
    expect:
      - part: socket
        saw: carrier
        within: 15s
"""


def _write(tmp_path, text, name="j.yaml"):
    d = tmp_path / ".glyph" / "journeys"
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_text(text)


def test_a_good_journey_parses(tmp_path):
    _write(tmp_path, _GOOD)
    js, problems = load_journeys(str(tmp_path))
    assert problems == []
    j = js[0]
    assert j.name == "render-a-project" and j.parts == ["api", "socket", "render"]
    assert j.account == "internal-admin"
    assert j.steps[1].expect[0].part == "socket"
    assert j.steps[1].expect[0].kind == "saw" and j.steps[1].expect[0].within == 15.0


def test_an_unknown_assertion_is_a_LOUD_problem_not_a_silent_drop(tmp_path):
    """`load_override` swallows every error into `[]` (plan.py:149-150), so a malformed dev-env.yaml
    produces nothing the user can see. That is the wrong behaviour to copy: a journey that silently
    lost its only assertion still reports green, which is the exact failure this feature exists to
    stop."""
    _write(tmp_path, _GOOD.replace("saw: carrier", "matches_regex: 'job \\\\d+'"))
    js, problems = load_journeys(str(tmp_path))
    assert js == []
    assert any("matches_regex" in p for p in problems)


def test_a_misspelled_expect_key_does_not_quietly_take_the_assertions_with_it(tmp_path):
    """The vocabulary has to be closed at the STEP level too, not only inside an expect entry.
    `expcet:` leaves a step with exactly one action, so the step itself is well formed; the reader
    then looks up the correctly spelled key, finds nothing, and hands back a step that clicks a
    button and asserts nothing — green forever, which is the one outcome this module exists to
    prevent. Rejects checking only the keys inside an expect entry."""
    _write(tmp_path, _GOOD.replace("    expect:", "    expcet:"))
    js, problems = load_journeys(str(tmp_path))
    assert js == []
    assert any("expcet" in p for p in problems)


def test_a_misspelled_qualifier_inside_an_expect_entry_is_a_problem(tmp_path):
    """`witin: 15s` parses clean today because the unknown-key report only runs when the assertion
    count is wrong — so the assertion survives with no wait at all and fails whenever the part is a
    beat slower than the browser. Rejects reporting unknown keys only on the failure path."""
    _write(tmp_path, _GOOD.replace("within: 15s", "witin: 15s"))
    js, problems = load_journeys(str(tmp_path))
    assert js == []
    assert any("witin" in p for p in problems)


def test_broken_yaml_is_reported_with_the_file_name(tmp_path):
    _write(tmp_path, "name: [unclosed\n", name="bad.yaml")
    js, problems = load_journeys(str(tmp_path))
    assert js == []
    assert any("bad.yaml" in p for p in problems)


def test_no_journeys_directory_is_not_an_error(tmp_path):
    assert load_journeys(str(tmp_path)) == ([], [])


def test_one_broken_file_does_not_take_the_journeys_beside_it_down(tmp_path):
    """Rejects the plausible wrong fix of `return [], problems` on the first problem: a directory
    is per-file, and a typo in a second journey must not quietly stop the first one from running."""
    _write(tmp_path, _GOOD)
    _write(tmp_path, "name: [unclosed\n", name="bad.yaml")
    js, problems = load_journeys(str(tmp_path))
    assert [j.name for j in js] == ["render-a-project"]
    assert any("bad.yaml" in p for p in problems)


def test_every_assertion_in_the_closed_vocabulary_parses(tmp_path):
    _write(tmp_path, """
name: v
parts: [a]
steps:
  - goto: /
    expect:
      - part: a
        saw: carrier
      - part: a
        created: renderqueue
      - part: a
        absent: carrier
        within: 5s
""")
    js, problems = load_journeys(str(tmp_path))
    assert problems == []
    assert [e.kind for e in js[0].steps[0].expect] == ["saw", "created", "absent"]
