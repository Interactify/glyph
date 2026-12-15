"""Trust gate for MCP tool calls.

A trusted server's tools run freely; any other server routes each call through the same approval
prompt Glyph already uses (so it shows in the UI and survives a refresh). Used per-run by the engine
to wire the `approver` on the MCP gateway + pinned adapters.
"""
from __future__ import annotations

import uuid

from glyph.agent import events as ev


def make_mcp_approver(manager, approvals, emit, unattended=None):
    """Build an `async approver(server, tool, args) -> bool`.

    - trusted server → True (runs directly).
    - otherwise → emit an ApprovalRequested and await the user's decision; no approvals manager → deny.

    `unattended(gate, what) -> bool | None` answers for a run nobody is watching (None = a human is
    there to ask). An untrusted server stays a no there: trust is the whole gate, and there is
    nobody to extend it.
    """
    async def approver(server: str, tool: str, args) -> bool:
        if manager is not None and manager.is_trusted(server):
            return True
        if unattended is not None:
            answer = unattended("mcp", f"{server}.{tool}")
            if answer is not None:
                return bool(answer)
        if approvals is None:
            return False
        aid = uuid.uuid4().hex
        emit(ev.ApprovalRequested(id=aid, command=f"MCP {server}.{tool}"))
        return bool(await approvals.request(aid))

    return approver
