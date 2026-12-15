"""Pure unit tests for glyph.improve.sweeps — the sweep-marker store and suppression predicate.
No git, no server: `is_swept` only ever consults what it is handed.

Markers are keyed by (part, category), not category alone: a project is often several
repositories, and a commit sha only ever identifies a state in ONE of them (mirrors why
scan.py's `_proposal_id` appends `part`). `part == ""` is the single-repository case."""
import pytest
from glyph.improve.sweeps import STOCK_CATEGORIES, SweepStore, is_swept


# --- SweepStore -------------------------------------------------------------------------------

def test_store_starts_empty(tmp_path):
    assert SweepStore(str(tmp_path)).load() == {}


def test_store_roundtrips_a_marker_for_the_single_repo_case(tmp_path):
    store = SweepStore(str(tmp_path))
    store.set_marker("bugfix", "deadbeef")             # part defaults to ""
    reloaded = SweepStore(str(tmp_path)).load()
    marker = reloaded[("", "bugfix")]
    assert marker.commit == "deadbeef"
    assert marker.category == "bugfix"
    assert marker.part == ""
    assert marker.swept_at                              # stamped automatically


def test_store_keeps_two_parts_of_the_same_category_separate(tmp_path):
    """The exact scenario the part-less design got wrong: two repositories, same category, two
    unrelated commits — sweeping one must not touch, or collide with, the other."""
    store = SweepStore(str(tmp_path))
    store.set_marker("bugfix", "api-commit", part="api")
    store.set_marker("bugfix", "site-commit", part="site")
    reloaded = SweepStore(str(tmp_path)).load()
    assert reloaded[("api", "bugfix")].commit == "api-commit"
    assert reloaded[("site", "bugfix")].commit == "site-commit"
    assert len(reloaded) == 2


def test_sweeping_one_part_does_not_affect_another(tmp_path):
    store = SweepStore(str(tmp_path))
    store.set_marker("bugfix", "c1", part="api")
    store.set_marker("bugfix", "c2", part="api")        # re-sweep api — overwrites api only
    store.set_marker("security", "c3", part="site")
    reloaded = SweepStore(str(tmp_path)).load()
    assert reloaded[("api", "bugfix")].commit == "c2"
    assert reloaded[("site", "security")].commit == "c3"
    assert ("site", "bugfix") not in reloaded


def test_store_writes_beside_proposals_json(tmp_path):
    (tmp_path / "improve").mkdir()
    (tmp_path / "improve" / "proposals.json").write_text("{}")
    store = SweepStore(str(tmp_path))
    store.set_marker("security", "abc123", part="api")
    assert store.path == tmp_path / "improve" / "sweeps.json"
    assert store.path.is_file()


def test_deleting_the_improve_dir_unsweeps_everything(tmp_path):
    """'Start over' means the pile is unswept again — deleting improve/ (which also removes
    proposals.json) must leave SweepStore reading no markers at all, not a stale one."""
    import shutil
    store = SweepStore(str(tmp_path))
    store.set_marker("bugfix", "deadbeef", part="api")
    assert store.load()
    shutil.rmtree(tmp_path / "improve")
    assert SweepStore(str(tmp_path)).load() == {}


def test_set_marker_rejects_a_stream_category(tmp_path):
    store = SweepStore(str(tmp_path))
    with pytest.raises(ValueError):
        store.set_marker("dependencies", "deadbeef")
    with pytest.raises(ValueError):
        store.set_marker("build", "deadbeef", part="api")
    assert store.load() == {}          # the rejected call wrote nothing


def test_set_marker_requires_a_commit(tmp_path):
    store = SweepStore(str(tmp_path))
    with pytest.raises(ValueError):
        store.set_marker("bugfix", "")


def test_corrupt_marker_file_degrades_to_no_markers(tmp_path):
    (tmp_path / "improve").mkdir()
    (tmp_path / "improve" / "sweeps.json").write_text("not json")
    assert SweepStore(str(tmp_path)).load() == {}


def test_a_marker_file_written_before_part_keying_is_read_as_the_single_repo_case(tmp_path):
    """Migration: the OLD on-disk shape was flat, {category: {commit, swept_at}} — no part level at
    all. Silently dropping it would un-suppress a pile with no explanation, so it must load as
    part == "", not be discarded."""
    import json
    (tmp_path / "improve").mkdir()
    (tmp_path / "improve" / "sweeps.json").write_text(json.dumps(
        {"markers": {"bugfix": {"commit": "old-commit", "swept_at": "2026-01-01T00:00:00+00:00"}}}))
    reloaded = SweepStore(str(tmp_path)).load()
    assert reloaded[("", "bugfix")].commit == "old-commit"
    assert reloaded[("", "bugfix")].part == ""


