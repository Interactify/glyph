"""Expose MCP tools to the agent as native ``Tool``s.

Two flavours:

* :class:`McpToolAdapter` — a *pinned* MCP tool surfaced as a first-class
  native tool. Its JSON schema is the server-provided MCP ``input_schema``
  verbatim, so the LLM sees exactly what the server expects.
* :class:`McpSearchTool` / :class:`McpCallTool` — the gateway, letting the
  model discover and invoke any MCP tool by ``server`` + ``tool`` name without
  pinning each one as a native tool.

Trust gating is wired via an optional ``approver`` coroutine (the real policy
lands in Phase 3). With no approver, calls are always allowed.
"""
from __future__ import annotations

import time

from typing import Any, Awaitable, Callable, Optional

import re

from pydantic import BaseModel, ConfigDict, Field

from ..tools.base import Tool

Approver = Callable[[str, str, dict], Awaitable[Any]]


def _safe_tool_name(s: str) -> str:
    """LLM tool names must match ^[a-zA-Z0-9_-]+$. Sanitize a server/tool name (e.g. a server called
    'Unreal Engine' would otherwise produce the invalid tool name 'Unreal Engine__foo')."""
    return re.sub(r"[^a-zA-Z0-9_-]", "_", s or "") or "mcp"


#: What the gateway answers for Cua Driver — however the person configured it (computer use, D1).
DRIVER_REFUSAL = "Cua Driver is reached only through the computer tool, which asks the person first"


def _is_driver(manager, server: str) -> bool:
    """Is this server Cua Driver? Read from the server's own config. The generic gateway never
    reaches it: operating an app on the person's Mac goes through the `computer` tool, which asks
    them first and checks every target — never a raw driver tool the model names."""
    from glyph.plugins.computer.driver import is_driver_config
    config = getattr(manager, "config", None)
    cfg = config(server) if callable(config) else None
    return cfg is not None and is_driver_config(cfg)


class _PassthroughArgs(BaseModel):
    """Accepts whatever the LLM sends; the real schema is the MCP input schema."""

    model_config = ConfigDict(extra="allow")


EditorStarter = Callable[[str], Awaitable[bool]]


def _translate_binding_fault(result: dict) -> tuple[dict, str]:
    """Classify a `manager.call_tool` result and translate a known binding fault into words a
    model can act on. Returns `(possibly-translated result, problem)`; `problem` is `""` for
    `ok=True` or a failure `binding_problem` doesn't recognise — in both cases `result` comes
    back untouched.

    Applied to BOTH the first call's result and any retry's result (see
    `_call_with_editor_recovery` below): a retry that itself lands on `ambiguous` or
    `daemon_down` must be translated too, not returned raw just because it happened on attempt 2.
    """
    from glyph.plugins.godot.fennara import binding_problem

    if result.get("ok"):
        return result, ""
    text = f"{result.get('error') or ''}\n{result.get('content') or ''}"
    problem = binding_problem(text)
    if problem == "ambiguous":
        return {**result, "ok": False,
                "error": "two Godot editors are open on this project — close one"}, problem
    if problem == "daemon_down":
        return {**result, "ok": False,
                # Cause-neutral on purpose: Fennara answers the same for "no editor is open" and
                # "an open editor lost its daemon", so naming the reload prompt blamed an editor
                # that often was never opened.
                "error": "Fennara cannot reach a Godot editor for this project — either none is "
                         "open, or an open editor lost its Fennara connection (its daemon is not running, "
                         "e.g. after the editor's \"reload?\" prompt). If none is open, call the "
                         "`godot` tool with action `open_editor`; if one is open, ask the person to "
                         "restart the Godot editor. Never launch Godot through the shell."}, problem
    return result, problem


