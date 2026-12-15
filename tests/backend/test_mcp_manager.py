"""Tests for the MCP session manager (Tasks 1.4 + 1.5)."""
from __future__ import annotations

import asyncio
import json

from mcp.server.fastmcp import FastMCP

from glyph.mcp.config import McpServerConfig
from glyph.mcp.manager import McpManager


def _echo_server() -> FastMCP:
    srv = FastMCP("echo")

    @srv.tool()
    def shout(text: str) -> str:
        return text.upper()

    return srv


async def test_manager_lists_and_calls_in_memory():
    mgr = McpManager.in_memory({"echo": _echo_server()})
    await mgr.connect_all()
    try:
        assert any(
            s["name"] == "echo" and s["state"] == "connected" for s in mgr.status()
        )
        tools = mgr.list_tools("echo")
        assert any(t["name"] == "shout" for t in tools)
        res = await mgr.call_tool("echo", "shout", {"text": "hi"})
        assert res["ok"] and "HI" in str(res["content"])
    finally:
        await mgr.shutdown()


async def test_failed_stdio_does_not_block_inmemory():
    bad = McpServerConfig(
        name="bad",
        transport="stdio",
        command="this_binary_does_not_exist_xyz",
    )
    mgr = McpManager.in_memory({"echo": _echo_server()}, extra_configs=[bad])
    await mgr.connect_all()
    try:
        states = {s["name"]: s for s in mgr.status()}
        assert states["bad"]["state"] == "error"
        assert states["bad"]["error"]
        assert states["echo"]["state"] == "connected"
    finally:
        await mgr.shutdown()


async def test_call_tool_times_out():
    srv = FastMCP("slow")

    @srv.tool()
    async def nap(seconds: float) -> str:
        await asyncio.sleep(seconds)
        return "done"

    mgr = McpManager.in_memory({"slow": srv}, call_timeout=0.2)
    await mgr.connect_all()
    try:
        res = await mgr.call_tool("slow", "nap", {"seconds": 5})
        assert res == {"ok": False, "error": "timeout"}
    finally:
        await mgr.shutdown()


async def test_call_unknown_tool():
    mgr = McpManager.in_memory({"echo": _echo_server()})
    await mgr.connect_all()
    try:
        res = await mgr.call_tool("echo", "nope", {})
        assert res["ok"] is False
        assert res["error"]
    finally:
        await mgr.shutdown()


async def test_disabled_config_is_not_connected():
    disabled = McpServerConfig(
        name="off",
        transport="stdio",
        command="whatever",
        enabled=False,
    )
    mgr = McpManager.in_memory({"echo": _echo_server()}, extra_configs=[disabled])
    await mgr.connect_all()
    try:
        states = {s["name"]: s for s in mgr.status()}
        assert states["off"]["state"] == "disabled"
        assert states["echo"]["state"] == "connected"
    finally:
        await mgr.shutdown()


async def test_reconnect_one_server():
    mgr = McpManager.in_memory({"echo": _echo_server()})
    await mgr.connect_all()
    try:
        await mgr.reconnect("echo")
        states = {s["name"]: s for s in mgr.status()}
        assert states["echo"]["state"] == "connected"
        res = await mgr.call_tool("echo", "shout", {"text": "yo"})
        assert res["ok"] and "YO" in str(res["content"])
    finally:
        await mgr.shutdown()


class _FakeSecrets:
    def __init__(self, vals):
        self._v = vals

    async def get(self, ref):
        return self._v.get(ref)


async def test_auth_headers_bearer_and_none():
    cfg_bearer = McpServerConfig(name="r", transport="http", url="https://x/mcp",
                                 auth={"type": "bearer", "token_ref": "tok:r"})
    cfg_none = McpServerConfig(name="n", transport="http", url="https://x/mcp")
    mgr = McpManager([cfg_bearer, cfg_none], secrets=_FakeSecrets({"tok:r": "SEKRET"}))
    assert await mgr._auth_headers(cfg_bearer) == {"Authorization": "Bearer SEKRET"}
    assert await mgr._auth_headers(cfg_none) == {}


async def test_auth_headers_bearer_missing_token():
    cfg = McpServerConfig(name="r", transport="http", url="https://x/mcp",
                          auth={"type": "bearer", "token_ref": "tok:missing"})
    mgr = McpManager([cfg], secrets=_FakeSecrets({}))
    assert await mgr._auth_headers(cfg) == {}


