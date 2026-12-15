"""The Steward daemon — the missing wire that turns the manual, self-capping autopilot into a
continuous, self-directed SHIFT. A crash-proof background loop (mirrors github/poller.py) that, for each
project the user opted into (`project_steward.enabled`), starts an autopilot shift whenever its cadence
is due — and, auto-starting at boot, RESUMES shifts after a restart (which the volatile autopilot row
otherwise leaves paused).

Injected deps (testable without the real engine/scheduler): `db`, `start_shift(project_id)->awaitable`
(= server `_start_autopilot_shift`), `is_running(project_id)->bool` (= `pid in _autopilot_tasks`),
`now()->float` (wall clock; injectable for tests), and an optional `log(project_id, text)`."""
from __future__ import annotations

import asyncio
import time

#: cadence label → seconds between shifts. 'continuous' restarts soon after a shift idles so the board
#: never sits empty for long; 'off' is filtered out before we get here.
CADENCE_SECONDS = {
    "continuous": 15 * 60,
    "hourly": 60 * 60,
    "every_6h": 6 * 60 * 60,
    "daily": 24 * 60 * 60,
}


def cadence_interval(cadence: str) -> int | None:
    return CADENCE_SECONDS.get(cadence or "off")


class StewardDaemon:
    def __init__(self, db, *, start_shift, is_running, now=time.time, log=None, poll_seconds: float = 60):
        self.db = db
        self._start_shift = start_shift
        self._is_running = is_running
        self._now = now
        self._log = log
        self.poll_seconds = poll_seconds
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        if not self._task:
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            self._task = None

    async def _loop(self) -> None:
        while True:                                          # crash-proof: one bad tick never kills the loop
            try:
                await self.tick(self._now())
            except asyncio.CancelledError:
                raise
            except Exception as e:
                print(f"Glyph steward: tick error: {e}")
            await asyncio.sleep(self.poll_seconds)

    async def tick(self, now: float) -> list[str]:
        """Start a shift for every enabled project whose cadence is due and that isn't already running.
        Returns the project ids started (for tests)."""
        started: list[str] = []
        for s in await self.db.list_enabled_stewards():
            pid = s["project_id"]
            interval = cadence_interval(s.get("cadence"))
            if interval is None:                             # 'off' / unknown → skip
                continue
            if (s.get("next_shift_at") or 0) > now:          # not due yet
                continue
            if self._is_running(pid):                        # a shift is still running → wait for it
                continue
            # Schedule the NEXT shift first, so a failed/instant shift doesn't hot-loop this project.
            await self.db.set_steward(pid, last_shift_at=now, next_shift_at=now + interval)
            try:
                res = await self._start_shift(pid)
            except Exception as e:
                res = {"ok": False, "error": str(e)}
            if res.get("ok"):
                started.append(pid)
                if self._log:
                    self._log(pid, f"🕒 Steward shift started (cadence: {s.get('cadence')})")
            elif self._log:
                self._log(pid, f"🕒 Steward: couldn't start a shift now ({res.get('error')}) — "
                               f"will retry next cadence", )
        return started
