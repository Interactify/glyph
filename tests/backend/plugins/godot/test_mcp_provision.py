"""Provisioning a Fennara server for a Godot project — pure, no daemon, no subprocess."""
import os
from pathlib import Path

from glyph.mcp.adapter import _safe_tool_name
from glyph.plugins.godot.provision import DEFAULT_PINNED, godot_servers, preflight_message, server_name


def _godot_project(tmp_path, name="game"):
    root = tmp_path / name
    (root / "addons" / "fennara").mkdir(parents=True)
    (root / "project.godot").write_text("config_version=5\n")
    return str(root)


def test_a_godot_project_gets_one_server_bound_both_ways(tmp_path):
    root = _godot_project(tmp_path)
    cfgs = godot_servers("p1", [("game", root)], launcher="/bin/fennara-mcp")
    assert len(cfgs) == 1
    cfg = cfgs[0]
    assert cfg.name == server_name("p1", "game")
    assert cfg.command == "/bin/fennara-mcp"
    # Both the flag and the working directory: they are the first and third entries of
    # Fennara's own resolution order, so a launcher that ignored the flag still lands right.
    assert cfg.args == ["--project-path", os.path.abspath(root)]
    assert cfg.cwd == os.path.abspath(root)
    assert cfg.project_id == "p1"
    assert cfg.call_timeout == 300
    assert cfg.trusted is True
    assert cfg.pinned == DEFAULT_PINNED


def test_a_directory_without_project_godot_gets_nothing(tmp_path):
    plain = tmp_path / "web"
    plain.mkdir()
    assert godot_servers("p1", [("web", str(plain))], launcher="/bin/fennara-mcp") == []


def test_no_launcher_means_no_server_rather_than_a_broken_one(tmp_path, monkeypatch):
    root = _godot_project(tmp_path)
    monkeypatch.setattr("glyph.plugins.godot.provision.fennara_launcher", lambda: None)
    assert godot_servers("p1", [("game", root)], launcher=None) == []


def test_two_godot_parts_get_two_distinctly_named_servers(tmp_path):
    a, b = _godot_project(tmp_path, "a"), _godot_project(tmp_path, "b")
    cfgs = godot_servers("p1", [("a", a), ("b", b)], launcher="/bin/fennara-mcp")
    assert [c.name for c in cfgs] == [server_name("p1", "a"), server_name("p1", "b")]
    assert {c.args[1] for c in cfgs} == {os.path.abspath(a), os.path.abspath(b)}


def test_an_empty_root_is_skipped(tmp_path):
    assert godot_servers("p1", [("ghost", "")], launcher="/bin/fennara-mcp") == []


def test_untrusted_provisioning_is_possible(tmp_path):
    root = _godot_project(tmp_path)
    cfg = godot_servers("p1", [("game", root)], launcher="/bin/x", trusted=False)[0]
    assert cfg.trusted is False


def test_unnamed_parts_from_different_projects_do_not_collide(tmp_path):
    root1 = _godot_project(tmp_path, "game1")
    root2 = _godot_project(tmp_path, "game2")
    cfg1 = godot_servers("p1", [("", root1)], launcher="/bin/fennara-mcp")
    cfg2 = godot_servers("p2", [("", root2)], launcher="/bin/fennara-mcp")
    assert cfg1[0].name == server_name("p1")
    assert cfg2[0].name == server_name("p2")
    assert cfg1[0].name != cfg2[0].name


