"""The files tool's write to an editor-tracked file goes through THIS project's Fennara server for
THAT Godot folder (26/9 review: the refusal cost 29 round trips that each made this same call)."""
from __future__ import annotations

import os

from glyph import server
from glyph.plugins.godot import editor
from glyph.plugins.godot.provision import server_name


class _Mgr:
    def __init__(self, rows):
        self.rows = rows
        self.calls: list = []

    def status(self):
        return self.rows

    async def call_tool(self, name, tool, args, **kw):
        self.calls.append((name, tool, args))
        return {"ok": True, "content": "Status: success"}


def _real(p):
    return os.path.realpath(str(p))


async def test_it_writes_through_the_server_bound_to_that_folder(tmp_path, monkeypatch):
    game, proto = tmp_path / "game", tmp_path / "prototype"
    game.mkdir(); proto.mkdir()
    mgr = _Mgr([
        {"name": server_name("p1", "", "prototype"), "state": "connected", "cwd": _real(proto)},
        {"name": server_name("p1", "", "game"), "state": "connected", "cwd": _real(game)},
    ])
    monkeypatch.setattr(server, "mcp_manager", mgr)
    write = editor.fennara_writer_for("p1")
    res = await write(str(game), {"file_path": "res://a.gd", "mode": "write", "new_content": "x"})
    assert res["ok"] is True
    assert mgr.calls == [(server_name("p1", "", "game"), "write_or_update_file",
                          {"file_path": "res://a.gd", "mode": "write", "new_content": "x"})]


async def test_no_connected_server_for_the_folder_is_none(tmp_path, monkeypatch):
    mgr = _Mgr([{"name": server_name("p1", "", "game"), "state": "disconnected", "cwd": _real(tmp_path)},
                {"name": server_name("p2"), "state": "connected", "cwd": _real(tmp_path)}])
    monkeypatch.setattr(server, "mcp_manager", mgr)
    assert await editor.fennara_writer_for("p1")(str(tmp_path), {}) is None
    assert mgr.calls == []                     # another project's server never writes for this one


def test_the_host_hands_the_files_tool_its_writer():
    """Everything above passes with nothing wired: the registry the server builds must carry it."""
    reg = server.build_registry(None, set(), project_id="p1")
    assert callable(reg.get("files").fennara_write)
    assert server.build_registry(None, set()).get("files").fennara_write is None
