"""Both gates, and only both. A part that is explained is left alone; a part with nothing to explain
costs nothing; and a human's orientation is never overwritten."""
from glyph.knowledge.orientation import Evidence, Orientation, sha_of


def _scan(**over) -> dict:
    base = {"edges": [], "unchecked": {}, "skipped": [], "parts": ["backend", "website"],
            "counts": {}, "oriented": []}
    base.update(over)
    return base


def _site(part, role, kind="http", canonical="/api/jobs", file="src/api.ts", line=1):
    return {"part": part, "role": role, "kind": kind, "canonical": canonical, "method": "GET",
            "file": file, "line": line, "fields": [], "parsed": False}


def _edge(kind, state, producers=(), consumers=(), canonical="/api/jobs"):
    return {"kind": kind, "method": "GET", "canonical": canonical, "state": state,
            "confidence": "low", "producers": list(producers), "consumers": list(consumers)}


def test_no_orientation_is_unexplained(tmp_path):
    from glyph.improve.diagnose import is_unexplained
    assert is_unexplained(None, str(tmp_path)) is True


def test_a_declared_orientation_is_never_overwritten(tmp_path):
    """A human wrote it, the same rule every other hand-declared row in Glyph follows."""
    from glyph.improve.diagnose import is_unexplained
    o = Orientation(part="backend", source="declared", complete=False,
                    evidence=[Evidence(path="gone.php", sha="")])
    assert is_unexplained(o, str(tmp_path)) is False


def test_an_incomplete_derived_orientation_is_retried(tmp_path):
    from glyph.improve.diagnose import is_unexplained
    o = Orientation(part="backend", source="derived", complete=False)
    assert is_unexplained(o, str(tmp_path)) is True


def test_a_complete_derived_orientation_is_explained_until_its_files_change(tmp_path):
    from glyph.improve.diagnose import is_unexplained
    f = tmp_path / "routes.php"
    f.write_text("<?php\n", encoding="utf-8")
    o = Orientation(part="backend", source="derived", complete=True,
                    evidence=[Evidence(path="routes.php", sha=sha_of(f))])
    assert is_unexplained(o, str(tmp_path)) is False
    f.write_text("<?php // changed\n", encoding="utf-8")
    assert is_unexplained(o, str(tmp_path)) is True


def test_a_situation_silencing_row_is_explained_only_for_the_situation_it_names(tmp_path):
    """The free "nothing here needed explaining" record has NO evidence, so `stale_evidence` can
    never reopen it — before the fingerprint it silenced its part for every future situation too,
    and gate 1 short-circuits before gate 2 is consulted.

    `unexplained_signals` reads a solution-wide `matched` set, so a claim recorded against another
    part can reveal a signal here with nothing in this part moving. The row can honestly silence the
    situation it was written for, and only that."""
    from glyph.improve.diagnose import is_unexplained, situation_fingerprint
    quiet = situation_fingerprint([])
    o = Orientation(part="worker", source="derived", complete=True, situation=quiet)
    assert is_unexplained(o, str(tmp_path), situation=quiet) is False
    moved = situation_fingerprint(["1 http producer(s) declared in worker, and no http seam matched"])
    assert is_unexplained(o, str(tmp_path), situation=moved) is True


def test_a_row_resting_on_evidence_is_not_reopened_by_the_situation_moving(tmp_path):
    """The clause is scoped to rows that carry a fingerprint, and `save_orientation` never writes
    one: a run's conclusion rests on files it read in the repository, not on one scan's signal list,
    and §1.5 says a run that reaches a conclusion stops the part firing again. Without this bound
    the new clause would re-diagnose every explained part in the solution whenever any neighbour
    recorded a claim."""
    from glyph.improve.diagnose import is_unexplained, situation_fingerprint
    f = tmp_path / "routes.php"
    f.write_text("<?php\n", encoding="utf-8")
    o = Orientation(part="backend", source="derived", complete=True,
                    evidence=[Evidence(path="routes.php", sha=sha_of(f))])
    assert o.situation == ""
    assert is_unexplained(o, str(tmp_path), situation=situation_fingerprint(["anything at all"])) is False


def test_a_kind_with_ends_in_this_part_and_no_matched_seam_is_a_signal():
    from glyph.improve.diagnose import unexplained_signals
    result = _scan(edges=[
        _edge("http", "unused-producer", producers=[_site("backend", "produces")]),
        _edge("http", "orphan-consumer", consumers=[_site("website", "consumes")],
              canonical="/api/me"),
    ])
    assert any("producer" in s for s in unexplained_signals(result, "backend"))
    assert any("consumer" in s for s in unexplained_signals(result, "website"))