async def test_http_bad_url_ends_in_error_others_fine():
    bad = McpServerConfig(
        name="remote",
        transport="http",
        url="http://127.0.0.1:1/does-not-exist",
    )
    mgr = McpManager.in_memory({"echo": _echo_server()}, extra_configs=[bad])
    await mgr.connect_all()
    try:
        states = {s["name"]: s for s in mgr.status()}
        assert states["remote"]["state"] == "error"
        assert states["remote"]["error"]
        assert states["echo"]["state"] == "connected"
    finally:
        await mgr.shutdown()


async def test_shutdown_from_a_different_task_is_clean():
    mgr = McpManager.in_memory({"echo": _echo_server()})
    await mgr.connect_all()                                   # this task
    assert await asyncio.create_task(
        mgr.call_tool("echo", "shout", {"text": "x"})
    )  # cross-task call
    # tear down from a DIFFERENT task — must not raise and must mark not-connected
    await asyncio.create_task(mgr.shutdown())
    assert all(s["state"] != "connected" for s in mgr.status())


async def test_reconnect_from_a_different_task():
    mgr = McpManager.in_memory({"echo": _echo_server()})
    await mgr.connect_all()
    await asyncio.create_task(mgr.reconnect("echo"))          # cross-task reconnect
    try:
        res = await mgr.call_tool("echo", "shout", {"text": "y"})
        assert res["ok"] and "Y" in res["content"]
    finally:
        await mgr.shutdown()


async def test_search_tools_ranks_by_relevance():
    srv = FastMCP("mail")

    @srv.tool()
    def send_email(to: str) -> str:
        return "sent"

    @srv.tool()
    def list_files() -> str:
        return "[]"

    mgr = McpManager.in_memory({"mail": srv})
    await mgr.connect_all()
    try:
        hits = mgr.search_tools("email")
        assert hits and hits[0]["name"] == "send_email"
    finally:
        await mgr.shutdown()


