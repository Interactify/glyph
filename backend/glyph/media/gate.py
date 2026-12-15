"""One readers/writer gate per model server: chat calls read, a media render (video or image) writes.

The router cannot hold the chat model and the video model at once: a video stops the chat model, and
a chat request sent meanwhile hangs in HTTP until the render ends — minutes, past every timeout, with
nothing on screen saying why. So while a video renders (or waits to), Glyph keeps its own chat calls
in its own queue, as "waiting_media", where they are visible and nothing times out. Images work the
same way (2026-10-10): the router swaps GLM out for Qwen-Image as it does for the video model, and the
writer carries its kind, because a chat model may fit beside one kind and not the other.

Exclusive is decided per (server, model): the router serves some chat models beside the video
model and not others (Qwen3.8-Flash-Next fits beside H3 on its own Spark, GLM-5.3-Flash does not),
so a call to a model that fits neither waits for a render nor holds one off — and a call to one that
does not, waits. Only a (server, model) the exclusive check names is gated. The check defaults to "never" and is installed by
discovery once a server is known to serve video; until then `chat()` costs one call of the check and
never suspends — every chat call in Glyph passes through here. One video per server holds either way.
Every chat call is COUNTED all the same, under its model: a model turns exclusive while calls run
on it (video switched on, discovery's first read after boot, the router's per-model flag going
false), and a video must wait for those calls too — the check is asked again each time it looks.

No asyncio.Condition: its lock must be re-acquired to release, and a release that awaits can be
cancelled — a reader that never decrements freezes the server's chat for good. Here every state
change and wake-up is synchronous; only the waiting awaits, and a cancelled waiter undoes its own
counter in `finally`.
"""
from __future__ import annotations

import asyncio
import inspect
import time
import weakref
from contextvars import ContextVar
from typing import Callable, Optional


#: "Has the run this code belongs to been stopped?" — set by the engine for each run, inherited by
#: every task the run starts. A call held here has no stream yet to notice Stop on, and the bounded
#: orchestration calls pass no `should_stop` at all; this is how all of them hear it (llm.complete).
run_stopped: ContextVar[Optional[Callable[[], bool]]] = ContextVar("glyph_video_run_stopped",
                                                                  default=None)

#: The session the run belongs to, set beside `run_stopped`. The video tool names its render with
#: it (`rendering`) and keeps the conversation's copy under it; a tool is otherwise never told which
#: session it serves, and sub-agents inherit this as they inherit the stop flag.
run_session: ContextVar[str] = ContextVar("glyph_video_run_session", default="")


def _never(server_id: str, model: Optional[str] = None, kind: str = "video") -> bool:
    return False


_check: Callable[[str, Optional[str], str], bool] = _never


def _binds(fn: Callable, *args) -> bool:
    try:
        inspect.signature(fn).bind(*args)
        return True
    except (TypeError, ValueError):
        return False


def set_exclusive_check(fn: Optional[Callable[..., bool]]) -> None:
    """Install which (server, model) cannot run chat beside a render of `kind`; `model` None = the
    server's default. A check that takes no kind answers alike for every kind; one that takes only
    the server answers alike for every model too. None restores the default (none)."""
    global _check
    if fn is None:
        _check = _never
    elif _binds(fn, "server", None, "video"):
        _check = fn
    elif _binds(fn, "server", None):
        _check = lambda server_id, model=None, kind="video": fn(server_id, model)    # noqa: E731
    else:
        _check = lambda server_id, model=None, kind="video": fn(server_id)           # noqa: E731


def exclusive(server_id: str, model: Optional[str] = None, kind: str = "video") -> bool:
    """Fails open: a broken check must not stop every chat call in Glyph, so it reads as today."""
    try:
        return bool(_check(server_id, model, kind))
    except Exception:
        return False


class _State:
    __slots__ = ("loop_ref", "readers", "by_model", "writer_active", "writers_waiting",
                 "media_lock", "waiters", "rendering", "kind")

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self.loop_ref = weakref.ref(loop)
        self.readers = 0
        #: Running chat calls per model (None = named none): a video waits only for the models
        #: that cannot run beside it, judged when it looks, not when the call entered.
        self.by_model: dict[Optional[str], int] = {}
        self.writer_active = False
        self.writers_waiting = 0
        self.media_lock = asyncio.Lock()
        self.waiters: set[asyncio.Future] = set()
        self.rendering: Optional[dict] = None
        #: The kind of the writer holding the media lock (rendering or waiting to), else None.
        self.kind: Optional[str] = None

    def busy(self) -> bool:
        return self.writer_active or self.writers_waiting > 0

    def exclusive_readers(self, server_id: str, kind: str) -> bool:
        return any(n > 0 and exclusive(server_id, m, kind) for m, n in list(self.by_model.items()))

    def wake(self) -> None:
        for f in self.waiters:
            if not f.done():
                f.set_result(None)

    async def wait_until(self, ready: Callable[[], bool]) -> None:
        loop = asyncio.get_running_loop()
        while not ready():
            fut = loop.create_future()
            self.waiters.add(fut)
            try:
                await fut
            finally:
                self.waiters.discard(fut)


