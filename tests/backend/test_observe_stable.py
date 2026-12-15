"""Two runs of the same flow. Anything that changed between them is data, not contract."""
from glyph.tools.browser import Seen
from glyph.observe.stable import stable_across


def _s(url, status=200, shape="{id:int}", method="GET", kind="response", resource_type="xhr"):
    return Seen(kind=kind, method=method, url=url, status=status,
                body_shape=shape, text="", at=1.0, resource_type=resource_type)


def test_a_request_that_behaved_identically_twice_is_stable():
    facts = stable_across([_s("/api/projects")], [_s("/api/projects")]).facts
    assert len(facts) == 1 and facts[0].status == 200


def test_a_request_seen_in_only_one_run_is_not_stable():
    """It may depend on timing, on data, or on what the tester happened to click. Asserting it
    would produce a test that fails for reasons the code did not cause."""
    assert stable_across([_s("/api/projects"), _s("/api/extra")], [_s("/api/projects")]) == \
           stable_across([_s("/api/projects")], [_s("/api/projects")])


def test_a_status_that_differed_between_runs_is_not_stable():
    assert stable_across([_s("/api/x", status=200)], [_s("/api/x", status=500)]).facts == []


def test_a_shape_that_differed_between_runs_is_not_stable():
    assert stable_across([_s("/api/x", shape="{id:int}")],
                         [_s("/api/x", shape="{id:str}")]).facts == []


def test_an_id_in_the_path_is_generalised_so_the_two_runs_can_meet():
    """Two runs create two different rows, so `/api/projects/4711` and `/api/projects/4712` are the
    same endpoint. Without this the interesting half of every recording falls out as unstable."""
    facts = stable_across([_s("/api/projects/4711")], [_s("/api/projects/4712")]).facts
    assert len(facts) == 1 and "{}" in facts[0].url_pattern


def test_a_uuid_in_the_path_is_generalised_too():
    """The other half of the same rule: plenty of products key rows by uuid rather than by number,
    and a recording of one of those would otherwise meet itself nowhere at all."""
    facts = stable_across([_s("/api/projects/3f2504e0-4f89-11d3-9a0c-0305e82c3301")],
                          [_s("/api/projects/8be1a2c4-1111-4f89-9a0c-0305e82c3399")]).facts
    assert len(facts) == 1 and facts[0].url_pattern == "/api/projects/{}"


def test_two_different_endpoints_are_not_generalised_into_each_other():
    """The generalisation has to stop at id-shaped segments. Collapsing every segment would make
    the whole recording agree with itself and report a contract nobody has."""
    assert stable_across([_s("/api/projects")], [_s("/api/users")]).facts == []


def test_the_same_path_with_a_different_method_is_not_the_same_fact():
    """`GET /api/projects` and `POST /api/projects` are two behaviours, and the recording is the
    only place that distinction survives."""
    assert stable_across([_s("/api/projects", method="POST")],
                         [_s("/api/projects", method="GET")]).facts == []


def test_a_query_string_does_not_split_one_endpoint_into_two():
    """Two runs page or filter differently; the endpoint is the same one. This is `canon_path`'s
    own rule, which is why this module reuses it rather than writing a second one."""
    facts = stable_across([_s("/api/projects?page=1")], [_s("/api/projects?page=2")]).facts
    assert len(facts) == 1 and facts[0].url_pattern == "/api/projects"


def test_a_console_error_seen_in_both_runs_is_a_fact_that_keeps_its_kind():
    """The kind travels, because it is what `classify` reads: an error reproduced twice is the
    strongest evidence a recording can carry, and it must not arrive looking like a 200."""
    err = _s("http://x.test/dashboard", status=0, shape="", kind="console-error", method="",
             resource_type="")
    facts = stable_across([err], [err]).facts
    assert [f.kind for f in facts] == ["console-error"]


def test_who_issued_the_request_travels_to_the_fact():
    """`classify` is downstream of this intersection and has nothing else to read: a 404 the app
    fired at itself and a 404 the tester navigated to are the same status, and only this field
    separates them. Dropping it here is where the whole distinction dies."""
    facts = stable_across([_s("/gone", status=404, resource_type="document")],
                          [_s("/gone", status=404, resource_type="document")]).facts
    assert [f.resource_type for f in facts] == ["document"]


def test_a_url_navigated_to_in_one_run_and_fetched_by_the_app_in_the_other_is_not_one_fact():
    """Two different behaviours that happen to share a URL. Merging them would have to pick one of
    the two resource types for the fact, and whichever it picked would be a claim about a run that
    did not do that — the same reason `GET` and `POST` are not merged either."""
    assert stable_across([_s("/api/x", resource_type="document")],
                         [_s("/api/x", resource_type="xhr")]).facts == []


def test_a_request_repeated_within_one_run_is_reported_once():
    """A poll fires eight times in a long run and twice in a short one. That is one contract, and
    eight copies of it would bury the rest of the list."""
    assert len(stable_across([_s("/api/x"), _s("/api/x"), _s("/api/x")], [_s("/api/x")]).facts) == 1


