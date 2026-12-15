"""Awaiting something that starts an OS process, without leaking the process.

`chromium.launch()` and `async_playwright().start()` both start a process BEFORE the coroutine you
awaited returns, and both keep it when the awaiting coroutine is cancelled. Awaiting either directly
under `asyncio.wait_for` is what leaks: the caller is raised at, the process lives on, and the
attribute that would have owned it stays None — so the next call starts another.

This lived inside the host search launcher (since removed), where it was written and measured. `browser.py` — the browser the
agent itself drives — never got it, and five days later the machine held two orphaned Chromium
families belonging to the Glyph server, one alive 23 h 56 m having never opened a page. One helper
now, imported by both, so the two cannot drift apart again.
"""
from __future__ import annotations

import asyncio
from typing import Any, Awaitable, Callable


async def reapable(coro: Awaitable[Any], shut: Callable[[Any], Awaitable[None]],
                   timeout: float) -> Any:
    """Await `coro` under `timeout`, and close whatever it produced if we stop waiting.

    Shielded so the work itself is never cancelled — a half-started browser is worse than a fully
    started one — and reaped on ANY way out. `CancelledError` is a BaseException, so a
    `TimeoutError`-only handler misses an outer cancel (a tool timeout, a watchdog, shutdown) and
    re-leaks exactly what this exists to prevent. Measured before that widening: an outer cancel
    gave `launched=1 closed=0`; after it, `closed=1`.
    """
    task = asyncio.ensure_future(coro)

    def _reap(t: "asyncio.Task") -> None:
        if t.cancelled() or t.exception() is not None:
            return                                    # nothing was produced to close

        async def _shut() -> None:
            try:
                await shut(t.result())
            except Exception:
                pass                                  # a reap that fails must not raise into nowhere
        asyncio.get_running_loop().create_task(_shut())

    try:
        # `asyncio.timeout`, not `wait_for`: on 3.11 `wait_for` returns the result when a cancel lands
        # as the launch completes (gh-86296), handing the caller a process it was told to drop.
        async with asyncio.timeout(timeout):
            return await asyncio.shield(task)
    except BaseException:
        task.add_done_callback(_reap)
        raise
