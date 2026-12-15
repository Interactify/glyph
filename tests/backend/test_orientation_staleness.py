from pathlib import Path

from glyph.knowledge.orientation import Evidence, Orientation, sha_of, stale_evidence


def _write(root: Path, rel: str, text: str) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def test_fresh_orientation_has_no_stale_evidence(tmp_path):
    f = _write(tmp_path, "routes/api.php", "<?php Route::get('me');\n")
    o = Orientation(part="backend", evidence=[Evidence(path="routes/api.php", sha=sha_of(f))])
    assert stale_evidence(o, tmp_path) == []


def test_a_changed_file_makes_its_evidence_stale(tmp_path):
    f = _write(tmp_path, "routes/api.php", "<?php Route::get('me');\n")
    o = Orientation(part="backend", evidence=[Evidence(path="routes/api.php", sha=sha_of(f))])
    _write(tmp_path, "routes/api.php", "<?php Route::get('me'); Route::get('you');\n")
    stale = stale_evidence(o, tmp_path)
    assert [e.path for e in stale] == ["routes/api.php"]


def test_a_vanished_file_is_stale_rather_than_an_error(tmp_path):
    f = _write(tmp_path, "routes/api.php", "<?php\n")
    o = Orientation(part="backend", evidence=[Evidence(path="routes/api.php", sha=sha_of(f))])
    f.unlink()
    assert [e.path for e in stale_evidence(o, tmp_path)] == ["routes/api.php"]


def test_only_the_changed_entry_is_reported(tmp_path):
    a = _write(tmp_path, "routes/api.php", "a\n")
    b = _write(tmp_path, "next.config.mjs", "b\n")
    o = Orientation(part="x", evidence=[Evidence("routes/api.php", sha_of(a)),
                                        Evidence("next.config.mjs", sha_of(b))])
    _write(tmp_path, "next.config.mjs", "b changed\n")
    assert [e.path for e in stale_evidence(o, tmp_path)] == ["next.config.mjs"]


def test_an_orientation_with_no_evidence_is_never_stale(tmp_path):
    # A hand-written orientation may cite nothing. That is a weaker claim, not a stale one — it is
    # never re-derived because there is nothing to notice changing.
    assert stale_evidence(Orientation(part="x"), tmp_path) == []


def test_an_entry_with_empty_recorded_sha_is_stale(tmp_path):
    # A claim whose evidence was never verifiable (recorded sha="") is stale, even if the file
    # doesn't exist or never existed. This prevents claims that assert more than their evidence supports.
    o = Orientation(part="backend", evidence=[Evidence(path="routes/never_existed.php", sha="")])
    stale = stale_evidence(o, tmp_path)
    assert [e.path for e in stale] == ["routes/never_existed.php"]


def test_an_absolute_path_in_evidence_is_stale(tmp_path):
    # An absolute path in evidence cannot be verified as part-relative and is treated as stale.
    # This guards against escaping the repository.
    o = Orientation(part="backend", evidence=[Evidence(path="/etc/passwd", sha="abc123")])
    stale = stale_evidence(o, tmp_path)
    assert [e.path for e in stale] == ["/etc/passwd"]


def test_a_path_with_dotdot_that_escapes_is_stale(tmp_path):
    # A path using .. segments to escape the root is treated as stale.
    o = Orientation(part="backend", evidence=[Evidence(path="../../etc/passwd", sha="abc123")])
    stale = stale_evidence(o, tmp_path)
    assert [e.path for e in stale] == ["../../etc/passwd"]
