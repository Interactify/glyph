"""Start a project's dev environment, wait for it, and never lose track of it.

Everything Glyph starts is recorded in the same `process` table the local processes use, so the one
Processes view shows everything. Sessions are named `glyph-<project>`: that name is the ownership
record, and anything not matching it is somebody else's and is never touched."""
from __future__ import annotations

import asyncio
import os
import re
import shlex
import time
import uuid

from glyph.devenv.observe import adopt_preview_url, find_network_url, find_url
from glyph.devenv.plan import Service, resolve_project_plan
from glyph.devenv.ready import check_ready
from glyph import config
from glyph.devenv import reap, tmux


async def window_target(run_command, session: str, window: str) -> str:
    """The window as tmux can actually address it — its ID when the NAME has a dot in it.

    Public, and deliberately still HERE rather than beside the argv it wraps: `tmux.py` is "kept
    free of I/O so the shapes can be asserted without tmux installed" (its own docstring), and this
    function takes a `run_command` and makes a call. Every reader that addresses a single window by
    a name `resolve_project_plan` produced has to come through this one — `_pane` below, and the
    Dev-env tab's Output route (`server.devenv_output`), which had its own unresolved capture until
    the same defect was measured there too.

    tmux's target grammar is `session:window.pane`, split on the FIRST dot, so
    `glyph-p1:acme.example/dev` asks for window `acme`, pane `com/dev` and answers
    `can't find pane: com/dev` (measured, tmux 3.7c). `resolve_project_plan` names every service
    `<part>/<service>` on a multi-part project (plan.py:177-207) and the real Acme project
    has a part called `acme.example` — so that part's `log` readiness could only ever time out
    and its printed URL was never observed. `journeys.collect._read_one` resolves the same way
    through the same pair; this is that approach, not a second one.

    Only a dotted name pays for the extra `list-windows`. An unqualified plan — the single-part
    convention, which is every project that had one before parts existed — has no name tmux can
    misread, so it makes exactly the tmux calls it made before.

    A listing we could not get falls back to the NAME, which is precisely today's call, so the
    failure degrades exactly as today: `capture-pane` against a session that does not exist prints
    nothing on stdout, and the `run_command` contract keeps only stdout, so `_pane` answers "" and
    the readiness poll keeps polling instead of raising mid-poll. A killed read (`TimedOut`) is
    empty and takes the same path. tmux missing altogether raises out of `run_command` here rather
    than one call later at the capture — the same exception from the same function either way."""
    if "." not in window:
        return window
    listed = await run_command(tmux.list_windows_argv(session), ".")
    return tmux.parse_windows(listed).get(window, window)


async def _pane(run_command, session, window):
    """The VISIBLE pane, never the scrollback: `check_ready`'s `log` kind matches against what this
    returns, and giving it history would let a needle from a previous run read as ready."""
    return await run_command(
        tmux.capture_argv(session, await window_target(run_command, session, window)), ".")


def _anchor(parts: list[tuple[str, str]]) -> str:
    """A real, existing directory to run a SESSION-level tmux command in (`list-sessions`,
    `kill-session`) — those are not about any one service's repository, tmux resolves them by
    session name alone, so which of the project's repositories we happen to be sitting in when we
    ask does not change the answer. `run_command` still needs a real `cwd` to exec a subprocess in,
    so the first part's root is used rather than `"."` (this server's own cwd, which is not
    guaranteed to exist relative to the caller, and is not any of this project's repositories)."""
    return parts[0][1] if parts else "."


def _in_tmux(service) -> bool:
    """A tmux window is for something that KEEPS RUNNING. `docker compose up -d` detaches and exits
    immediately, and tmux destroys a session the moment its last window's command exits — verified
    against tmux 3.7c: `new-session -d -s X -n db "true"` leaves no server for `new-window` to attach
    to. So a compose-only plan would end with a dead session while every row still said `running`,
    and a compose-then-host plan could lose the session before the host window was ever created,
    surfacing only as a readiness timeout because `_run_command` drops exit codes.

    Compose services therefore run through `run_command` directly. Only `host` and `in-container`
    services — long-lived watch processes with output worth attaching to — get a window.

    An `app` service is excluded for a different reason, measured rather than reasoned: a Godot
    editor started inside a tmux window never binds its Fennara plugin on macOS (see
    `plan.editor_command`). It is launched detached with `open -a`, so there is no window to hold
    it, no pane to read, and stopping it means killing the process rather than the window."""
    return service.where not in ("compose", "app")


async def _ps_rows(run_command, cwd: str):
    """`(pid, ppid, pgid)` for every process, or None for "we could not look".

    The same tri-state `godot_editor_pids` already uses, for its reason: `run_command` swallows a
    non-raising failure into `""`, and a real `ps -e` always prints at least this process, so an
    EMPTY listing means the call did not work rather than that the machine is empty. Every caller
    here has to treat None as "could not confirm" — never as "nothing is running", which is the one
    reading that would turn a failed look into a clean result."""
    try:
        listing = await run_command(reap.ps_argv(), cwd)
    except Exception:
        return None
    if not (listing or "").strip():
        return None
    return reap.parse_ps(listing) or None


def _protect(rows) -> set[int]:
    """Pids the reap must never touch: this process, everything it descends from, and its own
    process group. See `reap.ancestors` for why the ancestry matters and the bare pid is not
    enough."""
    guard = reap.ancestors(rows, os.getpid())
    try:
        guard.add(os.getpgid(0))
    except OSError:
        pass
    return guard


async def _pane_pids(run_command, session: str, cwd: str) -> dict[str, int]:
    """`window name -> pane pid` for the session, read BEFORE anything is killed — once the pane
    dies its children reparent to PID 1 and nothing connects them to this session any more.

    `{}` on any failure, which the callers read as "we could not tell": for a LIVE session that is
    a refusal to claim the stop worked, and for a dead one there was nothing to read anyway."""
    try:
        return reap.parse_panes(await run_command(reap.list_panes_argv(session), cwd))
    except Exception:
        return {}


async def _reap_tree(run_command, cwd: str, pids: set[int], *,
                     settle: float = 0.4, tries: int = 6) -> set[int] | None:
    """SIGTERM the pids, then SIGKILL whatever is left. Returns what is STILL alive (empty on a
    clean reap), or None if we could not look and therefore cannot say.

    TERM first so a dev server gets to close its sockets and flush; KILL only for what ignores it.
    `tools/shell.py` goes straight to SIGKILL — it can afford to, because it is reaping a command
    that has already returned, where this is stopping a server someone may start again in a second
    and a half-closed port is exactly the collision `_port_holders` exists to report.

    Survivors are re-read from `ps` rather than inferred from `kill`'s exit code, which
    `run_command` discards anyway. A `kill` that cannot even run is not handled here at all: it is
    answered by the same re-read, which will simply still show the processes."""
    left = set(pids)
    if not left:
        return set()
    for signal_name in ("TERM", "KILL"):
        try:
            await run_command(reap.kill_argv(left, signal_name), cwd)
        except Exception:
            pass
        for attempt in range(tries):
            rows = await _ps_rows(run_command, cwd)
            if rows is None:
                return None
            left = reap.alive(rows, left)
            if not left:
                return set()
            if attempt + 1 < tries:
                await asyncio.sleep(settle)
    return left


