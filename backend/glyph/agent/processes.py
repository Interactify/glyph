"""Tracks long-running background processes (e.g. dev servers) the agent starts,
so the user can see and stop them — and so none are left running when Glyph closes."""
from __future__ import annotations

import asyncio
import os
import re
import shutil
import signal
import subprocess
import uuid

from glyph import config
from glyph.procgroup import command_shell

CONTAINER_ID_PREFIX = "container:"

_MEM_UNIT_BYTES = {
    "b": 1,
    "k": 1000, "kb": 1000, "kib": 1024,
    "m": 1000 ** 2, "mb": 1000 ** 2, "mib": 1024 ** 2,
    "g": 1000 ** 3, "gb": 1000 ** 3, "gib": 1024 ** 3,
    "t": 1000 ** 4, "tb": 1000 ** 4, "tib": 1024 ** 4,
}
_MEM_TOKEN_RE = re.compile(r"^\s*([0-9]+(?:\.[0-9]+)?)\s*([a-zA-Z]+)")


def _glyph_container_names() -> tuple[str, ...]:
    """Docker containers Glyph itself starts and owns (warm-reused across restarts)."""
    names = []
    for attr in ("SEARCH_BROWSER_CONTAINER", "AGENT_BROWSER_CONTAINER"):
        n = (getattr(config, attr, "") or "").strip()
        if n and n not in names:
            names.append(n)
    return tuple(names)


def _parse_docker_mem_bytes(usage: str) -> int | None:
    """Parse the left half of `docker stats` MemUsage (e.g. '245.6MiB / 7.775GiB') into bytes."""
    used = (usage or "").split("/", 1)[0].strip()
    m = _MEM_TOKEN_RE.match(used)
    if not m:
        return None
    mult = _MEM_UNIT_BYTES.get(m.group(2).lower())
    if not mult:
        return None
    try:
        return int(float(m.group(1)) * mult)
    except ValueError:
        return None


def _parse_percent(raw: str) -> float | None:
    s = (raw or "").strip().rstrip("%").strip()
    try:
        return round(float(s), 1)
    except ValueError:
        return None


def _sample_resources() -> tuple[dict[int, tuple[int, float]], dict[int, tuple[int, float]]]:
    """Sample live (rss_bytes, cpu_percent) for all processes in one `ps` call, indexed by both
    pid and pgid (summing children in the same process group)."""
    by_pid: dict[int, tuple[int, float]] = {}
    by_pgid: dict[int, tuple[int, float]] = {}
    try:
        out = subprocess.run(["ps", "-axo", "pid=,pgid=,rss=,%cpu="],
                             capture_output=True, text=True, timeout=3).stdout
    except (OSError, subprocess.SubprocessError):
        return by_pid, by_pgid
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 4:
            continue
        try:
            pid = int(parts[0])
            pgid = int(parts[1])
            rss_bytes = int(parts[2]) * 1024
            cpu = float(parts[3])
        except ValueError:
            continue
        by_pid[pid] = (rss_bytes, round(cpu, 1))
        prev_r, prev_c = by_pgid.get(pgid, (0, 0.0))
        by_pgid[pgid] = (prev_r + rss_bytes, round(prev_c + cpu, 1))
    return by_pid, by_pgid


