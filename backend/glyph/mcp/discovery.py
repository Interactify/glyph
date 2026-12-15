"""Turn a connected MCP session's tools into a searchable, uniformly-callable index.

A server may expose its tools two ways:

* flat — everything via the standard ``list_tools()`` (``StandardDiscovery``);
* behind a meta-gateway — a few tools front a nested catalog the client must
  enumerate itself (``ToolsetRegistryDiscovery`` — e.g. a
  ``list_toolsets``/``describe_toolset``/``call_tool`` registry).

Each indexed tool carries an opaque ``invoke`` descriptor that
``McpManager.call_tool`` dispatches on, so the agent calls any tool by
``server`` + ``name`` regardless of how the server structures or routes it.
Adding a new server convention means adding one strategy class here; the
search / index / call layers do not change.
"""
from __future__ import annotations

import json
import re


def _normalise_schema(schema) -> dict:
    return dict(schema) if isinstance(schema, dict) else {}


_META_TOOLS = {"list_toolsets", "describe_toolset", "call_tool"}


def _text_of(result) -> str:
    return "\n".join(
        getattr(c, "text", "") for c in (getattr(result, "content", None) or [])
        if getattr(c, "text", None)
    )


def _parse_toolset_names(text: str) -> list[str]:
    """Toolset listing lines look like ``- <name>: <description>``."""
    return re.findall(r"^-?\s*([A-Za-z0-9_.]+):", text or "", re.M)


def _parse_described_tools(text: str) -> list[dict]:
    """``describe_toolset`` returns JSON ``{"tools": [{name, description, input_schema|inputSchema}]}``."""
    try:
        obj = json.loads(text)
    except Exception:
        return []
    tools = obj.get("tools") if isinstance(obj, dict) else None
    if not isinstance(tools, list):
        return []
    out: list[dict] = []
    for t in tools:
        if not isinstance(t, dict) or not t.get("name"):
            continue
        out.append({
            "name": t["name"],
            "description": t.get("description") or "",
            "input_schema": t.get("input_schema") or t.get("inputSchema") or {},
        })
    return out


def _strip_prefix(full: str, toolset: str) -> str:
    """The gateway wants the tool name WITHOUT its toolset prefix."""
    prefix = toolset + "."
    if full.startswith(prefix):
        return full[len(prefix):]
    return full.rsplit(".", 1)[-1]


class StandardDiscovery:
    """Baseline strategy: index a server's tools exactly as ``list_tools()`` reports them."""

    name = "standard"

    async def applies(self, session, raw_tools) -> bool:
        return True

    async def discover(self, session, config, raw_tools) -> list[dict]:
        return [
            {
                "server": config.name,
                "name": t.name,
                "description": t.description or "",
                "input_schema": _normalise_schema(getattr(t, "inputSchema", None)),
                "group": "",
                "invoke": {"kind": "standard", "tool": t.name},
            }
            for t in raw_tools
        ]


_STANDARD = StandardDiscovery()


class ToolsetRegistryDiscovery:
    """Meta-gateway strategy: enumerate the nested catalog behind
    ``list_toolsets`` / ``describe_toolset`` / ``call_tool``.

    Covers any server using that convention (Unreal is one). Degrades to the
    flat meta-tools if enumeration fails, so a server is never left empty.
    """

    name = "toolset_registry"

    async def applies(self, session, raw_tools) -> bool:
        return _META_TOOLS.issubset({t.name for t in raw_tools})

    async def discover(self, session, config, raw_tools) -> list[dict]:
        try:
            listing = _text_of(await session.call_tool("list_toolsets", {}))
            out: list[dict] = []
            for toolset in _parse_toolset_names(listing):
                try:
                    described = _text_of(
                        await session.call_tool("describe_toolset", {"toolset_name": toolset})
                    )
                except Exception:
                    continue  # skip a broken toolset, keep the rest
                for tool in _parse_described_tools(described):
                    full = tool["name"]
                    out.append({
                        "server": config.name,
                        "name": full,
                        "description": tool["description"],
                        "input_schema": _normalise_schema(tool["input_schema"]),
                        "group": toolset,
                        "invoke": {
                            "kind": "gateway",
                            "gateway_tool": "call_tool",
                            "toolset_name": toolset,
                            "tool_name": _strip_prefix(full, toolset),
                        },
                    })
            if out:
                return out
        except Exception:
            pass
        # Total failure → never leave the server empty: index the flat meta-tools.
        return await _STANDARD.discover(session, config, raw_tools)


# Non-standard strategies, tried in order under "auto".
_STRATEGIES: list = [ToolsetRegistryDiscovery()]


async def discover_tools(session, config, raw_tools) -> list[dict]:
    """Build the indexed-tool list for one server, honoring ``config.discovery``.

    ``standard`` / a specific mode forces that strategy; ``auto`` picks the first
    registered non-standard strategy whose ``applies()`` is true, else standard.
    """
    mode = getattr(config, "discovery", "auto")
    if mode == "standard":
        return await _STANDARD.discover(session, config, raw_tools)
    if mode != "auto":
        for strat in _STRATEGIES:
            if strat.name == mode:
                return await strat.discover(session, config, raw_tools)
        return await _STANDARD.discover(session, config, raw_tools)
    for strat in _STRATEGIES:
        try:
            if await strat.applies(session, raw_tools):
                return await strat.discover(session, config, raw_tools)
        except Exception:
            continue
    return await _STANDARD.discover(session, config, raw_tools)
