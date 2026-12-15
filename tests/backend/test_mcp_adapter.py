import json

import pytest
from mcp.server.fastmcp import FastMCP

from glyph.mcp.manager import McpManager
from glyph.mcp.adapter import McpToolAdapter, McpSearchTool, McpCallTool


@pytest.fixture(autouse=True)
def _journal_to_tmp(tmp_path, monkeypatch):
    """Point the fault journal at a scratch dir for EVERY test in this file. The recovery paths
    write one line per observed fault, and without this they wrote into the developer's own
    `~/.glyph/fennara-faults.jsonl` — the file a person greps when the daemon really does die, so
    test noise in it is worse than untidy: it is invented evidence in a diagnostic log."""
    from glyph import config
    monkeypatch.setattr(config, "GLYPH_HOME", str(tmp_path))


def _echo():
    s = FastMCP("echo")

    @s.tool()
    def shout(text: str) -> str:
        "Shout the text"
        return text.upper()

    return s


async def test_adapter_name_schema_and_call():
    mgr = McpManager.in_memory({"echo": _echo()})
    await mgr.connect_all()
    tool_meta = next(t for t in mgr.list_tools("echo") if t["name"] == "shout")
    ad = McpToolAdapter(
        mgr, "echo", "shout", tool_meta["description"], tool_meta["input_schema"]
    )
    try:
        assert ad.name == "echo__shout"
        params = ad.json_schema()["function"]["parameters"]
        # MCP schema reaches the LLM sanitised (lean + grammar-safe): same fields,
        # but title/$ref noise stripped so weak local models handle it.
        assert set(params["properties"]) == set(tool_meta["input_schema"]["properties"])
        assert params["properties"]["text"]["type"] == "string"
        assert "title" not in params and "title" not in params["properties"]["text"]
        res = await ad.run(ad.args_model(text="hi"))
        assert res["ok"] and "HI" in res["content"]
    finally:
        await mgr.shutdown()


async def test_adapter_passes_through_screenshot_b64():
    class StubMgr:
        async def call_tool(self, server, tool, args):
            return {"ok": True, "content": "", "screenshot_b64": "ABC123"}

    ad = McpToolAdapter(StubMgr(), "s", "shot", "", {"type": "object"})
    res = await ad.run(ad.args_model())
    assert res["screenshot_b64"] == "ABC123"


async def test_adapter_denied_approver_blocks_call():
    calls = []

    class StubMgr:
        async def call_tool(self, server, tool, args):
            calls.append((server, tool, args))
            return {"ok": True, "content": "should not happen"}

    async def deny(server, tool, args):
        return False

    ad = McpToolAdapter(
        StubMgr(), "s", "t", "", {"type": "object"}, approver=deny
    )
    res = await ad.run(ad.args_model())
    assert res == {"ok": False, "error": "denied"}
    assert calls == []


async def test_adapter_empty_description_falls_back_to_tool_name():
    class StubMgr:
        async def call_tool(self, server, tool, args):
            return {"ok": True, "content": ""}

    ad = McpToolAdapter(StubMgr(), "s", "mytool", "", {})
    assert ad.description == "mytool"


async def test_adapter_default_parameters_when_schema_empty():
    class StubMgr:
        async def call_tool(self, server, tool, args):
            return {"ok": True, "content": ""}

    ad = McpToolAdapter(StubMgr(), "s", "t", "", {})
    params = ad.json_schema()["function"]["parameters"]
    assert params == {"type": "object", "properties": {}}


async def test_gateway_search_and_call():
    mgr = McpManager.in_memory({"echo": _echo()})
    await mgr.connect_all()
    try:
        s = McpSearchTool(mgr)
        assert s.name == "mcp_search"
        hits = (await s.run(s.args_model(query="shout")))["tools"]
        assert any(t["name"] == "shout" for t in hits)

        c = McpCallTool(mgr)
        assert c.name == "mcp_call"
        res = await c.run(c.args_model(server="echo", tool="shout", args={"text": "hey"}))
        assert res["ok"] and "HEY" in res["content"]
    finally:
        await mgr.shutdown()


