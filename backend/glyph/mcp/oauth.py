"""OAuth support for the MCP client (Task 4.2).

Two collaborators, both intentionally small: the MCP SDK's
``OAuthClientProvider`` owns the actual handshake (dynamic client registration,
PKCE, code→token exchange). Glyph only has to (a) persist the resulting tokens
and client-registration and (b) bridge the provider's two async handlers to a
real browser round-trip driven over HTTP.

``McpTokenStorage`` implements the SDK's ``TokenStorage`` protocol on top of the
existing ``SecretStore`` — values are stored serialized and are never logged.

``McpOAuthFlows`` mirrors the ``ApprovalManager`` future pattern: the provider
calls ``redirect_handler`` with the authorization URL (which the connect
endpoint hands to the frontend to open), then blocks in ``callback_handler``
until the ``/oauth/callback`` route ``resolve``s the awaited future with the
code returned by the OAuth server.
"""
from __future__ import annotations

import asyncio
from typing import Awaitable, Callable
from urllib.parse import parse_qs, urlparse

from mcp.client.auth import TokenStorage
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken


class McpTokenStorage(TokenStorage):
    """Persist OAuth tokens + client-registration for one server via SecretStore."""

    def __init__(self, secrets, server: str):
        self._secrets = secrets
        self._tokens_ref = f"mcp:oauth:{server}:tokens"
        self._client_ref = f"mcp:oauth:{server}:client"

    async def get_tokens(self) -> OAuthToken | None:
        raw = await self._secrets.get(self._tokens_ref)
        if not raw:
            return None
        return OAuthToken.model_validate_json(raw)

    async def set_tokens(self, tokens: OAuthToken) -> None:
        await self._secrets.set(self._tokens_ref, tokens.model_dump_json())

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        raw = await self._secrets.get(self._client_ref)
        if not raw:
            return None
        return OAuthClientInformationFull.model_validate_json(raw)

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        await self._secrets.set(self._client_ref, client_info.model_dump_json())


class McpOAuthFlows:
    """Coordinate the browser authorization round-trip; one active flow per server."""

    def __init__(self):
        # server -> {"url": str | None, "future": asyncio.Future}
        self._flows: dict[str, dict] = {}

    def redirect_handler(self, server: str) -> Callable[[str], Awaitable[None]]:
        """Return the SDK's ``redirect_handler``: store the auth URL + a fresh future.

        Called first by ``OAuthClientProvider`` with the authorization URL the
        user must open. Overwrites any prior (stale) flow for this server.
        """
        async def handler(url: str) -> None:
            fut: asyncio.Future = asyncio.get_event_loop().create_future()
            self._flows[server] = {"url": url, "future": fut}

        return handler

    def callback_handler(self, server: str) -> Callable[[], Awaitable[tuple[str, str | None]]]:
        """Return the SDK's ``callback_handler``: block until ``resolve`` fires.

        The provider calls this after ``redirect_handler``; it must not return
        until the user finishes in the browser and ``/oauth/callback`` resolves
        the future with ``(code, state)``.
        """
        async def handler() -> tuple[str, str | None]:
            flow = self._flows.get(server)
            if flow is None:
                raise RuntimeError(f"no active OAuth flow for '{server}'")
            return await asyncio.wait_for(flow["future"], timeout=300)

        return handler

    def get_url(self, server: str) -> str | None:
        flow = self._flows.get(server)
        return flow.get("url") if flow else None

    def resolve(self, state: str, code: str) -> str | None:
        """Complete the flow whose stored auth URL carries ``state``.

        Returns the matched server name (so the caller can report it), or None
        if no active flow's URL has this exact ``state`` — a mismatch never
        resolves any future.
        """
        for server, flow in self._flows.items():
            url = flow.get("url")
            if not url:
                continue
            qs = parse_qs(urlparse(url).query)
            if state in qs.get("state", []):
                fut = flow.get("future")
                if fut is not None and not fut.done():
                    fut.set_result((code, state))
                return server
        return None
