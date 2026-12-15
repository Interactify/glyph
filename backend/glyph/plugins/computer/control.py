"""Who may operate which app, and when: the per-conversation grants, the one lease, and Stop.

One `Controller` per Glyph, on the host (`server.computer_controller`, built by lifecycle.py). It
owns the driver connection — a dedicated `McpManager` holding only Cua Driver, never the host's
(decision D1) — and:

- the GRANTS (D9): per session, the apps the person allowed on the card, keyed on the casefolded
  bundle id the driver reported. In memory only: after a restart the person is asked again.
- the LEASE (D8): one conversation operates at a time, as the driver's own guidance asks ("keep one
  controller for a shared desktop"). The lease is also what the status line reports: `● operating
  <App>` is emitted when a session takes it and cleared ("") when it is dropped — by `done`, by the
  end of the run, by Stop — so the line is never shown without a live driver session behind it.
- STOP (D13): `halt` cancels the session's driver call in flight, closes the connection (killing
  Glyph's `cua-driver mcp` child — the MCP SDK sends no cancel notification, so closing is the only
  way to stop waiting on the far side), refuses every further call in that run, and clears the
  status. An action the daemon already received may still complete; the tool keeps actions short.
"""
from __future__ import annotations

import asyncio
import contextlib
import inspect
import uuid
from typing import Any, Awaitable, Callable, Optional

from glyph.agent import events as ev
from glyph.plugins.computer.client import AppRow, CuaClient, DriverError

SERVER = "cua-driver"
STOPPED = "Stopped — the person pressed Stop; nothing more is sent to the app in this run."


class Halted(RuntimeError):
    """This session was stopped; nothing more goes to the driver in this run."""


class LeaseHeld(RuntimeError):
    """Another conversation is operating an app."""


def session_ended(e: BaseException) -> bool:
    """The driver ended the connection's implicit session (it sat idle past the driver's TTL) and
    rejected the call: "session 'mcp-…' has ended; tool call '…' was rejected"."""
    text = str(e)
    return isinstance(e, DriverError) and "has ended" in text and "was rejected" in text


def question_for(app: str) -> str:
    return f"Glyph wants to see and operate {app} — allow for this session?"


async def _maybe_await(value):
    return await value if inspect.isawaitable(value) else value