def _list_glyph_containers() -> list[dict]:
    """Running Glyph-owned Docker browser containers, with live RAM/CPU from `docker stats`."""
    if os.environ.get("GLYPH_SKIP_DOCKER_PROCS") == "1" or not shutil.which("docker"):
        return []
    allowed = set(_glyph_container_names())
    if not allowed:
        return []
    cmd = ["docker", "ps", "--format", "{{.Names}}\t{{.Image}}\t{{.Status}}\t{{.CreatedAt}}"]
    for name in sorted(allowed):
        cmd.extend(["--filter", f"name=^/{name}$"])
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=2.5)
    except (OSError, subprocess.SubprocessError):
        return []
    if res.returncode != 0 or not res.stdout.strip():
        return []
    found: list[dict] = []
    for line in res.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) < 4:
            continue
        name, image, status_text, created_at = parts[0].strip(), parts[1].strip(), parts[2].strip(), parts[3].strip()
        if name not in allowed:
            continue
        found.append({
            "id": f"{CONTAINER_ID_PREFIX}{name}",
            "project_id": None,
            "session_id": None,
            "command": f"{name} ({image})" if image else name,
            "cwd": status_text,
            "pid": None,
            "status": "running",
            "exit_code": None,
            "log_path": None,
            "started_at": created_at[:19],
            "ended_at": None,
            "kind": "container",
            "service": name,
            "env_key": "",
        })
    if not found:
        return []
    names = [r["service"] for r in found]
    try:
        st = subprocess.run(
            ["docker", "stats", "--no-stream", "--format", "{{.Name}}\t{{.MemUsage}}\t{{.CPUPerc}}", *names],
            capture_output=True, text=True, timeout=4.0,
        )
        if st.returncode == 0:
            stats_by_name: dict[str, tuple[int | None, float | None]] = {}
            for line in st.stdout.splitlines():
                parts = line.split("\t")
                if len(parts) >= 3:
                    stats_by_name[parts[0].strip()] = (
                        _parse_docker_mem_bytes(parts[1]),
                        _parse_percent(parts[2]),
                    )
            for row in found:
                pair = stats_by_name.get(row["service"])
                if pair:
                    if pair[0] is not None:
                        row["rss_bytes"] = pair[0]
                    if pair[1] is not None:
                        row["cpu_percent"] = pair[1]
    except (OSError, subprocess.SubprocessError):
        pass
    return found