async def test_gateway_call_default_args_empty_dict():
    calls = []

    class StubMgr:
        def in_scope(self, server, project_id):
            return True

        async def call_tool(self, server, tool, args):
            calls.append((server, tool, args))
            return {"ok": True, "content": ""}

    c = McpCallTool(StubMgr())
    await c.run(c.args_model(server="s", tool="t"))
    assert calls == [("s", "t", {})]


async def test_gateway_call_denied_approver_blocks():
    calls = []

    class StubMgr:
        def in_scope(self, server, project_id):
            return True

        async def call_tool(self, server, tool, args):
            calls.append((server, tool, args))
            return {"ok": True, "content": ""}

    async def deny(server, tool, args):
        return False

    c = McpCallTool(StubMgr(), approver=deny)
    res = await c.run(c.args_model(server="s", tool="t", args={"a": 1}))
    assert res == {"ok": False, "error": "denied"}
    assert calls == []


async def test_adapter_sanitizes_server_name_with_spaces():
    """A server named 'Unreal Engine' must produce a VALID llm tool name (no spaces), while the call
    still uses the original server/tool names."""
    import re
    captured = {}
    class StubMgr:
        async def call_tool(self, server, tool, args):
            captured["server"] = server; captured["tool"] = tool
            return {"ok": True, "content": ""}
    from glyph.mcp.adapter import McpToolAdapter
    ad = McpToolAdapter(StubMgr(), "Unreal Engine", "list_toolsets", "", {"type": "object"})
    assert ad.name == "Unreal_Engine__list_toolsets"
    assert re.fullmatch(r"[a-zA-Z0-9_-]+", ad.name)          # valid OpenAI/LM Studio tool name
    await ad.run(ad.args_model())
    assert captured == {"server": "Unreal Engine", "tool": "list_toolsets"}   # original names used


async def test_mcp_search_empty_query_lists_all():
    from mcp.server.fastmcp import FastMCP
    from glyph.mcp.manager import McpManager
    from glyph.mcp.adapter import McpSearchTool
    srv = FastMCP("s")
    @srv.tool()
    def a() -> str: return "a"
    @srv.tool()
    def b() -> str: return "b"
    mgr = McpManager.in_memory({"s": srv})
    await mgr.connect_all()
    try:
        tool = McpSearchTool(mgr)
        hits = (await tool.run(tool.args_model()))["tools"]   # empty query
        assert {t["name"] for t in hits} == {"a", "b"}
    finally:
        await mgr.shutdown()


def _registry_server():
    srv = FastMCP("reg")
    TOOLSETS = {
        "editor.PrimitiveTools": [
            {"name": "editor.PrimitiveTools.add_cube", "description": "Add a cube",
             "input_schema": {"type": "object", "properties": {"size": {"type": "number"}}}},
        ],
    }

    @srv.tool()
    def list_toolsets() -> str:
        return "\n".join(f"- {n}: tools" for n in TOOLSETS)

    @srv.tool()
    def describe_toolset(toolset_name: str) -> str:
        return json.dumps({"tools": TOOLSETS.get(toolset_name, [])})

    @srv.tool()
    def call_tool(tool_name: str, toolset_name: str = "", arguments: dict | None = None) -> str:
        return json.dumps({"routed_toolset": toolset_name, "routed_tool": tool_name,
                           "arguments": arguments or {}})

    return srv


async def test_pinned_nested_tool_routes_through_gateway():
    from glyph.mcp.adapter import build_mcp_tools
    mgr = McpManager.in_memory(
        {"reg": _registry_server()},
        pinned={"reg": ["editor.PrimitiveTools.add_cube"]},
    )
    await mgr.connect_all()
    try:
        tools = build_mcp_tools(mgr)
        adapter = next(t for t in tools if t.name.endswith("add_cube"))
        # LLM-facing name is sanitized (dots → underscores), call still routes correctly
        args = adapter.args_model(**{"size": 3})
        res = await adapter.run(args)
        assert res["ok"]
        routed = json.loads(res["content"])
        assert routed["routed_tool"] == "add_cube"
        assert routed["arguments"] == {"size": 3}
    finally:
        await mgr.shutdown()


