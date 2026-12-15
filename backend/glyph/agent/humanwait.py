"""Time spent waiting for a PERSON, which no timeout may count against the work.

Glyph bounds a tool call at `TOOL_TIMEOUT` (180 s) and a shell command at its own `timeout_sec`.
Both clocks are there to stop a hung subprocess. Neither is entitled to measure how long somebody
took to type a password — and asking for one happens *inside* both of them.

Measured on 2026-09-20 from the prompt journal: four prompts withdrawn at 179, 177, 180 and 178
seconds. Each time the run moved on and the next command asked again, so the person answered the
same question repeatedly and none of the answers arrived anywhere.

`waits_for_human` on a tool class already exempts tools that ALWAYS wait (clarify, approvals).
This is for a tool that turns out to be waiting partway through: `shell` mostly runs commands and
must stay bounded, but sometimes it stops and asks — for a password (`_password_for`) or for an
approval (`ApprovalManager.request`, which marks every gate's card at once). Until 2026-10-02 only
the password was marked: that day three `rm -rf` cards ran out the 180 s clock and came back as
"tool 'shell' timed out", for commands that never ran.
"""
from __future__ import annotations

import time
from contextlib import contextmanager
from contextvars import ContextVar


class HumanWait:
    """How long has been spent waiting for a person. Mutated in place, never rebound, so both the
    code that waits and the code that times it out see the same object."""

    def __init__(self) -> None:
        self.since: float | None = None
        self.total = 0.0
        # Counted: concurrent branches of one tool call can wait at the video gate together
        # (offclock.off_the_clock), and the first to get through must not end the others' credit.
        self._depth = 0

    def start(self) -> None:
        self._depth += 1
        if self.since is None:
            self.since = time.monotonic()

    def stop(self) -> None:
        if self._depth:
            self._depth -= 1
        if self._depth == 0 and self.since is not None:
            self.total += time.monotonic() - self.since
            self.since = None

    def elapsed(self) -> float:
        """Including a wait still in progress — someone still thinking is still not the work."""
        return self.total + (time.monotonic() - self.since if self.since is not None else 0.0)


#: The wait being accounted for the call in flight. A ContextVar so it follows the task the loop
#: creates for `tool.run`, and so two runs cannot credit each other's waiting.
current: ContextVar[HumanWait | None] = ContextVar("glyph_human_wait", default=None)


@contextmanager
def waiting_for_person():
    """Mark this stretch as the person's time, not the tool's. Safe with nothing listening."""
    wait = current.get()
    if wait is None:
        yield
        return
    wait.start()
    try:
        yield
    finally:
        wait.stop()
