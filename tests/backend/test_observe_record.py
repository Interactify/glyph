"""Two lists, and the reason there are two: accepting a characterization test does not require
deciding whether the behaviour is right. That is what makes the big list bulk-acceptable and keeps
the list a human actually reads down to the things evidence already flagged."""
import json

import pytest

from glyph.observe.record import RecordingStore, lists
from glyph.observe.stable import Fact, stable_across
from glyph.tools.browser import Seen


def _f(status=200, kind="response", url=None, resource_type="xhr"):
    return Fact(method="GET", url_pattern=url or f"/api/{status}", status=status,
                body_shape="{id:int}", kind=kind, resource_type=resource_type)


def _s(url):
    """A recorder observation, so a test can hand `save` the real thing `stable_across` returns."""
    return Seen(kind="response", method="GET", url=url, status=200, body_shape="{id:int}",
                text="", at=1.0, resource_type="xhr")


def test_the_two_lists_are_split_by_classification():
    out = lists([_f(200), _f(500), _f(404)])
    assert [f.status for f in out["tests"]] == [200]
    assert sorted(f.status for f in out["attention"]) == [404, 500]


def test_a_console_error_is_on_the_short_list_even_though_its_status_is_reasonable():
    """The split is `classify`'s answer, not a status comparison. A script that threw carries
    status 0 — reading the status alone files a page error as a test to pin, which is the one
    thing the whole two-list split exists to prevent."""
    out = lists([_f(status=0, kind="console-error"), _f(status=0, kind="page-error")])
    assert out["tests"] == []
    assert len(out["attention"]) == 2


def test_the_404s_a_user_test_provokes_on_purpose_stay_off_the_list_a_human_reads():
    """The noise that gets a feature switched off within a week. A user test opens a URL that does
    not exist BECAUSE that is what it is testing, and every one of those landed on the short list
    while the only evidence of who asked sat in a keyword nothing supplied."""
    out = lists([_f(404, resource_type="document"), _f(404, url="/api/gone", resource_type="xhr")])
    assert [f.url_pattern for f in out["tests"]] == ["/api/404"]
    assert [f.url_pattern for f in out["attention"]] == ["/api/gone"]


def test_a_recording_survives_a_round_trip(tmp_path):
    s = RecordingStore(str(tmp_path))
    s.save("sign-in", [_f(200)])
    assert [f.url_pattern for f in s.load("sign-in")] == ["/api/200"]


def test_every_field_of_a_fact_survives_the_round_trip(tmp_path):
    """A store that writes the url and drops `kind` reads a page error back as an ordinary 200,
    and the two lists then disagree with the run that produced them. The status must come back an
    int too: `classify` compares it numerically, and a "500" from JSON is not 500.

    Who issued the request is in the same position: dropped on the way to disk, the 404 a tester
    navigated to reads back as one the app fired at itself, and the file quietly disagrees with the
    run — which is worse than never having recorded it."""
    s = RecordingStore(str(tmp_path))
    facts = [_f(200), _f(404, resource_type="document"),
             _f(status=0, kind="page-error", url="/app", resource_type="")]
    s.save("sign-in", facts)
    loaded = s.load("sign-in")
    assert loaded == facts
    assert all(isinstance(f.status, int) for f in loaded)
    assert lists(loaded)["attention"] == lists(facts)["attention"]
    assert [f.url_pattern for f in lists(loaded)["attention"]] == ["/app"]


def test_loading_a_recording_that_does_not_exist_is_empty_not_an_error(tmp_path):
    assert RecordingStore(str(tmp_path)).load("never-run") == []


def test_a_recording_file_that_is_not_readable_json_is_empty_not_an_error(tmp_path):
    """Same answer as `SweepStore.load`: a half-written or hand-edited file is an unusable
    recording, and a crash here would take down the run that was only trying to compare against
    it. It reads as empty, which — per the rule below — is exactly what cannot then be saved on
    top of a real one."""
    s = RecordingStore(str(tmp_path))
    s.save("sign-in", [_f(200)])
    next(tmp_path.rglob("*.json")).write_text("{not json", encoding="utf-8")
    assert s.load("sign-in") == []


def test_an_empty_recording_is_not_written_over_a_real_one(tmp_path):
    """The `should_write` rule again: a run that observed nothing must not erase what a run that
    observed something left behind."""
    s = RecordingStore(str(tmp_path))
    s.save("sign-in", [_f(200)])
    s.save("sign-in", [])
    assert len(s.load("sign-in")) == 1


def test_the_store_says_it_refused_rather_than_reporting_a_save_that_did_not_happen(tmp_path):
    """Refusing silently is the failure this repository keeps paying for: the caller believes it
    recorded a flow, and the file on disk is a week old. The refusal has to be visible in the
    return value so the caller can say "observed nothing" instead of "recorded"."""
    s = RecordingStore(str(tmp_path))
    assert s.save("sign-in", [_f(200)]).written is True
    assert s.save("sign-in", []).written is False