from glyph.mcp.config import McpServerConfig
from glyph.mcp.adapter import build_mcp_tools


async def _two_project_manager():
    mgr = McpManager(
        [McpServerConfig(name="mine", transport="stdio", trusted=True, project_id="p1"),
         McpServerConfig(name="theirs", transport="stdio", trusted=True, project_id="p2"),
         McpServerConfig(name="global", transport="stdio", trusted=True)],
        _servers={"mine": _echo(), "theirs": _echo(), "global": _echo()})
    await mgr.connect_all()
    return mgr


async def test_search_shows_only_this_projects_servers_and_the_global_ones():
    mgr = await _two_project_manager()
    try:
        tools = build_mcp_tools(mgr, project_id="p1")
        search = next(t for t in tools if t.name == "mcp_search")
        found = {t["server"] for t in (await search.run(search.args_model(query="")))["tools"]}
        assert found == {"mine", "global"}
    finally:
        await mgr.shutdown()


async def test_a_run_with_no_project_sees_only_global_servers():
    mgr = await _two_project_manager()
    try:
        tools = build_mcp_tools(mgr)
        search = next(t for t in tools if t.name == "mcp_search")
        found = {t["server"] for t in (await search.run(search.args_model(query="")))["tools"]}
        assert found == {"global"}
    finally:
        await mgr.shutdown()


async def test_calling_another_projects_server_is_refused_in_words():
    mgr = await _two_project_manager()
    try:
        tools = build_mcp_tools(mgr, project_id="p1")
        call = next(t for t in tools if t.name == "mcp_call")
        res = await call.run(call.args_model(server="theirs", tool="shout", args={"text": "hi"}))
        assert res["ok"] is False
        assert "another project" in res["error"]
    finally:
        await mgr.shutdown()


async def test_pinned_tools_of_an_out_of_scope_server_are_not_built():
    mgr = McpManager(
        [McpServerConfig(name="theirs", transport="stdio", trusted=True,
                         project_id="p2", pinned=["shout"])],
        _servers={"theirs": _echo()})
    await mgr.connect_all()
    try:
        assert [t.name for t in build_mcp_tools(mgr, project_id="p1")] == []
    finally:
        await mgr.shutdown()


class _NotConnectedThenFine:
    """First call reports no editor, every later call succeeds."""

    def __init__(self):
        self.calls = 0

    async def call_tool(self, server, tool, args):
        self.calls += 1
        if self.calls == 1:
            return {"ok": False, "error": "bound_project_not_connected",
                    "content": "Error: bound_project_not_connected"}
        return {"ok": True, "content": "scene tree"}

    def in_scope(self, server, project_id):
        return True

    def is_trusted(self, server):
        return True


async def test_a_missing_editor_is_started_once_and_the_call_retried():
    mgr = _NotConnectedThenFine()
    started = []

    async def starter(server):
        started.append(server)
        return True

    ad = McpToolAdapter(mgr, "fennara:game", "get_scene_tree", "", {"type": "object"},
                        editor_starter=starter)
    res = await ad.run(ad.args_model())
    assert res["ok"] is True
    assert started == ["fennara:game"]
    assert mgr.calls == 2


async def test_the_editor_is_started_at_most_once_per_instance():
    """Calling the SAME adapter twice starts the editor once. This pins per-instance dedup
    only — see test_the_editor_is_started_at_most_once_per_run_across_tools below for the
    real per-run guarantee across multiple tool objects."""
    class _NeverConnects:
        def __init__(self):
            self.calls = 0

        async def call_tool(self, server, tool, args):
            self.calls += 1
            return {"ok": False, "error": "bound_project_not_connected",
                    "content": "bound_project_not_connected"}

        def in_scope(self, server, project_id):
            return True

        def is_trusted(self, server):
            return True

    mgr = _NeverConnects()
    started = []

    async def starter(server):
        started.append(server)
        return True

    ad = McpToolAdapter(mgr, "fennara:game", "get_scene_tree", "", {"type": "object"},
                        editor_starter=starter)
    await ad.run(ad.args_model())
    await ad.run(ad.args_model())
    assert started == ["fennara:game"]   # one attempt for the whole run, never a loop


