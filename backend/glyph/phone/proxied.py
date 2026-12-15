"""The listener `tailscale serve` points at.

`tailscale serve` terminates HTTPS on the tailnet and forwards to a local port, so every request
it carries arrives from 127.0.0.1 — the one address Glyph trusts without a login, and the only one
allowed to change the password. Pointed at the normal port, it would have handed every device on
the tailnet the whole app. Requests on this listener are marked by the listener itself (the ASGI
scope, never a header a client could send), and nothing marked is loopback."""
from __future__ import annotations

import contextlib

import uvicorn

_FLAG = "glyph_proxied"


def is_proxied(scope: dict) -> bool:
    return bool(scope.get(_FLAG))


class ProxiedApp:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "lifespan":
            # The main listener owns the lifespan; a second start would boot a second engine.
            while True:
                msg = await receive()
                if msg["type"] == "lifespan.startup":
                    await send({"type": "lifespan.startup.complete"})
                elif msg["type"] == "lifespan.shutdown":
                    await send({"type": "lifespan.shutdown.complete"})
                    return
        scope = dict(scope)
        scope[_FLAG] = True
        await self.app(scope, receive, send)


class _InLoopServer(uvicorn.Server):
    # Runs inside the main server's loop: the signals stay the main server's.
    @contextlib.contextmanager
    def capture_signals(self):
        yield

    def install_signal_handlers(self) -> None:   # uvicorn < 0.29 name, harmless otherwise
        pass


class ServeListener:
    def __init__(self) -> None:
        self._server: _InLoopServer | None = None
        self._task = None

    @property
    def running(self) -> bool:
        return self._server is not None and self._server.started and not self._server.should_exit

    async def _serve(self, server, sock) -> None:
        # uvicorn 0.49 answers a failed startup with sys.exit(1); in a task that SystemExit escapes
        # the event loop and takes the whole Glyph server with it.
        try:
            await server.serve(sockets=[sock])
        except SystemExit as e:
            raise OSError(f"the phone listener could not start (exit {e.code})") from None
        finally:
            sock.close()

    async def start(self, app, port: int) -> None:
        import asyncio
        import socket
        if self.running:
            return
        if self._task is not None:                      # a half-started earlier attempt
            await self.stop()
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", port))              # a busy port fails HERE, before any server
        except OSError:
            sock.close()
            raise
        # log_config=None: building a Config with a log_level re-runs dictConfig and would turn the
        # MAIN server's shared uvicorn loggers down to that level.
        cfg = uvicorn.Config(ProxiedApp(app), lifespan="off", log_config=None, access_log=False)
        self._server = _InLoopServer(cfg)
        self._task = asyncio.get_running_loop().create_task(self._serve(self._server, sock))
        for _ in range(100):
            if self._server.started or self._task.done():
                break
            await asyncio.sleep(0.05)
        if not self._server.started:
            task, self._server, self._task = self._task, None, None
            if not task.done():
                task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                raise OSError("the phone listener did not start within 5 s") from None
            raise OSError("the phone listener stopped while starting")

    async def stop(self) -> None:
        import asyncio
        if self._server is None and self._task is None:
            return
        server, task, self._server, self._task = self._server, self._task, None, None
        if server is not None:
            server.should_exit = True
        if task is None:
            return
        try:
            async with asyncio.timeout(5):
                await task
        except TimeoutError:
            if server is not None:
                server.force_exit = True
            task.cancel()
        except BaseException as e:                     # the task's own ending never escapes stop()
            if isinstance(e, asyncio.CancelledError) and not task.cancelled():
                raise