#: Process-wide, so N sub-agents cannot each restart the same editor. `editor_state` is built per
#: REGISTRY, not per run — `_registry_for` is called again for every sub-agent — so its "once" is
#: not a bound on a destructive action. Keyed by server name, holding the monotonic time of the last
#: restart; a second restart of the same editor waits out `RESTART_COOLDOWN`.
_last_restart: dict[str, float] = {}
#: Longer than one whole restart cycle on purpose. A Godot editor's readiness budget is 180s
#: (`devenv/plan.py`, because a first open imports the entire project), so a shorter cooldown has
#: already expired by the time one restart finishes — and a daemon a restart cannot fix (the addon
#: disabled, "Set Up Fennara" never pressed) then becomes an editor-kill loop firing every ~180s
#: for the life of the run, taking whatever the user reopened by hand with it each time.
RESTART_COOLDOWN = 300.0


def _reserve_restart(server: str) -> bool:
    """Claim the right to restart `server`, or refuse. Claiming is SYNCHRONOUS — no await between
    reading the last restart and writing this one — because the probe that follows is a real MCP
    round trip, and a check-then-act across it let every concurrent caller through: measured, three
    concurrent adapters produced three restarts of one editor, the second killing what the first had
    just started. Glyph runs every session in one process, so "concurrent" is the normal case."""
    last = _last_restart.get(server)
    if last is not None and (time.monotonic() - last) < RESTART_COOLDOWN:
        return False
    _last_restart[server] = time.monotonic()
    return True


def _restart_key(manager, server: str) -> str:
    """What the restart cooldown is claimed for: the Godot FOLDER the server is bound to, else its
    name. Two server names can reach one folder (two projects on a parent and a child folder), and
    a cooldown keyed by name let both restart — and the second killed what the first had started."""
    try:
        for row in manager.status():
            if row.get("name") == server and row.get("cwd"):
                import os
                return os.path.realpath(str(row["cwd"]))
    except Exception:
        pass
    return server


def _release_restart(server: str) -> None:
    """Give the claim back when the probe said the daemon is fine after all — a false alarm must
    not spend the cooldown that a real fault later in the run would need."""
    _last_restart.pop(server, None)


async def _daemon_really_down(manager, server: str) -> bool:
    """Ask the daemon about itself, instead of believing another tool's error text.

    `fennara_status` is answered by the MCP process, which is alive whether or not the daemon is —
    that is the whole three-layer point. So a status call that SUCCEEDS and names a connected
    project proves the daemon is up and the classification was a false positive. A status call that
    fails, or reports nothing connected, is the daemon's own account of being gone.

    Fails CLOSED: any exception answers "not down", so an unanswerable probe never authorises a
    restart."""
    from glyph.plugins.godot.fennara import daemon_reported_down
    try:
        res = await manager.call_tool(server, "fennara_status", {})
    except Exception:
        return False
    if not res.get("ok"):
        # A status call that FAILED says nothing about the daemon. Captured from a real machine with
        # the daemon down, `fennara_status` answers ok=True — the MCP process is alive whether or not
        # the daemon is, which is the whole three-layer point. So a failed status call means the MCP
        # layer itself is unwell, and classifying it with `binding_problem` would be a tautology
        # whenever the failing tool WAS `fennara_status` (reachable through `mcp_call`): the same
        # error would then authorise the kill it was supposed to be checked against.
        return False
    # Real capture (2026-09-06, daemon down): "Status: success / Daemon: not connected / Godot
    # plugin: not connected / Message: Open a Godot project with Fennara enabled...". Note the body
    # contains the sentence `binding_problem` matches on even though the CALL succeeded — which is
    # exactly why only an explicit statement about the DAEMON is allowed to authorise a restart.
    return daemon_reported_down(f"{res.get('error') or ''}\n{res.get('content') or ''}")


def _journal(problem: str, server: str, tool: str, action: str, project_id,
             result: dict | None = None) -> None:
    """`detail` carries what Fennara actually SAID. Without it the journal records that a daemon
    went away and not a word about how it announced it — and the wording is the whole reason this
    exists, since nothing else on the machine records the daemon's death at all."""
    from glyph.plugins.godot.fennara_journal import record
    said = ""
    if isinstance(result, dict):
        said = f"{result.get('error') or ''} {result.get('content') or ''}".strip()
    record(problem, server=server, tool=tool, action=action, project_id=project_id, detail=said)