async def _port_holders(run_command, cwd: str, port) -> set[int]:
    """Pids LISTENing on `port` — `set()` when nobody is, and also when we could not ask.

    That collapse is deliberate, and it is the one place here that does NOT follow "a look we could
    not complete counts as still running". The rule applies to the signal that DECIDES a verdict,
    and this one never does: `ps` decides whether a stop worked — it is on every POSIX machine, and
    `godot_editor_pids` already depends on it — while this only ever reports. What it reports is
    worth having: on the stop side, that the port the next start wants is spoken for
    (`_confirm_tmux_stop`), and on the start side, that starting would race a server already there
    (`_blocking_port_holder`). Read the other way round, a machine without `lsof` would fail every
    stop it ever ran and refuse every start, which is not honesty but noise."""
    if not port:
        return set()
    try:
        return reap.parse_listening(await run_command(reap.listening_argv(int(port)), cwd))
    except Exception:
        return set()


async def _blocking_port_holder(run_command, svc):
    """Is something ALREADY listening on the port this service declares? `{"pid", "command"}`, or
    None when the port is free, undeclared, or not ours to reason about.

    This is the start-side half of the leak, and it is the half that corrupts results rather than
    merely wasting memory. A server that escaped a previous stop keeps serving the build it was
    started with. Start it again and one of two things happens: the new process fails to bind and
    the environment is simply down, or — with no `--strictPort` — it quietly moves to the next port
    while readiness, `_observed_urls` and every journey afterwards go on addressing the DECLARED
    one. The second is worse in exactly the way `ports.py`'s docstring describes for a guessed
    port: everything passes, against somebody else's application.

    So a held port refuses the start rather than racing it, and refuses it WITHOUT killing
    anything. `portguard.reclaim_port` may kill, because it matches on `glyph.server` and so can
    only ever be killing the thing it is replacing; here the holder is any program on the machine —
    a neighbouring project's dev server, or the person's own — and the rule this module already
    follows for a Godot editor it did not open applies unchanged: report it, leave it alone, let a
    person decide. `_confirm_tmux_stop` warns about the same port at the other end, so a stop that
    could not clear it and a start that will not use it say the same thing.

    Host services only: an `in-container` service's port lives in the container's namespace and
    `load_override` never sets `port` for one, so there is nothing here to compare against, and a
    compose service publishes through docker, which reports the collision itself."""
    if svc.where != "host" or not svc.port:
        return None
    holders = await _port_holders(run_command, svc.root, svc.port)
    if not holders:
        return None
    pid = sorted(holders)[0]
    return {"pid": pid, "command": await _describe_pid(run_command, svc.root, pid)}


def _port_reserved_result(svc, command: str) -> dict | None:
    """A service that declares one of Glyph's own ports is refused before anything looks at who
    holds it: free right now is not free — the phone door forwards to it all the same."""
    reason = config.reserved_port_refusal(svc.port, f"the service {svc.name!r}") if svc.port else ""
    if not reason:
        return None
    return {"name": svc.name, "state": "port-reserved", "start": command, "port": svc.port,
            "url": "", "lan_url": "", "reason": reason}


def _port_in_use_result(svc, command: str, held: dict) -> dict:
    who = f" — {held['command']}" if held.get("command") else ""
    return {"name": svc.name, "state": "port-in-use", "start": command, "port": svc.port,
            "url": "", "lan_url": "",
            "reason": (f"port {svc.port} is already held by PID {held['pid']}{who} — not starting a "
                       f"second server on it")}


async def _describe_pid(run_command, cwd: str, pid: int) -> str:
    """One pid's command line, for naming who holds a port. "" when it cannot be read — the
    message then says the pid alone, which is still enough to act on."""
    try:
        out = await run_command(reap.cmdline_argv(pid), cwd)
    except Exception:
        return ""
    return " ".join((out or "").split())[:120]


async def _stale_running_row(run_command, session: str, svc) -> bool:
    """Is `svc`'s `running` row lying about ITS OWN window, even though the session it lives in is
    genuinely live? Chosen over the other fix the same review named — running `check_ready` ahead
    of the short-circuit — because `check_ready` answers "is it READY", not "is it still there",
    and the two diverge for exactly the service this exists to fix: a Godot editor mid-import can
    sit not-ready for up to 180s (`plan.py`'s `default_binary` branch) while genuinely booting in
    its own still-open window. Gating on readiness there would restart a service that is merely
    slow, racing a second `godot --editor` into the same project — precisely the "two Godot editors
    are open" case `check_ready`'s own `fennara` branch already has to warn about. A window check
    only asks whether the process this row claims is still THERE, so a booting service's row stays
    trusted and only a truly abandoned one (its window gone, the process behind it dead) is retried.

    Compose has no window at all — `environment_status` already treats it as running from its row
    alone, `live` or not — so it is never stale by this measure; only a tmux-hosted service (a
    window `start_service`/`start_environment` actually opened) can fail this check.

    An EMPTY listing is answered as "not stale" — trust the row — rather than "gone". `run_command`
    discards stderr and returns `""` for a non-raising failure exactly the same way it would for a
    session that genuinely has zero windows (same caveat noted in `stop_environment`'s docstring),
    and a LIVE tmux session always has at least one window. So an empty answer, arriving right after
    `have_session` was just observed true, is far more likely `tmux list-windows` glitching than
    tmux truthfully reporting nothing — and restarting on a misread risks a second `godot --editor`
    on the same project, the exact failure this function exists to prevent. A window that is
    genuinely gone still yields a NON-empty listing that simply lacks this service's name — the
    branch below, unchanged. "We could not tell" must fail toward the row, the same rule
    `adopt_sessions` already follows for a compose check it could not complete."""
    if not _in_tmux(svc):
        return False
    listed = await run_command(tmux.list_windows_argv(session), ".")
    windows = tmux.parse_windows(listed)
    if not windows:
        return False
    return svc.name not in windows


