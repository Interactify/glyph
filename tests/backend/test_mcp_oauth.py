"""Tests for MCP OAuth support: token storage + browser round-trip coordinator.

The end-to-end OAuth handshake (dynamic client registration + PKCE + code→token
exchange) is owned by the MCP SDK's ``OAuthClientProvider`` and requires a live
OAuth-capable MCP server, so it is NOT exercised here. These tests cover the two
pieces Glyph owns: persisting tokens/client-info via the SecretStore, and the
coordinator that bridges the SDK's redirect/callback handlers to the HTTP flow.
"""
from __future__ import annotations

import asyncio
from urllib.parse import urlencode

import pytest

from glyph.mcp.oauth import McpOAuthFlows, McpTokenStorage


class FakeSecrets:
    """Minimal SecretStore stand-in backed by a plain dict (async get/set)."""

    def __init__(self):
        self.store: dict[str, str] = {}

    async def get(self, ref):
        return self.store.get(ref)

    async def set(self, ref, value):
        self.store[ref] = value

    async def delete(self, ref):
        self.store.pop(ref, None)


# ---- McpTokenStorage ----------------------------------------------------

@pytest.mark.asyncio
async def test_token_storage_round_trip_tokens():
    from mcp.shared.auth import OAuthToken

    secrets = FakeSecrets()
    storage = McpTokenStorage(secrets, "acme")

    assert await storage.get_tokens() is None  # nothing stored yet

    tok = OAuthToken(access_token="abc123", token_type="Bearer", refresh_token="r1")
    await storage.set_tokens(tok)

    # persisted under the namespaced ref, serialized (not the raw object)
    assert "mcp:oauth:acme:tokens" in secrets.store
    assert secrets.store["mcp:oauth:acme:tokens"] != tok

    got = await storage.get_tokens()
    assert got is not None
    assert got.access_token == "abc123"
    assert got.refresh_token == "r1"


@pytest.mark.asyncio
async def test_token_storage_round_trip_client_info():
    from mcp.shared.auth import OAuthClientInformationFull

    secrets = FakeSecrets()
    storage = McpTokenStorage(secrets, "acme")

    assert await storage.get_client_info() is None

    info = OAuthClientInformationFull(
        client_id="cid-9",
        redirect_uris=["http://localhost:8765/api/mcp/oauth/callback"],
    )
    await storage.set_client_info(info)

    assert "mcp:oauth:acme:client" in secrets.store
    got = await storage.get_client_info()
    assert got is not None
    assert got.client_id == "cid-9"


@pytest.mark.asyncio
async def test_token_storage_blank_is_none():
    secrets = FakeSecrets()
    secrets.store["mcp:oauth:acme:tokens"] = ""  # blank counts as missing
    storage = McpTokenStorage(secrets, "acme")
    assert await storage.get_tokens() is None


@pytest.mark.asyncio
async def test_token_storage_namespaced_per_server():
    from mcp.shared.auth import OAuthToken

    secrets = FakeSecrets()
    a = McpTokenStorage(secrets, "alpha")
    b = McpTokenStorage(secrets, "beta")
    await a.set_tokens(OAuthToken(access_token="A", token_type="Bearer"))
    assert await b.get_tokens() is None  # beta unaffected
    got = await a.get_tokens()
    assert got.access_token == "A"


# ---- McpOAuthFlows ------------------------------------------------------

def _auth_url(state: str, extra: dict | None = None) -> str:
    params = {"client_id": "c", "state": state, "response_type": "code"}
    if extra:
        params.update(extra)
    return "https://auth.example.com/authorize?" + urlencode(params)


@pytest.mark.asyncio
async def test_redirect_handler_stores_url_and_get_url_returns_it():
    flows = McpOAuthFlows()
    assert flows.get_url("srv") is None

    handler = flows.redirect_handler("srv")
    url = _auth_url("st-1")
    await handler(url)

    assert flows.get_url("srv") == url


@pytest.mark.asyncio
async def test_resolve_completes_callback_future():
    flows = McpOAuthFlows()
    state = "state-xyz"
    url = _auth_url(state)

    await flows.redirect_handler("srv")(url)

    callback = flows.callback_handler("srv")
    task = asyncio.create_task(callback())
    await asyncio.sleep(0)  # let the callback start awaiting

    server = flows.resolve(state, "the-code")
    assert server == "srv"

    code, got_state = await asyncio.wait_for(task, timeout=1)
    assert code == "the-code"
    assert got_state == state


@pytest.mark.asyncio
async def test_resolve_wrong_state_returns_none_and_does_not_resolve():
    flows = McpOAuthFlows()
    await flows.redirect_handler("srv")(_auth_url("real-state"))

    callback = flows.callback_handler("srv")
    task = asyncio.create_task(callback())
    await asyncio.sleep(0)

    assert flows.resolve("wrong-state", "code") is None
    assert not task.done()

    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(asyncio.shield(task), timeout=0.05)
    task.cancel()


@pytest.mark.asyncio
async def test_redirect_handler_overwrites_prior_flow():
    flows = McpOAuthFlows()
    await flows.redirect_handler("srv")(_auth_url("old"))
    await flows.redirect_handler("srv")(_auth_url("new"))
    # resolving the stale state no longer matches
    assert flows.resolve("old", "c") is None
    assert flows.resolve("new", "c") == "srv"


# ---- connect endpoint (hermetic, no network) ----------------------------

@pytest.mark.asyncio
async def test_connect_endpoint_returns_auth_url(monkeypatch):
    """POST /connect kicks off OAuth and returns the URL the SDK would emit.

    We monkeypatch ``mcp_manager.reconnect`` to invoke the coordinator's own
    ``redirect_handler`` with a fake URL — standing in for what
    ``OAuthClientProvider`` does when it needs the user to authorize. No network.
    """
    from httpx import ASGITransport, AsyncClient

    from glyph import server as srv

    fake_url = _auth_url("hermetic-state")

    class FakeManager:
        async def reconnect(self, name):
            await srv.mcp_oauth.redirect_handler(name)(fake_url)

    srv.mcp_oauth = McpOAuthFlows()
    monkeypatch.setattr(srv, "mcp_manager", FakeManager())

    transport = ASGITransport(app=srv.app)
    async with AsyncClient(transport=transport, base_url="http://t") as client:
        resp = await client.post("/api/mcp/servers/acme/connect")
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["auth_url"] == fake_url


@pytest.mark.asyncio
async def test_oauth_callback_returns_html_even_on_no_match(monkeypatch):
    from httpx import ASGITransport, AsyncClient

    from glyph import server as srv

    srv.mcp_oauth = McpOAuthFlows()  # empty: no flow to match
    transport = ASGITransport(app=srv.app)
    async with AsyncClient(transport=transport, base_url="http://t") as client:
        resp = await client.get("/api/mcp/oauth/callback", params={"code": "c", "state": "s"})
    assert resp.status_code == 200
    assert "text/html" in resp.headers["content-type"]