async def test_the_editor_is_started_at_most_once_per_run_across_tools():
    """The real guarantee: build_mcp_tools shares ONE editor_state (by reference) across the
    gateway (mcp_call) and every pinned McpToolAdapter it builds. A single Fennara server yields
    several tool objects (mcp_call plus one adapter per pinned tool) — calling a down editor
    through two DIFFERENT tool objects must still only start it once for the whole run."""
    from glyph.mcp.adapter import build_mcp_tools

    class _NeverConnects:
        def __init__(self):
            self.calls = 0

        def status(self):
            return [{"name": "fennara:game", "state": "connected"}]

        def in_scope(self, server, project_id):
            return True

        def pinned_tools(self):
            return [{"server": "fennara:game", "name": "get_scene_tree",
                     "description": "", "input_schema": {"type": "object"}}]

        async def call_tool(self, server, tool, args):
            self.calls += 1
            return {"ok": False, "error": "bound_project_not_connected",
                    "content": "bound_project_not_connected"}

    mgr = _NeverConnects()
    started = []

    async def starter(server):
        started.append(server)
        return True

    tools = build_mcp_tools(mgr, editor_starter=starter)
    call = next(t for t in tools if t.name == "mcp_call")
    adapter = next(t for t in tools if t.name.endswith("get_scene_tree"))

    await call.run(call.args_model(server="fennara:game", tool="get_scene_tree", args={}))
    await adapter.run(adapter.args_model())

    assert started == ["fennara:game"]   # one attempt for the whole run, shared across tools
    # call 1 (fails) + retry after the one allowed start (fails again) + call 2 (fails, no
    # second retry because state[server] is already set) = 3 manager.call_tool invocations
    assert mgr.calls == 3


async def test_a_starter_that_fails_leaves_the_result_untouched_and_does_not_retry():
    class _NeverConnects:
        def __init__(self):
            self.calls = 0

        async def call_tool(self, server, tool, args):
            self.calls += 1
            return {"ok": False, "error": "bound_project_not_connected",
                    "content": "bound_project_not_connected"}

        def in_scope(self, server, project_id):
            return True

        def is_trusted(self, server):
            return True

    mgr = _NeverConnects()
    started = []

    async def failing_starter(server):
        started.append(server)
        return False

    ad = McpToolAdapter(mgr, "fennara:game", "get_scene_tree", "", {"type": "object"},
                        editor_starter=failing_starter)
    res = await ad.run(ad.args_model())
    assert res["ok"] is False
    assert started == ["fennara:game"]
    assert mgr.calls == 1   # no retry after a failed start


async def test_two_open_editors_are_reported_not_retried():
    class _Ambiguous:
        def __init__(self):
            self.calls = 0

        async def call_tool(self, server, tool, args):
            self.calls += 1
            return {"ok": False, "error": "ambiguous_project_binding",
                    "content": "ambiguous_project_binding"}

        def in_scope(self, server, project_id):
            return True

        def is_trusted(self, server):
            return True

    mgr = _Ambiguous()
    started = []

    async def starter(server):
        started.append(server)
        return True

    ad = McpToolAdapter(mgr, "fennara:game", "get_scene_tree", "", {"type": "object"},
                        editor_starter=starter)
    res = await ad.run(ad.args_model())
    assert res["ok"] is False
    assert started == []          # a person has to close one; starting another cannot help
    assert mgr.calls == 1
    # I6: the raw `ambiguous_project_binding` token must not reach the model — only the honest
    # sentence ready.py's dev-env readiness check already uses for the exact same fault.
    assert res["error"] == "two Godot editors are open on this project — close one"
    assert "ambiguous_project_binding" not in res["error"]