def test_a_refusal_says_which_of_the_two_empties_it_was(tmp_path):
    """"The run did not observe" and "the two runs agreed on nothing" are opposite claims that
    arrive as the same empty list, and the store is where a person finds out which one emptied
    their recording. It reports the result's own reason rather than inventing a second one."""
    s = RecordingStore(str(tmp_path))
    silent = s.save("sign-in", stable_across([], [_s("/api/x")]))
    disagreed = s.save("sign-in", stable_across([_s("/api/a")], [_s("/api/b")]))

    assert (silent.written, disagreed.written) == (False, False)
    assert silent.reason == stable_across([], [_s("/api/x")]).reason
    assert silent.reason != disagreed.reason


def test_a_bare_empty_list_is_refused_for_the_only_reason_there_is(tmp_path):
    """A caller that hands over a list rather than a result kept nothing about how the list got
    empty, and the store says exactly that instead of guessing at one of the two."""
    s = RecordingStore(str(tmp_path))
    refused = s.save("sign-in", [])
    assert refused.written is False and refused.reason


def test_a_refused_save_is_falsy_so_the_obvious_check_still_sees_the_refusal(tmp_path):
    """The return value grew from a bool into something that can carry a reason, and an object is
    truthy by default — which would turn every `if not store.save(...)` in existence into a branch
    that never fires. A refusal reading as a success is the exact bug this store exists to
    prevent."""
    s = RecordingStore(str(tmp_path))
    assert s.save("sign-in", [_f(200)])
    assert not s.save("sign-in", [])


def test_a_result_carrying_facts_is_saved_like_the_list_it_wraps(tmp_path):
    """`stable_across` is the producer this store is fed by, so its result is a thing `save` takes
    directly. Requiring the caller to unwrap it is how the reason gets dropped on the floor."""
    s = RecordingStore(str(tmp_path))
    assert s.save("sign-in", stable_across([_s("/api/x")], [_s("/api/x")])).written is True
    assert [f.url_pattern for f in s.load("sign-in")] == ["/api/x"]


def test_an_empty_recording_leaves_no_file_behind_at_all(tmp_path):
    """Not "do not overwrite" but "do not write": an empty recording file is indistinguishable
    from a flow that genuinely stopped making requests, and creating one makes a run that failed
    look like a run that happened and saw nothing."""
    s = RecordingStore(str(tmp_path))
    assert s.save("never-observed", []).written is False
    assert list(tmp_path.rglob("*.json")) == []


def test_a_lazy_empty_result_cannot_erase_a_real_recording_either(tmp_path):
    """`not <generator>` is False for every generator, empty or not, so a guard that tests the
    argument as given lets a filtered-down-to-nothing result through — writes `{"facts": []}` over
    a real recording and reports True. The caller that hits this is the ordinary one: `save(name,
    (f for f in facts if ...))`, the shape `lists` already accepts."""
    s = RecordingStore(str(tmp_path))
    s.save("sign-in", [_f(200)])
    assert s.save("sign-in", (f for f in [] if f)).written is False
    assert [f.status for f in s.load("sign-in")] == [200]


def test_a_lazy_recording_that_does_have_facts_is_written_whole(tmp_path):
    """The other half of the same argument, and the reason the fix is to materialise rather than
    to count: a guard that consumes the iterable to measure it leaves nothing for the write, so
    the file lands empty while the return value still says True — the original bug with an extra
    step in front of it."""
    s = RecordingStore(str(tmp_path))
    assert s.save("sign-in", (f for f in [_f(200), _f(500)])).written is True
    assert sorted(f.status for f in s.load("sign-in")) == [200, 500]


def test_an_ordinary_redirect_is_a_test_to_pin_and_not_something_to_read():
    """`tests` is everything `classify` carries no verdict on, not "the ones that returned 200".
    A 302 is the app working; putting it on the short list because it is not 200 fills the list a
    human reads with the traffic the two-list split exists to keep out of it."""
    out = lists([_f(302), _f(204), _f(500)])
    assert sorted(f.status for f in out["tests"]) == [204, 302]
    assert [f.status for f in out["attention"]] == [500]


def test_a_second_real_recording_does_replace_the_first(tmp_path):
    """The guard is about EMPTINESS, not about the file already existing. "Never overwrite" passes
    the rule above and quietly freezes the recording at whatever the first run happened to see, so
    a genuine change in the app could never be recorded again."""
    s = RecordingStore(str(tmp_path))
    s.save("sign-in", [_f(200)])
    assert s.save("sign-in", [_f(500)]).written is True
    assert [f.status for f in s.load("sign-in")] == [500]


