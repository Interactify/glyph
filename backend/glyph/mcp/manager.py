"""Long-lived MCP session manager.

Holds one connected ``ClientSession`` per enabled server, caches each server's
tool list, and exposes a uniform ``call_tool`` that normalises MCP results.

Connections are opened concurrently and each is bounded by ``connect_timeout``;
a server that fails to connect is recorded with state ``"error"`` and never
blocks the others. Tool calls are bounded by ``call_timeout``.

Lifecycle: each connection runs on its OWN dedicated asyncio task. That task
both enters and exits the connection's ``AsyncExitStack`` (the MCP SDK opens
anyio cancel scopes / task groups inside ``stdio_client`` /
``streamablehttp_client`` / ``sse_client`` / ``ClientSession.__aenter__``, and
anyio requires a cancel scope to be exited in the *same* task that entered it).
``connect``/``close``/``reconnect``/``shutdown`` therefore only *signal* that
task (via events), so they are safe to call from any task — e.g. FastAPI
request handlers — without leaking the subprocess/connection. The in-memory
transport (tests), a real stdio subprocess, and remote http (streamable) / sse
endpoints are supported; remote endpoints carry optional bearer auth resolved
from the secret store.
"""
from __future__ import annotations

import asyncio
import contextlib
from typing import TYPE_CHECKING, Optional

from mcp import ClientSession
from mcp.client.sse import sse_client
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import streamablehttp_client
from mcp.shared.memory import (
    create_connected_server_and_client_session as connect_mem,
)

from .config import McpServerConfig
from .discovery import discover_tools

if TYPE_CHECKING:  # pragma: no cover
    from mcp.server.fastmcp import FastMCP


class _Connection:
    """One server's live session + cached tools + dedicated lifecycle task.

    The ``AsyncExitStack`` that holds the transport / session is owned entirely
    by ``_task`` (see ``McpManager._runner``); it is never entered or closed
    from any other task. ``_ready`` fires once the runner has finished its
    connect attempt (success or failure); ``_stop`` asks the runner to tear the
    session down on its own task.
    """

    def __init__(self, config: McpServerConfig, server: "FastMCP | None" = None):
        self.config = config
        self.server = server  # in-memory FastMCP, if any
        self.session: Optional[ClientSession] = None
        self.tools: list[dict] = []
        self.state: str = "disabled" if not config.enabled else "error"
        self.error: Optional[str] = None
        self._task: Optional[asyncio.Task] = None
        self._ready: asyncio.Event = asyncio.Event()
        self._stop: asyncio.Event = asyncio.Event()
        #: Calls currently awaiting this session. `remove_named` refuses a busy connection: closing
        #: one under an in-flight call does NOT fail that call, it HANGS it for the whole
        #: `call_timeout` (measured: 300s for a provisioned Fennara server) and then answers the
        #: single word "timeout", which nothing downstream can translate.
        self.inflight: int = 0
        #: Made on first use (an asyncio primitive binds to the loop that first waits on it).
        #: Held for each call to a server NO project owns — see `McpManager.call_tool`.
        self.call_lock: Optional[asyncio.Lock] = None


def _public(tool: dict) -> dict:
    """The model-facing projection of an indexed tool — never exposes `invoke`."""
    return {k: tool.get(k) for k in ("server", "name", "description", "input_schema", "group")}


