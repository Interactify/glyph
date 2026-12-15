"""Tests for the MCP tool discovery layer."""
from __future__ import annotations

import json

import pytest
from mcp.server.fastmcp import FastMCP
from mcp.shared.memory import create_connected_server_and_client_session as connect_mem

from glyph.mcp.config import McpServerConfig
from glyph.mcp import discovery


def _cfg(name="srv", discovery_mode="auto") -> McpServerConfig:
    return McpServerConfig(name=name, transport="stdio", command="x", discovery=discovery_mode)


def _flat_server() -> FastMCP:
    srv = FastMCP("flat")

    @srv.tool()
    def shout(text: str) -> str:
        """Uppercase text."""
        return text.upper()

    return srv


async def test_standard_discovery_maps_flat_tools():
    async with connect_mem(_flat_server()) as session:
        await session.initialize()
        raw = (await session.list_tools()).tools
        tools = await discovery.StandardDiscovery().discover(session, _cfg(), raw)
    shout = next(t for t in tools if t["name"] == "shout")
    assert shout["server"] == "srv"
    assert shout["group"] == ""
    assert shout["invoke"] == {"kind": "standard", "tool": "shout"}
    assert shout["input_schema"]["type"] == "object"


async def test_discover_tools_defaults_to_standard():
    async with connect_mem(_flat_server()) as session:
        await session.initialize()
        raw = (await session.list_tools()).tools
        tools = await discovery.discover_tools(session, _cfg(discovery_mode="standard"), raw)
    assert all(t["invoke"]["kind"] == "standard" for t in tools)
    assert any(t["name"] == "shout" for t in tools)


def test_config_discovery_defaults_to_auto():
    assert McpServerConfig(name="s", transport="stdio", command="x").discovery == "auto"


def _registry_server() -> FastMCP:
    """A meta-gateway server shaped like Unreal's toolset registry."""
    srv = FastMCP("reg")
    TOOLSETS = {
        "editor.PrimitiveTools": [
            {"name": "editor.PrimitiveTools.add_cube", "description": "Add a cube",
             "input_schema": {"type": "object", "properties": {"size": {"type": "number"}}}},
            {"name": "editor.PrimitiveTools.create", "description": "Create a primitive",
             "input_schema": {"type": "object"}},
        ],
        "editor.BlueprintTools": [
            {"name": "editor.BlueprintTools.create", "description": "Create a blueprint",
             "input_schema": {"type": "object"}},
        ],
    }

    @srv.tool()
    def list_toolsets() -> str:
        return "\n".join(f"- {name}: tools for {name}" for name in TOOLSETS)

    @srv.tool()
    def describe_toolset(toolset_name: str) -> str:
        return json.dumps({"tools": TOOLSETS.get(toolset_name, [])})

    @srv.tool()
    def call_tool(tool_name: str, toolset_name: str = "", arguments: dict | None = None) -> str:
        return json.dumps({"routed_toolset": toolset_name, "routed_tool": tool_name,
                           "arguments": arguments or {}})

    return srv


def _broken_registry_server() -> FastMCP:
    """list_toolsets works but describe_toolset always errors → discovery must fall back."""
    srv = FastMCP("reg")

    @srv.tool()
    def list_toolsets() -> str:
        return "- editor.PrimitiveTools: tools"

    @srv.tool()
    def describe_toolset(toolset_name: str) -> str:
        raise RuntimeError("boom")

    @srv.tool()
    def call_tool(tool_name: str, toolset_name: str = "", arguments: dict | None = None) -> str:
        return "{}"

    return srv


async def test_registry_applies_only_when_meta_tools_present():
    reg = discovery.ToolsetRegistryDiscovery()
    async with connect_mem(_registry_server()) as session:
        await session.initialize()
        raw = (await session.list_tools()).tools
        assert await reg.applies(session, raw) is True
    async with connect_mem(_flat_server()) as session:
        await session.initialize()
        raw = (await session.list_tools()).tools
        assert await reg.applies(session, raw) is False


async def test_registry_discover_enumerates_nested_tools():
    async with connect_mem(_registry_server()) as session:
        await session.initialize()
        raw = (await session.list_tools()).tools
        tools = await discovery.discover_tools(session, _cfg(), raw)
    names = {t["name"] for t in tools}
    # nested tools indexed by full dotted name; meta-tools NOT indexed
    assert "editor.PrimitiveTools.add_cube" in names
    assert "editor.BlueprintTools.create" in names
    assert "editor.PrimitiveTools.create" in names       # same bare name, distinct full name
    assert "list_toolsets" not in names and "call_tool" not in names
    cube = next(t for t in tools if t["name"] == "editor.PrimitiveTools.add_cube")
    assert cube["group"] == "editor.PrimitiveTools"
    assert cube["invoke"] == {"kind": "gateway", "gateway_tool": "call_tool",
                              "toolset_name": "editor.PrimitiveTools", "tool_name": "add_cube"}
    assert cube["input_schema"]["properties"]["size"]["type"] == "number"


async def test_registry_discover_falls_back_when_describe_fails():
    async with connect_mem(_broken_registry_server()) as session:
        await session.initialize()
        raw = (await session.list_tools()).tools
        tools = await discovery.discover_tools(session, _cfg(), raw)
    # never empty: falls back to indexing the flat meta-tools
    names = {t["name"] for t in tools}
    assert "list_toolsets" in names
    assert all(t["invoke"]["kind"] == "standard" for t in tools)


def _empty_toolset_server() -> FastMCP:
    """list_toolsets names a toolset, but it has zero tools."""
    srv = FastMCP("reg")

    @srv.tool()
    def list_toolsets() -> str:
        return "- editor.EmptyTools: nothing here"

    @srv.tool()
    def describe_toolset(toolset_name: str) -> str:
        return json.dumps({"tools": []})

    @srv.tool()
    def call_tool(tool_name: str, toolset_name: str = "", arguments: dict | None = None) -> str:
        return "{}"

    return srv


async def test_registry_discover_never_empty_when_all_toolsets_empty():
    """A registry whose every toolset has zero tools must still yield a non-empty index —
    it falls back to the flat meta-tools rather than leaving the server with nothing."""
    async with connect_mem(_empty_toolset_server()) as session:
        await session.initialize()
        raw = (await session.list_tools()).tools
        tools = await discovery.discover_tools(session, _cfg(), raw)
    names = {t["name"] for t in tools}
    assert names == {"list_toolsets", "describe_toolset", "call_tool"}
    assert all(t["invoke"]["kind"] == "standard" for t in tools)


async def test_discovery_mode_override_forces_standard_on_registry():
    async with connect_mem(_registry_server()) as session:
        await session.initialize()
        raw = (await session.list_tools()).tools
        tools = await discovery.discover_tools(session, _cfg(discovery_mode="standard"), raw)
    names = {t["name"] for t in tools}
    assert names == {"list_toolsets", "describe_toolset", "call_tool"}
