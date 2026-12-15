"""`complete` is what makes "this run reached a conclusion" durable, and the default has to be True
or every orientation already on disk — every one a human wrote — reads as an unfinished run."""
import pytest

from glyph.knowledge.orientation import (Evidence, Orientation, OrientationStore, confine_evidence,
                                         sha_of)


def test_complete_defaults_to_true_so_existing_orientations_stay_explained():
    assert Orientation(part="backend").complete is True
    # An orientation.json written before this field existed has no "complete" key at all.
    old = {"part": "backend", "path_prefixes": [], "build_dirs": [], "own_hosts": [],
           "evidence": [], "note": "", "source": "declared"}
    assert Orientation.from_dict(old).complete is True


def test_complete_round_trips_through_the_store(tmp_path):
    store = OrientationStore(str(tmp_path))
    store.save(Orientation(part="backend", source="derived", complete=False,
                           evidence=[Evidence(path="routes/api.php", sha="abc")]))
    again = store.load()["backend"]
    assert again.complete is False and again.source == "derived"
    assert "complete" in Orientation(part="x").to_dict()


def test_confine_evidence_hashes_what_it_reads(tmp_path):
    (tmp_path / "routes").mkdir()
    f = tmp_path / "routes" / "api.php"
    f.write_text("<?php Route::get('me');\n", encoding="utf-8")
    evidence, err = confine_evidence(tmp_path, ["routes/api.php", "  ", ""])
    assert err == ""
    assert [e.path for e in evidence] == ["routes/api.php"]
    assert evidence[0].sha == sha_of(f)


def test_confine_evidence_refuses_an_absolute_or_traversing_path(tmp_path):
    # pathlib silently discards the left operand when the right is absolute.
    _, err = confine_evidence(tmp_path, ["/etc/passwd"])
    assert "escapes" in err
    _, err = confine_evidence(tmp_path, ["../../../../etc/passwd"])
    assert "escapes" in err


def test_require_readable_is_off_by_default_and_refuses_when_on(tmp_path):
    """A declared orientation may name a file that has gone — stale_evidence then reports it. A
    DERIVED one may not: sha_of returns "" for anything it cannot read and stale_evidence treats ""
    as stale, so such a row would be unexplained forever."""
    evidence, err = confine_evidence(tmp_path, ["routes/gone.php"])
    assert err == "" and evidence[0].sha == ""

    _, err = confine_evidence(tmp_path, ["routes/gone.php"], require_readable=True)
    assert "could not be read" in err and "routes/gone.php" in err
