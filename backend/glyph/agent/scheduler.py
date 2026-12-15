"""Cron scheduler — fires recurring tasks into the queue on an interval or a rhythm.

Each fire creates a fresh session in the cron's project and enqueues the task,
so scheduled work shows up as new sessions the user can inspect. The loop is a
thin wrapper around ``tick(now)``, which is pure and unit-testable.

A cron with an empty `schedule_json` is an interval cron and behaves exactly as it always did. One
with a rhythm (knowledge/rhythm.py — words the person said, parsed in code) is scheduled at its next
LOCAL fire after each run. Either way the next run is computed from now, so a schedule missed while
the server was down fires once and never as a burst. What a fire MAKES is `WORK_RUNS[cron.work]`.
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass
from typing import Callable

from glyph.knowledge.rhythm import Rhythm, next_fire

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class WorkRun:
    """How a fire becomes a run: its session kind, whether nobody is watching it, and its task."""
    kind: str
    unattended: bool
    task: Callable[[dict], str]
    title: Callable[[dict], str]


#: `work` -> how its run is made. "task" is today's cron: kind `scheduled`, NOT unattended (marking
#: it so would auto-approve risky commands in a task the person wrote — a change of consent), the
#: task text as given.
WORK_RUNS: dict[str, WorkRun] = {
    "task": WorkRun(kind="scheduled", unattended=False, task=lambda c: c["task_text"],
                    title=lambda c: f"⏰ {c['task_text'][:40]}"),
}


def next_run_after(cron: dict, now: float) -> float:
    """When a cron fires next after `now`: its rhythm's next local time, else now + its interval."""
    sj = (cron.get("schedule_json") or "").strip()
    if not sj:
        return now + cron["interval_seconds"]              # an interval cron: exactly as before
    try:
        return next_fire(Rhythm.from_json(sj), now)
    except (ValueError, KeyError, TypeError):
        # An unreadable rhythm must not fire on every tick: an hour, or its interval if longer.
        return now + max(3600, int(cron.get("interval_seconds") or 0))


#: The digest is looked at most this often (seconds).
DIGEST_CHECK_S = 300.0


def _glyph_project_dir(project_id: str) -> str:
    import os
    from glyph import config
    return os.path.join(config.GLYPH_HOME, "projects", project_id)