def test_llm_facing_tool_names_fit_openai_64_char_limit(tmp_path):
    # Realistic 32-character hex project ID (uuid.uuid4().hex format)
    realistic_project_id = "a" * 32
    root = _godot_project(tmp_path)
    cfgs = godot_servers(realistic_project_id, [("backend", root)], launcher="/bin/fennara-mcp")
    assert len(cfgs) == 1
    cfg = cfgs[0]
    # Verify that for each tool in DEFAULT_PINNED, the constructed LLM-facing name
    # does not exceed the 64-character OpenAI function name limit
    for tool in DEFAULT_PINNED:
        llm_name = f"{_safe_tool_name(cfg.name)}__{_safe_tool_name(tool)}"
        assert len(llm_name) <= 64, (
            f"Tool name '{llm_name}' ({len(llm_name)} chars) exceeds 64-char limit for "
            f"project_id={realistic_project_id[:8]}, part='backend', tool='{tool}'"
        )


# "every project is provisioned from its own parts" and "a broken project does not sink the
# others" moved to tests/backend/test_mcp_api.py — `provision.provisioned_configs()` (which they
# used to exercise) was deleted: it computed a DIFFERENT answer from the live path
# (`provisioning._provisioned_mcp_configs`, via `_provisioned_mcp_configs_for`) — neither the
# `godot_backend == "cli"` short-circuit nor the trust/pin overrides — while sitting in the
# module that owns the concept, under the name a maintainer would reach for first. The two cases
# now live on the path that actually runs.


def test_preflight_is_silent_when_everything_is_in_place(tmp_path):
    assert preflight_message(_godot_project(tmp_path), launcher="/bin/fennara-mcp") == ""


def test_preflight_names_the_missing_launcher(tmp_path):
    msg = preflight_message(_godot_project(tmp_path), launcher=None)
    assert "not installed" in msg and "fennara install" in msg


def test_preflight_names_a_missing_addon(tmp_path):
    root = tmp_path / "bare"
    root.mkdir()
    (root / "project.godot").write_text("config_version=5\n")
    msg = preflight_message(str(root), launcher="/bin/fennara-mcp")
    assert "addons/fennara" in msg and "fennara install" in msg


# ---- I5: "both" mode says the CLI still works, "fennara" mode says nothing does ------

def test_both_mode_names_the_cli_fallback_for_a_missing_launcher(tmp_path):
    msg = preflight_message(_godot_project(tmp_path), launcher=None, mode="both")
    assert "godot check" in msg and "cannot run" not in msg


def test_both_mode_names_the_cli_fallback_for_a_missing_addon(tmp_path):
    root = tmp_path / "bare2"
    root.mkdir()
    (root / "project.godot").write_text("config_version=5\n")
    msg = preflight_message(str(root), launcher="/bin/fennara-mcp", mode="both")
    assert "godot check" in msg and "cannot run" not in msg


def test_fennara_mode_and_both_mode_say_different_sentences(tmp_path):
    fennara_msg = preflight_message(_godot_project(tmp_path, "f"), launcher=None, mode="fennara")
    both_msg = preflight_message(_godot_project(tmp_path, "b"), launcher=None, mode="both")
    assert fennara_msg != both_msg


# ---- version drift: the addon in the project vs. the Fennara installed on this machine ----

def _set_installed_version(monkeypatch, tmp_path, version, release_tag=None):
    app_dir = tmp_path / "AppSupport" / "Fennara"
    app_dir.mkdir(parents=True, exist_ok=True)
    import json as _json
    (app_dir / "current.json").write_text(_json.dumps(
        {"version": version, "release_tag": release_tag or f"v{version}"}))
    monkeypatch.setattr("glyph.plugins.godot.provision._fennara_app_dir", lambda: app_dir)


def test_preflight_is_silent_when_addon_and_install_versions_match(tmp_path, monkeypatch):
    root = _godot_project(tmp_path)
    (Path(root) / "addons" / "fennara" / "VERSION").write_text("0.4.2\n")
    _set_installed_version(monkeypatch, tmp_path, "0.4.2")
    assert preflight_message(root, launcher="/bin/fennara-mcp") == ""