def test_two_flows_are_two_recordings(tmp_path):
    """A store that ignores the name has one file for the whole project, and every flow recorded
    after the first reads back as the last one that ran."""
    s = RecordingStore(str(tmp_path))
    s.save("sign-in", [_f(200)])
    s.save("checkout", [_f(500)])
    assert [f.status for f in s.load("sign-in")] == [200]
    assert [f.status for f in s.load("checkout")] == [500]


def test_a_recording_is_stored_under_the_project_and_not_wherever_its_name_points(tmp_path):
    """The name comes from a flow, which comes from a person or from a plan — not from this code.
    `<project_dir>/observe/<name>.json` with an unchecked name writes anywhere on the disk the
    process can reach, and the traversal is the whole of the bug."""
    s = RecordingStore(str(tmp_path / "project"))
    for bad in ("../escaped", "a/b", "..", "/etc/passwd", ""):
        with pytest.raises(ValueError):
            s.save(bad, [_f(200)])
        with pytest.raises(ValueError):
            s.load(bad)
    assert list(tmp_path.rglob("*.json")) == []


def test_what_is_written_is_json_a_human_can_read(tmp_path):
    """The file is the artefact a person opens when they want to know what the run saw, so its
    shape is part of the contract rather than a pickle detail."""
    s = RecordingStore(str(tmp_path))
    s.save("sign-in", [_f(200)])
    data = json.loads(next(tmp_path.rglob("*.json")).read_text(encoding="utf-8"))
    assert data["facts"][0]["url_pattern"] == "/api/200"
    assert data["facts"][0]["status"] == 200


def test_the_message_of_a_defect_survives_being_written_to_disk(tmp_path):
    """The other half of why the message rides on the `Fact`: only facts are persisted, so a
    message the store drops is gone the moment the recording is saved — and the file is what a
    person opens to find out what the run saw."""
    s = RecordingStore(str(tmp_path))
    thrown = Fact(method="", url_pattern="/dashboard", status=0, body_shape="",
                  kind="console-error", messages=("x is undefined", "y is null"))
    assert s.save("dashboard", [thrown]).written is True
    assert s.load("dashboard") == [thrown]
    assert json.loads(next(tmp_path.rglob("*.json")).read_text(
        encoding="utf-8"))["facts"][0]["messages"] == ["x is undefined", "y is null"]


def test_a_stored_message_that_is_not_a_list_of_strings_does_not_come_back_as_one(tmp_path):
    """A recording is a file on disk that a person can edit and an older version of this code can
    write. `tuple("x is undefined")` is a tuple of nineteen characters, which is the shape a
    hand-edited string turns into if it is trusted on the way in."""
    s = RecordingStore(str(tmp_path))
    s.save("dashboard", [_f(200)])
    path = next(tmp_path.rglob("*.json"))
    data = json.loads(path.read_text(encoding="utf-8"))
    data["facts"][0]["messages"] = "x is undefined"
    path.write_text(json.dumps(data), encoding="utf-8")

    assert s.load("dashboard")[0].messages == ()


# --- which repository the recording was made against ------------------------

def test_a_recording_remembers_which_repository_it_was_driven_against(tmp_path):
    """`part` decides the checkout a fix is branched, edited, built and gated in. The board is
    rebuilt from EVERY recording on disk, so a part held only by the run that happened to refresh it
    last is stamped on every other flow's findings too — recording the api flow moves the app flow's
    500 into the api's repository. The recording is the only thing that knows, so it is what
    remembers."""
    s = RecordingStore(str(tmp_path))
    s.save("sign-in", [_f(500)], part="frontend")
    assert s.part_of("sign-in") == "frontend"


def test_two_recordings_keep_two_different_repositories(tmp_path):
    """Rejects a store that remembers one part for the whole project — which is the bug one file
    down from where it was."""
    s = RecordingStore(str(tmp_path))
    s.save("sign-in", [_f(500)], part="frontend")
    s.save("checkout", [_f(500)], part="backend")
    assert (s.part_of("sign-in"), s.part_of("checkout")) == ("frontend", "backend")


def test_a_recording_that_never_said_which_repository_says_so(tmp_path):
    """A file written before the part was stored, and a file this version wrote without one, are
    the same thing: nothing is claimed. The caller then falls back to what it can infer about the
    project — guessing here would be the wrong-repository bug with an extra step in front of it."""
    s = RecordingStore(str(tmp_path))
    s.save("sign-in", [_f(500)])
    path = next(tmp_path.rglob("*.json"))
    data = json.loads(path.read_text(encoding="utf-8"))
    assert "part" not in data or data["part"] == ""
    path.write_text(json.dumps({"facts": data["facts"]}), encoding="utf-8")
    assert s.part_of("sign-in") == ""
    assert s.part_of("never-recorded") == ""


