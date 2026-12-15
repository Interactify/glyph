"""§4.2's discriminator: a carrier appears in two or more parts, DIFFERS between two runs, and is
stable within a run. The middle test is the whole idea and the only reason no model is involved."""
from glyph.journeys.collect import Observation
from glyph.journeys.carrier import find_carrier


def _obs(part, at, line):
    return Observation(part=part, at=at, line=line)


def test_a_value_that_crosses_parts_and_changes_between_runs_is_the_carrier():
    a = [_obs("api", 1.0, "created renderqueue 4711"), _obs("render", 2.0, "picked up 4711")]
    b = [_obs("api", 1.0, "created renderqueue 4712"), _obs("render", 2.0, "picked up 4712")]
    r = find_carrier(a, b)
    assert r.value == "4711"
    assert sorted(r.parts) == ["api", "render"]


def test_a_constant_that_crosses_parts_is_not_a_carrier():
    """`queued` appears in three services and is identical in both runs. This is the case that makes
    the rule mechanical: no vocabulary, no model, no product knowledge."""
    a = [_obs("api", 1.0, "state queued"), _obs("render", 2.0, "state queued")]
    b = [_obs("api", 1.0, "state queued"), _obs("render", 2.0, "state queued")]
    assert find_carrier(a, b).value is None


def test_a_value_in_only_one_part_is_not_a_carrier():
    a = [_obs("api", 1.0, "created 4711")]
    b = [_obs("api", 1.0, "created 4712")]
    r = find_carrier(a, b)
    assert r.value is None
    assert "one part" in r.reason


def test_no_carrier_is_an_honest_answer_not_a_guess():
    """§4.3. When nothing satisfies the test the result says so; it never returns its best guess."""
    r = find_carrier([], [])
    assert r.value is None and r.reason


def test_candidates_from_the_code_scan_break_a_tie_but_cannot_invent_one():
    """Code-side candidates (§4.1) may PREFER one qualifying value over another. They must never
    promote a value that failed the run-side test — otherwise a stale scan fabricates a carrier."""
    a = [_obs("api", 1.0, "job 4711 tenant 99"), _obs("render", 2.0, "job 4711 tenant 99")]
    b = [_obs("api", 1.0, "job 4712 tenant 98"), _obs("render", 2.0, "job 4712 tenant 98")]
    assert find_carrier(a, b, candidates=["tenant"]).value == "99"
    assert find_carrier(a, b, candidates=["nothing-that-ran"]).value in {"4711", "99"}


def test_a_cross_part_constant_that_is_not_a_bare_word_is_not_a_carrier():
    """The DIFFERS clause on its own, with nothing else able to cover for it. A channel name, an
    image tag, a version string, a container name — the normal furniture of a real log — all cross
    parts and none of them is a word, so `_BORING` cannot reject them and only "present in run B
    too" can. Rejects deleting the run-diff and calling the longest cross-part token the carrier."""
    a = [_obs("api", 1.0, "publish render:progress job 4711"),
         _obs("render", 2.0, "subscribe render:progress job 4711")]
    b = [_obs("api", 1.0, "publish render:progress job 4712"),
         _obs("render", 2.0, "subscribe render:progress job 4712")]
    assert find_carrier(a, b).value == "4711"


def test_a_word_that_differs_between_runs_is_still_not_an_identity():
    """The word filter, with nothing covering for it. Two runs of the same journey need not end the
    same way — one finished, one was still queued — so a plain status word can cross parts AND
    differ between runs, and the only thing left to reject it is that a word identifies nothing."""
    a = [_obs("api", 1.0, "state rendering"), _obs("render", 2.0, "state rendering")]
    b = [_obs("api", 1.0, "state queued"), _obs("render", 2.0, "state queued")]
    assert find_carrier(a, b).value is None


def test_a_value_that_is_unstable_within_a_single_run_is_not_a_carrier():
    """"Stable within a single run" — a clock or a counter changes constantly and identifies nothing."""
    a = [_obs("api", 1.0, "t 111"), _obs("api", 1.5, "t 222"), _obs("render", 2.0, "t 333")]
    b = [_obs("api", 1.0, "t 444"), _obs("api", 1.5, "t 555"), _obs("render", 2.0, "t 666")]
    assert find_carrier(a, b).value is None


