"""A tool's way to say how far it has got while it is still running ("step 12/40").

`_dispatch` sets `current` around ONE tool call to a reporter bound to that call's id, so a tool just
calls `report(...)` and needs no wiring from the engine. Outside a run it is a no-op. The same
mechanism as `humanwait.current`: a ContextVar follows the task `_run_bounded_by_work` creates for
`tool.run`, so two runs cannot report into each other's rows.
"""
from __future__ import annotations

from contextvars import ContextVar
from typing import Callable, Optional

current: ContextVar[Optional[Callable[[str], None]]] = ContextVar("glyph_tool_progress", default=None)
# The id of the tool call `_dispatch` is running, set beside `current`. A sub-agent the `delegate`
# tool starts carries it, so a client can show the call and the sub-agent it started as one line.
call_id: ContextVar[Optional[str]] = ContextVar("glyph_tool_call_id", default=None)


def report(text: str) -> None:
    fn = current.get()
    if fn is None:
        return
    try:
        fn(text)
    except Exception:
        pass            # progress is a courtesy: it must never fail the tool that reports it
