"""build_mcp_tools: the MCP tools added to a run's registry (gateway + pinned adapters)."""
from mcp.server.fastmcp import FastMCP

from glyph.mcp.manager import McpManager
from glyph.mcp.adapter import build_mcp_tools


def _echo():
    s = FastMCP("echo")

    @s.tool()
    def shout(text: str) -> str:
        "Shout the text"
        return text.upper()

    return s


async def test_build_mcp_tools_gateway_and_pinned():
    mgr = McpManager.in_memory({"echo": _echo()}, pinned={"echo": ["shout"]})
    await mgr.connect_all()
    try:
        names = {t.name for t in build_mcp_tools(mgr)}
        assert "mcp_search" in names and "mcp_call" in names
        assert "echo__shout" in names  # pinned → native adapter
    finally:
        await mgr.shutdown()


async def test_build_mcp_tools_unpinned_is_gateway_only():
    mgr = McpManager.in_memory({"echo": _echo()})  # nothing pinned
    await mgr.connect_all()
    try:
        assert {t.name for t in build_mcp_tools(mgr)} == {"mcp_search", "mcp_call"}
    finally:
        await mgr.shutdown()


async def test_build_mcp_tools_empty_when_nothing_connected():
    mgr = McpManager([])
    await mgr.connect_all()
    assert build_mcp_tools(mgr) == []
    assert build_mcp_tools(None) == []
