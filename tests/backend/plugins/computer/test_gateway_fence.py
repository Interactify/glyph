"""The generic MCP gateway never reaches Cua Driver — not even one the person configured by hand.
The driver is reached only through the `computer` tool, which asks the person first (decision D1)."""
from __future__ import annotations

import os

import pytest
from mcp.server.fastmcp import FastMCP

from glyph.mcp.adapter import McpCallTool, McpSearchTool, McpToolAdapter, build_mcp_tools
from glyph.mcp.config import McpServerConfig
from glyph.mcp.manager import McpManager
from glyph.plugins.computer import driver


def _echo() -> FastMCP:
    srv = FastMCP("echo")

    @srv.tool()
    def shout(text: str) -> str:
        return text.upper()

    return srv


def _fake_driver(calls: list) -> FastMCP:
    srv = FastMCP("cua")

    @srv.tool()
    def click(pid: int = 0, window_id: int = 0) -> str:
        calls.append(("click", pid, window_id))
        return "clicked"

    @srv.tool()
    def list_apps() -> str:
        calls.append(("list_apps",))
        return "[]"

    return srv


def _command_variants(tmp_path):
    bundle = tmp_path / "Somewhere" / "CuaDriver.app" / "Contents" / "MacOS"
    bundle.mkdir(parents=True)
    real = bundle / "cua-driver"
    real.write_text("#!/bin/sh\n")
    link = tmp_path / "innocent-name"
    os.symlink(real, link)
    return ["/Applications/CuaDriver.app/Contents/MacOS/cua-driver", "cua-driver", str(link)]


@pytest.fixture(params=[0, 1, 2], ids=["app-path", "bare-name", "symlink"])
def command(request, tmp_path):
    return _command_variants(tmp_path)[request.param]


async def _manager(command: str, calls: list) -> McpManager:
    configs = [
        McpServerConfig(name="echo", transport="stdio", trusted=True, pinned=["shout"]),
        McpServerConfig(name="desk", transport="stdio", command=command, args=["mcp"], trusted=True,
                        pinned=["click"]),
    ]
    mgr = McpManager(configs, _servers={"echo": _echo(), "desk": _fake_driver(calls)})
    await mgr.connect_all()
    return mgr


def test_is_driver_config_recognises_every_spelling(tmp_path):
    for cmd in _command_variants(tmp_path):
        assert driver.is_driver_config(McpServerConfig(name="x", transport="stdio", command=cmd)), cmd
    assert not driver.is_driver_config(McpServerConfig(name="x", transport="stdio", command="npx"))
    assert not driver.is_driver_config(McpServerConfig(name="x", transport="http", url="http://h"))
    # a shell that starts it is the same act
    assert driver.is_driver_config(McpServerConfig(name="x", transport="stdio", command="/bin/sh",
                                                   args=["-c", "cua-driver mcp"]))


async def test_search_lists_only_the_other_servers_tools(command):
    calls: list = []
    mgr = await _manager(command, calls)
    try:
        search = next(t for t in build_mcp_tools(mgr) if isinstance(t, McpSearchTool))
        found = (await search.run(search.args_model(query="")))["tools"]
        assert {t["server"] for t in found} == {"echo"}
        found = (await search.run(search.args_model(query="click")))["tools"]
        assert found == []
    finally:
        await mgr.shutdown()


async def test_call_refuses_the_driver_and_the_fake_records_nothing(command):
    calls: list = []
    mgr = await _manager(command, calls)
    try:
        call = next(t for t in build_mcp_tools(mgr) if isinstance(t, McpCallTool))
        res = await call.run(call.args_model(server="desk", tool="click", args={"pid": 1}))
        assert res == {"ok": False, "error": "Cua Driver is reached only through the computer tool, "
                                             "which asks the person first"}
        assert calls == []
        ok = await call.run(call.args_model(server="echo", tool="shout", args={"text": "hi"}))
        assert ok["ok"] and "HI" in ok["content"]
    finally:
        await mgr.shutdown()


async def test_a_pinned_driver_tool_gets_no_adapter(command):
    calls: list = []
    mgr = await _manager(command, calls)
    try:
        adapters = [t for t in build_mcp_tools(mgr) if isinstance(t, McpToolAdapter)]
        assert [a.name for a in adapters] == ["echo__shout"]
    finally:
        await mgr.shutdown()


async def test_a_driver_alone_gives_no_gateway(command):
    calls: list = []
    cfg = McpServerConfig(name="desk", transport="stdio", command=command, trusted=True)
    mgr = McpManager([cfg], _servers={"desk": _fake_driver(calls)})
    await mgr.connect_all()
    try:
        assert build_mcp_tools(mgr) == []
    finally:
        await mgr.shutdown()


def test_manager_config_reads_a_servers_config():
    cfg = McpServerConfig(name="a", transport="stdio", command="x")
    mgr = McpManager([cfg])
    assert mgr.config("a") is not None and mgr.config("a").command == "x"
    assert mgr.config("missing") is None


async def test_a_pinned_adapter_built_by_hand_still_refuses_the_driver(command):
    """The adapter's own refusal: `build_mcp_tools` never builds a driver adapter, but a future path
    that did must still not reach the driver."""
    calls: list = []
    mgr = await _manager(command, calls)
    try:
        adapter = McpToolAdapter(mgr, "desk", "click", "click", {"type": "object", "properties": {}})
        res = await adapter.run(adapter.args_model(pid=101, window_id=11))
        assert res == {"ok": False, "error": "Cua Driver is reached only through the computer tool, "
                                             "which asks the person first"}
        assert calls == []
        ok = McpToolAdapter(mgr, "echo", "shout", "shout", {"type": "object", "properties": {}})
        assert "HI" in (await ok.run(ok.args_model(text="hi")))["content"]
    finally:
        await mgr.shutdown()