async def _call_with_editor_recovery(manager, server: str, tool: str, args: dict,
                                     starter, state: dict, restarter=None,
                                     project_id: str | None = None) -> dict:
    """Call an MCP tool; if it failed only because no Godot editor is connected, start the
    project's editor ONCE and try again.

    `state` is a dict SHARED across every tool built for one run (`build_mcp_tools` builds one
    and passes it by reference into the gateway `McpCallTool` and every pinned `McpToolAdapter`),
    keyed by server name — so "once" means once per server for the whole run, not once per tool
    instance: an agent that calls two different pinned tools on the same down editor must not
    start it twice, and a project with two Godot servers must still be able to start each once.
    An ambiguous binding is never retried: two editors on one project is a decision only a
    person can make, and starting a third cannot help.

    I6: an ambiguous binding is also translated into words HERE, unconditionally (whether or not
    a `starter` is even configured for this run) — `ready.py`'s dev-env readiness check has the
    honest sentence for this, but a tool call never reaches that code path, so without this the
    raw `ambiguous_project_binding` token from Fennara passed straight through to the model.

    A dead daemon (`daemon_down`) gets the same "report and stop" treatment as `ambiguous`, and
    deliberately NOT the `not_connected` treatment, even though `state`/`starter` are right here
    and could self-heal it: `not_connected` starts an editor that is not running, which is safe.
    `daemon_down` means the editor IS running — a hot-reload just dropped its daemon connection
    underneath it — so restarting it automatically could destroy unsaved scene edits the user has
    open in front of them right now. That makes it a decision only a person should make, same as
    two editors on one project — and, like `ambiguous`, the explanation is worded on EVERY call
    that hits it, not deduped: a tool result is the model's only channel, not a notice for a
    human reading a transcript, and by the second or third identical failure the model is already
    casting about for why — a bare, unexplained `Connection refused` at that point is exactly
    what makes it thrash.

    The retry after a successful `starter` call is translated through the SAME classification
    (`_translate_binding_fault`) as the first call, not returned raw: the editor and the daemon
    behind it do not start instantly, so a retry that lands while the daemon is still coming up
    can itself read as `daemon_down` (or, in principle, `ambiguous`). Without re-translating that
    retry, its raw socket error would reach the model exactly the way this whole fix exists to
    prevent — the blind spot would just move from "no retry" to "an untranslated retry".
    """
    result = await manager.call_tool(server, tool, args)
    translated, problem = _translate_binding_fault(result)
    if not problem:
        return translated

    if problem == "not_connected":
        if starter is None or state.get(server):
            _journal(problem, server, tool, "reported", project_id, result)
            return translated
        state[server] = True
        _journal(problem, server, tool, "started the editor", project_id, result)
        if not await starter(server):
            return translated
        retry_result = await manager.call_tool(server, tool, args)
        retried, _ = _translate_binding_fault(retry_result)
        return retried

    if problem == "daemon_down" and restarter is not None:
        restart_key = _restart_key(manager, server)
        if not _reserve_restart(restart_key):
            _journal(problem, server, tool, "reported (restart on cooldown)", project_id, result)
            return translated
        # Never act destructively on ANOTHER call's error text. `binding_problem` matches a bare
        # sentence anywhere in a failing result's body, and it was tuned when a false positive cost
        # one wrong sentence to the model; killing an editor is not that. Ask the daemon itself.
        if not await _daemon_really_down(manager, server):
            _release_restart(restart_key)
            _journal(problem, server, tool, "reported (status says the daemon is up)", project_id, result)
            return translated
        _journal(problem, server, tool, "restarting the editor", project_id, result)
        if not await restarter(server):
            _journal(problem, server, tool, "restart failed", project_id, result)
            return translated
        retry_result = await manager.call_tool(server, tool, args)
        retried, _ = _translate_binding_fault(retry_result)
        return retried

    _journal(problem, server, tool, "reported", project_id, result)
    return translated