async def _observed_urls(run_command, session, service, state: str) -> tuple[str, str]:
    """The URLs this service printed for itself — loopback and LAN — read once it is actually up.

    Four refusals, each for a reason. A service that never reached ready has not demonstrated it
    serves anything, so its pane is not evidence. A compose service has no tmux window to read. A
    capture that raises costs the URLs, never the start — the environment is running either way,
    and an empty `preview_url` is a well-behaved state everywhere (spec §3.1). And an IN-CONTAINER
    service is skipped although it does get a window: `_in_tmux` is `where != "compose"`, so the
    gate here is `where == "host"` and deliberately stricter. A container prints URLs in its own
    network namespace, and `load_override` (`plan.py:150-153`) — the only producer of such a
    service — never sets `port`, so nothing here can map a container port to the host port it is
    published on. Translating without that mapping would be deriving.

    The catch covers the capture alone. A crash inside `find_url` is a bug in our own parser and
    must surface, not be silently converted into "the server printed nothing"."""
    if state != "ready" or service.where != "host":
        return "", ""
    try:
        pane = await _pane(run_command, session, service.name)
    except Exception:
        return "", ""
    return find_url(pane), find_network_url(pane)


async def start_environment(db, project_id: str, parts: list[tuple[str, str]], *, run_command, smoke,
                            poll_interval: float = 1.0, timeout_override: float | None = None,
                            fennara_status=None) -> dict:
    """Serialise against `start_service` on this project, then run `_start_environment` (below,
    which carries the behaviour and its reasoning). Both starters create the tmux session; see
    `_start_lock` for the race that is."""
    async with _start_lock(project_id):
        return await _start_environment(db, project_id, parts, run_command=run_command, smoke=smoke,
                                        poll_interval=poll_interval,
                                        timeout_override=timeout_override,
                                        fennara_status=fennara_status)


async def _start_environment(db, project_id: str, parts: list[tuple[str, str]], *, run_command, smoke,
                             poll_interval: float = 1.0, timeout_override: float | None = None,
                             fennara_status=None) -> dict:
    """Refuses to start twice. A second Start over a live session adds duplicate windows and duplicate
    rows and races a second `npm run dev` into a port conflict, so a live session means: report what
    is already there, start nothing.

    `parts` is this project's repositories, as `(name, root_dir)` pairs — one shared tmux session,
    every service run in ITS OWN repository (`Service.root`, from `resolve_project_plan`), not a
    single working_dir standing in for all of them.

    `fennara_status` is an `async () -> str` returning `fennara_status` output; None means the
    `fennara` readiness kind cannot be answered and reports not-ready rather than guessing."""
    session = tmux.session_name(project_id)
    services = resolve_project_plan(parts)
    anchor = _anchor(parts)
    existing = await run_command(tmux.list_sessions_argv(), anchor)
    have_session = session in tmux.parse_sessions(existing)
    if have_session:
        status = await environment_status(db, project_id, parts, run_command=run_command)
        return {**status, "already_running": True,
                "message": f"already running — attach with `tmux attach -t {session}`"}
    out = []
    ok = True
    for svc in services:
        command = tmux.service_command(svc)
        if svc.where == "app" and svc.godot_root:
            # An editor opened as an app has no tmux session to say it is already there, and the
            # launch makes a NEW instance (`open -n`) — so Start asks the process table, as
            # start_service does: already open is left alone, "could not tell" opens nothing.
            from glyph.devenv.plan import editor_root
            alive = await godot_editor_running(run_command, editor_root(svc))
            if alive is not False:
                out.append({"name": svc.name, "state": "running" if alive else "unknown",
                            "reason": ("an editor is already open on this project" if alive else
                                       "could not tell whether an editor is open — not opening another"),
                            "start": command, "port": svc.port, "url": "", "lan_url": ""})
                continue
        reserved = _port_reserved_result(svc, command)
        if reserved is not None:
            ok = False
            out.append(reserved)
            continue
        held = await _blocking_port_holder(run_command, svc)
        if held is not None:
            ok = False
            out.append(_port_in_use_result(svc, command, held))
            continue
        if _in_tmux(svc):
            argv = (tmux.window_argv(session, svc.name, command) if have_session
                    else tmux.new_session_argv(session, svc.name, command))
            have_session = True
        else:
            argv = shlex.split(command)
        await run_command(argv, svc.root)
        await db.add_process(uuid.uuid4().hex, project_id, None, command, svc.root, None, None,
                             kind="compose" if svc.where == "compose" else "tmux", service=svc.name)

        limit = timeout_override if timeout_override is not None else (svc.ready or {}).get("timeout", 60)
        state, reason = "timeout", ""
        # Real elapsed time, not a count of sleeps: `check_ready` itself can take seconds (an http
        # smoke, a `docker compose ps`), and counting only the sleeps let a declared 60s budget run
        # for minutes while holding the HTTP request open.
        deadline = time.monotonic() + limit
        while True:
            res = await check_ready(svc, cwd=svc.root,
                                    pane_text=lambda: _pane(run_command, session, svc.name),
                                    run_command=run_command, smoke=smoke,
                                    fennara_status=fennara_status)
            reason = res["reason"]
            if res["ready"]:
                state = "ready"
                break
            if time.monotonic() >= deadline:
                break
            await asyncio.sleep(poll_interval)
        ok = ok and state == "ready"
        url, lan_url = await _observed_urls(run_command, session, svc, state)
        out.append({"name": svc.name, "state": state, "reason": reason, "start": command,
                    "port": svc.port, "url": url, "lan_url": lan_url})
    # The first service that printed EITHER address wins: file order is start order, so that is the
    # one the repo starts first. BOTH addresses are then read off THAT service — picking each
    # independently would pair one service's localhost with another's network address, a pair that
    # existed nowhere. Gating on `url` alone would throw away a LAN address that WAS observed: a
    # server bound to one interface only (`uvicorn --host 192.168.1.7`) prints no loopback line at
    # all, so its `url` is legitimately "" while its `lan_url` is real. `adopt_preview_url` decides
    # whether the loopback side is written — never over a human's value, and never when nothing was
    # observed, which an empty `url` here still correctly triggers. `lan_url` is never written: it
    # is for the person's own browser, and `projects.preview_url` is read only by code running here.
    first = next((s for s in out if s["url"] or s["lan_url"]), None)
    preview = await adopt_preview_url(db, project_id, first["url"] if first else "")
    return {"ok": ok, "services": out,
            "preview": {**preview, "lan_url": first["lan_url"] if first else ""}}


# One lock per PROJECT, process-wide: Glyph runs every session in ONE server process,
# and `_editor_starter` is reachable concurrently from each of them — `editor_state` only
# serialises calls WITHIN a run, never across two runs racing the same self-heal. `setdefault` is
# synchronous and `asyncio.Lock()` does not await, so two coroutines racing to create the SAME
# key's lock cannot interleave between the check and the store: only one `Lock` instance is ever
# kept for a given key, which is what makes locking on it actually exclusive.
_start_locks: dict[str, tuple[object, asyncio.Lock]] = {}


