"""Tracks long-running background processes (e.g. dev servers) the agent starts,
so the user can see and stop them — and so none are left running when Glyph closes."""
from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import uuid

from glyph import config
from glyph.procgroup import command_shell


def _group_alive(pgid: int | None) -> bool:
    """True while any process remains in `pgid` (excluding Glyph's own group)."""
    if not pgid or pgid <= 0 or pgid == os.getpgrp():
        return False
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _command_line(pid: int, fallback: str) -> str:
    """Full command line for `pid` when readable, else `fallback`."""
    try:
        out = subprocess.run(["ps", "-o", "command=", "-p", str(pid)],
                             capture_output=True, text=True, timeout=2).stdout.strip()
        return out or fallback
    except (OSError, subprocess.SubprocessError):
        return fallback


class ProcessManager:
    def __init__(self, db, broadcast):
        self.db = db
        self.broadcast = broadcast          # (dict) -> None
        self._procs: dict[str, dict] = {}   # id -> tracked process metadata
        self._watchers: set[asyncio.Task] = set()
        self._poll_interval: float = 0.5

    def _log_dir(self) -> str:
        d = os.path.join(config.GLYPH_HOME, "process_logs")
        os.makedirs(d, exist_ok=True)
        return d

    async def _emit(self, event: str, id: str) -> None:
        row = await self.db.get_process(id)
        if row is not None:
            self.broadcast({"type": "process", "event": event, "process": row})

    async def start(self, command, cwd, project_id, session_id, env=None) -> dict:
        id = uuid.uuid4().hex
        log_path = os.path.join(self._log_dir(), f"{id}.log")
        proc_env = {**os.environ, **(env or {})}
        log = open(log_path, "wb")
        try:
            proc = await asyncio.create_subprocess_shell(
                command, stdout=log, stderr=asyncio.subprocess.STDOUT,
                cwd=cwd, env=proc_env, start_new_session=True, executable=command_shell())
        except Exception:
            log.close()
            raise
        # pgid == pid: start_new_session=True makes the child its own process-group leader
        self._procs[id] = {"proc": proc, "pgid": proc.pid, "log_path": log_path, "log": log, "kind": "local"}
        await self.db.add_process(id, project_id, session_id, command, cwd, proc.pid, log_path)
        await self._emit("start", id)
        task = asyncio.create_task(self._watch(id, proc, proc.pid, log))
        self._watchers.add(task)
        task.add_done_callback(self._watchers.discard)
        return {"id": id, "pid": proc.pid, "log_path": log_path}

    async def adopt_detached(self, pid: int, name: str, mark: str,
                             project_id: str = "", session_id: str = "", cwd: str = "") -> dict | None:
        """Track a detached process that escaped its shell process group (found by GLYPH_RUN mark)
        so it still appears in the Processes tab and can be stopped there."""
        if not pid or pid <= 0 or not mark:
            return None
        try:
            pgid = os.getpgid(pid)
        except OSError:
            pgid = None
        for e in self._procs.values():
            if e.get("pid") == pid or (pgid and e.get("pgid") == pgid):
                return None
        id = uuid.uuid4().hex
        cmd = await asyncio.to_thread(_command_line, pid, name)
        self._procs[id] = {
            "pid": pid, "pgid": pgid, "mark": mark,
            "log_path": "", "log": None, "kind": "local", "detached": True,
        }
        await self.db.add_process(id, project_id, session_id, cmd, cwd, pid, "", kind="local")
        await self._emit("start", id)
        task = asyncio.create_task(self._watch_detached(id, pid, mark))
        self._watchers.add(task)
        task.add_done_callback(self._watchers.discard)
        return {"id": id, "pid": pid, "log_path": ""}

    async def _watch(self, id, proc, pgid: int, log) -> None:
        try:
            await proc.wait()
            # A command that backgrounds a child (`python3 -m http.server 8000 & sleep 2`) lets
            # its wrapper shell exit while the child keeps running in the same process group.
            # Keep the row "running" (and stoppable in the Processes tab) until the whole group ends.
            while id in self._procs and _group_alive(pgid):
                await asyncio.sleep(self._poll_interval)
        finally:
            try:
                log.close()
            except Exception:
                pass
            if self._procs.pop(id, None) is not None:  # natural exit (not a manual stop)
                await self.db.set_process_status(id, "exited", exit_code=proc.returncode)
                await self._emit("exit", id)

    async def _watch_detached(self, id: str, pid: int, mark: str) -> None:
        from glyph import leftovers
        try:
            while id in self._procs:
                alive = await asyncio.to_thread(lambda: leftovers._alive(pid) and leftovers.carries(pid, mark))
                if not alive:
                    break
                await asyncio.sleep(self._poll_interval)
        finally:
            if self._procs.pop(id, None) is not None:
                await self.db.set_process_status(id, "exited", exit_code=None)
                await self._emit("exit", id)

    async def stop(self, id) -> bool:
        entry = self._procs.pop(id, None)
        if entry is None:
            return False
        if entry.get("detached"):
            from glyph import leftovers
            await asyncio.to_thread(leftovers.stop, [entry["pid"]], entry["mark"])
            await self.db.set_process_status(id, "stopped", exit_code=None)
            await self._emit("stop", id)
            return True
        pgid = entry["pgid"]
        proc = entry["proc"]
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(pgid, sig)
            except ProcessLookupError:
                break
            # Wait for BOTH the leader shell AND any backgrounded children in the process group.
            deadline = loop.time() + 2.0
            while True:
                if proc.returncode is None:
                    try:
                        async with asyncio.timeout(0.05):
                            await proc.wait()
                    except asyncio.TimeoutError:
                        pass
                if proc.returncode is not None and not _group_alive(pgid):
                    break
                if loop.time() >= deadline:
                    break
                await asyncio.sleep(0.05)
            if proc.returncode is not None and not _group_alive(pgid):
                break
        try:
            if entry.get("log") is not None:
                entry["log"].close()
        except Exception:
            pass
        await self.db.set_process_status(id, "stopped", exit_code=proc.returncode)
        await self._emit("stop", id)
        return True

    async def stop_all(self) -> None:
        """Shutdown kills LOCAL processes only. A dev environment lives in tmux and deliberately
        survives Glyph closing (see the dev-environment spec); adoption on startup is what keeps it
        from becoming invisible. Local processes keep the old guarantee: nothing is left running."""
        for id in [i for i, e in self._procs.items() if e.get("kind", "local") == "local"]:
            await self.stop(id)

    async def list(self) -> dict:
        return await self.db.list_processes()

    def running(self, id) -> bool:
        """Whether the background process `id` is still running — not yet exited or stopped."""
        return id in self._procs

    def tracked_pgids(self) -> set[int]:
        """The process groups of the background processes running now. The Processes tab shows
        them and stops them, so a run's end need not ask about them again."""
        return {e["pgid"] for e in self._procs.values() if e.get("pgid")}

    async def read_log(self, id, lines: int = 200) -> dict:
        row = await self.db.get_process(id)
        path = row.get("log_path") if row else None
        if not path or not os.path.exists(path):
            return {"log": "", "missing": True}
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                return {"log": "".join(f.readlines()[-lines:]), "missing": False}
        except OSError:
            return {"log": "", "missing": True}

    async def delete(self, id) -> bool:
        row = await self.db.get_process(id)
        if row is None or row["status"] == "running":
            return False
        await self.db.delete_process(id)
        return True
