"""Appearance (redesign A1 Task 5): `ui_theme`/`ui_motion` persist exactly like any other
`llm_*` setting — a default in LLM_SETTINGS, a field of SettingsBody, written by PUT, read back
by GET, saved under the `llm_` prefix a restart's `load_settings` would read, and carried through
the CLI's settings save (the trap `cmd_settings_set`'s own comment documents: a field missing from
its rebuilt body is silently reset to the API model's default on every `glyph settings set`).
Follows the shape of test_the_lead_has_a_switch.py.
"""
import copy
import inspect

import pytest

from tests.backend.route_listing import app_routes


@pytest.fixture(autouse=True)
def _restore_llm_settings():
    """LLM_SETTINGS is one module-global dict for the whole pytest process. put_settings rewrites
    most of it (base_url, model, every role, ui_theme…), so a test here that saves must hand the
    dict back exactly as it found it — or the next test in the same worker inherits "nord"."""
    from glyph.server import LLM_SETTINGS
    saved = copy.deepcopy(LLM_SETTINGS)
    yield
    LLM_SETTINGS.clear()
    LLM_SETTINGS.update(saved)


def test_defaults_in_llm_settings():
    from glyph.server import LLM_SETTINGS
    assert LLM_SETTINGS["ui_theme"] == "tokyo-night"
    assert LLM_SETTINGS["ui_motion"] == "full"


def test_settings_body_defaults_match():
    from glyph.server import SettingsBody
    assert SettingsBody.model_fields["ui_theme"].default == "tokyo-night"
    assert SettingsBody.model_fields["ui_motion"].default == "full"


def test_ui_motion_rejects_an_unknown_level():
    from glyph.server import SettingsBody
    import pydantic
    with pytest.raises(pydantic.ValidationError):
        SettingsBody(base_url="http://x/v1", model="m", ui_motion="turbo")


async def test_get_settings_reports_the_defaults_before_anything_is_saved(tmp_path):
    from glyph import server as srv
    from glyph.persistence.db import Database

    srv.app.state.db = await Database.connect(str(tmp_path / "s.db"))
    got = await srv.get_settings()
    assert got["ui_theme"] == "tokyo-night"
    assert got["ui_motion"] == "full"
    await srv.app.state.db.close()


async def test_put_settings_saves_and_get_settings_reflects_it(tmp_path, monkeypatch):
    from glyph import server as srv
    from glyph.persistence.db import Database

    db = await Database.connect(str(tmp_path / "s.db"))
    srv.app.state.db = db

    async def fake_models(base_url, api_key):
        return []
    monkeypatch.setattr(srv, "_list_models", fake_models)

    body = srv.SettingsBody(base_url="http://x/v1", model="m", ui_theme="nord", ui_motion="reduced")
    res = await srv.put_settings(body)
    assert res["ok"] is True

    got = await srv.get_settings()
    assert got["ui_theme"] == "nord"
    assert got["ui_motion"] == "reduced"

    # Persisted under the llm_ prefix — the exact shape `load_settings` reads back at boot.
    assert await db.get_setting("llm_ui_theme") == "nord"
    assert await db.get_setting("llm_ui_motion") == "reduced"
    await db.close()


def test_the_cli_carries_the_appearance_settings_through_a_save():
    from glyph import cli
    src = inspect.getsource(cli.cmd_settings_set)
    for field in ("ui_theme", "ui_motion"):
        assert f'"{field}"' in src, (
            f"{field} missing from the rebuilt body — a save from the CLI resets it silently")


# ── PUT /api/settings/appearance ────────────────────────────────────────────────────────────────
# Theme and motion are saved the moment they are picked in Settings, on their own: no model
# listing, no "model not on this provider" warnings, no model refresh, no status check — none of
# what the full save does for a connection change.

@pytest.fixture
async def appearance_db(tmp_path, monkeypatch):
    from glyph import server as srv
    from glyph.persistence.db import Database

    db = await Database.connect(str(tmp_path / "a.db"))
    srv.app.state.db = db

    async def no_listing(*_a, **_k):
        raise AssertionError("the appearance save listed a provider's models")
    monkeypatch.setattr(srv, "_list_models", no_listing)
    monkeypatch.setattr(srv, "apply_loop_config",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("the appearance save re-applied the loop config")))
    yield db
    await db.close()


def test_the_appearance_route_is_a_put():
    from glyph.server import app
    routes = {(r.path, m) for r in app_routes(app) for m in r.methods}
    assert ("/api/settings/appearance", "PUT") in routes


async def test_appearance_round_trip(appearance_db):
    from glyph import server as srv

    res = await srv.put_appearance(srv.AppearanceBody(ui_theme="catppuccin-latte", ui_motion="off"))
    assert res == {"ok": True, "ui_theme": "catppuccin-latte", "ui_motion": "off"}
    got = await srv.get_settings()
    assert got["ui_theme"] == "catppuccin-latte"          # the CLI reads it from /api/settings
    assert got["ui_motion"] == "off"
    assert await appearance_db.get_setting("llm_ui_theme") == "catppuccin-latte"
    assert await appearance_db.get_setting("llm_ui_motion") == "off"


async def test_appearance_saves_only_what_was_sent(appearance_db):
    from glyph import server as srv

    await srv.put_appearance(srv.AppearanceBody(ui_theme="nord", ui_motion="reduced"))
    await srv.put_appearance(srv.AppearanceBody(ui_motion="full"))
    assert srv.LLM_SETTINGS["ui_theme"] == "nord"
    assert srv.LLM_SETTINGS["ui_motion"] == "full"
    assert await appearance_db.get_setting("llm_ui_theme") == "nord"


@pytest.mark.parametrize("body", [
    {"ui_theme": "not-a-theme"},
    {"ui_theme": ""},
    {"ui_motion": "turbo"},
    {"ui_theme": "nord", "ui_motion": "turbo"},       # all or nothing: nord is not saved either
])
async def test_appearance_rejects_unknown_values_with_400(appearance_db, body):
    from glyph import server as srv

    before = (srv.LLM_SETTINGS["ui_theme"], srv.LLM_SETTINGS["ui_motion"])
    res = await srv.put_appearance(srv.AppearanceBody(**body))
    assert res.status_code == 400
    assert (srv.LLM_SETTINGS["ui_theme"], srv.LLM_SETTINGS["ui_motion"]) == before
    assert await appearance_db.get_setting("llm_ui_theme") is None


def test_the_known_themes_are_the_frontends_files():
    from glyph import server as srv
    ids = srv._theme_ids()
    assert "tokyo-night" in ids and "catppuccin-latte" in ids and "nord" in ids
    assert "calm-dark" in ids and "calm-light" in ids
    assert len(ids) == 8


def test_zz_nothing_leaks_out_of_this_module():
    """Runs last in this file (in file order): the tests above saved nord/reduced/off/latte; none
    of it may still be in the process-wide dict."""
    from glyph.server import LLM_SETTINGS
    assert LLM_SETTINGS["ui_theme"] == "tokyo-night"
    assert LLM_SETTINGS["ui_motion"] == "full"