def _start_lock(project_id: str) -> asyncio.Lock:
    """Keyed on the project, not on (project, service). The finer key closed the duplicate-window
    race it was written for and left the coarser one open: two DIFFERENT services starting at once
    with no session yet each read `have_session = False` and each issue `new-session` under the same
    name. tmux refuses the second, `run_command` swallows a non-raising failure, and the loser still
    records a `running` row for a service that never started. `start_environment` creates the session
    too and held no lock at all, so the same race ran between the two functions as well.

    Both starters now hold this for their whole run. They are the only two, and neither calls the
    other, so there is no second key to deadlock against. The cost is that a self-heal waits out an
    environment start on the same project — the outcome we want anyway, since that start is usually
    already bringing up the very service the heal fired for.

    The loop is kept beside each lock and a lock from a DIFFERENT loop is replaced rather than
    reused: an `asyncio.Lock` binds to the loop it first blocks on, and blocking on it again from
    another one raises `bound to a different event loop`. The server has exactly one loop, so this
    changes nothing in production — but a module-level dict outlives any single loop, and under test
    every case gets a fresh one, which turned an honest contention test into that error. Still no
    await between the read and the store, so two coroutines cannot each install their own lock."""
    loop = asyncio.get_running_loop()
    held = _start_locks.get(project_id)
    if held is None or held[0] is not loop:
        held = (loop, asyncio.Lock())
        _start_locks[project_id] = held
    return held[1]


async def start_service(db, project_id: str, parts: list[tuple[str, str]], name: str, *,
                        run_command, smoke, poll_interval: float = 1.0,
                        timeout_override: float | None = None, fennara_status=None) -> dict:
    """Start exactly ONE named service — the gap `start_environment` leaves (I4): its early
    return treats a live session as "nothing more to do here", which is right for a second Start
    but wrong for a self-heal that fires because ONE service (typically the Godot editor) needs a
    nudge while everything else the session already hosts keeps running untouched. Starting every
    detected service over one failed Fennara tool call is its own bug — this is the fix for both
    halves: it works whether or not the session already exists, and it only ever touches `name`.

    `parts`/`name` together pick the exact `Service` from `resolve_project_plan` — the SAME plan
    `start_environment` resolves services from, so a name found here is one that plan would also
    have started. An unknown name is `{"ok": False, "error": ...}`, never a silent no-op.

    Idempotent the same way `start_environment` is, off a source close to but not exactly
    `environment_status`'s: a `running` row is necessary but not sufficient. `environment_status`'s
    liveness is SESSION-level (`live` = the tmux session exists at all) with no window-level check
    anywhere — nothing marks one service's row `exited` when only ITS window closes
    (`set_process_status` runs from `stop_environment` and dead-session/compose reconciliation
    only). So the exact case this exists to fix — the editor was started earlier, the user closed
    just its window, and `npm run dev` in another window kept the session alive — used to read as
    `running` forever: the row survived, the session survived, and nothing ever looked at the one
    window that mattered. `_stale_running_row` below closes that gap for tmux-hosted services;
    compose has no window to lose and is already reconciled against docker elsewhere
    (`adopt_sessions`), so it is exempt and behaves exactly as before.

    Never a duplicate window racing the first for the same project: no longer because a `running`
    row alone made a race structurally impossible (a stale row can now be overridden, which is the
    whole point), but because the check-and-start below runs under `_start_lock(project_id,
    svc.name)` — one lock per (project, service), held across the read-the-row-and-decide step and
    the window-or-session creation that follows it. Two concurrent callers (Glyph runs every
    session in one server process, and `_editor_starter` is reachable from any of them) now
    serialise on that lock instead of both observing "stale" and both issuing `new-window` for the
    same name — tmux does not itself refuse a duplicate window name, and two editors on one project
    is exactly the `ambiguous_project_binding` state only a person can resolve (`ready.py`)."""
    services = resolve_project_plan(parts)
    svc = next((s for s in services if s.name == name), None)
    if svc is None:
        return {"ok": False, "error": f"no such service: {name}"}
    async with _start_lock(project_id):
        session = tmux.session_name(project_id)
        anchor = _anchor(parts)
        existing = await run_command(tmux.list_sessions_argv(), anchor)
        have_session = session in tmux.parse_sessions(existing)
        status = await environment_status(db, project_id, parts, run_command=run_command)
        row = next((s for s in status["services"] if s["name"] == svc.name), None)
        if svc.where == "app" and svc.godot_root:
            # An editor opened as an app is only safe to launch when the process table SAYS nothing
            # is open on its folder. "Could not tell" with no row used to read as stopped, and a
            # launch then could put a second editor on the project.
            from glyph.devenv.plan import editor_root
            alive = await godot_editor_running(run_command, editor_root(svc))
            if alive is None:
                return {"ok": False, "error": (f"could not tell whether an editor is already open on "
                                               f"{editor_root(svc)} — not opening another"),
                        "service": {"name": svc.name, "state": "unknown"}}
        if (row and row.get("state") == "running"
                and not await _stale_running_row(run_command, session, svc)):
            return {"ok": True, "already_running": True,
                    "message": f"already running — attach with `tmux attach -t {session}`",
                    "service": row}
        command = tmux.service_command(svc)
        # After the already-running check, never before it: a service Glyph itself has running is
        # holding its own port, and that is the `already_running` answer above, not a collision.
        reserved = _port_reserved_result(svc, command)
        if reserved is not None:
            return {"ok": False, "error": reserved["reason"], "service": reserved}
        held = await _blocking_port_holder(run_command, svc)
        if held is not None:
            blocked = _port_in_use_result(svc, command, held)
            return {"ok": False, "error": blocked["reason"], "service": blocked}
        if _in_tmux(svc):
            argv = (tmux.window_argv(session, svc.name, command) if have_session
                    else tmux.new_session_argv(session, svc.name, command))
        else:
            argv = shlex.split(command)
        await run_command(argv, svc.root)
        await db.add_process(uuid.uuid4().hex, project_id, None, command, svc.root, None, None,
                             kind="compose" if svc.where == "compose" else "tmux", service=svc.name)

        limit = timeout_override if timeout_override is not None else (svc.ready or {}).get("timeout", 60)
        state, reason = "timeout", ""
        deadline = time.monotonic() + limit
        while True:
            res = await check_ready(svc, cwd=svc.root,
                                    pane_text=lambda: _pane(run_command, session, svc.name),
                                    run_command=run_command, smoke=smoke,
                                    fennara_status=fennara_status)
            reason = res["reason"]
            if res["ready"]:
                state = "ready"
                break
            if time.monotonic() >= deadline:
                break
            await asyncio.sleep(poll_interval)
        url, lan_url = await _observed_urls(run_command, session, svc, state)
        service = {"name": svc.name, "state": state, "reason": reason, "start": command,
                  "port": svc.port, "url": url, "lan_url": lan_url}
        return {"ok": state == "ready", "service": service}


