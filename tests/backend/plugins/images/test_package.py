"""Image generation as a plugin package: its declaration, client, tool, status route and one setting.
Since 2026-10-10 the image comes from a model server's image model; the local image server, its
manager and its setup are gone, and nothing of them may linger as an importable path."""
from __future__ import annotations

import importlib.util

import pytest

from glyph import server
from tests.backend.route_listing import app_routes


@pytest.mark.parametrize("old", ["glyph.images", "glyph.images.manager", "glyph.images.setup",
                                 "glyph.images.client", "glyph.tools.image",
                                 "glyph.plugins.images.manager", "glyph.plugins.images.setup",
                                 "glyph.plugins.images.lifecycle", "image_server"])
def test_the_old_image_paths_are_gone(old):
    """No shim, and no leftover folder that would import as a namespace package."""
    try:
        spec = importlib.util.find_spec(old)
    except ModuleNotFoundError:          # its parent package is gone too
        spec = None
    assert spec is None


def test_the_image_declaration_is_the_packages():
    from glyph.plugins import builtin, images
    assert next(p for p in builtin.PLUGINS if p.name == "images") is images.PLUGIN
    assert images.PLUGIN.name == "images"


def test_the_image_status_route_is_the_packages_and_the_only_one():
    """The route ORDER is pinned by tests/backend/plugin_pins/routes.json."""
    routes = {r.path: r for r in app_routes(server.app) if r.is_api}
    assert routes["/api/images/status"].endpoint.__module__ == "glyph.plugins.images.routes"
    assert not {"/api/images/setup", "/api/images/remove"} & set(routes)
    assert not hasattr(server, "image_manager") and not hasattr(server, "image_setup")


def test_the_image_settings_belong_to_the_package():
    from glyph.plugins import packages
    from glyph.plugins.images import settings
    assert ("images", settings.SECTION) in packages.sections()
    assert set(settings.SECTION.defaults) == {"image_gen_enabled"}