async def test_ambiguous_binding_is_worded_even_with_no_starter_configured():
    """I6's fix is unconditional: a run with no editor_starter at all (no tmux, no project) must
    still get the honest sentence instead of the raw MCP token — the original bug was that ANY
    early return before the binding_problem check (no starter, ok=True, already tried) skipped
    the translation entirely."""
    class _Ambiguous:
        async def call_tool(self, server, tool, args):
            return {"ok": False, "error": "ambiguous_project_binding",
                    "content": "ambiguous_project_binding"}

        def in_scope(self, server, project_id):
            return True

        def is_trusted(self, server):
            return True

    ad = McpToolAdapter(_Ambiguous(), "fennara:game", "get_scene_tree", "", {"type": "object"})
    res = await ad.run(ad.args_model())
    assert res["ok"] is False
    assert res["error"] == "two Godot editors are open on this project — close one"


async def test_without_a_starter_the_result_passes_through_untouched():
    mgr = _NotConnectedThenFine()
    ad = McpToolAdapter(mgr, "fennara:game", "get_scene_tree", "", {"type": "object"})
    res = await ad.run(ad.args_model())
    assert res["ok"] is False
    assert mgr.calls == 1


class _DaemonDown:
    """The daemon behind Fennara's MCP server died (a Godot hot-reload dropped it) while the
    editor and the MCP server process both stay up. Every call keeps failing the same way —
    there is nothing transient to retry."""

    def __init__(self):
        self.calls = 0

    async def call_tool(self, server, tool, args):
        self.calls += 1
        return {"ok": False, "error": "Open a Godot project with Fennara enabled.",
                "content": "Connection refused (os error 61)"}

    def in_scope(self, server, project_id):
        return True

    def is_trusted(self, server):
        return True


async def test_a_dead_daemon_is_reported_not_retried_and_the_editor_is_not_restarted():
    mgr = _DaemonDown()
    started = []

    async def starter(server):
        started.append(server)
        return True

    ad = McpToolAdapter(mgr, "fennara:game", "get_scene_tree", "", {"type": "object"},
                        editor_starter=starter)
    res = await ad.run(ad.args_model())
    assert res["ok"] is False
    # Never auto-restart: the editor is running with unsaved scene edits the user may have open;
    # only a person should decide to restart it.
    assert started == []
    assert mgr.calls == 1   # no retry — this failure is not transient
    low = res["error"].lower()
    assert "daemon" in low and "not running" in low
    assert "restart" in low and "godot editor" in low
    assert "reload" in low


async def test_daemon_down_is_worded_even_with_no_starter_configured():
    """Same unconditional guarantee I6 established for `ambiguous`: a run with no editor_starter
    at all must still get the honest sentence instead of the raw MCP error text."""
    mgr = _DaemonDown()
    ad = McpToolAdapter(mgr, "fennara:game", "get_scene_tree", "", {"type": "object"})
    res = await ad.run(ad.args_model())
    assert res["ok"] is False
    assert "daemon" in res["error"].lower()
    assert "Connection refused" not in res["error"]   # raw errno text never reaches the model


async def test_the_daemon_down_explanation_repeats_on_every_call_like_ambiguous_does():
    """Deliberately NOT deduped, matching `ambiguous`. A tool result is the model's only channel,
    not a notice for a human reading a transcript: by the second identical failure the model is
    already casting about for why, and a bare unexplained `Connection refused` on that call is
    exactly what makes it thrash. So every one of a server's fourteen pinned tools failing this
    way in one run must each carry the full explanation, not just the first."""
    mgr = _DaemonDown()
    ad = McpToolAdapter(mgr, "fennara:game", "get_scene_tree", "", {"type": "object"})
    first = await ad.run(ad.args_model())
    second = await ad.run(ad.args_model())
    assert "restart the Godot editor" in first["error"]
    assert "restart the Godot editor" in second["error"]
    assert mgr.calls == 2   # both calls still went through the manager