async def _never_text() -> str:
    return ""


async def _never_smoke(url: str) -> dict:
    return {"passed": False, "output": ""}


async def _confirm_tmux_stop(run_command, cwd: str, svc, *, live: bool,
                             pids: set[int] | None, swept: set[int] | None):
    """Did this tmux-hosted service actually stop? `(error or None, warnings)`.

    Three ways to answer, in order of how much they prove.

    A session that was NOT live has nothing to confirm — there were no panes to enumerate and no
    processes to sweep — so it stops clean. That is Stop pressed twice, or an environment the
    person closed by hand, and failing it would make the ordinary case look broken.

    A live session we could not READ is a failure. `pids is None` means `list-panes` or `ps` came
    back empty while the session was up, and `swept is None` means the re-read afterwards did not
    work. Neither is evidence of anything, and "we could not look" must never be spent as a pass —
    that is precisely how a failure reads as a clean result.

    Otherwise the evidence is the pids themselves. Any of this service's own processes still in the
    table is the plain case: it is still running, and the row stays `running` to say so.

    The port is asked as well, and it is deliberately NOT allowed to decide. Once the pids are
    confirmed gone there is no pid left that could still be holding the socket, so anything
    listening on this service's declared port is by construction something else — and nothing
    available here can tell a neighbouring project's dev server apart from a survivor that was
    already an orphan before the enumeration ran. Failing on it would mark this row `running`
    forever whenever two repos share a port, which is a lie no amount of pressing Stop could clear.
    Swallowing it would be worse in the other direction: the next start either collides with that
    server or — the real damage — smoke-tests it and passes against the OLD build. So it is
    reported as a warning, and `_blocking_port_holder` refuses to start over it when that moment
    comes. The process walk is what catches a survivor, and it catches it by both descent and
    process group precisely so the port never has to."""
    if not live:
        return None, []
    if pids is None:
        return f"could not confirm '{svc.name}' stopped: its processes could not be listed", []
    if swept is None:
        return f"could not confirm '{svc.name}' stopped: the process table could not be re-read", []
    left = pids & swept
    if left:
        names = ", ".join(str(p) for p in sorted(left))
        return f"still running after stop (pid{'s' if len(left) > 1 else ''} {names})", []
    if svc.where != "host" or not svc.port:
        return None, []
    holders = await _port_holders(run_command, cwd, svc.port)
    if holders:
        pid = sorted(holders)[0]
        who = await _describe_pid(run_command, cwd, pid)
        return None, [{"name": svc.name, "port": svc.port, "pid": pid,
                       "warning": (f"'{svc.name}' stopped, but port {svc.port} is still held by PID "
                                   f"{pid}{(' — ' + who) if who else ''}. It is not a process this "
                                   f"environment started; starting again will not use that port.")}]
    return None, []


async def stop_environment(db, project_id: str, parts: list[tuple[str, str]], *, run_command,
                           settle: float = 0.4) -> dict:
    """Kill the tmux session first — nothing can restart inside a window that no longer
    exists — then reap what the panes left behind, then run each service's declared `stop`.
    `docker compose up -d` detaches, so a compose service keeps running unless its own
    `docker compose stop` is issued; the tmux kill alone does nothing to the containers.

    `run_command` swallows exit codes (see `open_fix_pr`'s git checkout in
    `glyph/improve/pr.py`, same caveat) — a real `docker compose stop` that fails still
    returns normally. So a raised exception is not the only way a stop can fail: for a
    compose service we re-check with `check_ready`'s `compose_healthy` afterward and ask
    docker where it actually landed, exactly as `start_environment` does to confirm it came
    up. Still reporting healthy after "stopping" is a failure whether or not the command
    raised.

    Either kind of failure must not block the rest from being attempted — but it must also
    never be marked `stopped`: that status is the claim that nothing is running, and a
    failed stop means we no longer believe that. The failing service's row is left `running`
    on purpose, so the Processes view keeps showing it — that's the entire point of the table.

    **A tmux service now gets that second signal too.** An earlier revision of this docstring said
    it could not have one — "the tmux session is gone, which is the whole story for them" — and
    that is wrong. It is very nearly right: `tmux kill-session` SIGHUPs the pane's whole process
    group, so an ordinary `npm run dev` -> `vite` -> `esbuild` tree does die with the session
    (measured, tmux 3.7c, against a real Vite tree). What escapes is a child that LEFT that group —
    `setsid`, a `detached` spawn, any self-daemonising server — which survives, reparents to PID 1
    and keeps holding its port, invisible to every later check. So the panes' process trees are
    read BEFORE the kill (`_pane_pids` + `reap.reapable`, which is the only moment the `ppid` links
    still exist), swept afterwards, and then RE-READ: a service whose pids are still alive is
    `failed` and keeps its `running` row, on exactly the argument the compose path above already
    makes. Its declared port is asked about too, but only ever reports — `_confirm_tmux_stop` has
    the reason it cannot be allowed to decide a verdict.

    "We could not look" is a failure here too, and the asymmetry is on purpose: while the session
    is LIVE, a `list-panes` or `ps` that comes back empty is a look that did not work, and claiming
    `stopped` off it is how a failure reads as a clean result. A session that is already gone is a
    different thing entirely — there was nothing to enumerate — and stops cleanly, so pressing Stop
    twice, or stopping an environment the user closed by hand, behaves as it always did.

    `settle` is the pause between re-reads while the reap lands; tests pass 0.

    `parts` is `(name, root_dir)` pairs, same as `start_environment` — each service's declared
    `stop` runs with ITS OWN repository as cwd (`svc.root`), not a shared one: `docker compose
    stop` resolves the compose file from cwd, and two parts' compose files are not interchangeable."""
    session = tmux.session_name(project_id)
    anchor = _anchor(parts)
    services = resolve_project_plan(parts)
    # Everything the panes hold, read while the session is still up. After `kill-session` a
    # survivor's parent is gone and nothing ties it to this project any more.
    live = session in tmux.parse_sessions(await run_command(tmux.list_sessions_argv(), anchor))
    panes = await _pane_pids(run_command, session, anchor) if live else {}
    rows_before = await _ps_rows(run_command, anchor) if live else None
    protect = _protect(rows_before) if rows_before else set()
    # A service ABSENT from a listing that worked has no window, so it has nothing to reap and
    # nothing to confirm — `set()`, a clean stop. A service missing because the listing itself came
    # back empty is a different thing and stays out of this dict entirely, so `_confirm_tmux_stop`
    # sees None and refuses to claim anything. Same rule `_stale_running_row` reads a window
    # listing by: a non-empty listing lacking a name is evidence, an empty one is not.
    owned: dict[str, set[int]] = {}
    for svc in services:
        if not _in_tmux(svc) or not panes or rows_before is None:
            continue
        owned[svc.name] = (reap.reapable(rows_before, [panes[svc.name]], protect=protect)
                           if svc.name in panes else set())
    await run_command(tmux.kill_argv(session), anchor)
    # One sweep for the whole session rather than one per service: the pids are already attributed
    # per service above (that is what the verification reads), and a single `kill` cannot leave one
    # window's tree half-signalled while another's is still being enumerated.
    swept = await _reap_tree(run_command, anchor, set().union(*owned.values()) if owned else set(),
                             settle=settle)
    # Rows are matched by the service they ARE, not by the text of their start command: an adopted
    # row, or one written before a command was re-rendered, has no matching command string and so
    # could never be cleared — leaving a `running` row for a service that is demonstrably down.
    cleared: set[str] = set()
    stopped, failed, warnings = [], [], []
    for svc in services:
        error = None
        if svc.where == "app":
            # The tmux kill above cannot reach it — it was launched detached and has no window.
            res = await _stop_app_service(db, project_id, svc, run_command=run_command)
            if res.get("ok"):
                stopped.append(svc.name)          # its row is cleared by the helper itself
            else:
                failed.append({"name": svc.name, "error": res.get("error")})
            continue
        if svc.stop:
            try:
                await run_command(shlex.split(svc.stop), svc.root)
            except Exception as exc:
                error = str(exc)
        if error is None and "compose_healthy" in (svc.ready or {}):
            # The re-check gets the same per-service guard the stop command has: a check that
            # blows up must cost us this one service, never the ones after it. And a check we
            # could not complete is a failure, not a pass — "we could not look" is exactly the
            # state in which we must keep believing the container is still up.
            try:
                still = await check_ready(svc, cwd=svc.root, pane_text=_never_text,
                                          run_command=run_command, smoke=_never_smoke)
            except Exception as exc:
                error = f"could not confirm it stopped: {exc}"
            else:
                if still["ready"]:
                    error = f"still running after stop ({still['reason']})"
        if error is None and _in_tmux(svc):
            error, warned = await _confirm_tmux_stop(run_command, svc.root, svc, live=live,
                                                     pids=owned.get(svc.name), swept=swept)
            warnings.extend(warned)
        if error is not None:
            failed.append({"name": svc.name, "error": error})
            continue
        cleared.add(svc.name)
        stopped.append(svc.name)
    for row in (await db.list_processes())["running"]:
        if (row["project_id"] == project_id and row.get("kind") in ("tmux", "compose")
                and (row.get("service") or "") in cleared):
            await db.set_process_status(row["id"], "stopped")
    out = {"ok": not failed, "stopped": stopped, "failed": failed}
    if warnings:
        out["warnings"] = warnings
    return out


