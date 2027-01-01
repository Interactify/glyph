"""Start every part of a project together for a TEST, from each part's own start instructions, and
reap all of it.

A test run is ephemeral and owned by one call. It is not the person's Dev environment: it never
creates a tmux session, never writes a `process` row, and never adopts `preview_url`. The person's
containers are used as they are; one that is not running is started only when the caller says the
project allows it (`start_compose` — the issue desk's per-project setting), from the person's own
checkout the way their Dev env would, and exactly the containers this run started are stopped again
when it ends. A container that publishes a port that answers HTTP gives its address only when the
caller asks for it (`container_urls`): it serves the person's checkout, not a copy.

Every host service is a process group of Glyph's own (`start_new_session=True`; the pgid IS the
pid, `procgroup.group_pgid`) with its output in a regular file under Glyph's project dir, and every group is reaped on every exit path — success, exception
and cancellation alike (`whole_system`).

What runs is `resolve_project_plan(parts, for_test=True)`: each part's own detected and declared
services, with a stand-in only where the PROJECT declared one. Glyph never supplies a command the
project did not write, so a part that will not start is DOWN, and says why.

An address is only ever one a process printed (`observe.find_url`) — no port table, no host
substitution.

Every group is written down under GLYPH_HOME at spawn (`whole.groups`) and removed when it is
reaped, so one that outlives Glyph (a crash, a kill, a cancel on top of a cancel) is reaped at the
next boot or the next test run. A port someone else holds is its own outcome (`port-in-use`): the
machine's state, never "would not start", never asked about, never a gap.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import shutil
import signal
import uuid
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from glyph import config
from glyph.devenv.observe import find_url
from glyph.devenv.plan import (DEFAULT_TIMEOUT, Service, override_problems, parts_without_services,
                               resolve_project_plan)
from glyph.devenv.ready import check_ready
from glyph.procgroup import command_shell, group_pgid, reap_group
from glyph.whole import groups

STATES = ("ready", "exited", "timeout", "port-in-use", "shared", "not-started", "skipped", "stopped")
#: Would not start from its own instructions: the project's problem, and asked about.
DOWN = ("exited", "timeout")
#: Its port is taken: the machine's state, never asked about, never a gap, never remembered.
BLOCKED = ("port-in-use",)
#: What an exit that could not bind its address says, in the runtimes' own words.
_ADDR_IN_USE = re.compile(r"EADDRINUSE|address already in use|address in use|"
                          r"port \d+ is (?:already )?in use|only one usage of each socket address",
                          re.I)
KEEP_RUNS = 5
URL_WAIT = 3.0
STOP_GRACE = 3.0
REASON_LIMIT = 400


@dataclass
class ServiceRun:
    name: str
    part: str
    where: str
    source: str
    state: str
    reason: str
    url: str = ""
    log_path: str = ""
    stand_in_why: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("_") or "service"


def _last_line(text: str) -> str:
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    return lines[-1] if lines else ""


def _read_tail(path: str, lines: int = 200) -> str:
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - 64 * 1024))
            data = fh.read().decode("utf-8", "replace")
    except OSError:
        return ""
    return "\n".join(data.splitlines()[-lines:])


def _shaped(text: str) -> str:
    from glyph.knowledge.gaps import mask_secrets
    from glyph.tools.captured import shape_tail
    return mask_secrets(shape_tail(text or "", limit=REASON_LIMIT, line_cap=200)[-REASON_LIMIT:])


class RunBusy(RuntimeError):
    """Another test run of this project holds its lock: said at once, never waited on silently."""


def _group_alive(pgid: int | None) -> bool:
    if pgid is None:
        return False
    try:
        os.killpg(pgid, 0)
        return True
    except (ProcessLookupError, PermissionError, OSError):
        return False


async def _stop_groups(held: list[tuple]) -> None:
    """Stop several groups at once: SIGTERM every one first, synchronously; wait up to STOP_GRACE
    for them to go; then SIGKILL whatever is left — in a `finally`, so a cancel that lands during
    the grace (a second Stop, the loop's own shutdown) still kills every group, not only the one
    it happened to be waiting on."""
    pgids = [pg for _proc, pg in held if pg is not None]
    for pg in pgids:
        reap_group(pg, signal.SIGTERM)
    try:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + STOP_GRACE
        while any(_group_alive(pg) for pg in pgids) and loop.time() < deadline:
            await asyncio.sleep(0.05)
    finally:
        for pg in pgids:
            reap_group(pg)
            groups.unregister(pg)


@dataclass
class WholeRun:
    project_id: str
    run_dir: str
    services: list[ServiceRun] = field(default_factory=list)
    without_services: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    # ---- how it was started, so a part can be stopped and started again exactly the same way
    parts: list[tuple[str, str]] = field(default_factory=list, repr=False)
    plan: list[Service] = field(default_factory=list, repr=False)
    _ctx: dict = field(default_factory=dict, repr=False)
    _procs: dict = field(default_factory=dict, repr=False)      # name -> (proc, pgid)
    _compose_started: list = field(default_factory=list, repr=False)  # (cwd, service) this run started

    # ---- reading ---------------------------------------------------------
    def part_names(self) -> list[str]:
        return [n for n, r in self.parts if str(r or "").strip()]

    def rows_for(self, part: str) -> list[ServiceRun]:
        return [r for r in self.services if r.part == part]

    def urls(self) -> dict[str, str]:
        """Per part, the URL the first ready service (in start order) printed."""
        out: dict[str, str] = {}
        for r in self.services:
            if r.state == "ready" and r.url and r.part not in out:
                out[r.part] = r.url
        return out

    def _by_part(self, states) -> dict[str, list[ServiceRun]]:
        out: dict[str, list[ServiceRun]] = {}
        for r in self.services:
            if r.state in states:
                out.setdefault(r.part, []).append(r)
        return out

    def down(self) -> dict[str, list[ServiceRun]]:
        """Parts with a service that would not start from its own instructions."""
        return self._by_part(DOWN)

    def blocked(self) -> dict[str, list[ServiceRun]]:
        """Parts with a service whose port someone else holds — the machine's state."""
        return self._by_part(BLOCKED)

    def log_marks(self, part: str) -> dict[str, int]:
        """Where each of the part's logs ends now, in bytes — so what is printed after can be read
        whole, however long the log already is."""
        out = {}
        for r in self.rows_for(part):
            if r.log_path:
                try:
                    out[r.log_path] = os.path.getsize(r.log_path)
                except OSError:
                    out[r.log_path] = 0
        return out

    def log_since(self, marks: dict[str, int]) -> str:
        chunks = []
        for path, at in marks.items():
            try:
                with open(path, "rb") as fh:
                    fh.seek(at)
                    chunks.append(fh.read(4 * 1024 * 1024).decode("utf-8", "replace"))
            except OSError:
                pass
        return "\n".join(chunks)

    def verdict(self) -> str:
        """One line per the rows, built by code: every part named, what state it is in and why."""
        names = self.part_names()
        phrases = []
        for part in names:
            phrases.append(self._part_phrase(part))
        return f"{len(names)} part{'s' if len(names) != 1 else ''}: " + ", ".join(phrases)

    def _part_phrase(self, part: str) -> str:
        left_out = self._ctx.get("left_out", {})
        if part in left_out:
            return f"{part} left out — {left_out[part]}"
        if part in self.without_services:
            return f"{part} declares no way to start"
        rows = self.rows_for(part)
        blocked = [r for r in rows if r.state in BLOCKED]
        if blocked:
            return f"{part} not started: {blocked[0].reason}; try again when it is free"
        down = [r for r in rows if r.state in DOWN]
        if down:
            r = down[0]
            what = "would not start" if r.state == "exited" else "was not ready in time"
            last = _last_line(r.reason)
            return f"{part} down: {what}" + (f" — {last}" if last else "")
        if any(r.state == "stopped" for r in rows):
            return f"{part} stopped"
        ready = [r for r in rows if r.state == "ready"]
        bits = []
        if ready:
            url = next((r.url for r in ready if r.url), "")
            stand = next((r for r in ready if r.source == "stand-in"), None)
            if stand is not None:
                why = f" ({stand.stand_in_why})" if stand.stand_in_why else ""
                bits.append(f"{part} ready on its declared stand-in{why}")
            else:
                bits.append(f"{part} ready" + (f" at {url}" if url else ""))
        for r in rows:
            short = r.name.split("/", 1)[1] if "/" in r.name and r.name.startswith(part + "/") else r.name
            if r.state == "shared":
                bits.append(f"{part}'s {short} shared (the person's own container, used as it is)")
            elif r.state == "not-started":
                bits.append(f"{part}'s {short} not started — {r.reason}")
        if not bits:
            return f"{part}: nothing to start for a test"
        return "; ".join(bits)

    # ---- acting ----------------------------------------------------------
    def _mark_stopped(self, names) -> None:
        for r in self.services:
            if r.name in names and r.state == "ready":
                r.state, r.reason = "stopped", "stopped by the test run"

    async def stop_part(self, part: str) -> None:
        names = [r.name for r in self.rows_for(part) if r.name in self._procs]
        held = [self._procs.pop(n) for n in names]
        self._mark_stopped(names)
        await _stop_groups(held)

    async def restart_part(self, part: str) -> None:
        """Stop that part's services, then start them again exactly as the first time."""
        await self.stop_part(part)
        for r in list(self.services):
            if r.part != part:
                continue
            svc = next((s for s in self.plan if s.name == r.name), None)
            if svc is None:
                continue
            fresh = await _start_one(self, svc)
            self.services[self.services.index(r)] = fresh
        _record_gaps(self, only=part)

    async def stop(self) -> None:
        """Idempotent: every group this run started is stopped, whatever else happened — every one
        signalled before the first wait, and killed in a `finally` (`_stop_groups`)."""
        names = list(self._procs)
        held = [self._procs.pop(n) for n in names]
        self._mark_stopped(names)
        try:
            await _stop_groups(held)
        finally:
            await self._stop_compose()

    async def _stop_compose(self) -> None:
        """Stop the containers this run started — never one that was already running."""
        started, self._compose_started = list(self._compose_started), []
        run_command = self._ctx.get("run_command")
        for cwd, name in started:
            with contextlib.suppress(Exception):        # one that will not stop never keeps the next running
                await run_command(["docker", "compose", "stop", name], cwd)


# ---- starting --------------------------------------------------------------
def _part_of(run: WholeRun, svc: Service) -> str:
    if svc.part:
        return svc.part
    names = run.part_names()
    return names[0] if len(names) == 1 else ""


async def _start_one(run: WholeRun, svc: Service) -> ServiceRun:
    part = _part_of(run, svc)
    base = dict(name=svc.name, part=part, where=svc.where, source=svc.source,
                stand_in_why=svc.stand_in_why)
    if svc.where == "compose":
        return await _compose_state(run, svc, base)
    if svc.where == "in-container":
        return ServiceRun(**base, state="not-started",
                          reason="runs inside a container of the person's own environment")
    if svc.where == "app":
        return ServiceRun(**base, state="skipped", reason="an editor, not a service a test crosses")
    if svc.where != "host":
        return ServiceRun(**base, state="skipped", reason=f"runs {svc.where!r}, not on this host")
    if not (svc.start or "").strip():
        return ServiceRun(**base, state="exited", reason="it declares no command to start it")
    return await _start_host(run, svc, base)


async def _start_host(run: WholeRun, svc: Service, base: dict) -> ServiceRun:
    from glyph.devenv.runner import _blocking_port_holder
    ctx = run._ctx
    run_command = ctx["run_command"]
    # Glyph's own port is held for the phone door even when nothing listens on it yet: the same
    # outcome as a port someone else holds, so nothing downstream asks the person about the part.
    if svc.port and (refused := config.reserved_port_refusal(svc.port, f"the service {svc.name!r}")):
        return ServiceRun(**base, state="port-in-use", reason=refused)
    try:
        held = await _blocking_port_holder(run_command, svc)
    except Exception:
        held = None
    if held:
        return ServiceRun(**base, state="port-in-use", reason=_in_use(svc.port, held))
    log_path = os.path.join(run.run_dir, f"{_safe(svc.name)}.log")
    with open(log_path, "wb") as fh:
        proc = await asyncio.create_subprocess_shell(
            svc.start, cwd=svc.root or None, stdin=asyncio.subprocess.DEVNULL, stdout=fh,
            stderr=asyncio.subprocess.STDOUT, start_new_session=True,
            env={**os.environ, **ctx["env"]} if ctx.get("env") else None,
            executable=command_shell())
    pgid = group_pgid(proc)
    run._procs[svc.name] = (proc, pgid)
    groups.register(pgid, svc.start, svc.root)
    row = ServiceRun(**base, state="timeout", reason="", log_path=log_path)

    async def pane_text() -> str:
        return _read_tail(log_path)

    loop = asyncio.get_running_loop()
    limit = ctx.get("timeout_override") or float((svc.ready or {}).get("timeout") or DEFAULT_TIMEOUT)
    deadline = loop.time() + float(limit)
    poll = float(ctx.get("poll") or 0.2)
    last_reason = ""
    while True:
        if proc.returncode is not None:
            return await _exited(run, row, proc, svc)
        try:
            res = await check_ready(svc, cwd=svc.root, pane_text=pane_text,
                                    run_command=run_command, smoke=ctx["smoke"])
        except Exception as e:                      # a readiness probe that breaks is not "ready"
            res = {"ready": False, "reason": f"readiness check failed: {e}"}
        last_reason = str(res.get("reason") or "")
        if res.get("ready"):
            break
        if loop.time() >= deadline:
            row.reason = _shaped(f"not ready after {limit:g}s ({last_reason})\n" + _read_tail(log_path))
            return row
        await asyncio.sleep(poll)
    # Ready. The address is only ever one the process printed; give it a moment to print it.
    url_deadline = loop.time() + URL_WAIT
    while True:
        url = find_url(_read_tail(log_path))
        if proc.returncode is not None:
            return await _exited(run, row, proc, svc)
        if url or loop.time() >= url_deadline:
            break
        await asyncio.sleep(min(poll, 0.1))
    row.state, row.url, row.reason = "ready", url, last_reason
    return row


def _in_use(port, held: dict | None) -> str:
    if not held:
        return f"port {port} is in use" if port else "its port is in use"
    who = f" ({held['command']})" if held.get("command") else ""
    return f"port {port} is in use by pid {held['pid']}{who}"


async def _exited(run: WholeRun, row: ServiceRun, proc, svc: Service) -> ServiceRun:
    held = run._procs.pop(row.name, None)
    # the leader is gone, but a child it left behind may not be — reap the group now
    pgid = held[1] if held else group_pgid(proc)
    reap_group(pgid)
    groups.unregister(pgid)
    text = _read_tail(row.log_path)
    line = next((ln for ln in reversed(text.splitlines()) if _ADDR_IN_USE.search(ln)), "")
    if line:
        # It could not bind: somebody else holds the address. The machine's state, not the
        # project's — the same outcome as a declared port found held before the start.
        from glyph.devenv.runner import _describe_pid, _port_holders
        m = re.search(r":(\d{2,5})\b", line) or re.search(r"\bport (\d{2,5})\b", line, re.I)
        port = int(m.group(1)) if m else (svc.port or 0)
        who = None
        if port:
            try:
                pids = await _port_holders(run._ctx["run_command"], svc.root, port)
                if pids:
                    pid = sorted(pids)[0]
                    who = {"pid": pid,
                           "command": await _describe_pid(run._ctx["run_command"], svc.root, pid)}
            except Exception:
                who = None
        row.state = "port-in-use"
        row.reason = _shaped(_in_use(port, who) if (port or who) else f"its port is in use — {line.strip()}")
        return row
    row.state = "exited"
    row.reason = _shaped(f"exited with code {proc.returncode}\n{text}".rstrip())
    return row


async def _compose_state(run: WholeRun, svc: Service, base: dict) -> ServiceRun:
    """A container service is the person's own: asked about in their checkout and used as it is.
    Started only when the run may (`start_compose`), and then stopped again by `stop`."""
    live = (run._ctx.get("live_roots") or {}).get(base["part"]) or svc.root
    short = _short(svc.name, svc.part)
    rows = await _compose_rows(run, live, short)
    if not _compose_up(rows) and run._ctx.get("start_compose") and not _compose_running(rows):
        return await _compose_start(run, svc, base, live, short)
    ready = dict(svc.ready or {})
    if "compose_healthy" not in ready:
        ready = {"compose_healthy": short, "timeout": ready.get("timeout", DEFAULT_TIMEOUT)}
    probe = Service(name=svc.name, where="compose", start="", root=live, ready=ready)
    try:
        res = await check_ready(probe, cwd=live, pane_text=_no_text,
                                run_command=run._ctx["run_command"], smoke=run._ctx["smoke"])
    except Exception as e:
        res = {"ready": False, "reason": f"could not ask about it ({e})"}
    if res.get("ready"):
        return ServiceRun(**base, state="shared", reason="the person's own container, used as it is",
                          url=await _compose_url(run, rows))
    return ServiceRun(**base, state="not-started",
                      reason=f"runs in the person's own containers, and is not running "
                             f"({res.get('reason') or 'no answer'})")


async def _compose_start(run: WholeRun, svc: Service, base: dict, live: str, short: str) -> ServiceRun:
    """`docker compose up -d <service>` in the person's checkout, waited on until docker says it is
    up or the service's own timeout ends. Remembered as this run's from the moment it is asked for, so
    one that comes up late is stopped too."""
    run_command = run._ctx["run_command"]
    run._compose_started.append((live, short))
    try:
        await run_command(["docker", "compose", "up", "-d", short], live)
    except Exception as e:                              # noqa: BLE001 — the reason goes in the row
        return ServiceRun(**base, state="not-started", reason=f"Glyph could not start it ({e})")
    loop = asyncio.get_running_loop()
    limit = run._ctx.get("timeout_override") or float((svc.ready or {}).get("timeout") or DEFAULT_TIMEOUT)
    deadline = loop.time() + float(limit)
    poll = float(run._ctx.get("poll") or 0.2)
    while True:
        rows = await _compose_rows(run, live, short)
        if _compose_up(rows):
            return ServiceRun(**base, state="shared", reason="the person's own container, started by Glyph "
                              "for this test and stopped after it", url=await _compose_url(run, rows))
        if loop.time() >= deadline:
            seen = ", ".join(_compose_health(r) for r in rows) or "nothing"
            return ServiceRun(**base, state="not-started",
                              reason=f"Glyph started it, and it was not up after {limit:g}s "
                                     f"(compose reports {seen})")
        await asyncio.sleep(poll)


async def _compose_rows(run: WholeRun, cwd: str, name: str) -> list[dict]:
    """What `docker compose ps` says about one service, asked in `cwd` — the compose project is the
    folder's, so a copy of the repository is a different project with no containers at all."""
    try:
        out = await run._ctx["run_command"](["docker", "compose", "ps", "--all", "--format", "json", name],
                                            cwd)
    except Exception:                                    # noqa: BLE001 — unanswered reads as nothing
        return []
    rows: list[dict] = []
    for line in (out or "").splitlines():
        try:
            parsed = json.loads(line.strip() or "null")
        except ValueError:
            continue
        for row in parsed if isinstance(parsed, list) else [parsed]:
            if isinstance(row, dict) and row.get("Service") == name:
                rows.append(row)
    return rows


def _compose_health(row: dict) -> str:
    return str(row.get("Health") or row.get("State") or "").lower()


def _compose_up(rows: list[dict]) -> bool:
    return bool(rows) and all(_compose_health(r) in ("healthy", "running") for r in rows)


def _compose_running(rows: list[dict]) -> bool:
    """Running at all, healthy or not: the person's, never started (or later stopped) by a run."""
    return any(str(r.get("State") or "").lower() in ("running", "restarting", "paused") for r in rows)


async def _compose_url(run: WholeRun, rows: list[dict]) -> str:
    """The first port the container publishes that answers HTTP — docker's own report of where it
    listens, checked with a real request; only when the caller asked for container addresses."""
    if not run._ctx.get("container_urls"):
        return ""
    probe = run._ctx.get("speaks_http") or speaks_http
    ports: list[int] = []
    for row in rows:
        for pub in row.get("Publishers") or []:
            port = int((pub or {}).get("PublishedPort") or 0)
            if port and (pub.get("Protocol") or "tcp") == "tcp" and port not in ports:
                ports.append(port)
    for port in ports:
        url = f"http://localhost:{port}"
        try:
            answers = await probe(url)
        except Exception:                                # noqa: BLE001 — a probe that breaks is a no
            answers = False
        if answers:
            return url
    return ""


async def speaks_http(url: str) -> bool:
    """Any HTTP answer at all, whatever its status (an API's / is often a 404): a database port
    does not speak HTTP and fails here."""
    try:
        import httpx
        async with httpx.AsyncClient(follow_redirects=False, timeout=5) as c:
            await c.get(url)
        return True
    except Exception:                                    # noqa: BLE001
        return False


async def _no_text() -> str:
    return ""


async def _tracked(run_command, root: str, rel: str) -> bool:
    try:
        out = await run_command(["git", "ls-files", "--error-unmatch", rel], root)
    except Exception:
        return False
    return rel in (out or "")


def _short(svc_name: str, part: str) -> str:
    return svc_name[len(part) + 1:] if part and svc_name.startswith(part + "/") else svc_name


def _record_gaps(run: WholeRun, *, only: str | None = None) -> None:
    gaps = run._ctx.get("gaps")
    if gaps is None:
        return
    src = "whole_system"
    by_part: dict[str, list[ServiceRun]] = {}
    for r in run.services:
        if only is not None and r.part != only:
            continue
        by_part.setdefault(r.part, []).append(r)
        if r.state in ("exited", "timeout"):
            gaps.record("part_would_not_start", part=r.part, subject=r.name, evidence=r.reason,
                        source=src)
        elif r.state == "ready":
            gaps.resolve("part_would_not_start", part=r.part, subject=r.name, source=src)
        short = _short(r.name, r.part)
        if r.where in ("compose", "in-container"):
            if r.state == "not-started":
                gaps.record("service_not_in_test", part=r.part, subject=short, evidence=r.reason,
                            source=src)
            elif r.state == "shared":
                gaps.resolve("service_not_in_test", part=r.part, subject=short, source=src)
    for part, rows in by_part.items():
        ready_host = [r for r in rows if r.state == "ready" and r.where == "host"]
        if not ready_host:
            continue
        if any(r.url for r in ready_host):
            gaps.resolve("no_address", part=part, source=src)
        else:
            gaps.record("no_address", part=part,
                        evidence=_last_line(_read_tail(ready_host[0].log_path)), source=src)


async def start_whole(project_id: str, parts: list[tuple[str, str]], *, run_dir: str, smoke,
                      run_command, gaps=None, live_roots: dict[str, str] | None = None,
                      poll: float = 0.2, timeout_override: float | None = None,
                      skip_parts: dict[str, str] | None = None, start_compose: bool = False,
                      container_urls: bool = False, env: dict[str, str] | None = None) -> WholeRun:
    """Start every part's test plan, in plan order, each host service waited on until ready, exited
    or out of time. `env` is added to what a host service runs with. `skip_parts` (part -> why) are left out without being started. If this is
    cancelled or raises, whatever it started is stopped before the error leaves."""
    os.makedirs(run_dir, exist_ok=True)
    usable = [(str(n), str(r)) for n, r in (parts or []) if str(r or "").strip()]
    plan = resolve_project_plan(usable, for_test=True)
    run = WholeRun(project_id=project_id, run_dir=run_dir, parts=usable, plan=plan,
                   _ctx={"smoke": smoke, "run_command": run_command, "gaps": gaps,
                         "live_roots": dict(live_roots or {}), "poll": poll,
                         "timeout_override": timeout_override,
                         "left_out": dict(skip_parts or {}),
                         "start_compose": start_compose, "container_urls": container_urls, "env": env})
    try:
        for svc in plan:
            if _part_of(run, svc) in run._ctx["left_out"]:
                continue
            run.services.append(await _start_one(run, svc))
        run.without_services = [p for p in parts_without_services(usable, plan)
                                if p not in run._ctx["left_out"]]
        for part, root in usable:
            run.problems += [f"{part}: {p}" for p in override_problems(root)]
        if gaps is not None:
            _record_gaps(run)
            for part in run.part_names():
                if part in run.without_services:
                    gaps.record("part_declares_no_start", part=part, source="whole_system")
                else:
                    gaps.resolve("part_declares_no_start", part=part, source="whole_system")
            live = run._ctx["live_roots"]
            for part in sorted({r.part for r in run.services if r.source == "stand-in"}):
                root = live.get(part) or dict(usable).get(part, "")
                if await _tracked(run_command, root, ".glyph/dev-env.yaml"):
                    gaps.resolve("not_carried", part=part, source="whole_system")
                else:
                    gaps.record("not_carried", part=part,
                                evidence=f"{part}/.glyph/dev-env.yaml is not tracked by git",
                                source="whole_system")
        return run
    except BaseException:
        await asyncio.shield(run.stop())
        raise


# ---- the default ways to ask the machine -------------------------------------
async def run_argv(argv: list[str], cwd: str, timeout: float = 60) -> str:
    """A read-only query (`git`, `lsof`, `ps`, `docker compose ps`): its stdout, "" when it could not
    run. Its own process group, reaped on every way out."""
    env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"}
    try:
        proc = await asyncio.create_subprocess_exec(
            *[str(a) for a in argv], cwd=cwd or None, env=env, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True)
    except OSError:
        return ""
    pgid = group_pgid(proc)
    try:
        async with asyncio.timeout(timeout):
            out, _ = await proc.communicate()
        return (out or b"").decode("utf-8", "replace")
    except asyncio.TimeoutError:
        return ""
    finally:
        reap_group(pgid)


async def default_smoke(url: str) -> dict:
    from glyph.improve.smoke import http_boot_smoke
    return await http_boot_smoke(url)


# ---- ownership -------------------------------------------------------------
_whole_locks: dict[str, tuple[object, asyncio.Lock]] = {}


def _whole_lock(project_id: str) -> asyncio.Lock:
    """One test run per project at a time — same shape and loop-rebinding rule as
    `runner._start_lock`: a lock bound to another event loop is replaced, never reused."""
    loop = asyncio.get_running_loop()
    held = _whole_locks.get(project_id)
    if held is None or held[0] is not loop:
        held = (loop, asyncio.Lock())
        _whole_locks[project_id] = held
    return held[1]


def new_run_dir(project_dir: str) -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    d = os.path.join(project_dir, "whole", "runs", f"{stamp}-{uuid.uuid4().hex[:8]}")
    os.makedirs(d, exist_ok=True)
    return d


def prune_runs(project_dir: str, keep: int = KEEP_RUNS) -> None:
    runs = Path(project_dir) / "whole" / "runs"
    try:
        dirs = sorted((p for p in runs.iterdir() if p.is_dir()), key=lambda p: p.name)
    except OSError:
        return
    for old in dirs[:-keep] if keep > 0 else dirs:
        shutil.rmtree(old, ignore_errors=True)


@asynccontextmanager
async def whole_system(project_id: str, parts: list[tuple[str, str]], *, project_dir: str, smoke,
                       run_command, gaps=None, live_roots: dict[str, str] | None = None,
                       poll: float = 0.2, timeout_override: float | None = None,
                       skip_parts: dict[str, str] | None = None, start_compose: bool = False,
                       container_urls: bool = False, env: dict[str, str] | None = None):
    """The started `WholeRun`, stopped in `finally` — on success, exception and cancellation alike."""
    lock = _whole_lock(project_id)
    if lock.locked():
        raise RunBusy("another test run of this project is running; try again when it has finished")
    async with lock:
        groups.reap_stale()               # what an earlier Glyph could not reap, before new ports
        run_dir = new_run_dir(project_dir)
        run = None
        try:
            run = await start_whole(project_id, parts, run_dir=run_dir, smoke=smoke,
                                    run_command=run_command, gaps=gaps, live_roots=live_roots,
                                    poll=poll, timeout_override=timeout_override,
                                    skip_parts=skip_parts, start_compose=start_compose,
                                    container_urls=container_urls, env=env)
            yield run
        finally:
            if run is not None:
                await asyncio.shield(run.stop())
            prune_runs(project_dir)
