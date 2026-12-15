"""Secret store for MCP server auth tokens.

Thin async wrapper over the ``mcp_secret`` table. Values are never logged and
never surfaced in ``repr`` — only ``token_ref`` keys are safe to expose.
"""
from __future__ import annotations


class SecretStore:
    def __init__(self, db):
        self._db = db

    async def get(self, ref: str) -> str | None:
        return await self._db.get_mcp_secret(ref)

    async def set(self, ref: str, value: str) -> None:
        await self._db.set_mcp_secret(ref, value)

    async def delete(self, ref: str) -> None:
        await self._db.delete_mcp_secret(ref)

    def __repr__(self) -> str:  # never reveal secret values
        return "<SecretStore>"