def model_tool_name(server: str, tool: str) -> str:
    """`<server>__<tool>` as the model sees it — never over the 64-character function-name limit a
    provider enforces for the whole tool list. Over it, the server half keeps its start and ends in
    a digest of the full server name, so the name stays unique and stable; the tool half is kept."""
    import hashlib
    safe_server, safe_tool = _safe_tool_name(server), _safe_tool_name(tool)
    name = f"{safe_server}__{safe_tool}"
    if len(name) <= 64:
        return name
    sd = hashlib.sha1(server.encode("utf-8")).hexdigest()[:6]
    short_server = f"{safe_server[:16]}-{sd}" if len(safe_server) > 23 else safe_server
    if len(short_server) + 2 + len(safe_tool) <= 64:
        return f"{short_server}__{safe_tool}"
    # A tool name too long to keep whole keeps its start and a digest of itself, so two long tools
    # of one server never collapse into one name (the registry would silently keep one of them).
    td = hashlib.sha1(tool.encode("utf-8")).hexdigest()[:6]
    room = 64 - 2 - len(short_server) - 7
    return f"{short_server}__{safe_tool[:room]}-{td}"


class McpToolAdapter(Tool):
    """A single pinned MCP tool presented as a native :class:`Tool`."""

    args_model = _PassthroughArgs

    def __init__(
        self,
        manager,
        server: str,
        tool_name: str,
        description: str,
        input_schema: dict,
        approver: Optional[Approver] = None,
        editor_starter: Optional[EditorStarter] = None,
        editor_state: Optional[dict] = None,
        editor_restarter: Optional[EditorStarter] = None,
        project_id: str | None = None,
    ):
        self._manager = manager
        self._project_id = project_id      # only for the fault journal; scoping is the gateway's job
        self._server = server
        self._tool_name = tool_name
        self._input_schema = input_schema
        self._approver = approver
        self._editor_starter = editor_starter
        # Shared across a whole run when the caller passes one in (see `build_mcp_tools`); a
        # directly-constructed tool with no `editor_state` still behaves sanely with its own.
        self._editor_state: dict = editor_state if editor_state is not None else {}
        # None unless the user has turned the setting on — see glyph.plugins.godot.editor._editor_restarter.
        self._editor_restarter = editor_restarter
        # `_server`/`_tool_name` keep the ORIGINAL names for the actual call; only the LLM-facing tool
        # name is sanitized (so a server like "Unreal Engine" produces a valid tool name).
        self.name = model_tool_name(server, tool_name)
        self.description = description or tool_name

    def json_schema(self) -> dict:
        # Third-party MCP servers emit arbitrary JSON schema; sanitise it like our own
        # tools so weak local models / grammar compilers get a lean, self-contained shape.
        from glyph.tools.schema_sanitize import sanitize_schema

        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": sanitize_schema(self._input_schema or {"type": "object", "properties": {}}),
            },
        }

    async def run(self, args: BaseModel) -> dict:
        data = args.model_dump()
        if _is_driver(self._manager, self._server):
            return {"ok": False, "error": DRIVER_REFUSAL}
        if self._approver is not None:
            allowed = await self._approver(self._server, self._tool_name, data)
            if not allowed:
                return {"ok": False, "error": "denied"}
        # Pass the manager result straight through: it already carries
        # ``screenshot_b64`` when the tool returned an image.
        return await _call_with_editor_recovery(
            self._manager, self._server, self._tool_name, data,
            self._editor_starter, self._editor_state,
            restarter=self._editor_restarter, project_id=self._project_id)


class _SearchArgs(BaseModel):
    query: str = ""


class McpSearchTool(Tool):
    """Gateway: discover MCP tools across all connected servers."""

    name = "mcp_search"
    description = (
        "Search the tools of connected external MCP servers (integrations such as a game engine, "
        "GitHub, a database) by keyword; an empty query lists ALL of them. Returns each tool's server, "
        "name, description and input schema. IMPORTANT: whenever the user asks you to work with an "
        "external app/service (e.g. 'talk to Unreal Engine', 'open a GitHub PR'), call mcp_search FIRST "
        "to find the tool, then run it with mcp_call — you very likely DO have access via MCP even though "
        "it is not one of your built-in tools. Never tell the user you lack MCP/integration access "
        "without checking mcp_search first."
    )
    args_model = _SearchArgs

    def __init__(self, manager, project_id: str | None = None):
        self._manager = manager
        self._project_id = project_id

    async def run(self, args: BaseModel) -> dict:
        found = self._manager.search_tools(args.query)
        return {"ok": True, "tools": [t for t in found
                                      if self._manager.in_scope(t["server"], self._project_id)
                                      and not _is_driver(self._manager, t["server"])]}