def test_old_shape_marker_can_still_be_overwritten_by_a_new_part_scoped_sweep(tmp_path):
    import json
    (tmp_path / "improve").mkdir()
    (tmp_path / "improve" / "sweeps.json").write_text(json.dumps(
        {"markers": {"bugfix": {"commit": "old-commit", "swept_at": ""}}}))
    store = SweepStore(str(tmp_path))
    store.set_marker("bugfix", "new-commit", part="api")
    reloaded = store.load()
    assert reloaded[("", "bugfix")].commit == "old-commit"     # untouched
    assert reloaded[("api", "bugfix")].commit == "new-commit"  # newly added alongside it


# --- is_swept ----------------------------------------------------------------------------------

def test_no_marker_means_never_suppressed():
    assert is_swept("bugfix", "a.py", "", None) is False
    assert is_swept("bugfix", "a.py", "", {}) is False


def test_unchanged_file_is_suppressed():
    changed = {("", "bugfix"): {"other.py"}}
    assert is_swept("bugfix", "a.py", "", changed) is True


def test_changed_file_is_reported():
    changed = {("", "bugfix"): {"a.py"}}
    assert is_swept("bugfix", "a.py", "", changed) is False


def test_absent_pair_degrades_to_unswept():
    """A (part, category) with no entry in changed_files — no marker, or a marker whose commit no
    longer resolves — must never be treated as 'nothing changed' (which would suppress everything)."""
    changed = {("", "security"): {"other.py"}}       # ("", "bugfix") has no entry at all
    assert is_swept("bugfix", "a.py", "", changed) is False


def test_none_value_for_pair_degrades_to_unswept():
    changed = {("", "bugfix"): None}
    assert is_swept("bugfix", "a.py", "", changed) is False


def test_a_marker_in_one_part_does_not_suppress_the_same_category_in_another():
    """The exact bug the part-keying fixes: sweeping 'api' must not touch 'site's identical-looking
    finding in a file of the same relative path."""
    changed = {("api", "bugfix"): set()}          # api: a.py unchanged since its marker
    assert is_swept("bugfix", "a.py", "api", changed) is True
    assert is_swept("bugfix", "a.py", "site", changed) is False   # site has no marker at all


def test_stream_categories_are_never_suppressed_even_with_an_entry():
    """dependencies and build must never be suppressed, even if a caller mistakenly builds a
    changed_files entry for one of those names."""
    changed = {("", "dependencies"): set(), ("", "build"): set()}
    assert is_swept("dependencies", "package.json", "", changed) is False
    assert is_swept("build", "", "", changed) is False


def test_unlocated_finding_is_never_suppressed():
    changed = {("", "bugfix"): set()}                # every tracked file is "unchanged"
    assert is_swept("bugfix", "", "", changed) is False


def test_stock_categories_constant():
    assert STOCK_CATEGORIES == {"bugfix", "security"}


def test_absolute_path_finding_is_never_suppressed():
    """sources.py's `_rel` falls back to the RAW (often absolute) path for a file outside the
    scanned root. An absolute path can never appear in `changed` (every entry there is
    root-relative), so comparing them would always read "not changed" — suppressed not because
    anyone verified it, but because the two representations structurally can never match."""
    changed = {("", "bugfix"): set()}                # "every tracked file is unchanged"
    assert is_swept("bugfix", "/outside/the/root/a.py", "", changed) is False


def test_relative_path_finding_still_suppressible_alongside_absolute_guard():
    """The absolute-path guard must not swallow the ordinary, in-root case."""
    changed = {("", "bugfix"): {"b.py"}}
    assert is_swept("bugfix", "a.py", "", changed) is True   # unchanged, in-root → still suppressed


# --- SweepStore.clear_marker: undoing a sweep -------------------------------------------------

def test_clear_marker_removes_it(tmp_path):
    store = SweepStore(str(tmp_path))
    store.set_marker("bugfix", "deadbeef", part="api")
    store.set_marker("security", "c0ffee", part="api")
    remaining = store.clear_marker("bugfix", part="api")
    assert ("api", "bugfix") not in remaining
    assert ("api", "security") in remaining            # the other marker is untouched
    assert ("api", "bugfix") not in SweepStore(str(tmp_path)).load()


def test_clear_marker_on_a_part_with_no_such_marker_is_a_harmless_no_op(tmp_path):
    store = SweepStore(str(tmp_path))
    store.set_marker("bugfix", "deadbeef")
    result = store.clear_marker("security", part="nope")   # nothing to clear
    assert result == {("", "bugfix"): store.load()[("", "bugfix")]}