def test_a_matched_seam_of_that_kind_silences_it():
    from glyph.improve.diagnose import unexplained_signals
    result = _scan(edges=[
        _edge("http", "matched", producers=[_site("backend", "produces")],
              consumers=[_site("website", "consumes")]),
        _edge("http", "unused-producer", producers=[_site("backend", "produces")],
              canonical="/api/unused"),
    ])
    assert unexplained_signals(result, "backend") == []


def test_an_external_edge_is_not_a_gap():
    """An external edge is consumer-only by construction — the producer is somebody else's server —
    so it is always orphan-consumer. Reading that as a gap would diagnose every part forever."""
    from glyph.improve.diagnose import unexplained_signals
    result = _scan(edges=[_edge("external", "orphan-consumer",
                                consumers=[_site("website", "consumes", kind="external")],
                                canonical="stripe.com/v1/charges")])
    assert unexplained_signals(result, "website") == []


def test_a_skip_row_and_an_unchecked_extension_are_signals():
    from glyph.improve.diagnose import unexplained_signals
    skipped = _scan(skipped=[{"part": "backend", "file": "big.php", "reason": "size",
                              "detail": "", "line": 0}])
    assert any("could not read" in s for s in unexplained_signals(skipped, "backend"))
    unchecked = _scan(unchecked={".go": ["worker/main.go", "other/x.go"]})
    assert any(".go" in s for s in unexplained_signals(unchecked, "worker"))
    assert unexplained_signals(unchecked, "backend") == []


def test_the_fingerprint_is_stable_and_order_independent():
    from glyph.improve.diagnose import situation_fingerprint
    a = situation_fingerprint(["two http consumers", "one skip"])
    b = situation_fingerprint(["one skip", "two http consumers"])
    assert a == b and len(a) == 10
    assert a != situation_fingerprint(["two http consumers"])


def test_a_skip_signal_names_where_the_unreadable_files_live():
    """The count and the reason are not enough for the model to act on.

    "24 file(s) in acme-api the scan could not read (size)" is true and useless: the one
    claim that would fix it is `build_dir`, and recording a build_dir requires knowing WHICH
    directory. Without the location the model has to go hunting, and on a real solution it did not —
    it left `build_dirs` as ["node_modules", "vendor"] while all 24 unreadable files sat under
    `public/js`, the compiled output of the app's own frontend. That blind spot is exactly where a
    consumer of the routes the scan then called unused would have been found.

    The shared directory is read off the paths, never guessed. With no shared directory, the signal
    says only what it did before."""
    from glyph.improve.diagnose import unexplained_signals

    skipped = [{"part": "api", "file": f"public/js/app/chunk-{i}.js", "reason": "size",
                "detail": "over the read limit", "line": 0} for i in range(24)]
    signal = " ".join(unexplained_signals({"skipped": skipped, "edges": []}, "api"))
    assert "could not read" in signal
    assert "public/js" in signal

    scattered = [{"part": "api", "file": "a/one.js", "reason": "size", "detail": "", "line": 0},
                 {"part": "api", "file": "b/two.js", "reason": "size", "detail": "", "line": 0}]
    plain = " ".join(unexplained_signals({"skipped": scattered, "edges": []}, "api"))
    assert "could not read" in plain
    assert "under " not in plain


def test_a_deferred_part_is_recorded_where_the_panel_can_read_it(tmp_path):
    """`MAX_PER_SCAN` is 2, so a solution with four parts that all need explaining leaves two
    waiting. That is a deliberate bound on model time — but the only place it was ever said was a
    log line, and the log keeps 80 entries and trims the oldest.

    The loop enqueues its runs and logs the deferral IMMEDIATELY, then those runs emit hundreds of
    tool-call lines that push the message out. So the user saw two parts reading "Nothing recorded
    yet" with nothing anywhere explaining why — indistinguishable from a part nobody ever scanned.

    Written to the project directory so it survives the reload the log does not."""
    from glyph.improve.diagnose import queued_parts, record_queue

    assert queued_parts(str(tmp_path)) == []

    record_queue(str(tmp_path), ["acme-socket-redis", "acme.example"])
    assert queued_parts(str(tmp_path)) == ["acme-socket-redis", "acme.example"]

    # Each scan replaces the queue outright. A part explained on the next scan must stop claiming
    # to be waiting, and nothing else revises this file.
    record_queue(str(tmp_path), ["acme.example"])
    assert queued_parts(str(tmp_path)) == ["acme.example"]

    record_queue(str(tmp_path), [])
    assert queued_parts(str(tmp_path)) == []

    # An unreadable or malformed file costs the hint, never the panel.
    (tmp_path / "diagnose_queue.json").write_text("{ not json")
    assert queued_parts(str(tmp_path)) == []
