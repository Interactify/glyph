"""Time a run spends queued at the video gate, which no bound on its work may count.

A `full` video holds its model server for about six minutes, and every chat call on that server
waits at `glyph.media.gate` meanwhile — inside `llm.complete`, which is inside every bound
Glyph puts around model work: a 20 s router call, a 240 s coordinator turn, the 180 s tool clock, a
research sub-question's 180 s of allowed silence, a 600 s judge. Each of them would have fired on a
call that had not started yet, and said "too slow" about a model that was never asked.

Two kinds of clock, two ways to stop them:

* `bounded(seconds)` replaces `asyncio.timeout` around model work. It registers itself, and
  `off_the_clock()` takes it off its deadline for the length of the wait, then puts back exactly
  what was left. A bound still fires on a model that is slow once it runs.
* A clock read by polling (the tool clock's `HumanWait`, research's inactivity watchdog) is given
  the stretch the same way: `HumanWait` is credited, and a `register`ed clock is paused.

`off_the_clock()` is entered only by `llm.complete`, and only while a video holds the call's
server. A person's wait keeps `humanwait.waiting_for_person()`: pausing an outer bound for a person
is a different decision, not taken here.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from typing import Protocol

from glyph.agent import humanwait


class Pausable(Protocol):
    def pause(self) -> None: ...
    def resume(self) -> None: ...


#: Every clock running around the code in flight, outermost first. A ContextVar so it follows the
#: tasks a bounded call spawns (sub-agents, concurrent branches), and so two runs never pause each
#: other's clocks.
_clocks: ContextVar[tuple] = ContextVar("glyph_offclock_clocks", default=())


@contextmanager
def register(clock: Pausable):
    """Put `clock` under every gate wait in this block (and in the tasks it starts)."""
    token = _clocks.set(_clocks.get() + (clock,))
    try:
        yield clock
    finally:
        _clocks.reset(token)


class _PausedTimeout:
    """An entered `asyncio.Timeout`, taken off its deadline while any call under it is held.
    Counted, not flagged: concurrent branches of one turn can all be held at once, and the bound
    resumes only when the last of them gets through."""

    __slots__ = ("_t", "_depth", "_left")

    def __init__(self, t: asyncio.Timeout) -> None:
        self._t = t
        self._depth = 0
        self._left: float | None = None

    def pause(self) -> None:
        self._depth += 1
        if self._depth != 1:
            return
        when = self._t.when()
        if when is None or self._t.expired():
            return
        try:
            self._left = max(when - asyncio.get_running_loop().time(), 0.0)
            self._t.reschedule(None)
        except RuntimeError:         # already left (a branch outlived the block that bounded it)
            self._left = None

    def resume(self) -> None:
        if self._depth == 0:
            return
        self._depth -= 1
        if self._depth or self._left is None:
            return
        left, self._left = self._left, None
        try:
            self._t.reschedule(asyncio.get_running_loop().time() + left)
        except RuntimeError:
            pass


@asynccontextmanager
async def bounded(seconds: float | None):
    """`asyncio.timeout(seconds)` that does not run while a call under it waits at the video gate.
    Raises TimeoutError exactly as `asyncio.timeout` does."""
    async with asyncio.timeout(seconds) as t:
        with register(_PausedTimeout(t)):
            yield t


@contextmanager
def off_the_clock():
    """Mark this stretch as queueing behind a video: every clock around it stops until it ends.
    Never raises from a clock — a broken one must not stop the chat call it surrounds."""
    clocks = _clocks.get()
    paused = []
    for c in clocks:
        try:
            c.pause()
            paused.append(c)
        except Exception:            # noqa: BLE001
            pass
    wait = humanwait.current.get()
    if wait is not None:
        wait.start()
    try:
        yield
    finally:
        if wait is not None:
            wait.stop()
        for c in reversed(paused):
            try:
                c.resume()
            except Exception:        # noqa: BLE001
                pass