def test_re_recording_a_flow_against_another_repository_moves_it(tmp_path):
    """The part is refreshed with the facts, not pinned by the first run: an operator who corrects a
    surface's repository has to be able to correct the recording by recording it again."""
    s = RecordingStore(str(tmp_path))
    s.save("sign-in", [_f(500)], part="frontend")
    s.save("sign-in", [_f(500)], part="backend")
    assert s.part_of("sign-in") == "backend"


def test_a_refused_recording_does_not_change_which_repository_the_old_one_named(tmp_path):
    """`save` refusing an empty recording leaves the FILE alone, and the part is part of the file.
    A refusal that blanked the part would send the next fix into no repository at all."""
    s = RecordingStore(str(tmp_path))
    s.save("sign-in", [_f(500)], part="frontend")
    assert s.save("sign-in", [], part="").written is False
    assert s.part_of("sign-in") == "frontend"


def test_a_hand_edited_part_that_is_not_a_string_is_not_read_as_one(tmp_path):
    """The recording is a file a person can edit. A part read back as a list or a number reaches
    `Proposal.part` and then `_root_for`, and a repository lookup on a non-string is a crash inside
    the shift rather than the loud "no project directory" refusal."""
    s = RecordingStore(str(tmp_path))
    s.save("sign-in", [_f(500)], part="frontend")
    path = next(tmp_path.rglob("*.json"))
    for bad in (["frontend"], 7, {"name": "frontend"}, None):
        data = json.loads(path.read_text(encoding="utf-8"))
        data["part"] = bad
        path.write_text(json.dumps(data), encoding="utf-8")
        assert s.part_of("sign-in") == ""


# --- the recordings a project has ------------------------------------------

def test_every_recorded_flow_is_listed(tmp_path):
    """The board of observed findings is a projection of these files, so a flow missing from this
    list is a flow whose findings silently leave the board when any other flow is recorded."""
    s = RecordingStore(str(tmp_path))
    s.save("sign-in", [_f(500)])
    s.save("checkout", [_f(404)])
    assert s.names() == ["checkout", "sign-in"]


def test_the_recordings_are_listed_in_name_order_and_not_the_filesystems(tmp_path):
    """The board is built by walking this list, so its order is the order a person reads the cards
    in. `Path.glob` hands back the directory's own order — measured on this machine as
    `['middle', 'zebra', 'delta', 'alpha', 'kilo']` for the five names below — which is a hash of
    the name: stable, meaningless to a reader, and it moves as files are added and removed.

    A filesystem that happened to hand them back sorted would make this test pass without measuring
    anything, which is why there are five names and not two."""
    s = RecordingStore(str(tmp_path))
    for name in ("zebra", "alpha", "middle", "delta", "kilo"):
        s.save(name, [_f(500)])
    assert s.names() == ["alpha", "delta", "kilo", "middle", "zebra"]


def test_a_stray_file_beside_the_recordings_does_not_take_the_others_down_with_it(tmp_path):
    """`<project_dir>/observe/` is a directory a person can drop a file into, and `load` REFUSES a
    name `path_for` would not write — so a listing that reports every stem hands its own caller a
    name that raises. That is an HTTP 500 out of the recorder AFTER two full browser runs through a
    real flow have been paid for, and every other recording goes unread with it.

    `.hidden.json` is in the list because `glob` does not hide dotfiles (measured), which is the
    reason the check is a match against the same pattern `path_for` uses rather than a look for a
    separator."""
    s = RecordingStore(str(tmp_path))
    s.save("good", [_f(500)])
    for stray in ("my flow.json", ".hidden.json", "-x.json", "a b.json"):
        (tmp_path / "observe" / stray).write_text('{"facts": []}', encoding="utf-8")

    assert s.names() == ["good"]
    for name in s.names():
        s.load(name)      # every name this list yields is one `load` accepts, or the run dies here


def test_a_project_that_has_never_recorded_anything_lists_nothing(tmp_path):
    """The first run of the recorder reads the list before it writes anything, so a missing
    directory has to answer rather than raise."""
    assert RecordingStore(str(tmp_path / "nothing-here")).names() == []


def test_a_file_that_parses_but_is_not_a_recording_is_empty_and_not_a_crash(tmp_path):
    """"It parsed" is not "it is a recording": `json.loads` succeeds on a list, a string and a
    number, and `.get` on any of those is an AttributeError out of the recorder rather than the
    empty answer every other unusable file gets. Both readers go through the same check, so a part
    read from a list-shaped file cannot crash the run either."""
    s = RecordingStore(str(tmp_path))
    s.save("sign-in", [_f(200)], part="frontend")
    path = next(tmp_path.rglob("*.json"))
    for junk in ("[]", '["facts"]', '"a recording"', "7", "null"):
        path.write_text(junk, encoding="utf-8")
        assert s.load("sign-in") == []
        assert s.part_of("sign-in") == ""
