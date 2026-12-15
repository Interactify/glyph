"""A Godot run is shown its own Fennara tools — and never another project's.

The engine exposes `godot` and this project's pinned Fennara adapters as evidence when
`engine_detect` says the project is Godot (`provision.godot_tool_names`). The names come from the
one function that owns the provisioned naming rule, never a bare "fennara:" prefix (M9)."""
from __future__ import annotations

from glyph.mcp.adapter import McpToolAdapter
from glyph.plugins.godot.provision import DEFAULT_PINNED, godot_tool_names, server_name
from glyph.tools.base import ToolRegistry
from glyph.builtin.tools import FilesTool


def _adapters(server: str) -> list[McpToolAdapter]:
    return [McpToolAdapter(None, server, t, t, {"type": "object", "properties": {}})
            for t in DEFAULT_PINNED]


def test_every_pinned_fennara_tool_of_this_project_is_godot_evidence():
    own = _adapters(server_name("p1", "game"))
    reg = ToolRegistry([FilesTool(), *own])
    names = godot_tool_names(reg, "p1")
    assert "godot" in names
    for a in own:
        assert a.name in names


def test_a_different_projects_connected_fennara_server_does_not_leak_in():
    """A run for "p1" must see only "p1"'s own tools, never "p2"'s."""
    other = _adapters(server_name("p2", "game"))
    reg = ToolRegistry([FilesTool(), *other])
    assert godot_tool_names(reg, "p1") == ["godot"]
