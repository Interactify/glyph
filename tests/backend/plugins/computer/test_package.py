"""Computer use as a plugin package: its declaration is the last plugin, its routes are its own, and
the lifespan BUILDS its controller and setup onto the host — asserted on what the lifespan built,
not on a value a test set (memory: testclient-state-hides-lifespan-bugs)."""
from __future__ import annotations

from fastapi.testclient import TestClient

from glyph import server
from tests.backend.route_listing import app_routes


def test_the_declaration_is_the_last_plugin():
    from glyph.plugins import builtin, computer, images
    assert builtin.PLUGINS[-1] is computer.PLUGIN
    assert next(p for p in builtin.PLUGINS if p.name == "images") is images.PLUGIN


def test_the_routes_follow_the_image_routes():
    paths = [r.path for r in app_routes(server.app) if r.endpoint]
    # The video package's routes sit between the two (discover() order), so they are skipped here.
    i = paths.index("/api/video/status")
    assert paths[i - 1] == "/api/images/status" and paths[i + 1] == "/api/sessions/{session_id}/videos/{tool_id}.mp4"
    i += 1
    assert paths[i + 1:i + 5] == ["/api/computer/status", "/api/computer/install/plan",
                                  "/api/computer/install", "/api/computer/permissions/request"]


def test_the_lifespan_builds_the_controller_and_setup_and_hooks_stop(monkeypatch, tmp_path):
    from glyph.plugins.computer.control import Controller
    from glyph.plugins.computer.setup import DriverSetup
    monkeypatch.setattr(server, "computer_controller", None)
    monkeypatch.setattr(server, "computer_setup", None)
    monkeypatch.setattr(server.config, "DB_PATH", str(tmp_path / "s.db"))
    with TestClient(server.app) as c:
        ctl, setup = server.computer_controller, server.computer_setup
        assert isinstance(ctl, Controller) and isinstance(setup, DriverSetup)
        assert c.app.state.computer_controller is ctl and c.app.state.computer_setup is setup
        eng = c.app.state.engine
        assert ctl.halt in eng.stop_listeners
        assert ctl.release in eng.end_listeners
        assert ctl._manager is None                   # nothing connected at boot (D11)


def test_no_settings_section():
    from glyph.plugins import packages
    assert "computer" not in [name for name, _s in packages.sections()]