class McpManager:
    def __init__(
        self,
        configs: list[McpServerConfig],
        secrets=None,
        connect_timeout: float = 20,
        call_timeout: float = 60,
        _servers: Optional[dict[str, "FastMCP"]] = None,
        oauth_flows=None,
        callback_uri: str | None = None,
    ):
        self._secrets = secrets
        self._oauth_flows = oauth_flows
        self._callback_uri = callback_uri
        self.connect_timeout = connect_timeout
        self.call_timeout = call_timeout
        self._servers = _servers or {}
        self._conns: dict[str, _Connection] = {}
        for cfg in configs:
            self._conns[cfg.name] = _Connection(cfg, self._servers.get(cfg.name))

    # ---- construction ---------------------------------------------------
    @classmethod
    def in_memory(
        cls,
        servers: dict[str, "FastMCP"],
        extra_configs: Optional[list[McpServerConfig]] = None,
        pinned: Optional[dict[str, list[str]]] = None,
        connect_timeout: float = 20,
        call_timeout: float = 60,
    ) -> "McpManager":
        """TEST-ONLY: build a manager over in-memory ``FastMCP`` servers.

        Each named server gets a trivial trusted stdio ``McpServerConfig`` so the
        rest of the API stays uniform. ``extra_configs`` lets a test mix in real
        (e.g. deliberately broken) configs alongside the in-memory ones; ``pinned``
        maps a server name to the tool names to pin.
        """
        pinned = pinned or {}
        configs: list[McpServerConfig] = [
            McpServerConfig(name=name, transport="stdio", trusted=True,
                            pinned=pinned.get(name, []))
            for name in servers
        ]
        if extra_configs:
            configs.extend(extra_configs)
        return cls(
            configs,
            connect_timeout=connect_timeout,
            call_timeout=call_timeout,
            _servers=servers,
        )

    # ---- connecting -----------------------------------------------------
    async def connect_all(self) -> None:
        await asyncio.gather(
            *(self._connect_one(conn) for conn in self._conns.values())
        )

    async def _connect_one(self, conn: _Connection) -> None:
        if not conn.config.enabled:
            conn.state = "disabled"
            conn._ready.set()
            return
        conn._ready.clear()
        conn._stop.clear()
        conn._task = asyncio.create_task(self._runner(conn))
        try:
            await asyncio.wait_for(conn._ready.wait(),
                                   timeout=conn.config.connect_timeout or self.connect_timeout)
        except asyncio.TimeoutError:
            # The runner is wedged opening the transport: signal stop and let it
            # unwind on its own task; never block the other servers.
            conn.state = "error"
            conn.error = "timeout"
            conn.session = None
            await self._close(conn)

    async def _auth_headers(self, config: McpServerConfig) -> dict:
        """Resolve outgoing auth headers for a remote (http/sse) transport.

        Only ``bearer`` is handled here; ``oauth`` (Task 4.2) and ``none`` yield
        no header. A bearer ``token_ref`` is looked up via the secret store; a
        missing store or missing secret silently yields no header.
        """
        auth = config.auth or {}
        if auth.get("type") != "bearer":
            return {}
        if self._secrets is None:
            return {}
        token = await self._secrets.get(auth.get("token_ref"))
        if not token:
            return {}
        return {"Authorization": f"Bearer {token}"}

    def _oauth_provider(self, config: McpServerConfig):
        """Build the SDK ``OAuthClientProvider`` for an ``oauth``-auth remote server.

        The provider is an ``httpx.Auth`` that drives dynamic client
        registration + PKCE + code→token exchange itself; we only supply token
        storage and the two browser-round-trip handlers. Requires the OAuth
        wiring (flows + callback uri + secret store) to be present.
        """
        from mcp.client.auth import OAuthClientProvider
        from mcp.shared.auth import OAuthClientMetadata

        from .oauth import McpTokenStorage

        if self._oauth_flows is None or self._callback_uri is None or self._secrets is None:
            raise ValueError(
                f"server '{config.name}' uses oauth but OAuth is not configured "
                "(needs oauth_flows, callback_uri and a secret store)"
            )
        auth = config.auth or {}
        return OAuthClientProvider(
            server_url=config.url,
            client_metadata=OAuthClientMetadata(
                redirect_uris=[self._callback_uri],
                client_name="Glyph",
                scope=auth.get("scope"),
            ),
            storage=McpTokenStorage(self._secrets, config.name),
            redirect_handler=self._oauth_flows.redirect_handler(config.name),
            callback_handler=self._oauth_flows.callback_handler(config.name),
        )

    async def _runner(self, conn: _Connection) -> None:
        """Own one connection's whole lifecycle on a single dedicated task.

        The ``AsyncExitStack`` is entered AND closed here, so the anyio cancel
        scopes opened by the MCP transports are exited on the same task that
        entered them (anyio's requirement). Other tasks only signal via
        ``conn._stop``; the actual ``aclose()`` always happens right here.
        """
        stack = contextlib.AsyncExitStack()
        try:
            session = await self._open_into(conn, stack)
            conn.session = session
            conn.tools = await self._fetch_tools(conn)
            conn.state = "connected"
            conn.error = None
        except asyncio.CancelledError as exc:
            # anyio surfaces a failed transport connect as a CancelledError from
            # its own cancel scope (NOT an external cancel of this task). Treat
            # that as a connect error; only re-raise a genuine external cancel.
            with contextlib.suppress(BaseException):
                await stack.aclose()
            conn.session = None
            external = bool(getattr(asyncio.current_task(), "cancelling", lambda: 0)())
            conn.state = "error"
            conn.error = str(exc) or repr(exc) or "cancelled"
            conn._ready.set()
            if external:
                raise
            return
        except BaseException as exc:  # noqa: BLE001 - record, never propagate
            # Transports may raise BaseExceptionGroup (anyio task groups); record
            # a useful message and unwind the partial stack on THIS task.
            conn.state = "error"
            conn.error = str(exc) or repr(exc)
            conn.session = None
            with contextlib.suppress(BaseException):
                await stack.aclose()
            conn._ready.set()
            return
        finally:
            conn._ready.set()  # connect_all stops waiting (success OR failure)
        # Connected: hold the session open until asked to stop, then unwind here.
        try:
            await conn._stop.wait()
        finally:
            with contextlib.suppress(BaseException):
                await stack.aclose()
            conn.session = None

    async def _open_into(
        self, conn: _Connection, stack: contextlib.AsyncExitStack
    ) -> ClientSession:
        cfg = conn.config
        if conn.server is not None:
            session = await stack.enter_async_context(connect_mem(conn.server))
        elif cfg.transport in ("http", "sse"):
            if not cfg.url:
                raise ValueError(f"server '{cfg.name}' has no {cfg.transport} url")
            if (cfg.auth or {}).get("type") == "oauth":
                provider = self._oauth_provider(cfg)
                if cfg.transport == "http":
                    read, write, _ = await stack.enter_async_context(
                        streamablehttp_client(cfg.url, auth=provider)
                    )
                else:  # sse
                    read, write = await stack.enter_async_context(
                        sse_client(cfg.url, auth=provider)
                    )
            else:
                headers = await self._auth_headers(cfg)
                if cfg.transport == "http":
                    read, write, _ = await stack.enter_async_context(
                        streamablehttp_client(cfg.url, headers=headers)
                    )
                else:  # sse
                    read, write = await stack.enter_async_context(
                        sse_client(cfg.url, headers=headers)
                    )
            session = await stack.enter_async_context(ClientSession(read, write))
            await session.initialize()
        else:
            if not cfg.command:
                raise ValueError(f"server '{cfg.name}' has no stdio command")
            params = StdioServerParameters(
                command=cfg.command,
                args=list(cfg.args),
                env=dict(cfg.env) or None,
                cwd=cfg.cwd or None,
            )
            read, write = await stack.enter_async_context(stdio_client(params))
            session = await stack.enter_async_context(ClientSession(read, write))
            await session.initialize()
        return session

    async def _fetch_tools(self, conn: _Connection) -> list[dict]:
        session = conn.session
        assert session is not None
        try:
            result = await session.list_tools()
        except Exception:
            # in-memory helper may yield an un-initialized session
            await session.initialize()
            result = await session.list_tools()
        return await discover_tools(session, conn.config, result.tools)

    async def _close(self, conn: _Connection) -> None:
        """Ask the runner task to tear down, from ANY task.

        We only set ``conn._stop`` and await the runner; the actual stack
        ``aclose()`` happens on the runner task, so the anyio cancel scopes are
        exited where they were entered. A wedged teardown is bounded by
        ``connect_timeout`` and then cancelled so it can never hang forever.
        """
        task = conn._task
        if task is not None:
            conn._stop.set()
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=self.connect_timeout)
            except asyncio.TimeoutError:
                task.cancel()
                with contextlib.suppress(BaseException):
                    await task
            except BaseException:  # noqa: BLE001 - never propagate teardown errors
                pass
        conn._task = None
        conn.session = None

    # ---- introspection --------------------------------------------------
    def status(self) -> list[dict]:
        return [
            {
                "name": conn.config.name,
                "state": conn.state,
                "tools": len(conn.tools),
                "error": conn.error,
                "project_id": conn.config.project_id,
                "busy": conn.inflight > 0,
                # The folder it is bound to — how a caller matches a connection to an editor or a
                # Godot project by PATH instead of by parsing its name.
                "cwd": str(conn.config.cwd or ""),
            }
            for conn in self._conns.values()
        ]

    def list_tools(self, server: str | None = None) -> list[dict]:
        out: list[dict] = []
        for name, conn in self._conns.items():
            if server is not None and name != server:
                continue
            out.extend(conn.tools)
        return out

    def config(self, name: str) -> Optional[McpServerConfig]:
        """The config a server was built from, or None when this manager has no such server."""
        conn = self._conns.get(name)
        return conn.config if conn is not None else None

    def is_trusted(self, server: str) -> bool:
        conn = self._conns.get(server)
        return bool(conn and conn.config.trusted)

    def in_scope(self, server: str, project_id: str | None) -> bool:
        """A server with no project is visible everywhere; one bound to a project is visible
        only in that project's runs. A run with no project sees only the unbound ones."""
        conn = self._conns.get(server)
        if conn is None:
            return False
        owner = conn.config.project_id or ""
        return not owner or owner == (project_id or "")

    def pinned_tools(self) -> list[dict]:
        """Cached tool metas that each connected server's config has pinned."""
        out: list[dict] = []
        for conn in self._conns.values():
            if conn.state != "connected":
                continue
            names = set(conn.config.pinned or [])
            out.extend(t for t in conn.tools if t["name"] in names)
        return out

    def search_tools(self, query: str, limit: int = 10) -> list[dict]:
        terms = [t for t in (query or "").lower().split() if t]
        if not terms:                       # empty query → list all available tools
            return [_public(t) for t in self.list_tools()[:limit]]
        scored: list[tuple[float, int, dict]] = []
        for idx, tool in enumerate(self.list_tools()):
            name = (tool.get("name") or "").lower()
            desc = (tool.get("description") or "").lower()
            group = (tool.get("group") or "").lower()
            score = 0.0
            for term in terms:
                if term in name:
                    score += 10
                    if name == term:
                        score += 5
                if term in desc:
                    score += 1
                if term in group:
                    score += 2
            if score > 0:
                scored.append((score, idx, tool))
        scored.sort(key=lambda x: (-x[0], x[1]))
        return [_public(t) for _, _, t in scored[:limit]]

    # ---- calling --------------------------------------------------------
    async def call_tool(self, server: str, tool: str, args: dict, *, structured: bool = False) -> dict:
        """`structured=True` also hands back the result's `structuredContent` under "structured" —
        for a caller that reads the data itself (computer use: Cua Driver's text is a summary, its
        data is structured). Left False, the result is what every model-facing caller always got."""
        conn = self._conns.get(server)
        if conn is None:
            return {"ok": False, "error": f"unknown server '{server}'"}
        if conn.state != "connected" or conn.session is None:
            return {"ok": False, "error": f"server '{server}' not connected"}
        meta = next((t for t in conn.tools if t["name"] == tool), None)
        if meta is None:
            return {"ok": False, "error": f"unknown tool '{tool}' on '{server}'"}
        invoke = meta.get("invoke") or {"kind": "standard", "tool": tool}
        if invoke.get("kind") == "gateway":
            target = invoke["gateway_tool"]
            payload = {
                "toolset_name": invoke["toolset_name"],
                "tool_name": invoke["tool_name"],
                "arguments": args or {},
            }
        else:
            target = invoke.get("tool", tool)
            payload = args or {}
        # A server no project owns (Blender, driving one live application) is shared by every
        # project's run, and runs of different projects go at once (Parallel C4): its calls take
        # turns, or two runs interleave edits in the same scene. A project's own server (Fennara)
        # is used by one run at a time already, and keeps that run's own concurrency.
        shared = not (conn.config.project_id or "")
        if shared and conn.call_lock is None:
            conn.call_lock = asyncio.Lock()
        try:
            conn.inflight += 1
            try:
                async with (conn.call_lock if shared else contextlib.nullcontext()):
                    async with asyncio.timeout(conn.config.call_timeout or self.call_timeout):
                        result = await conn.session.call_tool(target, payload)
            finally:
                conn.inflight -= 1
        except asyncio.TimeoutError:
            return {"ok": False, "error": "timeout"}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc) or repr(exc)}
        out = self._normalise_result(result)
        if structured:
            data = getattr(result, "structuredContent", None)
            if data is not None:
                out["structured"] = data
        return out

    @staticmethod
    def _normalise_result(result) -> dict:
        texts: list[str] = []
        screenshot: Optional[str] = None
        for item in getattr(result, "content", None) or []:
            text = getattr(item, "text", None)
            if text is not None:
                texts.append(text)
                continue
            data = getattr(item, "data", None)
            if data is not None and screenshot is None:
                screenshot = data
        is_error = bool(getattr(result, "isError", False))
        content = "\n".join(texts)
        out: dict = {"ok": not is_error, "content": content}
        if screenshot is not None:
            out["screenshot_b64"] = screenshot
        if is_error:
            out["error"] = content
        return out

    # ---- growing the live manager ---------------------------------------
    async def add_new_servers(self, configs: list[McpServerConfig]) -> list[str]:
        """Add + connect only the configs this manager does NOT already know about; every
        existing connection is left completely untouched (not reconnected, not rebuilt) — safe
        to call while another server is mid-call, since nothing already running is ever signalled.

        This is the live-manager counterpart to `connect_all`: `connect_all` builds every
        connection from a fresh manager at startup, so it has no notion of "already have this
        one"; this is for a manager that is already running, when a caller (`server.py`'s
        `_ensure_provisioned`) discovers a config that did not exist — or did not yet resolve to
        anything — when the manager was built. A project.godot created mid-session is the
        motivating case: the config for it did not exist at startup, so it never had a chance to
        be in `_conns`, and without this it would sit un-provisioned until the next restart or
        MCP-settings reload.

        Returns the names actually added (a subset of `configs`), so a caller can log or assert
        on exactly what changed.

        Removal is deliberately out of scope: a project that stops being a Godot project (or any
        server whose config simply disappears) keeps its connection here until the next restart
        or MCP-settings reload — tearing one down opportunistically risks cancelling a call in
        flight on it, and "it lingers a bit stale" is a far cheaper mistake than "it vanished
        mid-call".
        """
        new_conns: list[_Connection] = []
        added: list[str] = []
        # NO `await` anywhere in this loop, by design: the membership check and the `_conns`
        # insert must happen as one atomic (non-yielding) step, or two concurrent callers could
        # both see a name as unknown and both insert a `_Connection` for it — a double
        # registration racing to connect the same server twice. Do not add logging or anything
        # else awaitable in here without re-checking that guarantee.
        for cfg in configs:
            if cfg.name in self._conns:
                continue
            conn = _Connection(cfg, self._servers.get(cfg.name))
            self._conns[cfg.name] = conn
            new_conns.append(conn)
            added.append(cfg.name)
        if new_conns:
            await asyncio.gather(*(self._connect_one(conn) for conn in new_conns))
        return added

    async def close_named(self, names: list[str]) -> None:
        """Close exactly the given connections (if present); every other connection on this
        manager is left alone. The narrow counterpart to `add_new_servers`, for a caller that
        just added servers here and then discovered this is no longer the LIVE manager (e.g. a
        concurrent reload swapped it out from under it) — it must clean up only what it itself
        just opened, without disturbing anything else this (now orphaned) manager might still be
        holding for someone else. An unknown name is silently ignored."""
        for name in names:
            conn = self._conns.get(name)
            if conn is None:
                continue
            await self._close(conn)
            conn.tools = []
            conn.state = "disabled" if not conn.config.enabled else "error"
            conn.error = None

    async def remove_named(self, names: list[str]) -> tuple[list[str], list[str]]:
        """Close AND forget the given connections. Returns `(removed, busy)`.

        The only method that deletes from `_conns`, and the counterpart `close_named` is not:
        `close_named` leaves the entry behind marked `error`, which is right for its own caller
        (it is handing the connection back in a failed state) but wrong for a server that should
        cease to exist — a closed-but-remembered entry is byte-identical to a failed one in
        `status()`, and `add_new_servers` would then skip re-adding the name if the same project
        ever came back.

        A BUSY connection is skipped, never closed. `add_new_servers` documents why removal was
        left out of scope — "tearing one down opportunistically risks cancelling a call in flight"
        — and a measurement shows the reality is worse than cancelling: the awaiting caller is not
        raised at, it blocks for the remaining `call_timeout` and receives `{"ok": False, "error":
        "timeout"}`, a word `fennara.binding_problem` cannot classify and nothing can explain. That
        rationale is not overturned here, it is narrowed: derivation-driven removal stays out of
        scope, an explicit lifecycle event (the user deleted the project) is not derivation — and
        even then a call in flight wins, because a leaked subprocess is cheap and a five-minute
        silent stall is not."""
        present = [n for n in names if n in self._conns]
        busy = [n for n in present if self._conns[n].inflight > 0]
        closeable = [n for n in present if n not in busy]
        # Shut the door BEFORE awaiting the teardown. `close_named` marks the connection only AFTER
        # `_close` returns, and `_close` awaits the runner task — so throughout that await a call
        # arriving from another coroutine still saw `state == "connected"` with a live session,
        # slipped past the busy check that had already run, and hung on a transport being torn down
        # for the full `call_timeout`. That is the 300s silent stall this method exists to avoid,
        # merely moved into a narrower window. `call_tool` refuses anything not "connected".
        for name in closeable:
            self._conns[name].state = "error"
        await self.close_named(closeable)
        # No await between deciding and forgetting — same atomicity rule `add_new_servers` keeps.
        for name in closeable:
            self._conns.pop(name, None)
        return closeable, busy

    # ---- lifecycle ------------------------------------------------------
    async def reconnect(self, server: str) -> None:
        conn = self._conns.get(server)
        if conn is None:
            raise KeyError(f"unknown server '{server}'")
        await self._close(conn)
        conn.tools = []
        conn.state = "disabled" if not conn.config.enabled else "error"
        conn.error = None
        await self._connect_one(conn)

    async def shutdown(self) -> None:
        # Snapshot: `remove_named` can delete from `_conns`, and it is reachable from an HTTP
        # handler, so a project delete landing between two of these awaits would raise
        # `RuntimeError: dictionary changed size during iteration`. Both callers of this method
        # swallow exceptions, so the symptom would not be a traceback but every remaining
        # connection silently left un-torn-down at exit — the leak this work exists to close.
        for conn in list(self._conns.values()):
            await self._close(conn)
            conn.tools = []
            conn.state = "disabled" if not conn.config.enabled else "error"
            conn.error = None