def test_a_run_that_observed_nothing_is_not_the_same_answer_as_two_runs_that_agreed_on_nothing():
    """The whole reason this returns a result rather than a list. "We did not observe" and "we
    observed, and nothing was stable" are opposite claims that both reduce to an empty list, and
    the plan's global constraint is that a recording which did not happen is not an empty
    recording. A caller handed `[]` twice cannot tell which one it was holding."""
    silent = stable_across([], [_s("/api/x")])
    disagreed = stable_across([_s("/api/a")], [_s("/api/b")])

    assert silent.facts == [] and disagreed.facts == []
    assert silent.reason != disagreed.reason
    assert "nothing was observed" in silent.reason
    assert "in common" in disagreed.reason


def test_a_result_that_did_find_something_says_why_those_facts_are_assertable():
    """`CarrierResult` fills its reason on the way out too, and for the same reason: a result read
    back later says on its face what it is claiming, rather than leaving the reader to infer it
    from a non-empty list."""
    assert stable_across([_s("/api/x")], [_s("/api/x")]).reason


def test_neither_run_producing_anything_is_still_a_run_that_did_not_observe():
    """The degenerate case reads the same way as one silent run: the answer is about observation
    having failed, not about the app being quiet."""
    both = stable_across([], [])
    assert both.facts == [] and "nothing was observed" in both.reason


def test_the_order_facts_come_back_in_does_not_depend_on_the_order_they_were_seen():
    """Two recordings of one flow arrive in whatever order the network delivered them, and a
    stored list that reshuffles itself between runs is a diff nobody can read."""
    a = [_s("/api/b"), _s("/api/a"), _s("/api/c")]
    b = [_s("/api/c"), _s("/api/b"), _s("/api/a")]
    assert stable_across(a, b) == stable_across(b, a)
    assert [f.url_pattern for f in stable_across(a, b).facts] == ["/api/a", "/api/b", "/api/c"]


def test_which_run_came_first_does_not_change_the_reason_either():
    """`stable_across(a, b)` and `stable_across(b, a)` answer the same question, so a reason that
    named "the first run" would make the two results unequal and the answer depend on argument
    order."""
    assert stable_across([], [_s("/api/x")]) == stable_across([_s("/api/x")], [])


def test_a_console_error_says_what_it_actually_was():
    """A defect on the list a human reads that cannot say what the error WAS is close to useless to
    whoever reads it. The message survives in the recorder's `Seen`, but only `Fact`s are persisted,
    so a message that does not travel here is gone the moment the recording is saved."""
    err = _s("http://x.test/dashboard", status=0, shape="", kind="console-error", method="",
             resource_type="")
    a = [Seen(**{**err.__dict__, "text": "TypeError: x is undefined"})]
    b = [Seen(**{**err.__dict__, "text": "TypeError: x is undefined"})]

    facts = stable_across(a, b).facts
    assert [f.messages for f in facts] == [("TypeError: x is undefined",)]


def test_two_different_errors_on_one_page_still_collapse_into_one_fact_but_name_both():
    """The collapse itself is correct — the two runs agree that this page throws — and it is why
    the messages have to ride along: without them one fact stands for two defects and says
    neither."""
    err = _s("http://x.test/dashboard", status=0, shape="", kind="console-error", method="",
             resource_type="")
    a = [Seen(**{**err.__dict__, "text": "x is undefined"}),
         Seen(**{**err.__dict__, "text": "y is null"})]
    b = list(reversed(a))

    facts = stable_across(a, b).facts
    assert len(facts) == 1
    assert facts[0].messages == ("x is undefined", "y is null"), "sorted, so two runs meet"
    assert stable_across(a, b) == stable_across(b, a)


def test_a_message_that_differs_between_runs_does_not_make_a_stable_defect_look_unstable():
    """The tension this field is caught in. A raw message is a VALUE, and this layer exists to
    strip values so two runs can meet — so the message stays out of the key. The page threw both
    times and that is the fact; what it said is not the same claim, and when the two runs disagree
    the honest answer is to report the defect and claim no message at all."""
    err = _s("http://x.test/dashboard", status=0, shape="", kind="console-error", method="",
             resource_type="")
    a = [Seen(**{**err.__dict__, "text": "x is undefined"})]
    b = [Seen(**{**err.__dict__, "text": "y is null"})]

    facts = stable_across(a, b).facts
    assert [f.kind for f in facts] == ["console-error"], "the defect is still reported"
    assert facts[0].messages == (), "and it does not claim a message neither run repeated"


def test_a_response_body_is_never_carried_as_a_message_even_when_both_runs_sent_the_same_one():
    """`text` on a response is the BODY, and a body's values are exactly what `body_shape` was
    reduced from in the first place. Carrying it for every kind is the one-line way to write this
    and it puts an id, a timestamp and a token straight back into the fact."""
    a = [Seen(kind="response", method="GET", url="/api/x", status=200, body_shape="{id:int}",
              text='{"id": 4711}', at=1.0, resource_type="xhr")]

    assert stable_across(a, list(a)).facts[0].messages == ()


def test_the_messages_one_fact_carries_are_bounded():
    """A page in a retry loop throws the same error with a different id in it every time, and each
    one is a distinct message. The fact is written whole to a JSON file a person opens."""
    from glyph.observe.stable import MAX_MESSAGES
    err = _s("http://x.test/dashboard", status=0, shape="", kind="console-error", method="",
             resource_type="")
    a = [Seen(**{**err.__dict__, "text": f"failed for job {i}"}) for i in range(MAX_MESSAGES * 3)]

    assert len(stable_across(a, list(a)).facts[0].messages) == MAX_MESSAGES