_PATH_ARG = re.compile(r"--path(?:=|\s+)(.+?)(?=\s+-{1,2}[A-Za-z]|\s*$)")


def _editor_pids_from(listing: str, root: str) -> list[str]:
    """PIDs in a `ps -eo pid=,args=` listing that are a Godot editor open on `root`.

    Both argument spellings count, because both occur: Glyph starts `--path <root> --editor` via
    `open -a`, and a person starting Godot from its own project manager produces the same. A
    headless run or an export names the root too and is not an open editor."""
    target = os.path.realpath(root).rstrip("/")
    out: list[str] = []
    for line in (listing or "").splitlines():
        line = line.strip()
        pid, _, args = line.partition(" ")
        low = args.lower()
        if not pid.isdigit() or "godot" not in low:
            continue
        # The value of `--path`, whole, compared as a resolved path. A substring test matched an
        # editor on `game-old` for `game`; ending the path at any space still matched `game copy`
        # (Finder's Duplicate) and `game 2`, because `ps` prints argv joined by spaces with no
        # quoting. A value runs to the next ` --flag` or the end of the line. This list is what
        # `_stop_app_service` kills.
        values = [m.group(1).rstrip("/") for m in _PATH_ARG.finditer(args)]
        if not any(v and os.path.realpath(v) == target for v in values):
            continue
        # `-e` is Godot's own spelling when the editor restarts itself (Project > Reload Current
        # Project re-execs `--path <project> -e`); missing it read a live editor as closed, and a
        # new-instance launch then put a second editor beside it.
        if "--editor" not in low and not re.search(r"(?:^|\s)-e(?:\s|$)", args):
            continue
        if "--headless" in low or "--export" in low:
            continue
        out.append(pid)
    return out


async def godot_editor_pids(run_command, root: str) -> list[str] | None:
    """PIDs of the Godot editors open on `root`, or None for "could not tell" — see
    `godot_editor_running` for why the tri-state matters."""
    try:
        listing = await run_command(["ps", "-eo", "pid=,args="], root)
    except Exception:
        return None
    if not (listing or "").strip():
        return None
    return _editor_pids_from(listing, root)


async def godot_editor_running(run_command, root: str) -> bool | None:
    """Is a Godot editor open on `root` — whoever started it? True / False / None for "could not
    tell".

    Asks the process table rather than Glyph's own rows, and that is the whole point: an editor the
    user opened by hand has no row and no tmux window here, and treating that as "nothing is
    running" would open a SECOND editor beside theirs — the ambiguous binding only a person can
    untangle, with their unsaved work stranded in the first one.

    Tri-state on purpose, and the caller must treat None as "do not start". `run_command` swallows a
    non-raising failure into "", which is indistinguishable from "no process matched", so an empty
    answer cannot be read as "no editor": it is the same "we could not tell" that
    `_stale_running_row` and `environment_status` already fall back on. A real `ps` always prints at
    least its own header-less self, so an empty result means the call did not work.

    Matching is on the resolved root appearing in a command line that also names a godot binary.
    Both spellings are covered because both occur: Glyph starts `godot --editor --path <root>` and
    Godot's own project manager starts `godot --path <root> --editor`."""
    pids = await godot_editor_pids(run_command, root)
    return None if pids is None else bool(pids)