class _CallArgs(BaseModel):
    server: str
    tool: str
    args: dict = Field(default_factory=dict)


class McpCallTool(Tool):
    """Gateway: invoke an MCP tool by server + tool name."""

    name = "mcp_call"
    description = (
        "Invoke an MCP tool on a connected MCP server. Provide the 'server' and "
        "'tool' names (as returned by mcp_search) plus an 'args' object matching "
        "the tool's input schema."
    )
    args_model = _CallArgs

    def __init__(self, manager, approver: Optional[Approver] = None, project_id: str | None = None,
                 editor_starter: Optional[EditorStarter] = None, editor_state: Optional[dict] = None,
                 editor_restarter: Optional[EditorStarter] = None):
        self._manager = manager
        self._approver = approver
        self._project_id = project_id
        self._editor_starter = editor_starter
        # Shared across a whole run when the caller passes one in (see `build_mcp_tools`); a
        # directly-constructed tool with no `editor_state` still behaves sanely with its own.
        self._editor_state: dict = editor_state if editor_state is not None else {}
        # None unless the user has turned the setting on — see glyph.plugins.godot.editor._editor_restarter.
        self._editor_restarter = editor_restarter

    async def run(self, args: BaseModel) -> dict:
        if _is_driver(self._manager, args.server):
            return {"ok": False, "error": DRIVER_REFUSAL}
        if not self._manager.in_scope(args.server, self._project_id):
            return {"ok": False,
                    "error": f"server '{args.server}' belongs to another project and is not "
                             "available in this run"}
        if self._approver is not None:
            allowed = await self._approver(args.server, args.tool, args.args)
            if not allowed:
                return {"ok": False, "error": "denied"}
        return await _call_with_editor_recovery(
            self._manager, args.server, args.tool, args.args,
            self._editor_starter, self._editor_state,
            restarter=self._editor_restarter, project_id=self._project_id)


def build_mcp_tools(manager, approver: Optional[Approver] = None, *,
                    project_id: str | None = None, editor_starter=None,
                    editor_restarter=None) -> list[Tool]:
    """The MCP tools to add to a run's registry: the gateway (search + call) plus a native
    adapter for every pinned tool. Empty when no in-scope MCP server is connected, so the
    model's tool surface stays clean. `approver` (Phase 3) gates untrusted calls; None = always
    allowed. `project_id` scopes visibility to a project's own servers plus global (unbound)
    ones — see `McpManager.in_scope`. `editor_starter` starts a project's Godot editor when a
    call fails only because none is connected yet — see `_call_with_editor_recovery`. One
    `editor_state` dict is built here and shared BY REFERENCE across the gateway `McpCallTool`
    and every pinned `McpToolAdapter`, so "started at most once" holds for the whole run
    (per server), not just for whichever single tool object happens to be called twice."""
    if manager is None:
        return []
    in_scope = [s for s in manager.status()
                if s.get("state") == "connected" and manager.in_scope(s["name"], project_id)
                and not _is_driver(manager, s["name"])]
    if not in_scope:
        return []
    editor_state: dict = {}
    tools: list[Tool] = [McpSearchTool(manager, project_id=project_id),
                         McpCallTool(manager, approver=approver, project_id=project_id,
                                    editor_starter=editor_starter, editor_state=editor_state,
                                    editor_restarter=editor_restarter)]
    for meta in manager.pinned_tools():
        if not manager.in_scope(meta["server"], project_id) or _is_driver(manager, meta["server"]):
            continue
        tools.append(McpToolAdapter(
            manager, meta["server"], meta["name"], meta.get("description", ""),
            meta.get("input_schema", {}), approver=approver, editor_starter=editor_starter,
            editor_state=editor_state, editor_restarter=editor_restarter,
            project_id=project_id))
    return tools
