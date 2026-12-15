from pathlib import Path

import pytest

from glyph.knowledge.integrations import MAX_FILE_BYTES, SKIP_DIRS, is_skipped, skip_dirs


@pytest.mark.parametrize("name", ["node_modules", ".git", "dist", "build", ".venv", "venv",
                                  "__pycache__", ".next", "out", "vendor", "coverage"])
def test_the_shared_set_covers_every_directory_any_extractor_knew(name):
    assert name in SKIP_DIRS


def test_out_is_in_the_shared_set_because_next_export_writes_there():
    # The measured precision failure: all 69 false event sites came from out/_next/static/chunks/.
    assert "out" in SKIP_DIRS


@pytest.mark.parametrize("rel,expected", [
    ("out/_next/static/chunks/999.js", True),
    (".next/server/app/page.js", True),
    ("node_modules/swiper/swiper.mjs", True),
    ("src/lib/api.ts", False),
    ("app/Http/Controllers/JobController.php", False),
])
def test_is_skipped_judges_a_relative_path(rel, expected):
    assert is_skipped(Path(rel)) is expected


def test_an_orientation_can_add_a_build_directory_the_shared_set_does_not_know():
    assert is_skipped(Path("public/js/app.js")) is False
    assert is_skipped(Path("public/js/app.js"), ["public/js"]) is True


def test_extra_directories_do_not_leak_into_the_shared_set():
    skip_dirs(["public/js"])
    assert "public/js" not in SKIP_DIRS


def test_the_byte_limit_is_shared():
    assert MAX_FILE_BYTES == 200_000


# --- one blind spot per extractor, not one per part ----------------------------------------------
# _dedup_skips keyed on (part, file, reason, line). Every extractor-error records the same
# ("(whole part)", "extractor-error", 0), so when one bad input failed four extractors for the same
# part only the FIRST was reported: the map looked blind in one place while it was blind in three.

def test_two_extractors_failing_the_same_part_are_both_reported(tmp_path, monkeypatch):
    from glyph.improve import extract_events, extract_schema, integration_scan

    def boom(*_a, **_kw):
        raise RuntimeError("nope")

    monkeypatch.setattr(extract_schema, "extract", boom)
    monkeypatch.setattr(extract_events, "extract", boom)
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    (tmp_path / "a" / "api.ts").write_text("fetch('/api/jobs')\n", encoding="utf-8")

    result = integration_scan.scan({"a": tmp_path / "a", "b": tmp_path / "b"},
                                   artisan=lambda r: None)

    failed = [s["detail"] for s in result["skipped"] if s["part"] == "a"]
    assert sorted(failed) == ["extract_events raised RuntimeError: nope",
                             "extract_schema raised RuntimeError: nope"]
    assert result["counts"]["skipped"] == len(result["skipped"])


def test_one_oversized_file_is_still_reported_once(tmp_path):
    # The other half of the same key: every extractor words a size skip identically, so the shared
    # blind spot must still collapse to a single line rather than one per extractor that wanted it.
    from glyph.improve import integration_scan

    for part in ("a", "b"):
        (tmp_path / part).mkdir()
    (tmp_path / "a" / "huge.ts").write_text("x" * (MAX_FILE_BYTES + 1), encoding="utf-8")

    result = integration_scan.scan({"a": tmp_path / "a", "b": tmp_path / "b"},
                                   artisan=lambda r: None)

    assert [(s["file"], s["reason"]) for s in result["skipped"]] == [("huge.ts", "size")]