async def test_the_daemon_down_explanation_repeats_across_tool_instances_too():
    """Same non-dedup guarantee across different tool OBJECTS sharing one editor_state dict
    (build_mcp_tools wires the gateway and every pinned adapter to the same dict by reference):
    a second failing call through a DIFFERENT tool object for the same server must still get the
    full explanation, not a shortened or blank one."""
    from glyph.mcp.adapter import build_mcp_tools

    class _DaemonDownServer:
        def __init__(self):
            self.calls = 0

        def status(self):
            return [{"name": "fennara:game", "state": "connected"}]

        def in_scope(self, server, project_id):
            return True

        def pinned_tools(self):
            return [{"server": "fennara:game", "name": "get_scene_tree",
                     "description": "", "input_schema": {"type": "object"}}]

        async def call_tool(self, server, tool, args):
            self.calls += 1
            return {"ok": False, "error": "Open a Godot project with Fennara enabled.",
                    "content": "Connection refused (os error 61)"}

    mgr = _DaemonDownServer()
    tools = build_mcp_tools(mgr)   # no editor_starter at all — daemon_down never needs one
    call = next(t for t in tools if t.name == "mcp_call")
    adapter = next(t for t in tools if t.name.endswith("get_scene_tree"))

    first = await call.run(call.args_model(server="fennara:game", tool="get_scene_tree", args={}))
    second = await adapter.run(adapter.args_model())

    assert "restart the Godot editor" in first["error"]
    assert "restart the Godot editor" in second["error"]
    assert mgr.calls == 2


class _NotConnectedThenDaemonDown:
    """IMPORTANT (found on review): the editor was not connected; `starter` reports success, but
    the daemon behind it is not actually up yet by the time the retry lands — a real race, since
    the editor and its daemon do not start instantly. The retry's own failure must be translated
    the same way the first call's would have been, not returned to the model as a raw,
    unexplained socket error just because it happened on attempt 2."""

    def __init__(self):
        self.calls = 0

    async def call_tool(self, server, tool, args):
        self.calls += 1
        if self.calls == 1:
            return {"ok": False, "error": "bound_project_not_connected",
                    "content": "Error: bound_project_not_connected"}
        return {"ok": False, "error": "Open a Godot project with Fennara enabled.",
                "content": "Connection refused (os error 61)"}

    def in_scope(self, server, project_id):
        return True

    def is_trusted(self, server):
        return True


async def test_a_retry_that_lands_on_a_dead_daemon_is_translated_too():
    mgr = _NotConnectedThenDaemonDown()
    started = []

    async def starter(server):
        started.append(server)
        return True

    ad = McpToolAdapter(mgr, "fennara:game", "get_scene_tree", "", {"type": "object"},
                        editor_starter=starter)
    res = await ad.run(ad.args_model())
    assert res["ok"] is False
    assert started == ["fennara:game"]
    assert mgr.calls == 2   # the initial not_connected call, plus the one retry
    assert "restart the Godot editor" in res["error"]
    assert "Connection refused" not in res["error"]   # raw errno text never reaches the model


# ---- restarting the editor when the daemon dies (off unless the user turns it on) --------------

#: Captured 2026-09-06 from a real fennara-mcp 0.4.2 with the daemon down. Two things in it are
#: load-bearing: the CALL SUCCEEDS (the MCP process is alive whether or not the daemon is), and the
#: body contains the very sentence `binding_problem` matches on — so a probe that classified this
#: with `binding_problem` would authorise a kill on a status report, not on the daemon's own words.
_STATUS_DOWN = (
    "Tool: fennara_status\nStatus: success\nMCP server: fennara-mcp 0.4.2\n"
    "Daemon: not connected\nGodot plugin: not connected\n"
    "Message: Open a Godot project with Fennara enabled. The local daemon is not reachable yet: "
    "Open a Godot project with Fennara enabled. (Connection refused (os error 61))"
)
#: The healthy shape of the same report.
_STATUS_UP = (
    "Tool: fennara_status\nStatus: success\nMCP server: fennara-mcp 0.4.2\n"
    "Daemon: connected\nGodot plugin: connected\n  Path: /tmp/game\n"
)


class _DaemonDownWithStatus:
    """A dead daemon whose `fennara_status` can be told to answer either way — the whole point of
    the independent probe is that these two answers can disagree."""

    def __init__(self, status_says_up: bool):
        self.calls, self.status_calls = 0, 0
        self._up = status_says_up

    async def call_tool(self, server, tool, args):
        if tool == "fennara_status":
            self.status_calls += 1
            if self._up:
                return {"ok": True, "content": _STATUS_UP}
            return {"ok": True, "content": _STATUS_DOWN}
        self.calls += 1
        return {"ok": False, "error": "Open a Godot project with Fennara enabled.",
                "content": "Connection refused (os error 61)"}

    def in_scope(self, server, project_id):
        return True

    def is_trusted(self, server):
        return True