# Keyed by (loop, server) as model_servers.limiter_for is: TestClient runs each test on a loop of
# its own, and futures or a Lock made on a dead loop must never be handed to a live one.
_states: dict[tuple[int, str], _State] = {}


def _state(server_id: str) -> _State:
    loop = asyncio.get_running_loop()
    key = (id(loop), server_id)
    st = _states.get(key)
    if st is not None and st.loop_ref() is loop:
        return st
    for k in [k for k, s in _states.items() if s.loop_ref() is None]:
        del _states[k]
    st = _states[key] = _State(loop)
    return st


def _find(server_id: str) -> Optional[_State]:
    """The state to REPORT from: the running loop's, or — from a thread with no loop — the live one."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    if loop is not None:
        st = _states.get((id(loop), server_id))
        return st if st is not None and st.loop_ref() is loop else None
    for (_, sid), st in list(_states.items()):
        if sid == server_id and st.loop_ref() is not None:
            return st
    return None


def waiting(server_id: str, model: Optional[str] = None) -> Optional[str]:
    """The kind ("video", "image") a chat call for `model` on this server would wait for now — a
    render of it holds or awaits the server and the model cannot run beside it — else None."""
    st = _find(server_id)
    if st is None or not st.busy() or st.kind is None:
        return None
    return st.kind if exclusive(server_id, model, st.kind) else None


def any_waiting() -> bool:
    """A render holding or awaiting any server, on any live loop — for a clock that cannot tell which server
    the work it times runs on (the autopilot's wait for a fix), and so stops for every render."""
    return any(st.loop_ref() is not None and (st.writer_active or st.writers_waiting > 0)
               for st in list(_states.values()))


def rendering(server_id: str) -> Optional[dict]:
    """`{"session_id", "started_at", "kind"}` of the render on this server, or None."""
    st = _find(server_id)
    return dict(st.rendering) if st is not None and st.rendering is not None else None


class chat:
    """`async with chat(server_id, model):` — a reader. Waits while a video holds or awaits the
    server, unless `model` runs beside the video there."""
    __slots__ = ("server_id", "model", "_st")

    def __init__(self, server_id: str, model: Optional[str] = None) -> None:
        self.server_id = server_id
        self.model = model
        self._st: Optional[_State] = None

    async def __aenter__(self) -> None:
        st = _state(self.server_id)
        # Free unless a render holds or awaits the server AND this model cannot run beside its kind.
        await st.wait_until(lambda: not st.busy() or st.kind is None
                            or not exclusive(self.server_id, self.model, st.kind))
        st.readers += 1
        st.by_model[self.model] = st.by_model.get(self.model, 0) + 1
        self._st = st
        return None

    async def __aexit__(self, *exc) -> bool:
        st, self._st = self._st, None
        if st is not None:
            st.readers -= 1
            n = st.by_model.get(self.model, 0) - 1
            if n > 0:
                st.by_model[self.model] = n
            else:
                st.by_model.pop(self.model, None)
            st.wake()
        return False


class media:
    """`async with media(server_id, kind, session_id=...):` — the writer, one per server whatever its
    kind (an image waits for a video on the same server, and the reverse). On a server exclusive for
    `kind` it waits for the running chat calls of every model that cannot run beside it, and blocks
    new ones from the moment it starts waiting; calls to a model that can are never in its way."""
    __slots__ = ("server_id", "kind", "session_id", "_st", "_wrote", "_locked")

    def __init__(self, server_id: str, kind: str, session_id: str = "") -> None:
        self.server_id = server_id
        self.kind = kind
        self.session_id = session_id
        self._st: Optional[_State] = None
        self._wrote = False
        self._locked = False

    def behind_another_render(self) -> bool:
        """True while this writer waits for another render's turn on the server, not for chat."""
        st = _find(self.server_id)
        return st is not None and not self._locked and st.media_lock.locked()

    async def __aenter__(self) -> None:
        st = _state(self.server_id)
        await st.media_lock.acquire()
        self._locked = True
        st.kind = self.kind
        try:
            if exclusive(self.server_id, None, self.kind):
                st.writers_waiting += 1
                try:
                    await st.wait_until(lambda: not st.exclusive_readers(self.server_id, self.kind)
                                        and not st.writer_active)
                finally:
                    st.writers_waiting -= 1
                    st.wake()
                st.writer_active = True
                self._wrote = True
            st.rendering = {"session_id": self.session_id, "started_at": time.time(), "kind": self.kind}
        except BaseException:
            self._locked = False
            st.kind = None
            st.media_lock.release()
            raise
        self._st = st
        return None

    async def __aexit__(self, *exc) -> bool:
        st, self._st = self._st, None
        if st is not None:
            if self._wrote:
                st.writer_active = False
                self._wrote = False
            st.rendering = None
            st.kind = None
            st.wake()
            self._locked = False
            st.media_lock.release()
        return False


def video(server_id: str, session_id: str = "") -> media:
    """The video writer: `media(server_id, "video", session_id)`."""
    return media(server_id, "video", session_id)


def _reset_for_tests() -> None:
    _states.clear()
