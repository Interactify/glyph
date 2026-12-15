import json
from glyph.improve.extract_php import extract
from tests.backend.multirepo_fixture import build_multirepo


def test_parses_routes_file_when_artisan_is_unavailable(tmp_path):
    parts = build_multirepo(tmp_path)
    sites = extract("backend", parts["backend"], artisan=lambda root: None)
    got = {(s.method, s.canonical) for s in sites}
    assert ("GET", "/api/jobs") in got
    assert ("GET", "/api/jobs/{}") in got
    assert ("POST", "/api/jobs") in got
    assert all(s.role == "produces" and s.kind == "http" for s in sites)
    # a file-parsed route is honest about not coming from the application itself
    assert all(s.parsed is False for s in sites)
    assert all(s.file == "routes/api.php" and s.line > 0 for s in sites)


def test_artisan_output_wins_and_is_marked_parsed(tmp_path):
    parts = build_multirepo(tmp_path)
    payload = json.dumps([
        {"method": "GET|HEAD", "uri": "api/jobs", "action": "JobController@index"},
        {"method": "DELETE", "uri": "api/jobs/{id}/retire", "action": "JobController@retire"},
    ])
    sites = extract("backend", parts["backend"], artisan=lambda root: payload)
    got = {(s.method, s.canonical) for s in sites}
    assert got == {("GET", "/api/jobs"), ("DELETE", "/api/jobs/{}/retire")}
    assert all(s.parsed for s in sites)


def test_no_routes_directory_yields_nothing(tmp_path):
    (tmp_path / "empty").mkdir()
    assert extract("x", tmp_path / "empty", artisan=lambda root: None) == []


# ---- default_artisan: it BOOTS the user's application, so it is opt-in and hardened -------------
# Every test above injects a fake, so this function had zero coverage until now.

def test_extract_never_shells_out_on_its_own(tmp_path, monkeypatch):
    """Booting the user's Laravel app must be impossible by accident. extract() with no artisan
    callable reads files and nothing else — the gate is in code, not in a habit."""
    import subprocess as sp
    from glyph.improve import extract_php

    def boom(*a, **k):
        raise AssertionError("extract() must not run a subprocess without being asked")
    monkeypatch.setattr(sp, "run", boom)

    parts = build_multirepo(tmp_path)
    (parts["backend"] / "artisan").write_text("#!/usr/bin/env php\n", encoding="utf-8")
    sites = extract_php.extract("backend", parts["backend"])
    assert {s.canonical for s in sites} == {"/api/jobs", "/api/jobs/{}", "/api/unused"}
    assert all(s.parsed is False for s in sites)


def test_default_artisan_is_silent_when_the_part_is_not_a_laravel_app(tmp_path):
    from glyph.improve.extract_php import default_artisan
    (tmp_path / "plain").mkdir()
    assert default_artisan(tmp_path / "plain") is None


def test_default_artisan_runs_an_argument_list_with_stdin_closed(tmp_path, monkeypatch):
    """No shell string (so a path cannot become an injection), cwd scoped to the part, output
    captured, a hard timeout, and stdin closed so a command that prompts fails fast."""
    from glyph.improve import extract_php
    root = tmp_path / "laravel"
    root.mkdir()
    (root / "artisan").write_text("#!/usr/bin/env php\n", encoding="utf-8")

    seen = {}

    class Done:
        returncode = 0
        stdout = b'[{"method": "GET", "uri": "api/jobs"}]'

    def fake_run(cmd, **kw):
        seen["cmd"], seen["kw"] = cmd, kw
        return Done()
    monkeypatch.setattr(extract_php.subprocess, "run", fake_run)

    payload = extract_php.default_artisan(root)
    assert payload == '[{"method": "GET", "uri": "api/jobs"}]'
    assert seen["cmd"] == ["php", "artisan", "route:list", "--json"]
    assert seen["kw"]["cwd"] == str(root)
    assert seen["kw"]["stdin"] is extract_php.subprocess.DEVNULL
    assert seen["kw"]["capture_output"] is True
    assert seen["kw"]["timeout"] == extract_php._ARTISAN_TIMEOUT


def test_default_artisan_returns_none_on_a_failed_or_impossible_run(tmp_path, monkeypatch):
    from glyph.improve import extract_php
    root = tmp_path / "laravel"
    root.mkdir()
    (root / "artisan").write_text("#!/usr/bin/env php\n", encoding="utf-8")

    class Failed:
        returncode = 1
        stdout = b"boom"
    monkeypatch.setattr(extract_php.subprocess, "run", lambda cmd, **kw: Failed())
    assert extract_php.default_artisan(root) is None

    def no_php(cmd, **kw):
        raise FileNotFoundError("php")
    monkeypatch.setattr(extract_php.subprocess, "run", no_php)
    assert extract_php.default_artisan(root) is None

    def too_slow(cmd, **kw):
        raise extract_php.subprocess.TimeoutExpired(cmd, 20)
    monkeypatch.setattr(extract_php.subprocess, "run", too_slow)
    assert extract_php.default_artisan(root) is None


def test_a_malformed_artisan_payload_is_reported_not_raised(tmp_path):
    """_from_artisan called row.get() with no isinstance check, so a payload of strings turned the
    whole scan into a 500. It now skips the row, says why, and falls back to file parsing."""
    from glyph.knowledge.integrations import Skip
    parts = build_multirepo(tmp_path)
    skipped: list[Skip] = []
    sites = extract("backend", parts["backend"],
                    artisan=lambda root: '["not-an-object", 7]', skipped=skipped)
    assert {s.canonical for s in sites} == {"/api/jobs", "/api/jobs/{}", "/api/unused"}
    assert all(s.parsed is False for s in sites)          # fell back to the routes file
    assert [s.reason for s in skipped] == ["syntax", "syntax"]


def test_unparseable_artisan_json_is_reported_not_swallowed(tmp_path):
    from glyph.knowledge.integrations import Skip
    parts = build_multirepo(tmp_path)
    skipped: list[Skip] = []
    extract("backend", parts["backend"], artisan=lambda root: "<html>500</html>", skipped=skipped)
    assert [s.reason for s in skipped] == ["syntax"]
    assert "JSON" in skipped[0].detail
