"""The `godot_backend` setting's two server-side integration points: the `build_registry`
narrowing (and that it does NOT leak between registry builds), and that the setting actually
takes effect on save by reloading the MCP manager when the backend choice changes.

Follows the shape of the old dynamic-toolsets registry test (build_registry under
`monkeypatch.setitem(server.LLM_SETTINGS, ...)`) and `tests/backend/test_mcp_api.py` (the
provisioned-Godot-project monkeypatch fixture) rather than growing either file.
"""
from __future__ import annotations

from glyph import server
from glyph.plugins.godot import provisioning


# ---- build_registry narrowing ---------------------------------------------

def test_fennara_backend_narrows_the_godot_tool_to_export(monkeypatch):
    monkeypatch.setitem(server.LLM_SETTINGS, "godot_backend", "fennara")
    reg = server.build_registry(None)
    assert reg.get("godot").allowed_actions == {"export", "open_editor"}   # opening the editor is not a CLI run


def test_cli_and_both_backends_leave_the_godot_tool_unrestricted(monkeypatch):
    for backend in ("cli", "both"):
        monkeypatch.setitem(server.LLM_SETTINGS, "godot_backend", backend)
        reg = server.build_registry(None)
        assert reg.get("godot").allowed_actions is None


def test_narrowing_does_not_leak_into_a_later_unnarrowed_registry(monkeypatch):
    # The leak this guards against: a pooled/reused GodotTool instance would carry the
    # "fennara" narrowing forward into a registry built for a project on a different backend.
    monkeypatch.setitem(server.LLM_SETTINGS, "godot_backend", "fennara")
    first = server.build_registry(None)
    assert first.get("godot").allowed_actions == {"export", "open_editor"}

    monkeypatch.setitem(server.LLM_SETTINGS, "godot_backend", "cli")
    second = server.build_registry(None)
    assert second.get("godot").allowed_actions is None
    # and the first registry's tool instance is untouched by the second build
    assert first.get("godot").allowed_actions == {"export", "open_editor"}


# ---- _provisioned_mcp_configs early return ---------------------------------

def _fake_parts(by_project):
    async def parts(project_id):
        return by_project.get(project_id, [])
    return parts


def _fake_projects(rows):
    async def projects():
        return rows
    return projects


async def test_cli_backend_provisions_no_fennara_server_even_with_a_godot_project(tmp_path, monkeypatch):
    monkeypatch.setitem(server.LLM_SETTINGS, "godot_backend", "cli")
    root = tmp_path / "game"
    (root / "addons" / "fennara").mkdir(parents=True)
    (root / "project.godot").write_text("config_version=5\n")
    # A launcher IS installed and the project IS a real Godot project with the addon — so an
    # empty result here can only be the "cli" early return, not an absent-launcher/absent-addon
    # short-circuit inside provisioned_configs/godot_servers.
    monkeypatch.setattr("glyph.plugins.godot.provision.fennara_launcher", lambda: "/bin/fennara-mcp")
    monkeypatch.setattr(server, "_devenv_parts", _fake_parts({"p1": [("game", str(root))]}))
    monkeypatch.setattr(server, "_list_projects_for_mcp", _fake_projects([{"id": "p1"}]))
    assert await provisioning._provisioned_mcp_configs() == []


# ---- put_settings reloads MCP only when the backend choice actually moved -

async def test_switching_the_backend_reloads_mcp_unchanged_does_not(tmp_path, monkeypatch):
    from glyph.persistence.db import Database

    server.app.state.db = await Database.connect(str(tmp_path / "s.db"))
    monkeypatch.setitem(server.LLM_SETTINGS, "godot_backend", "both")

    calls = {"n": 0}

    async def fake_reload():
        calls["n"] += 1
    monkeypatch.setattr(server, "_reload_mcp", fake_reload)

    async def fake_models(base_url, api_key):
        return None   # unreachable provider — not what this test is about
    monkeypatch.setattr(server, "_list_models", fake_models)

    same = server.SettingsBody(base_url="http://x/v1", model="m", godot_backend="both")
    res = await server.put_settings(same)
    assert res["ok"] is True
    assert calls["n"] == 0, "saving with the same value must not reload the MCP manager"

    changed = server.SettingsBody(base_url="http://x/v1", model="m", godot_backend="cli")
    res = await server.put_settings(changed)
    assert res["ok"] is True
    assert calls["n"] == 1, "switching backend must reload the MCP manager immediately"

    # Saving "cli" again (now the current value) must not trigger a second reload.
    res = await server.put_settings(changed)
    assert calls["n"] == 1
