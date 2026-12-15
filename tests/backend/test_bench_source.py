"""The benchmark runner reads the person's database read-only, by allowlist, and never a key."""
import json
import os
import sqlite3

import pytest

from glyph.bench import source
from tests.backend.bench_fixtures import SENTINEL, build_source_db, walk_values


@pytest.fixture
def src(tmp_path):
    db = tmp_path / "source.db"
    a, b = tmp_path / "repos" / "api", tmp_path / "repos" / "web"
    a.mkdir(parents=True)
    b.mkdir(parents=True)
    build_source_db(db, parts=[("api", str(a)), ("web", str(b))],
                    project_root=str(tmp_path / "repos"),
                    extra_projects=[("p2", "Twin"), ("p3", "Twin")])
    return db


def test_nothing_the_reader_returns_contains_a_key(src):
    got = [source.read_model_settings(src), source.servers_with_keys(src),
           source.read_project(src, "p1"), source.read_project(src, "Proj")]
    for value in walk_values(got):
        assert SENTINEL not in str(value), value


def test_the_model_settings_are_the_allowlist_with_the_servers_keyless(src):
    got = source.read_model_settings(src)
    assert got["llm_model"] == "test-model"
    assert got["ctx_learned_test-model"] == "30000"
    # What an older Glyph kept and this one ignores is not carried over.
    assert "ctx_window_test-model" not in got and "ctx_provenance_v1" not in got
    assert "llm_temperature" not in got
    assert "llm_api_key" not in got and "llm_brave_api_key" not in got
    assert all(k in source.MODEL_SETTING_KEYS or k == "llm_model_servers"
               or k.startswith(source.MODEL_SETTING_PREFIXES) for k in got)
    rows = json.loads(got["llm_model_servers"])
    assert [r["id"] for r in rows] == ["primary", "mac", "free"]
    assert all(set(r) <= {"id", "name", "base_url", "parallel"} for r in rows), \
        "server rows are copied field by field (review M2)"
    assert rows[2]["base_url"] == "http://127.0.0.1:11/v1", "credentials in a URL are dropped"
    assert got["llm_searxng_url"] == "http://127.0.0.1:12"
    assert "kv_pool" not in rows[0] and rows[0]["parallel"] == 2


def test_servers_with_keys_names_ids_only(src):
    assert source.servers_with_keys(src) == ["primary", "mac"]


def test_the_source_db_is_opened_read_only(src):
    before = os.stat(src).st_mtime_ns
    con = source.connect_ro(src)
    try:
        with pytest.raises(sqlite3.OperationalError):
            con.execute("INSERT INTO settings (key, value) VALUES ('x', 'y')")
    finally:
        con.close()
    source.read_model_settings(src)
    source.servers_with_keys(src)
    source.read_project(src, "p1")
    assert os.stat(src).st_mtime_ns == before


def test_a_missing_source_db_is_an_error_not_a_new_file(tmp_path):
    with pytest.raises(FileNotFoundError):
        source.read_model_settings(tmp_path / "nope.db")
    assert not (tmp_path / "nope.db").exists()


def test_ambiguous_project_name_is_refused_with_ids(src):
    with pytest.raises(source.SourceError) as err:
        source.read_project(src, "Twin")
    assert "p2" in str(err.value) and "p3" in str(err.value)
    with pytest.raises(source.SourceError):
        source.read_project(src, "nosuch")


def test_a_project_is_read_by_id_or_name_with_its_parts(src, tmp_path):
    p = source.read_project(src, "Proj")
    assert (p.name, p.role, p.goal, p.reasoning_effort) == ("Proj", "a role", "the goal", "high")
    assert [(x.name, x.kind, x.repo_slug, x.is_default) for x in p.parts] == [
        ("api", "backend", "org/api", False), ("web", "backend", "org/web", True)]
    assert p.parts[0].root_dir == str(tmp_path / "repos" / "api")
    assert source.read_project(src, "p1") == p


def test_an_older_database_without_newer_columns_still_reads(tmp_path):
    db = tmp_path / "old.db"
    con = sqlite3.connect(db)
    con.executescript("CREATE TABLE projects (id TEXT PRIMARY KEY, name TEXT, role TEXT);"
                      "INSERT INTO projects VALUES ('x', 'Old', 'r');"
                      "CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT);"
                      "INSERT INTO settings VALUES ('llm_model', 'm');"
                      "INSERT INTO settings VALUES ('llm_model_servers', 'not json');")
    con.commit()
    con.close()
    p = source.read_project(db, "Old")
    assert (p.name, p.role, p.goal, p.root_dir, p.parts) == ("Old", "r", "", "", [])
    assert source.read_model_settings(db) == {"llm_model": "m"}
    assert source.servers_with_keys(db) == []


# ---- effort calibration --------------------------------------------------------------------------

def _calibration_file(tmp_path, data) -> "os.PathLike":
    p = tmp_path / "effort_calibration.json"
    p.write_text(json.dumps(data) if not isinstance(data, str) else data)
    return p


def test_effort_calibration_carries_only_the_seeded_servers_entries(tmp_path):
    entry = {"wire": {"low": "", "medium": "high", "high": "high"}, "measured_at": "2026-11-15T12:53:45"}
    p = _calibration_file(tmp_path, {
        "http://router:8080/v1|DeepSeek": entry,
        "http://user:pw@other:9/v1/|GLM": entry,
        "http://elsewhere:1/v1|Qwen": entry,
    })
    rows = {"llm_base_url": "http://router:8080/v1/",
            "llm_model_servers": json.dumps([{"id": "primary", "base_url": "http://router:8080/v1"},
                                             {"id": "mac", "base_url": "http://other:9/v1"}])}
    got = source.read_effort_calibration(p, rows)
    # Keyed as the scratch's client will look it up: the seeded (credential-free) URL, no slash.
    assert got == {"http://router:8080/v1|DeepSeek": entry, "http://other:9/v1|GLM": entry}
    assert all("pw" not in k for k in got)


@pytest.mark.parametrize("content", [None, "not json", "[1, 2]", '{"http://router:8080/v1|m": "x"}'])
def test_a_missing_or_unreadable_calibration_carries_nothing(tmp_path, content):
    p = tmp_path / "effort_calibration.json" if content is None else _calibration_file(tmp_path, content)
    assert source.read_effort_calibration(p, {"llm_base_url": "http://router:8080/v1"}) == {}