def test_a_sequence_number_both_parts_stamp_is_unstable_even_though_it_crosses_parts():
    """The stability clause, with nothing covering for it. A per-message sequence number crosses
    parts and changes between runs, so clauses one and two both pass it; what gives it away is that
    the same label carries a DIFFERENT value further down the same run, which is what a counter is
    and a carrier never is. Rejects dropping the clause (then `5002` is returned) and rejects
    counting lines instead of values (`4711` is logged more often than either heartbeat, and it is
    the carrier)."""
    a = [_obs("api", 1.0, "heartbeat 50010001"), _obs("render", 1.1, "heartbeat 50010001"),
         _obs("api", 2.0, "heartbeat 50010002"), _obs("render", 2.1, "heartbeat 50010002"),
         _obs("api", 1.5, "created job 4711"), _obs("render", 1.6, "picked up job 4711"),
         _obs("render", 2.5, "finished job 4711")]
    b = [_obs(o.part, o.at, o.line.replace("5001000", "6001000")
              .replace("4711", "4712")) for o in a]
    assert find_carrier(a, b).value == "4711"


def test_a_carrier_every_part_logs_beats_a_token_that_appears_twice():
    """The clause above must not be paid for by the opposite error. A carrier is logged MORE than
    its neighbours, once per thing that happened to it, so any "too many lines" rule rejects the
    best-threaded value first: here `4711` is on seven lines and the batch size on two. Rejects
    thresholding on line count, under which `8x2` wins."""
    a = [_obs("api", 1.0, "created renderqueue 4711"),
         _obs("api", 1.2, "queued renderqueue 4711 batch 8x2"),
         _obs("api", 3.0, "job 4711 done"),
         _obs("render", 1.5, "picked up 4711 batch 8x2"),
         _obs("render", 2.0, "rendering 4711"),
         _obs("render", 2.8, "finished 4711"),
         _obs("socket", 2.5, "progress 4711 100")]
    b = [_obs(o.part, o.at, o.line.replace("4711", "4712").replace("8x2", "9y3")) for o in a]
    assert find_carrier(a, b).value == "4711"


def test_sightings_minutes_apart_lose_to_sightings_seconds_apart():
    """`window` is the second thing allowed to choose between values that already qualified: a value
    one part emits and another echoes inside the window is threading THIS journey, where two
    sightings eight minutes apart are more likely a coincidence. It only orders — rejects the
    plausible wrong fix of dropping the far-apart value, which would lose a slow real carrier."""
    a = [_obs("api", 1.0, "alpha 4711"), _obs("render", 2.0, "alpha 4711"),
         _obs("api", 1.0, "beta 88888"), _obs("render", 500.0, "beta 88888")]
    b = [_obs("api", 1.0, "alpha 4712"), _obs("render", 2.0, "alpha 4712"),
         _obs("api", 1.0, "beta 88889"), _obs("render", 500.0, "beta 88889")]
    assert find_carrier(a, b).value == "4711"
    assert find_carrier(a, b, window=600.0).value == "88888"


def test_a_late_line_in_the_same_run_does_not_push_a_carrier_out_of_the_window():
    """What the window is asking is the question in the docstring above — did one part emit this
    and another echo it promptly — which is the gap ACROSS a part boundary, not the distance from a
    run's first line to its last. Measuring the whole run punishes the carrier for being logged
    again at the end, which every carrier is: `4711` is echoed by render one second after api
    printed it, and then mentioned once more five minutes later when the job finishes. Rejects
    first-to-last span, under which the pid wins."""
    a = [_obs("api", 1.0, "created renderqueue 4711"), _obs("render", 2.0, "picked up 4711"),
         _obs("api", 5.0, "worker pid 991 ready"), _obs("render", 6.0, "worker pid 991 ready"),
         _obs("api", 300.0, "job 4711 done")]
    b = [_obs(o.part, o.at, o.line.replace("4711", "4712").replace("991", "992")) for o in a]
    assert find_carrier(a, b).value == "4711"


def test_a_run_that_said_nothing_reads_differently_from_one_that_said_nothing_identifying():
    """`collect.py` raises rather than return `[]` precisely so that unread and empty stay apart;
    the reason handed on from here has to keep them apart too. Rejects the plausible shortcut of
    one "produced no output" branch covering both, which reports a talkative stack as mute."""
    silent = find_carrier([], [])
    talkative = find_carrier([_obs("api", 1.0, "state queued")], [_obs("api", 1.0, "state queued")])
    assert silent.value is None and talkative.value is None
    assert "no output" in silent.reason
    assert silent.reason != talkative.reason