class Controller:
    def __init__(self, *, manager_factory: Optional[Callable[[], Any]],
                 ensure_daemon: Optional[Callable[[], Awaitable[None]]],
                 driver_bundle: Callable[[], Optional[str]] = lambda: None) -> None:
        self._manager_factory = manager_factory
        self._ensure_daemon = ensure_daemon
        #: Cua Driver's own bundle id, read from the installed app (refused as a target).
        self.driver_bundle = driver_bundle
        self._manager = None
        self._client: Optional[CuaClient] = None
        self._connect_lock: Optional[asyncio.Lock] = None
        self._grants: dict[str, dict[str, AppRow]] = {}
        self._lease: Optional[tuple[str, AppRow]] = None
        self._inflight: dict[str, asyncio.Task] = {}
        self._halted: set[str] = set()
        self._emit: dict[str, Callable] = {}
        self._background: set[asyncio.Task] = set()

    # ---- binding ---------------------------------------------------------------------------
    def bind(self, sid: str, emit: Callable) -> None:
        """A run of `sid` starts: this is where its status goes. A Stop pressed while no run was
        going (an idle session) must not refuse the next run, so the halt is cleared here too."""
        self._emit[sid] = emit
        self._halted.discard(sid)

    def _say(self, sid: str, app: str) -> None:
        emit = self._emit.get(sid)
        if emit is None:
            return
        try:
            emit(ev.ComputerStatus(app=app))
        except Exception:                               # noqa: BLE001 — telling never breaks Stop
            pass

    # ---- the connection --------------------------------------------------------------------
    async def client(self, sid: str) -> CuaClient:
        """The driver client, connected on first use: start the daemon if it is not running, build
        the dedicated manager, connect, and start this conversation's driver session."""
        if sid in self._halted:
            raise Halted(STOPPED)
        if self._connect_lock is None:
            self._connect_lock = asyncio.Lock()
        async with self._connect_lock:
            if self._client is None:
                if self._manager_factory is None or self._ensure_daemon is None:
                    raise DriverError("Cua Driver is not set up in this Glyph")
                await self._ensure_daemon()
                mgr = await _maybe_await(self._manager_factory())
                await mgr.connect_all()
                state = next((s for s in mgr.status() if s["name"] == SERVER), None)
                if state is None or state["state"] != "connected":
                    err = (state or {}).get("error") or "no connection"
                    with contextlib.suppress(Exception):
                        await mgr.shutdown()
                    raise DriverError(f"Cua Driver did not connect: {err}")
                self._manager = mgr
                self._client = CuaClient(mgr, SERVER)
                # The connection's own (implicit) driver session. A NAMED session is refused by the
                # real driver ("session is not available to this transport", live test 2026-09-26),
                # and actions that do not repeat a label use the implicit one anyway. Optional per
                # the driver; a failure here does not stop the work.
                with contextlib.suppress(DriverError):
                    await self._client.start_session()
            client = self._client
        if sid in self._halted:
            raise Halted(STOPPED)
        return client

    # ---- grants ----------------------------------------------------------------------------
    def granted(self, sid: str, bundle_id: str) -> bool:
        return (bundle_id or "").casefold() in self._grants.get(sid, {})

    async def ask(self, sid: str, app: AppRow, *, emit: Callable, approvals) -> bool:
        """The card: 'Glyph wants to see and operate <App> — allow for this session?'. Waits for
        the person; Stop denies it (the engine's deny_session). A yes is recorded for the session."""
        if approvals is None:
            return False
        cid = uuid.uuid4().hex
        emit(ev.AppAccessRequested(id=cid, app=app.name, bundle_id=app.bundle_id,
                                   question=question_for(app.name)))
        answer = await approvals.request(cid)
        if answer is True and sid not in self._halted:
            self._grants.setdefault(sid, {})[app.bundle_id.casefold()] = app
            return True
        return False

    def forget(self, sid: str) -> None:
        """The session is deleted: its grants go with it."""
        self._grants.pop(sid, None)

    # ---- the lease -------------------------------------------------------------------------
    def lease_blocks(self, sid: str) -> Optional[str]:
        """Why `sid` may not operate now (another conversation holds the lease), or None."""
        if self._lease is not None and self._lease[0] != sid:
            return f"Glyph is operating {self._lease[1].name} in another conversation"
        return None

    def take_lease(self, sid: str, app: AppRow) -> None:
        why = self.lease_blocks(sid)
        if why:
            raise LeaseHeld(why)
        if sid in self._halted:
            raise Halted(STOPPED)
        held = self._lease
        self._lease = (sid, app)
        if held is None or held[1].bundle_id != app.bundle_id:
            self._say(sid, app.name)

    def drop_lease(self, sid: str) -> bool:
        if self._lease is not None and self._lease[0] == sid:
            self._lease = None
            self._say(sid, "")
            return True
        return False

    def operating(self) -> list[dict]:
        return ([{"session_id": self._lease[0], "app": self._lease[1].name}]
                if self._lease is not None else [])

    # ---- running driver work ---------------------------------------------------------------
    async def run(self, sid: str, coro_fn: Callable[[], Awaitable[Any]]) -> Any:
        """Run one piece of driver work for `sid` as a task Stop can cancel. Raises `Halted` when
        the session was stopped, before or during.

        An ended driver session is replaced once: the connection is closed, `coro_fn` runs again on
        a new one (a new connection is a new implicit session — the way the first one was made), and
        a second ending is reported as it is. Sending it again is safe because the driver REJECTED
        the call: nothing of it ran."""
        try:
            return await self._run_once(sid, coro_fn)
        except DriverError as e:
            if not session_ended(e):
                raise
            await self._drop_connection()
            return await self._run_once(sid, coro_fn)

    async def _drop_connection(self) -> None:
        if self._connect_lock is None:
            self._connect_lock = asyncio.Lock()
        async with self._connect_lock:
            mgr, self._manager, self._client = self._manager, None, None
        if mgr is not None:
            await self._close(mgr)

    async def _run_once(self, sid: str, coro_fn: Callable[[], Awaitable[Any]]) -> Any:
        if sid in self._halted:
            raise Halted(STOPPED)
        task = asyncio.ensure_future(coro_fn())
        self._inflight[sid] = task
        try:
            return await task
        except asyncio.CancelledError:
            me = asyncio.current_task()
            if task.cancelled() and sid in self._halted and not (me and me.cancelling()):
                raise Halted(STOPPED) from None
            task.cancel()
            raise
        finally:
            if self._inflight.get(sid) is task:
                del self._inflight[sid]

    def halt(self, sid: str) -> None:
        """Stop (sync — called from `Engine.request_stop`): cancel the call in flight, refuse every
        further call in this run, clear the status, and close the driver connection when this
        session held the lease."""
        self._halted.add(sid)
        task = self._inflight.pop(sid, None)
        if task is not None and not task.done():
            task.cancel()
        held = self.drop_lease(sid)
        if not held:
            self._say(sid, "")
        if held or (task is not None and self._lease is None):
            self._close_connection()

    def _close_connection(self) -> None:
        mgr, self._manager, self._client = self._manager, None, None
        if mgr is None:
            return
        try:
            t = asyncio.get_running_loop().create_task(self._close(mgr))
        except RuntimeError:
            return
        self._background.add(t)
        t.add_done_callback(self._background.discard)

    @staticmethod
    async def _close(mgr) -> None:
        with contextlib.suppress(Exception):
            await mgr.close_named([SERVER])
        with contextlib.suppress(Exception):
            await mgr.shutdown()

    async def done(self, sid: str) -> None:
        """The model said it is finished with the app: stop showing it as operated. The grant
        stays for the conversation."""
        self.drop_lease(sid)

    async def release(self, sid: str) -> None:
        """The run ended, whatever ended it: drop the lease and the status, and forget the run's halt.
        The grants stay for the conversation (D9). The driver session is the connection's, and ends
        with it (`shutdown`, or Stop's close)."""
        self.drop_lease(sid)
        task = self._inflight.pop(sid, None)
        if task is not None and not task.done():
            task.cancel()
        self._halted.discard(sid)
        self._emit.pop(sid, None)

    async def shutdown(self) -> None:
        for sid in list(self._emit):
            with contextlib.suppress(Exception):
                await self.release(sid)
        self._lease = None
        client = self._client
        mgr, self._manager, self._client = self._manager, None, None
        if client is not None:
            with contextlib.suppress(Exception):
                async with asyncio.timeout(5):
                    await client.end_session()
        if mgr is not None:
            await self._close(mgr)
        for t in list(self._background):
            with contextlib.suppress(BaseException):
                await t