class Scheduler:
    def __init__(self, db, engine, poll_seconds: float = 5.0, *,
                 archive_days=None, sweep_interval: float = 86400.0,
                 project_dir=None, tz=None):
        self.db = db
        self.engine = engine
        self.poll_seconds = poll_seconds
        self.archive_days = archive_days or (lambda: 0)  # () -> int; 0 = disabled
        self.sweep_interval = sweep_interval
        self._next_sweep = 0.0  # 0 → first loop sweeps immediately (on startup)
        self._task: asyncio.Task | None = None
        #: project id -> the project's Glyph dir (the ledger, the check log, the digest state).
        self.project_dir = project_dir or _glyph_project_dir
        #: The person's time zone; None is this machine's local time.
        self.tz = tz
        self._next_digest = 0.0

    async def tick(self, now: float) -> None:
        for cron in await self.db.list_enabled_crons():
            if cron["next_run"] is None or cron["next_run"] > now:
                continue
            await self.fire(cron, now)

    async def fire(self, cron: dict, now: float, *, reschedule: bool = True) -> str:
        """One run of `cron`, now. `reschedule=False` is "Run now": the schedule is left as it is."""
        work = WORK_RUNS.get(cron.get("work") or "task")
        if work is None:
            # A kind that no longer exists (the `ideas` / `survey` rhythms filled the Improve board,
            # which is gone). Never run it as a plain task: its task_text was never written as one.
            # Switched off rather than left due, or it is skipped (and logged) on every tick forever.
            log.warning("cron %s: work %r no longer exists — switched off", cron.get("id"), cron.get("work"))
            await self.db.set_cron_enabled(cron["id"], False)
            return ""
        session_id = uuid.uuid4().hex
        # Its own kind: nobody is in this conversation when it runs, and what treats a run
        # differently for that (a second opinion is never spent on one) reads the kind.
        await self.db.create_session(session_id, cron["project_id"], work.title(cron), kind=work.kind)
        if work.unattended:
            # Before the enqueue: the run must never see a moment where a question would wait.
            await self.engine.set_unattended(session_id, True)
        # The fresh session runs with the project's role + memory (engine._run), but has no
        # prior turns — a cron's task_text must be self-contained (nothing to "continue from").
        await self.engine.enqueue(session_id, cron["project_id"], work.task(cron))
        next_run = next_run_after(cron, now) if reschedule else cron.get("next_run")
        await self.db.update_cron_after_fire(cron["id"], last_run=now, next_run=next_run)
        return session_id

    async def maybe_sweep(self, now: float) -> list[str]:
        """Archive stale agent skills, at most once per sweep_interval. Disabled when
        archive_days() <= 0. Sweeps every project (each store also covers the global dir;
        the redundant global passes are idempotent)."""
        if now < self._next_sweep:
            return []
        self._next_sweep = now + self.sweep_interval
        days = self.archive_days()
        if days <= 0:
            return []
        archived: list[str] = []
        # The hidden No-project project too: its chats learn skills like any other project's.
        for proj in await self.db.list_projects(include_hidden=True):
            try:
                archived += self.engine.store_factory(proj["id"]).archive_stale(days)
            except Exception:
                import traceback
                traceback.print_exc()
        if archived:
            print(f"Glyph: arkiverede {len(archived)} ubrugte skills: {archived}")
        return archived

    async def maybe_digest(self, now: float) -> list[str]:
        """The digest of the night (improve/digest.py): checked at most every DIGEST_CHECK_S; for
        each project, at the first check after DIGEST_HOUR local time, once per local calendar day.
        A quiet night posts nothing — but the day is still decided and the window still moves, so
        the next digest counts only what came after. Returns the project ids notified."""
        if now < self._next_digest:
            return []
        self._next_digest = now + DIGEST_CHECK_S
        from datetime import datetime, timezone
        from glyph.improve.digest import (DigestState, digest_for, digest_zone, due, render_digest,
                                          window_start)
        # The server's zone, named in the digest (`digest_zone`): the rule a rhythm is scheduled by.
        zone = digest_zone(self.tz)
        local = datetime.fromtimestamp(now, tz=zone)
        until_dt = datetime.fromtimestamp(now, tz=timezone.utc)
        until = until_dt.isoformat(timespec="seconds")
        sent: list[str] = []
        for proj in await self.db.list_projects():
            pdir = self.project_dir(proj["id"])
            state = DigestState(pdir)
            try:
                known = state.load()
                if not due(local, known):
                    continue
                since = window_start(str(known.get("last_digest_at") or ""), until_dt)
                d = digest_for(pdir, since=since, until=until, tz=zone)
                if d.has_news:
                    await self.db.add_notification(uuid.uuid4().hex, proj["id"], "digest",
                                                   f"Since {d.since_local}: {d.headline}",
                                                   render_digest(d, zone))
                    sent.append(proj["id"])
                state.update(last_digest_at=until, last_digest_day=local.date().isoformat())
            except Exception:
                import traceback
                traceback.print_exc()
        return sent

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            self._task = None

    async def _loop(self) -> None:
        while True:
            try:
                await self.tick(time.time())
            except Exception:
                import traceback
                traceback.print_exc()
            try:
                await self.maybe_sweep(time.time())
            except Exception:
                import traceback
                traceback.print_exc()
            # No nightly digest: it is news about the Improve board, which no screen opens since
            # 2026-11-28 (docs/superpowers/specs/2026-11-28-project-page-cleanup-design.md).
            await asyncio.sleep(self.poll_seconds)