async def _stop_app_service(db, project_id: str, svc, *, run_command) -> dict:
    """Close a detached GUI service by killing its process — there is no window to kill.

    Refuses on "could not tell" and reports failure if anything is still alive afterwards, the same
    rule the tmux path follows: the caller starts a replacement on `ok`, so a stop we did not
    witness becomes a second editor beside the live one. Killing NOTHING is a success — the service
    is already closed, which is exactly the state the caller wanted."""
    from glyph.devenv.plan import editor_root
    folder = editor_root(svc)
    pids = await godot_editor_pids(run_command, folder)
    if pids is None:
        return {"ok": False, "error": f"could not tell whether '{svc.name}' is running"}
    for pid in pids:
        try:
            await run_command(["kill", pid], svc.root)
        except Exception as exc:
            return {"ok": False, "error": f"could not stop '{svc.name}': {exc}"}
    if pids:
        await asyncio.sleep(1.5)          # a GUI app needs a moment to fold up
    left = await godot_editor_pids(run_command, folder)
    if left is None or left:
        return {"ok": False, "error": f"'{svc.name}' is still running after kill"}
    for row in (await db.list_processes())["running"]:
        if row["project_id"] == project_id and (row.get("service") or "") == svc.name:
            await db.set_process_status(row["id"], "stopped")
    return {"ok": True, "stopped": svc.name}


async def stop_service(db, project_id: str, parts: list[tuple[str, str]], name: str, *,
                       run_command, settle: float = 0.4) -> dict:
    """Stop exactly ONE service — the gap `stop_environment` leaves, which kills the whole tmux
    session and everything else running in it.

    Written for the daemon-restart path: bringing a Godot editor back must not take down the dev
    server, the database and every other window beside it. A compose service is refused rather than
    half-handled — its container outlives the session and its `stop` command is `stop_environment`'s
    business, and quietly doing nothing under a name that says "stop" is worse than saying no.

    The row is set `stopped` only when the window is actually gone AND the processes it held are
    too. "Gone" for the window means a NON-EMPTY listing that lacks it: `run_command` swallows exit
    codes, so a `kill-window` that failed returns normally, and an empty listing is
    indistinguishable from a `list-windows` that failed — so an empty listing is refused, on the
    same rule `_stale_running_row` and `environment_status` follow. "Gone" for the processes is
    `_confirm_tmux_stop`, reading the tree this function enumerated before the window died; a
    window closes without taking a child that left its process group, which is the measurement
    `stop_environment`'s docstring carries.

    A service the plan knows about is not necessarily a service Glyph started: `resolve_project_plan`
    yields `godot-editor` for any project with a `project.godot`, whether the editor was opened by
    Glyph or by hand. A hand-opened editor has no window here, so the listing will not contain it and
    this answers not-ok — which is the right answer, because Glyph cannot stop what it did not
    start."""
    svc = next((s for s in resolve_project_plan(parts) if s.name == name), None)
    if svc is None:
        return {"ok": False, "error": f"no such service: {name}"}
    if svc.where == "app":
        return await _stop_app_service(db, project_id, svc, run_command=run_command)
    if not _in_tmux(svc):
        return {"ok": False, "error": f"'{name}' is a compose service — use stop_environment"}
    async with _start_lock(project_id):     # never race the starter for the same project
        session = tmux.session_name(project_id)
        anchor = _anchor(parts)
        target = await window_target(run_command, session, svc.name)
        # Read the pane's tree BEFORE the window dies, for `stop_environment`'s reason: once the
        # pane is gone a survivor has reparented to PID 1 and nothing connects it to this service.
        panes = await _pane_pids(run_command, session, anchor)
        rows_before = await _ps_rows(run_command, anchor)
        pids = None
        if panes and rows_before is not None:
            pids = (reap.reapable(rows_before, [panes[svc.name]], protect=_protect(rows_before))
                    if svc.name in panes else set())
        try:
            await run_command(tmux.kill_window_argv(session, target), anchor)
        except Exception as exc:
            return {"ok": False, "error": f"could not stop '{name}': {exc}"}
        listed = tmux.parse_windows(await run_command(tmux.list_windows_argv(session), anchor))
        if not listed:
            # "Could not tell", not "it is gone" — `run_command` returns "" for a non-raising
            # failure exactly as it would for a session with no windows, and a live session always
            # has at least one. `_stale_running_row` and `environment_status` both fall back to the
            # row here; this must too, and the direction matters more here than there: the caller
            # (`glyph.plugins.godot.editor._editor_restarter`) starts a replacement editor on `ok`, so a stop we did not
            # witness becomes a SECOND `godot --editor` beside the live one — the ambiguous binding
            # only a person can untangle, with their unsaved work stranded in the first.
            return {"ok": False, "error": f"could not confirm '{name}' stopped: no window listing"}
        if svc.name in listed:
            return {"ok": False, "error": f"'{name}' is still listed after kill-window"}
        # The window being gone is not the same as its processes being gone — see
        # `stop_environment`'s docstring for the measurement. The caller
        # (`glyph.plugins.godot.editor._editor_restarter`) starts a replacement on `ok`, so an unconfirmed stop here is
        # a second server beside the live one, which is the same reason the window listing above is
        # refused when empty.
        swept = await _reap_tree(run_command, anchor, pids or set(), settle=settle)
        error, warned = await _confirm_tmux_stop(run_command, svc.root, svc, live=True,
                                                 pids=pids, swept=swept)
        if error is not None:
            return {"ok": False, "error": error}
        for row in (await db.list_processes())["running"]:
            if (row["project_id"] == project_id and row.get("kind") == "tmux"
                    and (row.get("service") or "") == svc.name):
                await db.set_process_status(row["id"], "stopped")
        out = {"ok": True, "stopped": svc.name}
        if warned:
            out["warnings"] = warned
        return out


