from glyph.knowledge.orientation import Evidence, Orientation, OrientationStore


def _o(part="backend", **over):
    base = dict(
        part=part,
        path_prefixes=[{"files": "routes/api*.php", "prefix": "/api"}],
        build_dirs=["out", ".next"],
        own_hosts=["api.acme.example"],
        evidence=[Evidence(path="app/Providers/RouteServiceProvider.php", sha="abc123")],
        note="prefix applied by RouteServiceProvider",
    )
    base.update(over)
    return Orientation(**base)


def test_round_trips_through_disk(tmp_path):
    store = OrientationStore(str(tmp_path))
    store.save(_o())
    again = OrientationStore(str(tmp_path)).get("backend")
    assert again is not None
    assert again.path_prefixes == [{"files": "routes/api*.php", "prefix": "/api"}]
    assert again.build_dirs == ["out", ".next"]
    assert again.own_hosts == ["api.acme.example"]
    assert again.evidence[0].path == "app/Providers/RouteServiceProvider.php"
    assert again.evidence[0].sha == "abc123"
    assert again.note == "prefix applied by RouteServiceProvider"


def test_holds_one_orientation_per_part(tmp_path):
    store = OrientationStore(str(tmp_path))
    store.save(_o("backend"))
    store.save(_o("website", build_dirs=["out"]))
    loaded = store.load()
    assert sorted(loaded) == ["backend", "website"]
    assert loaded["website"].build_dirs == ["out"]


def test_saving_the_same_part_replaces_rather_than_appends(tmp_path):
    store = OrientationStore(str(tmp_path))
    store.save(_o("backend", build_dirs=["out"]))
    store.save(_o("backend", build_dirs=["dist"]))
    assert store.get("backend").build_dirs == ["dist"]
    assert list(store.load()) == ["backend"]


def test_an_unknown_part_is_none_not_an_error(tmp_path):
    assert OrientationStore(str(tmp_path)).get("nope") is None


def test_a_corrupt_file_reads_as_empty_rather_than_raising(tmp_path):
    (tmp_path / "orientation.json").write_text("{ not json", encoding="utf-8")
    assert OrientationStore(str(tmp_path)).load() == {}


def test_delete_removes_only_that_part(tmp_path):
    store = OrientationStore(str(tmp_path))
    store.save(_o("backend"))
    store.save(_o("website"))
    store.delete("backend")
    assert list(store.load()) == ["website"]


def test_source_defaults_to_declared(tmp_path):
    # "declared" = a human wrote it. Sub-project 2 will write "derived" for a diagnostic run's output,
    # so the UI can say which it is looking at.
    store = OrientationStore(str(tmp_path))
    store.save(_o())
    assert store.get("backend").source == "declared"


def test_file_content_null_reads_as_empty(tmp_path):
    (tmp_path / "orientation.json").write_text("null", encoding="utf-8")
    assert OrientationStore(str(tmp_path)).load() == {}


def test_file_content_empty_list_reads_as_empty(tmp_path):
    (tmp_path / "orientation.json").write_text("[]", encoding="utf-8")
    assert OrientationStore(str(tmp_path)).load() == {}


def test_file_content_with_non_dict_orientations_reads_as_empty(tmp_path):
    (tmp_path / "orientation.json").write_text('{"orientations": [1, 2, 3]}', encoding="utf-8")
    assert OrientationStore(str(tmp_path)).load() == {}


def test_file_with_mixed_valid_and_invalid_entries_preserves_valid(tmp_path):
    # Valid entry should survive, invalid evidence entry should be skipped
    (tmp_path / "orientation.json").write_text(
        '{"orientations": [{"part": "good", "evidence": []}, {"part": "bad", "evidence": ["not-a-dict"]}]}',
        encoding="utf-8"
    )
    loaded = OrientationStore(str(tmp_path)).load()
    assert list(loaded.keys()) == ["good"]
    assert loaded["good"].part == "good"