def _registry_server() -> FastMCP:
    srv = FastMCP("reg")
    TOOLSETS = {
        "editor.PrimitiveTools": [
            {"name": "editor.PrimitiveTools.add_cube", "description": "Add a cube",
             "input_schema": {"type": "object", "properties": {"size": {"type": "number"}}}},
        ],
        "editor.BlueprintTools": [
            {"name": "editor.BlueprintTools.create", "description": "Create a blueprint",
             "input_schema": {"type": "object"}},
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


async def test_manager_indexes_and_calls_nested_gateway_tool():
    mgr = McpManager.in_memory({"reg": _registry_server()})
    await mgr.connect_all()
    try:
        names = {t["name"] for t in mgr.list_tools("reg")}
        assert "editor.PrimitiveTools.add_cube" in names
        assert "list_toolsets" not in names          # meta-tools hidden
        res = await mgr.call_tool("reg", "editor.PrimitiveTools.add_cube", {"size": 2})
        assert res["ok"]
        routed = json.loads(res["content"])
        assert routed["routed_toolset"] == "editor.PrimitiveTools"
        assert routed["routed_tool"] == "add_cube"    # un-prefixed
        assert routed["arguments"] == {"size": 2}
    finally:
        await mgr.shutdown()


async def test_search_finds_nested_tool_and_hides_invoke():
    mgr = McpManager.in_memory({"reg": _registry_server()})
    await mgr.connect_all()
    try:
        hits = mgr.search_tools("cube")
        assert hits and hits[0]["name"] == "editor.PrimitiveTools.add_cube"
        assert hits[0]["group"] == "editor.PrimitiveTools"
        assert "invoke" not in hits[0]                # internal routing never leaks to the model
    finally:
        await mgr.shutdown()


async def test_flat_server_still_works_end_to_end():
    mgr = McpManager.in_memory({"echo": _echo_server()})
    await mgr.connect_all()
    try:
        res = await mgr.call_tool("echo", "shout", {"text": "hi"})
        assert res["ok"] and "HI" in res["content"]
    finally:
        await mgr.shutdown()


async def test_a_servers_own_call_timeout_beats_the_global_one():
    srv = FastMCP("slow")

    @srv.tool()
    async def nap(seconds: float) -> str:
        await asyncio.sleep(seconds)
        return "done"

    cfg = McpServerConfig(name="slow", transport="stdio", trusted=True, call_timeout=0.2)
    mgr = McpManager([cfg], _servers={"slow": srv}, call_timeout=30)
    await mgr.connect_all()
    try:
        assert await mgr.call_tool("slow", "nap", {"seconds": 5}) == {"ok": False, "error": "timeout"}
    finally:
        await mgr.shutdown()


async def test_add_new_servers_connects_unknown_and_leaves_known_untouched():
    """The live-manager counterpart to `connect_all`: a project that becomes Godot-shaped mid-run
    needs its new Fennara server added to an ALREADY-RUNNING manager, without disturbing any
    connection already in use. `extra` is registered in `_servers` at construction (so it can be
    connected in-memory later) but has NO config yet — mirroring a project whose `project.godot`
    did not exist when the manager was built."""
    echo = _echo_server()
    extra = FastMCP("extra")

    @extra.tool()
    def ping() -> str:
        return "pong"

    mgr = McpManager(
        [McpServerConfig(name="echo", transport="stdio", trusted=True)],
        _servers={"echo": echo, "extra": extra},
    )
    await mgr.connect_all()
    try:
        existing_conn = mgr._conns["echo"]
        assert existing_conn.state == "connected"

        added = await mgr.add_new_servers([
            McpServerConfig(name="echo", transport="stdio", trusted=True),   # already known — ignored
            McpServerConfig(name="extra", transport="stdio", trusted=True),  # unknown — added + connected
        ])

        assert added == ["extra"]
        # the existing connection object is the SAME one — never rebuilt or reconnected
        assert mgr._conns["echo"] is existing_conn
        states = {s["name"]: s for s in mgr.status()}
        assert states["echo"]["state"] == "connected"
        assert states["extra"]["state"] == "connected"
        res = await mgr.call_tool("extra", "ping", {})
        assert res["ok"] and res["content"] == "pong"
        # the original server is still perfectly usable — adding "extra" touched nothing about it
        res = await mgr.call_tool("echo", "shout", {"text": "still here"})
        assert res["ok"] and "STILL HERE" in res["content"]
    finally:
        await mgr.shutdown()


async def test_add_new_servers_returns_empty_when_all_already_known():
    mgr = McpManager.in_memory({"echo": _echo_server()})
    await mgr.connect_all()
    try:
        added = await mgr.add_new_servers([
            McpServerConfig(name="echo", transport="stdio", trusted=True),
        ])
        assert added == []
    finally:
        await mgr.shutdown()


async def test_close_named_closes_only_the_named_connection():
    # The narrow counterpart to `add_new_servers`: `provisioning._ensure_provisioned` uses it to tear
    # down exactly what IT just added on a manager it discovers is no longer the live one,
    # without disturbing any other connection that manager might still be holding.
    mgr = McpManager.in_memory({"echo": _echo_server(), "extra": _echo_server()})
    await mgr.connect_all()
    try:
        assert mgr._conns["echo"].state == "connected"
        assert mgr._conns["extra"].state == "connected"

        await mgr.close_named(["echo"])

        assert mgr._conns["echo"].state != "connected"
        assert mgr._conns["echo"]._task is None
        # left completely alone
        assert mgr._conns["extra"].state == "connected"
        res = await mgr.call_tool("extra", "shout", {"text": "still up"})
        assert res["ok"] and "STILL UP" in res["content"]
    finally:
        await mgr.shutdown()


async def test_close_named_ignores_unknown_names():
    mgr = McpManager.in_memory({"echo": _echo_server()})
    await mgr.connect_all()
    try:
        await mgr.close_named(["does-not-exist"])  # must not raise
        assert mgr._conns["echo"].state == "connected"
    finally:
        await mgr.shutdown()


async def test_two_github_projects_no_longer_share_one_server_name():
    """Every GitHub-repo project's id is `github__<slug>`, and the name used the id's first eight
    characters — so EVERY GitHub project collapsed to `fennara:github__`. Measured before the fix:
    server_name('github__me__alpha') == server_name('github__me__beta'). The consequence was silent:
    whichever repo was provisioned first owned the name, `add_new_servers` skipped the second as
    already present, and `in_scope` then hid the first one's connection from the second's runs — so
    the second Godot repo had no Fennara at all."""
    from glyph.plugins.godot.provision import server_name
    assert server_name("github__me__alpha") != server_name("github__me__beta")
    assert server_name("github__me__alpha", "web") != server_name("github__me__beta", "web")


async def test_the_name_is_stable_and_still_fits_the_tool_name_budget():
    """A pinned tool is `<server>__<tool>` against a 64-character limit, which is why the tag is
    eight characters. The digest must not change that, and must not change between calls."""
    from glyph.plugins.godot.provision import server_name, project_tag
    assert project_tag("p1") == project_tag("p1")
    assert len(project_tag("0ab08bd751ec40629788756d08b864f4")) == 8
    longest = server_name("0ab08bd751ec40629788756d08b864f4", "acme.example")
    assert len(f"{longest}__run_asset_import_script".replace(":", "_").replace(".", "_")) <= 64


async def test_remove_named_forgets_the_connection_not_just_closes_it():
    """`close_named` leaves the entry behind marked `error` — right for its own caller, wrong for a
    server that should cease to exist. A closed-but-remembered entry is byte-identical to a FAILED
    one in `status()`, and `add_new_servers` would skip the name if the project ever came back."""
    mgr = McpManager.in_memory({"echo": _echo_server(), "extra": _echo_server()})
    await mgr.connect_all()
    try:
        removed, busy = await mgr.remove_named(["echo"])
        assert removed == ["echo"] and busy == []
        assert "echo" not in mgr._conns                       # forgotten, not just closed
        assert "echo" not in {s["name"] for s in mgr.status()}
        assert mgr._conns["extra"].state == "connected"       # untouched
    finally:
        await mgr.shutdown()


async def test_remove_named_refuses_a_connection_with_a_call_in_flight():
    """Closing under an in-flight call does not FAIL that call — it hangs it for the whole
    call_timeout (300s for a provisioned Fennara server) and answers the single word "timeout",
    which `fennara.binding_problem` cannot classify and nothing downstream can explain. A leaked
    subprocess is the cheaper mistake, so a busy connection is reported, never closed."""
    mgr = McpManager.in_memory({"echo": _echo_server()})
    await mgr.connect_all()
    try:
        mgr._conns["echo"].inflight = 1                       # stand in for a call mid-await
        removed, busy = await mgr.remove_named(["echo"])
        assert removed == [] and busy == ["echo"]
        assert mgr._conns["echo"].state == "connected"        # still usable by the call using it
    finally:
        mgr._conns["echo"].inflight = 0
        await mgr.shutdown()


async def test_a_completed_call_leaves_the_connection_removable():
    """The counter must come back down on every path, or one call would pin a connection forever."""
    mgr = McpManager.in_memory({"echo": _echo_server()})
    await mgr.connect_all()
    try:
        await mgr.call_tool("echo", "shout", {"text": "hi"})
        assert mgr._conns["echo"].inflight == 0
        await mgr.call_tool("echo", "no_such_tool", {})       # failure path too
        assert mgr._conns["echo"].inflight == 0
        removed, busy = await mgr.remove_named(["echo"])
        assert removed == ["echo"] and busy == []
    finally:
        await mgr.shutdown()


async def test_shutdown_survives_a_removal_landing_mid_teardown():
    """`remove_named` is the first thing that deletes from `_conns`, and it is reachable from an
    HTTP handler. Iterating the dict directly raised `RuntimeError: dictionary changed size during
    iteration` — and both callers of shutdown swallow exceptions, so the symptom would not be a
    traceback but every remaining connection left un-torn-down at exit."""
    mgr = McpManager.in_memory({f"s{i}": _echo_server() for i in range(4)})
    await mgr.connect_all()
    original = mgr._close

    async def close_and_remove(conn):
        await original(conn)
        mgr._conns.pop("s3", None)          # a delete landing between two teardowns
    mgr._close = close_and_remove
    await mgr.shutdown()                    # must not raise
    mgr._close = original
    assert all(c.state != "connected" for c in mgr._conns.values())


# ---- the record Fennara does not keep ----------------------------------------------------------

def test_the_fault_journal_records_what_glyph_saw(tmp_path, monkeypatch):
    from glyph import config
    from glyph.plugins.godot import fennara_journal as fj
    monkeypatch.setattr(config, "GLYPH_HOME", str(tmp_path))
    fj.record("daemon_down", server="fennara:abc", tool="get_scene_tree",
              action="restarting the editor", project_id="p1")
    entries = fj.read()
    assert len(entries) == 1
    e = entries[0]
    assert e["problem"] == "daemon_down" and e["tool"] == "get_scene_tree"
    assert e["action"] == "restarting the editor" and e["project_id"] == "p1"
    assert e["at"].endswith("+00:00")            # UTC, so two machines' records collate


def test_the_journal_never_breaks_the_call_it_describes(tmp_path, monkeypatch):
    """A diagnostic that can break the tool call it is describing is worse than no diagnostic."""
    from glyph import config
    from glyph.plugins.godot import fennara_journal as fj
    monkeypatch.setattr(config, "GLYPH_HOME", "/proc/nonexistent/cannot-write")
    fj.record("daemon_down", server="s", tool="t", action="reported")   # must not raise
    assert fj.read() == []


def test_the_journal_keeps_the_newest_half_when_it_grows(tmp_path, monkeypatch):
    """A stuck run hits a dead daemon on every call, so this must not be able to fill a disk — and
    the half that survives has to be the one covering the incident being diagnosed."""
    from glyph import config
    from glyph.plugins.godot import fennara_journal as fj
    monkeypatch.setattr(config, "GLYPH_HOME", str(tmp_path))
    monkeypatch.setattr(fj, "MAX_BYTES", 2000)
    for i in range(200):
        fj.record("daemon_down", server="s", tool=f"tool-{i}", action="reported")
    entries = fj.read(limit=1000)
    assert 0 < len(entries) < 200
    assert entries[-1]["tool"] == "tool-199"      # the newest record survived


async def test_the_counter_actually_rises_while_a_call_is_awaiting():
    """Deleting the whole `inflight` bookkeeping from `call_tool` left every other test in this file
    green: one sets the field by hand and the other asserts it is 0 AFTER a call, which is also true
    if nothing ever counted. This one observes it DURING an awaiting call, which is the only moment
    the busy check exists for."""
    import asyncio
    from mcp.server.fastmcp import FastMCP
    srv = FastMCP("slow")
    gate = asyncio.Event()

    @srv.tool()
    async def wait() -> str:
        "Block until released"
        await gate.wait()
        return "done"

    mgr = McpManager.in_memory({"slow": srv})
    await mgr.connect_all()
    try:
        call = asyncio.create_task(mgr.call_tool("slow", "wait", {}))
        for _ in range(200):                       # let the call reach its await
            await asyncio.sleep(0)
            if mgr._conns["slow"].inflight:
                break
        assert mgr._conns["slow"].inflight == 1

        removed, busy = await mgr.remove_named(["slow"])
        assert removed == [] and busy == ["slow"]  # refused while the call is in flight

        gate.set()
        await call
        assert mgr._conns["slow"].inflight == 0
    finally:
        gate.set()
        await mgr.shutdown()


async def test_a_call_arriving_during_the_teardown_is_refused_not_hung():
    """`close_named` marks the connection only AFTER `_close` returns, so a call arriving during the
    teardown used to see `connected` with a live session and hang for the whole call_timeout. The
    door is now shut synchronously, before the await."""
    mgr = McpManager.in_memory({"echo": _echo_server()})
    await mgr.connect_all()
    original = mgr._close
    seen = {}

    async def close_and_probe(conn):
        seen["res"] = await mgr.call_tool("echo", "shout", {"text": "x"})   # mid-teardown
        await original(conn)

    mgr._close = close_and_probe
    await mgr.remove_named(["echo"])
    mgr._close = original
    assert seen["res"]["ok"] is False and "not connected" in seen["res"]["error"]


def test_the_journal_keeps_what_fennara_actually_said(tmp_path, monkeypatch):
    """The wording is the whole reason the journal exists — nothing else on the machine records the
    daemon's death, so "a daemon_down happened" without the sentence is a tally, not evidence."""
    from glyph import config
    from glyph.plugins.godot import fennara_journal as fj
    monkeypatch.setattr(config, "GLYPH_HOME", str(tmp_path))
    fj.record("daemon_down", server="s", tool="get_scene_tree", action="restarting the editor",
              detail="Open a Godot project with Fennara enabled. (Connection refused (os error 61))")
    assert "Connection refused" in fj.read()[0]["detail"]


def _scene_server(state: dict) -> FastMCP:
    srv = FastMCP("scene")

    @srv.tool()
    async def edit(name: str) -> str:
        state["now"] += 1
        state["peak"] = max(state["peak"], state["now"])
        await asyncio.sleep(0.05)
        state["now"] -= 1
        return name

    return srv


async def test_a_server_no_project_owns_takes_one_call_at_a_time():
    """Parallel C4 (final review M2): a server not bound to a project — Blender, driving ONE live
    scene — is shared by every project's run, and runs of two projects now go at once. Their calls
    interleaved edits in the same scene; they take turns now."""
    state = {"now": 0, "peak": 0}
    mgr = McpManager.in_memory({"scene": _scene_server(state)})
    await mgr.connect_all()
    try:
        res = await asyncio.gather(*(mgr.call_tool("scene", "edit", {"name": f"n{i}"}) for i in range(3)))
        assert all(r["ok"] for r in res)
        assert state["peak"] == 1
    finally:
        await mgr.shutdown()


async def test_a_server_bound_to_a_project_is_not_serialised_by_glyph():
    """One project runs one run at a time already; a project's own server (Fennara) keeps
    whatever concurrency its own run gives it."""
    state = {"now": 0, "peak": 0}
    mgr = McpManager.in_memory({"scene": _scene_server(state)})
    await mgr.connect_all()
    try:
        mgr._conns["scene"].config.project_id = "p1"
        await asyncio.gather(*(mgr.call_tool("scene", "edit", {"name": f"n{i}"}) for i in range(3)))
        assert state["peak"] == 3
    finally:
        await mgr.shutdown()
