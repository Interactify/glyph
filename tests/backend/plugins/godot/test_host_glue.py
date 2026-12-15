"""Godot's server glue lives in the godot package, and still reads — and is reached through — the
host: a patch of `glyph.server` reaches the moved code, and a patch of the package reaches every
server caller of it."""
from __future__ import annotations

import pytest

from glyph import server
from glyph.plugins.godot import editor, provisioning

EDITOR = ("_editor_services", "_editor_root", "_server_folder", "_editor_for", "_editor_starter",
          "_editor_opener", "_editor_restarter", "_fennara_status_for")
PROVISIONING = ("_provisioned_mcp_configs_for", "_adopt_legacy_override", "_provisioned_mcp_configs",
                "_release_provisioned", "_ensure_provisioned")


@pytest.mark.parametrize("name", EDITOR + PROVISIONING)
def test_server_holds_no_godot_glue(name):
    assert not hasattr(server, name)
    assert hasattr(editor if name in EDITOR else provisioning, name)


def test_the_generic_helpers_stay_in_the_host():
    for name in ("_tmux_optional_run_command", "_devenv_parts", "_list_projects_for_mcp", "_reload_mcp"):
        assert hasattr(server, name)


class _Cfg:
    def __init__(self, name, cwd):
        self.name, self.cwd = name, cwd


class _Manager:
    def __init__(self):
        self.added: list = []

    def status(self):
        return []

    async def remove_named(self, names):
        return [], []

    async def add_new_servers(self, configs):
        self.added += [c.name for c in configs]
        return [c.name for c in configs]


async def test_a_patch_of_the_host_reaches_the_moved_code(monkeypatch, tmp_path):
    """The moved code reads `mcp_manager` from the host at call time; had it bound the global at
    import, it would act on whatever manager existed then (None), not on this one."""
    fake = _Manager()
    monkeypatch.setattr(server, "mcp_manager", fake)
    cfg = _Cfg("fennara:p1", str(tmp_path))

    async def configs(pid):
        return [cfg]
    monkeypatch.setattr(provisioning, "_provisioned_mcp_configs_for", configs)
    await provisioning._ensure_provisioned("p1")
    assert fake.added == ["fennara:p1"]


async def test_a_patch_of_the_package_reaches_the_servers_callers(monkeypatch, tmp_path):
    """server.py calls the moved code through the module attribute, so patching the package (not
    the server) is what a caller sees — the preview's start, here."""
    provisioned, asked = [], []

    async def ensure(pid):
        provisioned.append(pid)

    def status_for(pid, root=None):
        asked.append(pid)
        return None

    async def start_environment(db, pid, parts, **kw):
        assert kw["fennara_status"] is None
        return {"ok": True}
    monkeypatch.setattr(provisioning, "_ensure_provisioned", ensure)
    monkeypatch.setattr(editor, "_fennara_status_for", status_for)
    monkeypatch.setattr("glyph.devenv.runner.start_environment", start_environment)
    monkeypatch.setattr(server.app.state, "db", object(), raising=False)
    res = await server._preview_start("p1", [("", str(tmp_path))])
    assert res["ok"] is True
    assert provisioned == ["p1"] and asked == ["p1"]


def test_the_lifespan_hands_the_engine_the_packages_provisioner(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    monkeypatch.setattr(server.config, "DB_PATH", str(tmp_path / "s.db"))
    with TestClient(server.app) as c:
        assert c.app.state.engine.ensure_provisioned is provisioning._ensure_provisioned