def _clear_cooldown():
    from glyph.mcp import adapter
    adapter._last_restart.clear()


async def test_a_dead_daemon_restarts_the_editor_when_the_user_turned_it_on():
    _clear_cooldown()
    mgr = _DaemonDownWithStatus(status_says_up=False)
    restarted = []

    async def restarter(server):
        restarted.append(server)
        return True

    ad = McpToolAdapter(mgr, "fennara:game", "get_scene_tree", "", {"type": "object"},
                        editor_restarter=restarter)
    await ad.run(ad.args_model())
    assert restarted == ["fennara:game"]
    assert mgr.status_calls == 1      # asked the daemon itself before killing anything
    assert mgr.calls == 2             # the original call, then the retry after the restart


async def test_a_false_daemon_down_never_costs_the_editor():
    """`binding_problem` matches a bare sentence anywhere in a failing result's body, and it was
    tuned when a false positive cost one wrong sentence to the model. A tool whose own output
    quotes that sentence — a script echoing Fennara's setup line, a README read back — must not be
    able to kill a live editor. So the daemon is asked directly, and its answer wins."""
    _clear_cooldown()
    mgr = _DaemonDownWithStatus(status_says_up=True)
    restarted = []

    async def restarter(server):
        restarted.append(server)
        return True

    ad = McpToolAdapter(mgr, "fennara:game", "run_scene_edit_script", "", {"type": "object"},
                        editor_restarter=restarter)
    res = await ad.run(ad.args_model())
    assert restarted == []                    # the editor survives
    assert mgr.status_calls == 1
    assert res["ok"] is False                 # still an honest failure to the model


async def test_one_editor_is_restarted_once_however_many_subagents_hit_it():
    """`editor_state` is built per REGISTRY, and `_registry_for` runs again for every sub-agent, so
    its "once per run" is not a bound on a destructive action. The cooldown is process-wide."""
    _clear_cooldown()
    mgr = _DaemonDownWithStatus(status_says_up=False)
    restarted = []

    async def restarter(server):
        restarted.append(server)
        return True

    for _ in range(4):                        # four sub-agents, four fresh tool objects
        ad = McpToolAdapter(mgr, "fennara:game", "get_scene_tree", "", {"type": "object"},
                            editor_restarter=restarter)
        await ad.run(ad.args_model())
    assert restarted == ["fennara:game"]


async def test_turning_the_setting_off_disarms_it_immediately():
    """The switch is read at CALL time, not when the tool registry was built. `_registry_for` runs
    once per run and once per sub-agent, so a decision frozen there outlives the switch — someone
    who sees a restart and unticks the box would keep watching it happen for the rest of an
    autopilot shift."""
    from glyph import server
    from glyph.plugins.godot import editor
    before = server.LLM_SETTINGS.get("godot_editor_autorestart")
    try:
        server.LLM_SETTINGS["godot_editor_autorestart"] = True
        restart = editor._editor_restarter("p1")
        assert restart is not None
        server.LLM_SETTINGS["godot_editor_autorestart"] = False    # unticked mid-run
        assert await restart("fennara:whatever") is False
    finally:
        server.LLM_SETTINGS["godot_editor_autorestart"] = before


async def test_an_unreadable_status_never_authorises_a_restart():
    """The probe is the gate in front of killing an editor, so anything it does not positively
    recognise as "the daemon is gone" must answer no: a changed status format, an empty body, a
    report that merely lists no connected project."""
    _clear_cooldown()

    class _Vague(_DaemonDownWithStatus):
        async def call_tool(self, server, tool, args):
            if tool == "fennara_status":
                self.status_calls += 1
                return {"ok": True, "content": "Fennara 0.4.2\nProjects: (none)\n"}
            return await super().call_tool(server, tool, args)

    mgr, restarted = _Vague(status_says_up=False), []

    async def restarter(server):
        restarted.append(server)
        return True

    ad = McpToolAdapter(mgr, "fennara:game", "get_scene_tree", "", {"type": "object"},
                        editor_restarter=restarter)
    await ad.run(ad.args_model())
    assert restarted == []