def _stop_glyph_container(name: str) -> bool:
    if name not in _glyph_container_names() or not shutil.which("docker"):
        return False
    try:
        res = subprocess.run(["docker", "stop", "-t", "5", name],
                             capture_output=True, text=True, timeout=12.0)
        return res.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _read_glyph_container_log(name: str, lines: int = 200) -> dict:
    if name not in _glyph_container_names() or not shutil.which("docker"):
        return {"log": "", "missing": True}
    try:
        res = subprocess.run(["docker", "logs", "--tail", str(lines), name],
                             capture_output=True, text=True, timeout=4.0)
        if res.returncode != 0:
            return {"log": "", "missing": True}
        combined = (res.stdout or "") + (res.stderr or "")
        return {"log": combined, "missing": False}
    except (OSError, subprocess.SubprocessError):
        return {"log": "", "missing": True}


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
    def __init__(self, db, broadcast, *,
                 sample_resources=None,
                 list_containers=None,
                 stop_container=None,
                 read_container_log=None):
        self.db = db
        self.broadcast = broadcast          # (dict) -> None
        self._procs: dict[str, dict] = {}   # id -> tracked process metadata
        self._watchers: set[asyncio.Task] = set()
        self._poll_interval: float = 0.5
        self._sample_resources = sample_resources or _sample_resources
        self._list_containers = list_containers or _list_glyph_containers
        self._stop_container = stop_container or _stop_glyph_container
        self._read_container_log = read_container_log or _read_glyph_container_log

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
            if e.get("pid") == pid or (pgid and pgid != os.getpgrp() and e.get("pgid") == pgid):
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

    async def adopt_survivors(self, *, scan_marked=None) -> dict:
        """Reconcile prior-run local processes on boot so nothing Glyph started can become
        invisible after a crash or hard shutdown.

        1. Check existing DB `running` local rows: if the PID is still alive and carries a
           `GLYPH_RUN` mark, re-attach it in place (preserving its row/log/metadata) and watch it;
           otherwise mark the stale row `exited`.
        2. Scan all user processes carrying any `GLYPH_RUN` mark and adopt any survivors not yet
           tracked into `Processes -> Running now` with a working Stop button."""
        from glyph import leftovers

        reattached = 0
        exited = 0
        rows = (await self.db.list_processes()).get("running", [])
        outliving = set(getattr(self.db, "OUTLIVING_KINDS", ("tmux", "compose")))

        def _probe_pid(pid: int) -> tuple[bool, str | None, int | None]:
            if not leftovers._alive(pid):
                return False, None, None
            env = leftovers.environ(pid)
            mark = env.get(leftovers.MARK) if env else None
            if not mark:
                return False, None, None
            try:
                pgid = os.getpgid(pid)
            except OSError:
                pgid = None
            return True, mark, pgid

        for row in rows:
            if (row.get("kind") or "local") in outliving:
                continue
            row_id = row["id"]
            pid = row.get("pid")
            if isinstance(pid, int) and pid > 0:
                alive, mark, pgid = await asyncio.to_thread(_probe_pid, pid)
                if alive and mark:
                    self._procs[row_id] = {
                        "pid": pid, "pgid": pgid, "mark": mark,
                        "log_path": row.get("log_path") or "", "log": None,
                        "kind": "local", "detached": True,
                    }
                    task = asyncio.create_task(self._watch_detached(row_id, pid, mark))
                    self._watchers.add(task)
                    task.add_done_callback(self._watchers.discard)
                    reattached += 1
                    continue
            await self.db.set_process_status(row_id, "exited", exit_code=None)
            exited += 1

        scanner = scan_marked or leftovers.all_marked
        skip_pgids = self.tracked_pgids()
        skip_pids = {e["pid"] for e in self._procs.values() if isinstance(e.get("pid"), int)}
        survivors = await asyncio.to_thread(scanner, skip_pgids=skip_pgids, skip_pids=skip_pids)
        adopted = 0
        for p in survivors:
            pid = p.get("pid")
            mark = p.get("mark") or ""
            if isinstance(pid, int) and mark:
                rec = await self.adopt_detached(pid, p.get("name") or str(pid), mark)
                if rec is not None:
                    adopted += 1
        return {"reattached": reattached, "adopted": adopted, "exited": exited}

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
        if isinstance(id, str) and id.startswith(CONTAINER_ID_PREFIX):
            name = id[len(CONTAINER_ID_PREFIX):]
            ok = await asyncio.to_thread(self._stop_container, name)
            if ok:
                self.broadcast({
                    "type": "process",
                    "event": "stop",
                    "process": {
                        "id": id, "project_id": None, "session_id": None,
                        "command": name, "cwd": "", "pid": None,
                        "status": "stopped", "exit_code": None, "log_path": None,
                        "started_at": "", "ended_at": None, "kind": "container",
                    },
                })
            return ok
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

    async def stop_all(self, *, stop_containers: bool = False) -> None:
        """Shutdown kills LOCAL processes in parallel so a handful of lingering children cannot
        exhaust the launcher's SIGTERM grace window. Dev environments (tmux/compose) deliberately
        survive Glyph closing and are re-adopted on startup. Glyph's own browser containers are
        kept warm by default, or stopped here when `stop_containers=True`."""
        local_ids = [i for i, e in self._procs.items() if e.get("kind", "local") == "local"]
        tasks = [self.stop(i) for i in local_ids]
        if stop_containers:
            containers = await asyncio.to_thread(self._list_containers)
            tasks.extend(self.stop(c["id"]) for c in containers)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def list(self) -> dict:
        data = await self.db.list_processes()
        running = data["running"]
        if any(isinstance(r.get("pid"), int) and r["pid"] > 0 for r in running):
            by_pid, by_pgid = await asyncio.to_thread(self._sample_resources)
            my_pgid = os.getpgrp()
            for r in running:
                pid = r.get("pid")
                if not isinstance(pid, int) or pid <= 0:
                    continue
                entry = self._procs.get(r["id"])
                pgid = entry.get("pgid") if entry else None
                sample = None
                if pgid and pgid != my_pgid and not (entry and entry.get("detached")):
                    sample = by_pgid.get(pgid)
                if sample is None:
                    sample = by_pid.get(pid)
                if sample is not None:
                    r["rss_bytes"], r["cpu_percent"] = sample
        containers = await asyncio.to_thread(self._list_containers)
        if containers:
            data["running"] = [*running, *containers]
        return data

    def running(self, id) -> bool:
        """Whether the background process `id` is still running — not yet exited or stopped."""
        return id in self._procs

    def tracked_pgids(self) -> set[int]:
        """The process groups of the background processes running now. The Processes tab shows
        them and stops them, so a run's end need not ask about them again."""
        return {e["pgid"] for e in self._procs.values() if e.get("pgid")}

    async def read_log(self, id, lines: int = 200) -> dict:
        if isinstance(id, str) and id.startswith(CONTAINER_ID_PREFIX):
            name = id[len(CONTAINER_ID_PREFIX):]
            return await asyncio.to_thread(self._read_container_log, name, lines)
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
