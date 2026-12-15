from tests.backend.multirepo_fixture import build_multirepo


def test_fixture_has_four_parts_with_the_expected_seams(tmp_path):
    parts = build_multirepo(tmp_path)
    assert set(parts) == {"website", "backend", "relay", "worker"}
    assert (parts["backend"] / "routes" / "api.php").is_file()
    assert "render:progress" in (parts["relay"] / "index.js").read_text()
    assert "render:progress" in (parts["website"] / "src" / "live.ts").read_text()
    assert "render_complete" in (parts["worker"] / "main.py").read_text()
