"""MCP server configuration model + Claude-Desktop ``mcp.json`` import.

A single ``McpServerConfig`` describes one MCP server (stdio subprocess or
remote http/sse endpoint). ``parse_mcp_json`` accepts the Claude-Desktop shape
and normalises each entry into a config, ignoring unknown keys gracefully.
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class McpServerConfig(BaseModel):
    name: str
    transport: Literal["stdio", "http", "sse"]
    # stdio transport
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    # http/sse transport
    url: str | None = None
    # auth: type in {none, bearer, oauth}
    auth: dict = Field(default_factory=lambda: {"type": "none"})
    trusted: bool = False
    pinned: list[str] = Field(default_factory=list)
    enabled: bool = True
    # Which project this server belongs to. "" = global: visible in every run, today's
    # behaviour. A non-empty value scopes the server to one project (see mcp/adapter.py).
    project_id: str = ""
    # Working directory for a stdio subprocess. "" = inherit. Fennara resolves its project
    # from the startup directory when no --project-path is given, so this is a real binding
    # input, not a convenience.
    cwd: str = ""
    # Per-server overrides; None = use the manager's global default (20 / 60).
    connect_timeout: float | None = None
    call_timeout: float | None = None
    # How to index this server's tools. "auto" detects a meta-gateway (e.g. a
    # toolset registry) and otherwise treats the server as flat; the other
    # values force one strategy. Not server-specific.
    discovery: Literal["auto", "standard", "toolset_registry"] = "auto"


def parse_mcp_json(obj: dict) -> list[McpServerConfig]:
    """Parse the Claude-Desktop ``{"mcpServers": {name: {...}}}`` shape, and the
    VS Code ``{"servers": {name: {...}}}`` shape.

    For each entry: a ``command`` means a stdio subprocess (carrying
    command/args/env/cwd); otherwise a ``url`` means an http endpoint. Unknown
    keys are ignored.
    """
    out: list[McpServerConfig] = []
    seen: set[str] = set()
    # "mcpServers" is the Claude-Desktop shape; "servers" (with a "type") is the VS Code one.
    # Fennara's setup doc offers both, so reading only the first made a copy-pasted config
    # import to nothing at all. First key wins on a duplicate name.
    for key in ("mcpServers", "servers"):
        for name, entry in (obj.get(key) or {}).items():
            entry = entry or {}
            if name in seen:
                continue
            if entry.get("command"):
                out.append(McpServerConfig(
                    name=name, transport="stdio", command=entry.get("command"),
                    args=list(entry.get("args") or []), env=dict(entry.get("env") or {}),
                    cwd=str(entry.get("cwd") or "")))
                seen.add(name)
            elif entry.get("url"):
                out.append(McpServerConfig(name=name, transport="http", url=entry.get("url")))
                seen.add(name)
    return out