async def observe_running_url(db, project_id: str, parts: list[tuple[str, str]], *,
                              run_command, smoke=None, answers=None) -> dict:
    """The address a RUNNING environment printed for itself — read now, off its windows.

    `_start_environment` reads each pane once, the moment a service reaches ready. A dev server
    whose port opens before its banner prints is ready with nothing on the screen yet, so nothing
    was adopted, and a status path that only read `projects.preview_url` called a plainly running
    app address-less on every later look. This is the same observation, made when someone looks.

    From the SCROLLBACK, not the visible pane. Glyph never sizes a window, so a detached one is
    80x24, and Vite clears the screen on every hot update in a TTY: one edit after start and the
    banner was gone from the visible pane while still sitting in the history. `find_url` takes the
    last announcing line, so a watch-mode restart's newer banner still wins. (`_pane` stays
    visible-only: readiness must not see an old run's needle.)

    Only from a service that is serving NOW — the start path's rule, because it is the same
    evidence. A service that declares a port or an address must answer on it (a crashed nodemon
    still has its old "listening on" line in the history and its window still open); one that
    declares a log line must have printed it AND still accept connections on the address it printed
    — the history keeps a crashed service's ready line too (`answers`: a connection, because its root
    need not be a page and its certificate need not be one an HTTP client trusts); one that declares
    nothing has nothing to hold it to.
    Host services only, first in start order, and `adopt_preview_url` writes only into an EMPTY
    field — a person's value stands. Returns `{"url", "lan_url"}`, both "" when nothing was seen.
    Never raises: a window that cannot be read is an address not seen.
    """
    try:
        anchor = _anchor(parts)
        session = tmux.session_name(project_id)
        if session not in tmux.parse_sessions(await run_command(tmux.list_sessions_argv(), anchor)):
            return {"url": "", "lan_url": ""}
        for svc in resolve_project_plan(parts):
            if svc.where != "host":
                continue
            try:
                target = await window_target(run_command, session, svc.name)
                history = await run_command(tmux.history_argv(session, target), anchor) or ""
            except Exception:
                continue
            ready = svc.ready or {}
            if "log" in ready:
                if str(ready["log"]) not in history:
                    continue                          # it never said it was ready
            elif ("port" in ready or "http" in ready) and smoke is not None:
                try:
                    res = await check_ready(svc, cwd=svc.root, pane_text=lambda: _text(history),
                                            run_command=run_command, smoke=smoke)
                except Exception:
                    continue
                if not res.get("ready"):
                    continue                          # its window is open; it is not serving
            url, lan = find_url(history), find_network_url(history)
            if "log" in ready and (url or lan) and answers is not None:
                try:
                    alive = await answers(url or lan)
                except Exception:
                    alive = None
                if alive is False:
                    continue                          # it said it was ready once; nothing listens now
                if alive is None:
                    # Could not tell. Taking the next service's address instead would store the
                    # wrong one for good — the field is only ever written while it is empty.
                    return {"url": "", "lan_url": ""}
            if url or lan:
                if url:
                    await adopt_preview_url(db, project_id, url)
                return {"url": url, "lan_url": lan}
    except Exception:
        pass
    return {"url": "", "lan_url": ""}


async def _text(value: str) -> str:
    return value


async def environment_status(db, project_id: str, parts: list[tuple[str, str]], *, run_command) -> dict:
    """Same shape as `start_environment`'s services — `{"name", "where", "start", "state"}` —
    so callers don't have to reconcile two different service shapes for one environment.

    `parts` is `(name, root_dir)` pairs, same as `start_environment` and `stop_environment` — the
    plan (and so the set of names checked against the process table) is `resolve_project_plan`'s,
    the exact one those two functions used to create and clear the rows being checked here."""
    session = tmux.session_name(project_id)
    anchor = _anchor(parts)
    live = session in tmux.parse_sessions(await run_command(tmux.list_sessions_argv(), anchor))
    # Window-level, not session-level. A tmux session outlives any one of its windows, so a service
    # whose process died out of a session still up around its siblings reported `running` here while
    # nothing was there — and this is the answer the Dev-env tab renders. `_stale_running_row`
    # already asks exactly this question on the start path; the two now agree. An EMPTY listing is
    # read as "could not tell" and falls back to the row, for that function's reason: `run_command`
    # returns "" for a non-raising failure exactly as it would for a session with no windows, and a
    # live session always has at least one.
    windows = tmux.parse_windows(
        await run_command(tmux.list_windows_argv(session), anchor)) if live else {}
    rows = {(row.get("service") or "") for row in (await db.list_processes())["running"]
            if row["project_id"] == project_id and row.get("kind") in ("tmux", "compose")}
    services = []
    any_running = False
    for svc in resolve_project_plan(parts):
        command = tmux.service_command(svc)
        # A compose service does not live in the tmux session — its container outlives both the
        # session and Glyph — so its state is its own row, reconciled against docker by
        # `adopt_sessions`. Only tmux-hosted services need the session to be alive.
        if svc.where == "app":
            # No row required, and no window to ask about. An `app` service is the Godot editor,
            # and what matters is whether ONE is open on this project — by Glyph or by the person
            # sitting in front of it. Reporting a hand-opened editor as stopped would let
            # `start_service` open a second one beside it, the ambiguous binding only a person can
            # untangle. "Could not tell" keeps the row's claim, like every other reader here.
            from glyph.devenv.plan import editor_root
            alive = await godot_editor_running(run_command, editor_root(svc))
            running = (svc.name in rows) if alive is None else alive
        else:
            running = svc.name in rows and (
                svc.where == "compose" or (live and (not windows or svc.name in windows)))
        any_running = any_running or running
        services.append({"name": svc.name, "where": svc.where, "start": command,
                         "state": "running" if running else "stopped"})
    return {"ok": True, "running": any_running, "services": services}


async def _compose_is_up(run_command, cwd: str, name: str) -> bool:
    """Ask docker, not the process table. Raises when we could not look at all."""
    probe = Service(name=name, where="compose", start="", ready={"compose_healthy": name})
    res = await check_ready(probe, cwd=cwd, pane_text=_never_text,
                            run_command=run_command, smoke=_never_smoke)
    return bool(res["ready"])


async def adopt_sessions(db, *, run_command) -> int:
    """Reconcile what is actually running with the process table, both ways and for both kinds.

    These rows are exempt from the startup orphan sweep (`Database.OUTLIVING_KINDS`) precisely so
    this can be the thing that decides their fate — with the service identity intact, so a live
    environment stays matchable by `environment_status` and stoppable by `stop_environment`.

    tmux rows are settled by whether their session is in `list-sessions`. Compose rows cannot be:
    a detached container outlives the session that started it and has no session of its own, so it
    is asked of docker directly, per (project, working dir). A check that will not run at all —
    docker absent, daemon down — leaves the row `running`: "we could not look" is exactly the state
    in which we must keep believing the container is up, the same rule the stop path follows."""
    live = set(tmux.parse_sessions(await run_command(tmux.list_sessions_argv(), ".")))
    by_session: dict[str, list[dict]] = {}
    compose_rows: list[dict] = []
    for row in (await db.list_processes())["running"]:
        if not row["project_id"]:
            continue
        if row.get("kind") == "tmux":
            by_session.setdefault(tmux.session_name(row["project_id"]), []).append(row)
        elif row.get("kind") == "compose":
            compose_rows.append(row)
    adopted = 0
    for name in live - set(by_session):
        project_id = name[len(tmux.SESSION_PREFIX):]
        await db.add_process(uuid.uuid4().hex, project_id, None, f"tmux session {name}", None,
                             None, None, kind="tmux")
        adopted += 1
    for name, rows in by_session.items():
        if name not in live:
            for row in rows:          # every service of a dead session, not just the last one seen
                await db.set_process_status(row["id"], "exited")
    for row in compose_rows:
        service, cwd = (row.get("service") or ""), (row.get("cwd") or "")
        if not service or not cwd:
            continue                  # nothing to ask docker about; leave it visible
        try:
            up = await _compose_is_up(run_command, cwd, service)
        except Exception:
            continue
        if not up:
            await db.set_process_status(row["id"], "exited")
    return adopted
