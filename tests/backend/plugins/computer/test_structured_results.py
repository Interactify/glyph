"""Cua Driver answers in `structuredContent` (its own docs: "PREFERRED CONSUMERS read
structuredContent.elements"); the text beside it is a summary, not the data. Acceptance run 1 failed
to resolve Calculator because the manager dropped the structured part. A caller that asks for it
gets it; every other caller's result is unchanged."""
from __future__ import annotations

from mcp.server.fastmcp import FastMCP
from mcp.types import CallToolResult, TextContent

from glyph.mcp.manager import McpManager


def _server() -> FastMCP:
    srv = FastMCP("s")

    @srv.tool()
    def apps() -> CallToolResult:
        return CallToolResult(content=[TextContent(type="text", text="2 apps")],
                              structuredContent={"apps": [{"name": "A"}]})

    return srv


async def test_structured_content_is_handed_to_a_caller_that_asks():
    mgr = McpManager.in_memory({"s": _server()})
    await mgr.connect_all()
    try:
        res = await mgr.call_tool("s", "apps", {}, structured=True)
        assert res["ok"] and res["structured"] == {"apps": [{"name": "A"}]}
        assert res["content"] == "2 apps"
        plain = await mgr.call_tool("s", "apps", {})
        assert "structured" not in plain and plain["content"] == "2 apps"
    finally:
        await mgr.shutdown()