async def test_a_failed_restart_reports_rather_than_pretending():
    _clear_cooldown()
    mgr = _DaemonDownWithStatus(status_says_up=False)

    async def restarter(server):
        return False                      # e.g. the editor is not a service Glyph can stop

    ad = McpToolAdapter(mgr, "fennara:game", "get_scene_tree", "", {"type": "object"},
                        editor_restarter=restarter)
    res = await ad.run(ad.args_model())
    assert res["ok"] is False
    assert "restart the Godot editor" in res["error"]      # the honest sentence, unchanged
    assert mgr.calls == 1                                   # no retry against a dead daemon


async def test_concurrent_faults_restart_one_editor_once():
    """The cooldown is claimed synchronously, before the probe. Checked-then-acted across that
    await, three concurrent adapters produced three restarts — the second killing the editor the
    first had just started. Glyph runs every session in one process, so this is the normal case."""
    import asyncio
    _clear_cooldown()

    class _Slow(_DaemonDownWithStatus):
        async def call_tool(self, server, tool, args):
            await asyncio.sleep(0)            # a real probe is an MCP round trip
            return await super().call_tool(server, tool, args)

    mgr, restarted = _Slow(status_says_up=False), []

    async def restarter(server):
        restarted.append(server)
        return True

    async def one():
        ad = McpToolAdapter(mgr, "fennara:game", "get_scene_tree", "", {"type": "object"},
                            editor_restarter=restarter)
        await ad.run(ad.args_model())

    await asyncio.gather(one(), one(), one())
    assert restarted == ["fennara:game"]


async def test_a_failed_status_call_never_authorises_a_restart():
    """Captured from a real machine: with the daemon down, `fennara_status` answers ok=True. So a
    status call that FAILED says the MCP layer is unwell, not that the daemon is gone — and if the
    failing tool happened to BE fennara_status, classifying its error would make the safeguard a
    re-run of the very call it is checking."""
    _clear_cooldown()

    class _StatusBroken(_DaemonDownWithStatus):
        async def call_tool(self, server, tool, args):
            if tool == "fennara_status":
                self.status_calls += 1
                return {"ok": False, "error": "Open a Godot project with Fennara enabled."}
            return await super().call_tool(server, tool, args)

    mgr, restarted = _StatusBroken(status_says_up=False), []

    async def restarter(server):
        restarted.append(server)
        return True

    ad = McpToolAdapter(mgr, "fennara:game", "fennara_status", "", {"type": "object"},
                        editor_restarter=restarter)
    await ad.run(ad.args_model())
    assert restarted == []


async def test_a_false_alarm_does_not_spend_the_cooldown():
    """A probe that says the daemon is fine gives the claim back, so a real fault later in the same
    run is still allowed its one restart."""
    _clear_cooldown()
    mgr, restarted = _DaemonDownWithStatus(status_says_up=True), []

    async def restarter(server):
        restarted.append(server)
        return True

    ad = McpToolAdapter(mgr, "fennara:game", "get_scene_tree", "", {"type": "object"},
                        editor_restarter=restarter)
    await ad.run(ad.args_model())
    assert restarted == []

    mgr._up = False                                   # now the daemon really does go
    ad2 = McpToolAdapter(mgr, "fennara:game", "get_scene_tree", "", {"type": "object"},
                         editor_restarter=restarter)
    await ad2.run(ad2.args_model())
    assert restarted == ["fennara:game"]


async def test_the_restarter_is_armed_by_default():
    """Shipped ON by the owner's decision. A silent flip back to off would not fail anything else —
    the feature would simply stop existing while every other test stayed green."""
    from glyph import server
    assert server.LLM_SETTINGS["godot_editor_autorestart"] is True
    # An omitted field keeps it on — the shape `glyph settings set` and any partial PUT produce.
    body = server.SettingsBody(base_url="http://x", model="m", api_key="")
    assert body.godot_editor_autorestart is True