def test_preflight_names_both_versions_on_drift(tmp_path, monkeypatch):
    root = _godot_project(tmp_path)
    (Path(root) / "addons" / "fennara" / "VERSION").write_text("0.4.1\n")
    _set_installed_version(monkeypatch, tmp_path, "0.4.2")
    msg = preflight_message(root, launcher="/bin/fennara-mcp")
    assert "0.4.1" in msg and "0.4.2" in msg and "fennara update" in msg


def test_preflight_silent_when_project_has_no_version_file(tmp_path, monkeypatch):
    root = _godot_project(tmp_path)  # no VERSION file written
    _set_installed_version(monkeypatch, tmp_path, "0.4.2")
    assert preflight_message(root, launcher="/bin/fennara-mcp") == ""


def test_preflight_silent_when_installed_version_is_unreadable(tmp_path, monkeypatch):
    root = _godot_project(tmp_path)
    (Path(root) / "addons" / "fennara" / "VERSION").write_text("0.4.1\n")
    # current.json simply does not exist on this machine
    monkeypatch.setattr("glyph.plugins.godot.provision._fennara_app_dir", lambda: tmp_path / "nowhere")
    assert preflight_message(root, launcher="/bin/fennara-mcp") == ""


def test_preflight_silent_when_installed_version_is_malformed(tmp_path, monkeypatch):
    root = _godot_project(tmp_path)
    (Path(root) / "addons" / "fennara" / "VERSION").write_text("0.4.1\n")
    app_dir = tmp_path / "AppSupport" / "Fennara"
    app_dir.mkdir(parents=True)
    (app_dir / "current.json").write_text("{not json")
    monkeypatch.setattr("glyph.plugins.godot.provision._fennara_app_dir", lambda: app_dir)
    assert preflight_message(root, launcher="/bin/fennara-mcp") == ""


def test_missing_launcher_sentence_still_wins_over_drift(tmp_path, monkeypatch):
    root = _godot_project(tmp_path)
    (Path(root) / "addons" / "fennara" / "VERSION").write_text("0.4.1\n")
    _set_installed_version(monkeypatch, tmp_path, "0.4.2")
    msg = preflight_message(root, launcher=None)
    assert "not installed" in msg
    assert "0.4.1" not in msg and "0.4.2" not in msg


def test_missing_addon_sentence_still_wins_over_drift(tmp_path, monkeypatch):
    root = tmp_path / "bare3"
    root.mkdir()
    (root / "project.godot").write_text("config_version=5\n")
    _set_installed_version(monkeypatch, tmp_path, "0.4.2")
    msg = preflight_message(str(root), launcher="/bin/fennara-mcp")
    assert "addons/fennara" in msg
    assert "0.4.2" not in msg


def test_preflight_is_silent_when_the_only_difference_is_a_leading_v(tmp_path, monkeypatch):
    # `current.json`'s own `release_tag` uses the "v0.4.2" form, and nothing stops a project's
    # `VERSION` file from using it too — the two readers must normalize the SAME way, or a
    # formatting-only difference (not a real version mismatch) fires a false drift warning.
    root = _godot_project(tmp_path)
    (Path(root) / "addons" / "fennara" / "VERSION").write_text("v0.4.2\n")
    _set_installed_version(monkeypatch, tmp_path, "0.4.2")
    assert preflight_message(root, launcher="/bin/fennara-mcp") == ""


def test_preflight_silent_when_the_project_version_file_is_not_valid_text(tmp_path, monkeypatch):
    # `Path.read_text()` raises `UnicodeDecodeError` (a `ValueError`, not an `OSError`) for a file
    # that isn't valid text in the platform encoding — that must be swallowed the same as a
    # missing file, never escape `preflight_message` as an exception.
    root = _godot_project(tmp_path)
    (Path(root) / "addons" / "fennara" / "VERSION").write_bytes(b"\xff\xfe\x00\x81")
    _set_installed_version(monkeypatch, tmp_path, "0.4.2")
    assert preflight_message(root, launcher="/bin/fennara-mcp") == ""
