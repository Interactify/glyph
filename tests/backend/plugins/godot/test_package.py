"""Godot/Fennara as a plugin package: its own modules moved, nothing about what it does changed."""
from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import glyph
from glyph import server


@pytest.mark.parametrize("old", ["glyph.tools.godot", "glyph.mcp.provision", "glyph.mcp.fennara",
                                 "glyph.mcp.fennara_journal"])
def test_the_old_godot_paths_are_gone(old):
    """No shim: a re-export would split a monkeypatch between two module objects."""
    assert importlib.util.find_spec(old) is None


def test_the_godot_declaration_is_the_packages():
    from glyph.plugins import builtin, godot
    assert builtin.PLUGINS[0] is godot.PLUGIN
    assert godot.PLUGIN.name == "godot"


def test_the_godot_skill_is_listed_where_it_was():
    """Its place in the order is pinned by tests/backend/plugin_pins/builtin_skills.json; here, the
    `/skill` a person picks still finds it, with the moved file's own body. The engine matches a
    forced skill by the slug of its NAME (`_slug(s.name) == item.force_skill`), and the skill in
    the `godot-game` folder is named "Building a Godot game"."""
    from glyph.builtin import builtin_skills
    from glyph.knowledge.store import _slug
    md = Path(glyph.__file__).parent / "plugins" / "godot" / "skills" / "godot-game" / "SKILL.md"
    chosen = [s for s in builtin_skills() if _slug(s.name) == "building-a-godot-game"]
    assert len(chosen) == 1
    assert chosen[0].tier == "builtin"
    assert chosen[0].body and chosen[0].body in md.read_text(encoding="utf-8")


def test_the_godot_settings_section_roundtrips(monkeypatch, tmp_path):
    for k in ("godot_backend", "godot_editor_autorestart"):
        monkeypatch.setitem(server.LLM_SETTINGS, k, server.LLM_SETTINGS[k])
    reloads: list = []

    async def spy():
        reloads.append(server.LLM_SETTINGS["godot_backend"])
    monkeypatch.setattr(server, "_reload_mcp", spy)
    monkeypatch.setattr(server.config, "DB_PATH", str(tmp_path / "s.db"))
    with TestClient(server.app) as c:
        got = c.get("/api/settings").json()
        assert (got["godot_backend"], got["godot_editor_autorestart"]) == ("both", True)
        assert c.put("/api/settings", json=dict(got, godot_backend="cli",
                                                godot_editor_autorestart=False)).json()["ok"]
        assert reloads == ["cli"]                    # moved: reloaded once, after the new value
        got = c.get("/api/settings").json()
        assert (got["godot_backend"], got["godot_editor_autorestart"]) == ("cli", False)

        # An older client round-trips the rest of GET's body but does not know these fields.
        older_client = dict(got)
        older_client.pop("godot_backend")
        older_client.pop("godot_editor_autorestart")
        assert c.put("/api/settings", json=older_client).json()["ok"]
        got = c.get("/api/settings").json()
        assert (got["godot_backend"], got["godot_editor_autorestart"]) == ("cli", False)
        assert reloads == ["cli"]                    # omitted fields are kept, not reset or reloaded
        db = c.app.state.db
        assert asyncio.run(db.get_setting("llm_godot_backend")) == "cli"
        assert asyncio.run(db.get_setting("llm_godot_editor_autorestart")) == ""

        assert c.put("/api/settings", json=got).json()["ok"]
        assert reloads == ["cli"]                    # kept "cli": not reloaded again
    server.LLM_SETTINGS.update(godot_backend="both", godot_editor_autorestart=True)   # a restart
    with TestClient(server.app) as c:                # same database: the load path runs
        got = c.get("/api/settings").json()
    assert (got["godot_backend"], got["godot_editor_autorestart"]) == ("cli", False)


def test_the_godot_settings_belong_to_the_package():
    from glyph.plugins import packages
    from glyph.plugins.godot import settings
    assert ("godot", settings.SECTION) in packages.sections()
    assert set(settings.SECTION.defaults) == {"godot_backend", "godot_editor_autorestart"}


def test_a_reload_that_raises_does_not_cost_the_other_settings(monkeypatch, tmp_path):
    """The Godot backend's MCP reload runs after the image switch, the context pin and the workspace
    are written — where it ran before it moved into the package — so a reload that raises still
    leaves them saved."""
    import asyncio
    for k in ("godot_backend", "godot_editor_autorestart", "image_gen_enabled", "workspace"):
        monkeypatch.setitem(server.LLM_SETTINGS, k, server.LLM_SETTINGS[k])

    async def boom():
        raise RuntimeError("the MCP manager could not be built")
    monkeypatch.setattr(server, "_reload_mcp", boom)
    monkeypatch.setattr(server.config, "DB_PATH", str(tmp_path / "s.db"))
    with TestClient(server.app, raise_server_exceptions=False) as c:
        body = c.get("/api/settings").json()
        body.update(godot_backend="cli", image_gen_enabled=True,
                    workspace=str(tmp_path / "ws"))
        assert c.put("/api/settings", json=body).status_code == 500
        db = c.app.state.db
        saved = {k: asyncio.run(db.get_setting(k)) for k in
                 ("llm_godot_backend", "llm_image_gen_enabled", "llm_workspace")}
    assert saved == {"llm_godot_backend": "cli", "llm_image_gen_enabled": "1",
                     "llm_workspace": str(tmp_path / "ws")}
