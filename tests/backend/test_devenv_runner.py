import asyncio
import contextlib
import json
import os
import shutil
import signal
import socket
import sys
import pytest
import pytest_asyncio

from glyph.devenv import reap, tmux
from glyph.persistence.db import Database
from glyph.devenv.runner import (
    start_environment, start_service, stop_environment, stop_service, adopt_sessions,
    environment_status,
)


@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    try:
        yield d
    finally:
        await d.close()


def _repo(tmp_path):
    (tmp_path / "package.json").write_text(json.dumps({"scripts": {"dev": "next dev"}}))
    (tmp_path / ".glyph").mkdir(exist_ok=True)
    (tmp_path / ".glyph" / "dev-env.yaml").write_text(
        "services:\n  - name: dev\n    where: host\n    start: npm run dev\n"
        "    ready: { log: 'ready in' }\n")
    return str(tmp_path)


def _repo_mixed(tmp_path):
    """A compose service ("web", with a declared `stop`) alongside a host service ("dev",
    with none) — so stop behavior can be told apart per service."""
    (tmp_path / "docker-compose.yml").write_text("services:\n  web:\n    image: nginx\n")
    (tmp_path / "package.json").write_text(json.dumps({"scripts": {"dev": "next dev"}}))
    return str(tmp_path)


def _tmux(pane="ready in 1ms\n", sessions="", fail_on=None, compose_ps="", windows="", slow=False,
          leak=(), unkillable=(), ports=None, blind=()):
    """`compose_ps` is what `docker compose ps --format json ...` answers — default "" means
    "nothing reported", i.e. not running, since a stopped service's `docker compose ps` line
    for it disappears.

    `windows` seeds the window names already open in every session named in `sessions`
    (space-separated) — standing in for windows a PREVIOUS run opened that this fake never saw
    itself. A window opened THROUGH this fake (`new-session`'s or `new-window`'s `-n`) is recorded
    automatically and needs no seeding; `list-windows` answers from this same tracked state either
    way, so `start_service`'s stale-row check sees exactly what a real tmux session would report.

    It also models the MACHINE, because the stop path now asks about processes and ports rather
    than only about windows. Every window gets a pane process and one child of it, sharing the
    pane's process group — the shape `npm run dev` -> `node .../vite` really has (measured). A
    `kill-session`/`kill-window` reaps that group, which is what real tmux does.

    `leak` names the windows whose CHILD survives that reap — the `setsid` escape, the one thing
    tmux genuinely cannot reach. It stays killable by an explicit `kill`, so it models a reap that
    WORKS. `unkillable` names windows whose child survives even that, so a stop can be shown
    failing honestly. `ports` is `{port: [pid, ...]}` for `lsof`; the pid may be a child's (a
    service still serving) or a stranger's. `blind` names commands the fake refuses to answer at
    all — `"panes"`, `"ps"` or `"lsof"` — standing in for a tool that is missing or a call that
    failed, which must never read as "nothing is running"."""
    calls = []
    # Stateful about sessions, because "did a session survive?" is the thing under test: a session
    # this fake was asked to create is listed afterwards, and a killed one is not.
    livenames = {n for n in (sessions or "").split() if n}
    live_windows: dict[str, set[str]] = {n: set((windows or "").split()) for n in livenames}
    next_id = [0]
    # pids well above any real one (macOS caps at 99998), so the fake table can never collide with
    # this test process's own pid or group — which `_protect` reads from the live machine.
    pane_pid: dict[tuple[str, str], int] = {}
    procs: dict[int, tuple[int, int]] = {}      # pid -> (ppid, pgid)
    immortal: set[int] = set()                  # survives `kill` too, so a stop can fail honestly
    allocated: set[int] = set()                 # every pid this fake invented, alive or reaped
    next_pid = [500000]

    def _open(session, window):
        """Give a window a pane process and one child sharing its group, as tmux would."""
        if (session, window) in pane_pid:
            return
        next_pid[0] += 10
        pid = next_pid[0]
        pane_pid[(session, window)] = pid
        procs[pid] = (1, pid)                   # tmux setsid's the pane: it leads its own group
        procs[pid + 1] = (pid, pid)             # the server the start command spawned
        allocated.update({pid, pid + 1})
        if window in unkillable:
            immortal.add(pid + 1)

    def _reap(session, window):
        """What `kill-session`/`kill-window` reaches: the pane's process group, minus anything
        that left it."""
        pid = pane_pid.pop((session, window), None)
        if pid is None:
            return
        procs.pop(pid, None)
        if window not in leak and window not in unkillable:
            procs.pop(pid + 1, None)

    for name in livenames:
        for w in live_windows[name]:
            _open(name, w)

    async def rc(argv, cwd):
        # `slow` yields to the event loop on every call. A plain async function that never awaits
        # runs start-to-finish without giving another task a turn, so two concurrent starts could
        # not interleave at all and a race test would pass against unlocked code.
        if slow:
            await asyncio.sleep(0)
        calls.append(argv)
        if fail_on and argv[:len(fail_on)] == fail_on:
            raise RuntimeError("boom")
        if argv[:2] == ["tmux", "capture-pane"]:
            return pane
        if argv[:2] == ["tmux", "new-session"]:
            name = argv[argv.index("-s") + 1]
            livenames.add(name)
            window = argv[argv.index("-n") + 1]
            live_windows.setdefault(name, set()).add(window)
            _open(name, window)
            return ""
        if argv[:2] == ["tmux", "new-window"]:
            session = argv[argv.index("-t") + 1]
            window = argv[argv.index("-n") + 1]
            live_windows.setdefault(session, set()).add(window)
            _open(session, window)
            return ""
        if argv[:2] == ["tmux", "kill-window"]:
            sess, _, win = argv[argv.index("-t") + 1].partition(":")
            wins = live_windows.get(sess, set())
            # a real kill-window takes a name or an id; this fake tracks names, and an id was
            # resolved from the same listing window_target read it out of
            if win in wins:
                wins.discard(win)
            elif win.startswith("@") and wins:
                win = sorted(wins)[0]
                wins.discard(win)
            _reap(sess, win)
            return ""
        if argv[:2] == ["tmux", "kill-session"]:
            name = argv[argv.index("-t") + 1]
            livenames.discard(name)
            for win in list(live_windows.pop(name, set())):
                _reap(name, win)
            return ""
        if argv[:2] == ["tmux", "list-panes"]:
            if "panes" in blind:
                return ""
            session = argv[argv.index("-t") + 1]
            return "".join(f"{w}\t{pane_pid[(session, w)]}\n"
                           for w in sorted(live_windows.get(session, set()))
                           if (session, w) in pane_pid)
        if argv[:2] == ["ps", "-eo"] and argv[2].startswith("pid=,ppid=,pgid="):
            if "ps" in blind:
                return ""
            # a real `ps -e` always prints this process too, which is what makes an EMPTY answer
            # mean "the call failed" rather than "the machine is empty"
            rows = [f"{os.getpid()} {os.getppid()} {os.getpgid(0)}"]
            rows += [f"{pid} {ppid} {pgid}" for pid, (ppid, pgid) in sorted(procs.items())]
            return "\n".join(rows) + "\n"
        if argv[:1] == ["kill"]:
            for raw in argv[2:]:
                pid = int(raw)
                if pid in procs and pid not in immortal:
                    procs.pop(pid, None)
            return ""
        if argv[:1] == ["lsof"]:
            if "lsof" in blind:
                return ""
            port = int(argv[2].split(":")[-1])
            # A pid this fake invented disappears when it is reaped. A pid it did not — some other
            # program on the machine — is a stranger and keeps holding the port either way.
            return "".join(f"{p}\n" for p in (ports or {}).get(port, [])
                           if p in procs or p not in allocated)
        if argv[:2] == ["ps", "-o"]:
            return "node fake-server\n"
        if argv[:2] == ["tmux", "list-sessions"]:
            return "".join(f"{n}\n" for n in sorted(livenames))
        if argv[:2] == ["tmux", "list-windows"]:
            names = sorted(live_windows.get(argv[argv.index("-t") + 1], set()))
            lines = []
            for wname in names:
                next_id[0] += 1
                lines.append(f"{wname}\t@{next_id[0]}")
            return "".join(f"{line}\n" for line in lines)
        if argv[:3] == ["docker", "compose", "ps"]:
            return compose_ps
        return ""
    return rc, calls


async def _no_smoke(url):
    return {"passed": False, "output": "no answer"}


async def test_starting_records_the_service_so_it_cannot_run_unseen(db, tmp_path):
    rc, calls = _tmux()
    res = await start_environment(db, "p1", [("", _repo(tmp_path))], run_command=rc, smoke=_no_smoke)
    assert res["ok"] is True
    assert res["services"][0]["state"] == "ready"
    rows = (await db.list_processes())["running"]
    assert [r["kind"] for r in rows] == ["tmux"]
    assert rows[0]["project_id"] == "p1"


async def test_started_service_carries_the_command_that_was_run(db, tmp_path):
    """Task 8 renders the README from the commands that actually ran, so start_environment must
    hand back the command alongside name/state/reason — not just the first three fields."""
    rc, _ = _tmux()
    res = await start_environment(db, "p1", [("", _repo(tmp_path))], run_command=rc, smoke=_no_smoke)
    assert res["services"][0]["start"] == "npm run dev"


async def test_a_service_that_never_signals_ready_is_named_not_swallowed(db, tmp_path):
    rc, _ = _tmux(pane="compiling…\n")
    res = await start_environment(db, "p1", [("", _repo(tmp_path))], run_command=rc,
                                  smoke=_no_smoke, poll_interval=0, timeout_override=0)
    assert res["ok"] is False
    assert res["services"][0]["state"] == "timeout"
    assert "ready in" in res["services"][0]["reason"]


async def test_stopping_kills_the_session_and_marks_the_row(db, tmp_path):
    rc, calls = _tmux()
    await start_environment(db, "p1", [("", _repo(tmp_path))], run_command=rc, smoke=_no_smoke)
    await stop_environment(db, "p1", [("", _repo(tmp_path))], run_command=rc)
    assert ["tmux", "kill-session", "-t", "glyph-p1"] in calls
    assert (await db.list_processes())["running"] == []


async def test_stopping_runs_the_declared_stop_for_compose_but_not_for_host(db, tmp_path):
    """`docker compose up -d` detaches — killing the tmux window does nothing to the
    container. The compose service's declared `stop` must run, followed by the
    `compose_healthy` re-check (run_command swallows exit codes, so the stop's own return
    isn't proof); the host service has neither `stop` nor a healthy re-check, so it must add
    no extra command at all."""
    rc, calls = _tmux()
    root = _repo_mixed(tmp_path)
    await stop_environment(db, "p1", [("", root)], run_command=rc)
    # The session is not live, so there are no panes to enumerate and nothing to reap — the stop
    # asks tmux whether it is live, kills it anyway (harmless, and the only thing that could race
    # us), and then does exactly what it always did for each kind of service.
    assert calls == [["tmux", "list-sessions", "-F", "#{session_name}"],
                     ["tmux", "kill-session", "-t", "glyph-p1"],
                     ["docker", "compose", "stop", "web"],
                     ["docker", "compose", "ps", "--format", "json", "web"]]


async def test_stopping_kills_the_session_before_running_declared_stops(db, tmp_path):
    rc, calls = _tmux()
    root = _repo_mixed(tmp_path)
    await stop_environment(db, "p1", [("", root)], run_command=rc)
    kill_idx = calls.index(["tmux", "kill-session", "-t", "glyph-p1"])
    stop_idx = calls.index(["docker", "compose", "stop", "web"])
    assert kill_idx < stop_idx


async def test_a_service_with_no_declared_stop_produces_no_extra_command(db, tmp_path):
    rc, calls = _tmux()
    await stop_environment(db, "p1", [("", _repo(tmp_path))], run_command=rc)
    assert calls == [["tmux", "list-sessions", "-F", "#{session_name}"],
                     ["tmux", "kill-session", "-t", "glyph-p1"]]


async def test_a_failing_stop_reports_itself_and_leaves_its_row_running(db, tmp_path):
    """A failure in one service's stop command must not prevent the OTHER services from being
    attempted or marked — but the failing one is a container we no longer believe is stopped,
    so its row must stay `running` and the failure must be visible in the response, not
    swallowed. Marking it `stopped` anyway would recreate the exact invisible-process failure
    this feature exists to remove."""
    root = _repo_mixed(tmp_path)
    starter, _ = _tmux()
    await start_environment(db, "p1", [("", root)], run_command=starter, smoke=_no_smoke,
                            poll_interval=0, timeout_override=0)
    rc, calls = _tmux(fail_on=["docker", "compose", "stop"])
    res = await stop_environment(db, "p1", [("", root)], run_command=rc)
    assert res["ok"] is False
    assert [f["name"] for f in res["failed"]] == ["web"]
    assert res["stopped"] == ["dev"]
    assert ["docker", "compose", "stop", "web"] in calls
    rows = (await db.list_processes())["running"]
    assert [r["command"] for r in rows] == ["docker compose up -d web"]


async def test_a_stop_that_returns_normally_but_leaves_it_healthy_is_still_a_failure(db, tmp_path):
    """`run_command` swallows exit codes — a real `docker compose stop` that fails still returns
    normally, so a raised exception can't be the only failure signal. If `compose_healthy` still
    reports the service up afterward, that is a failure regardless of what the stop command
    returned, and the row must stay `running`."""
    root = _repo_mixed(tmp_path)
    starter, _ = _tmux()
    await start_environment(db, "p1", [("", root)], run_command=starter, smoke=_no_smoke,
                            poll_interval=0, timeout_override=0)
    still_up = json.dumps({"Service": "web", "Health": "running"})
    rc, calls = _tmux(compose_ps=still_up)
    res = await stop_environment(db, "p1", [("", root)], run_command=rc)
    assert res["ok"] is False
    assert [f["name"] for f in res["failed"]] == ["web"]
    assert res["stopped"] == ["dev"]
    assert ["docker", "compose", "stop", "web"] in calls
    rows = (await db.list_processes())["running"]
    assert [r["command"] for r in rows] == ["docker compose up -d web"]


async def test_a_verification_that_raises_costs_only_its_own_service(db, tmp_path):
    """The post-stop re-check is as fallible as the stop command — a malformed `compose ps`
    answer or a runner that throws. If that escapes, it aborts the stop for every service
    still to come, which is exactly what the per-service guard on the stop command exists to
    prevent. And a check we could not complete is not proof of a clean stop: the service we
    could not confirm is a failure with its row left `running`, while the one that verified
    cleanly is still stopped and marked."""
    (tmp_path / "docker-compose.yml").write_text(
        "services:\n  web:\n    image: nginx\n  api:\n    image: nginx\n")
    root = str(tmp_path)
    starter, _ = _tmux()
    await start_environment(db, "p1", [("", root)], run_command=starter, smoke=_no_smoke,
                            poll_interval=0, timeout_override=0)
    rc, calls = _tmux(fail_on=["docker", "compose", "ps", "--format", "json", "web"])
    res = await stop_environment(db, "p1", [("", root)], run_command=rc)
    assert res["ok"] is False
    assert [f["name"] for f in res["failed"]] == ["web"]
    assert res["stopped"] == ["api"]
    assert ["docker", "compose", "stop", "api"] in calls
    rows = (await db.list_processes())["running"]
    assert [r["command"] for r in rows] == ["docker compose up -d web"]


async def test_stopping_marks_every_row_when_all_stops_succeed(db, tmp_path):
    """The stop command returns normally AND `compose_healthy` then reports it down (the default
    `compose_ps=""` in `_tmux`) — the genuinely clean case."""
    root = _repo_mixed(tmp_path)
    starter, _ = _tmux()
    await start_environment(db, "p1", [("", root)], run_command=starter, smoke=_no_smoke,
                            poll_interval=0, timeout_override=0)
    rc, _ = _tmux()
    res = await stop_environment(db, "p1", [("", root)], run_command=rc)
    assert res["ok"] is True
    assert res["failed"] == []
    assert set(res["stopped"]) == {"web", "dev"}
    assert (await db.list_processes())["running"] == []


async def test_environment_status_reports_stopped_when_nothing_is_running(db, tmp_path):
    rc, _ = _tmux(sessions="")
    res = await environment_status(db, "p1", [("", _repo(tmp_path))], run_command=rc)
    assert res["ok"] is True
    assert res["running"] is False
    assert [s["state"] for s in res["services"]] == ["stopped"]


async def test_environment_status_reports_running_after_a_start(db, tmp_path):
    root = _repo(tmp_path)
    rc, _ = _tmux()
    await start_environment(db, "p1", [("", root)], run_command=rc, smoke=_no_smoke)
    res = await environment_status(db, "p1", [("", root)], run_command=rc)
    assert res["running"] is True
    assert res["services"][0] == {"name": "dev", "where": "host",
                                  "start": "npm run dev", "state": "running"}


async def test_environment_status_ignores_a_foreign_session(db, tmp_path):
    rc, _ = _tmux(sessions="someone-elses\n")
    res = await environment_status(db, "p1", [("", _repo(tmp_path))], run_command=rc)
    assert res["running"] is False
    assert res["services"][0]["state"] == "stopped"


async def test_adoption_re_records_a_session_that_outlived_us(db):
    """Without this, "survives restart" recreates exactly the invisible-process problem."""
    rc, _ = _tmux(sessions="glyph-p1\nsomeone-elses\n")
    n = await adopt_sessions(db, run_command=rc)
    assert n == 1
    rows = (await db.list_processes())["running"]
    assert [(r["project_id"], r["kind"]) for r in rows] == [("p1", "tmux")]


async def test_adoption_marks_rows_whose_session_is_gone(db):
    rc_live, _ = _tmux(sessions="glyph-p1\n")
    await adopt_sessions(db, run_command=rc_live)
    rc_gone, _ = _tmux(sessions="")
    await adopt_sessions(db, run_command=rc_gone)
    assert (await db.list_processes())["running"] == []


async def test_a_foreign_session_is_never_touched(db):
    rc, calls = _tmux(sessions="someone-elses\n")
    await adopt_sessions(db, run_command=rc)
    assert not any(a[:2] == ["tmux", "kill-session"] for a in calls)
    assert (await db.list_processes())["running"] == []


# ---- a compose service must not be given a tmux window -----------------------------------------
# tmux destroys a session when its last window's command exits, and `docker compose up -d` exits
# immediately. A compose window therefore kills the session it was started in — leaving `running`
# rows for a dead session in the compose-only case, and eating the `dev` window in the mixed case.

async def test_a_compose_service_is_started_directly_not_in_a_tmux_window(db, tmp_path):
    rc, calls = _tmux()
    root = _repo_mixed(tmp_path)
    await start_environment(db, "p1", [("", root)], run_command=rc, smoke=_no_smoke,
                            poll_interval=0, timeout_override=0)
    assert ["docker", "compose", "up", "-d", "web"] in calls
    windows = [a for a in calls if a[:2] in (["tmux", "new-session"], ["tmux", "new-window"])]
    assert all("web" not in a for a in windows), windows


async def test_a_compose_only_plan_never_creates_a_tmux_session(db, tmp_path):
    """The session would be destroyed the instant `docker compose up -d` returned, so creating one
    only manufactures the rows-say-running-but-nothing-is state."""
    (tmp_path / "docker-compose.yml").write_text("services:\n  web:\n    image: nginx\n")
    rc, calls = _tmux()
    await start_environment(db, "p1", [("", str(tmp_path))], run_command=rc, smoke=_no_smoke,
                            poll_interval=0, timeout_override=0)
    assert not any(a[:2] == ["tmux", "new-session"] for a in calls), calls


async def test_the_host_service_still_opens_the_session_even_after_a_compose_service(db, tmp_path):
    """Compose comes first in the plan. If it consumed `new-session`, the host service would get a
    `new-window` against a session that no longer exists — the 60s-timeout symptom."""
    rc, calls = _tmux()
    await start_environment(db, "p1", [("", _repo_mixed(tmp_path))], run_command=rc, smoke=_no_smoke,
                            poll_interval=0, timeout_override=0)
    assert ["tmux", "new-session", "-d", "-s", "glyph-p1", "-n", "dev", "npm run dev"] in calls
    assert not any(a[:2] == ["tmux", "new-window"] for a in calls), calls


# ---- service identity --------------------------------------------------------------------------

async def test_a_started_row_records_which_service_it_is(db, tmp_path):
    """Matching rows by command text cannot survive an adopted row or a re-rendered command; the
    service name is the identity `environment_status` and `stop_environment` match on."""
    rc, _ = _tmux()
    await start_environment(db, "p1", [("", _repo_mixed(tmp_path))], run_command=rc, smoke=_no_smoke,
                            poll_interval=0, timeout_override=0)
    rows = (await db.list_processes())["running"]
    assert {r["service"] for r in rows} == {"web", "dev"}


async def test_a_row_with_a_different_command_text_is_still_matched_and_stopped(db, tmp_path):
    """The row is the service, whatever string happens to be in `command`. A row that cannot be
    matched can never be cleared, so it stays `running` forever for a service that is down."""
    root = _repo(tmp_path)
    await db.add_process("x", "p1", None, "tmux session glyph-p1", root, None, None,
                         kind="tmux", service="dev")
    rc, _ = _tmux()
    res = await stop_environment(db, "p1", [("", root)], run_command=rc)
    assert res["ok"] is True
    assert (await db.list_processes())["running"] == []


async def test_status_finds_a_row_whose_command_text_does_not_match(db, tmp_path):
    root = _repo(tmp_path)
    await db.add_process("x", "p1", None, "tmux session glyph-p1", root, None, None,
                         kind="tmux", service="dev")
    rc, _ = _tmux(sessions="glyph-p1\n")
    res = await environment_status(db, "p1", [("", root)], run_command=rc)
    assert res["running"] is True
    assert res["services"][0]["state"] == "running"


async def test_a_compose_service_is_running_without_any_tmux_session(db, tmp_path):
    """Its container outlives the session that started it — and now is never in one at all — so its
    state is its own row, not the session's."""
    root = _repo_mixed(tmp_path)
    starter, _ = _tmux()
    await start_environment(db, "p1", [("", root)], run_command=starter, smoke=_no_smoke,
                            poll_interval=0, timeout_override=0)
    await starter(["tmux", "kill-session", "-t", "glyph-p1"], root)   # the watch process died
    res = await environment_status(db, "p1", [("", root)], run_command=starter)
    states = {s["name"]: s["state"] for s in res["services"]}
    assert states["web"] == "running"
    assert states["dev"] == "stopped"


# ---- Start is not a second Start ----------------------------------------------------------------

async def test_starting_over_a_live_session_starts_nothing_and_says_so(db, tmp_path):
    """A second Start would add duplicate windows and rows and race a second `npm run dev` into a
    port conflict."""
    root = _repo(tmp_path)
    rc, calls = _tmux(sessions="glyph-p1\n")
    await db.add_process("x", "p1", None, "npm run dev", root, None, None,
                         kind="tmux", service="dev")
    res = await start_environment(db, "p1", [("", root)], run_command=rc, smoke=_no_smoke,
                                  poll_interval=0, timeout_override=0)
    assert res["already_running"] is True
    assert "already running" in res["message"]
    assert res["services"][0]["state"] == "running"
    assert not any(a[:2] in (["tmux", "new-session"], ["tmux", "new-window"]) for a in calls), calls
    assert len((await db.list_processes())["running"]) == 1


# ---- adoption ------------------------------------------------------------------------------------

async def test_adoption_marks_every_row_of_a_dead_session_not_just_one(db):
    await db.add_process("a", "p1", None, "npm run dev", "/tmp", None, None, kind="tmux", service="dev")
    await db.add_process("b", "p1", None, "make up", "/tmp", None, None, kind="tmux", service="up")
    rc, _ = _tmux(sessions="")
    await adopt_sessions(db, run_command=rc)
    assert (await db.list_processes())["running"] == []


async def test_adoption_marks_a_compose_row_exited_when_its_container_is_gone(db, tmp_path):
    """A compose container has no session of its own, so nothing else can ever settle its row: it
    would sit `running` forever after the container died."""
    await db.add_process("c", "p1", None, "docker compose up -d web", str(tmp_path), None, None,
                         kind="compose", service="web")
    rc, calls = _tmux(sessions="", compose_ps="")
    await adopt_sessions(db, run_command=rc)
    assert ["docker", "compose", "ps", "--format", "json", "web"] in calls
    assert (await db.list_processes())["running"] == []


async def test_adoption_keeps_a_compose_row_whose_container_is_still_up(db, tmp_path):
    await db.add_process("c", "p1", None, "docker compose up -d web", str(tmp_path), None, None,
                         kind="compose", service="web")
    rc, _ = _tmux(sessions="", compose_ps=json.dumps({"Service": "web", "Health": "running"}))
    await adopt_sessions(db, run_command=rc)
    assert [r["id"] for r in (await db.list_processes())["running"]] == ["c"]


async def test_adoption_keeps_a_compose_row_it_could_not_ask_docker_about(db, tmp_path):
    """"We could not look" is exactly the state in which we must keep believing it is up — the same
    rule the stop path follows. Marking it exited would hide a container that is still running."""
    await db.add_process("c", "p1", None, "docker compose up -d web", str(tmp_path), None, None,
                         kind="compose", service="web")
    rc, _ = _tmux(sessions="", fail_on=["docker", "compose", "ps"])
    await adopt_sessions(db, run_command=rc)
    assert [r["id"] for r in (await db.list_processes())["running"]] == ["c"]


async def test_an_environment_stays_matchable_across_a_restart(db, tmp_path):
    """The whole chain: start, survive the startup orphan sweep, get reconciled by adoption, and
    still report every service as running — and still be stoppable."""
    root = _repo_mixed(tmp_path)
    rc, _ = _tmux(compose_ps=json.dumps({"Service": "web", "State": "running"}))
    await start_environment(db, "p1", [("", root)], run_command=rc, smoke=_no_smoke,
                            poll_interval=0, timeout_override=0)
    await db.mark_orphan_processes_exited()       # what the server does on startup
    await adopt_sessions(db, run_command=rc)
    res = await environment_status(db, "p1", [("", root)], run_command=rc)
    assert [s["state"] for s in res["services"]] == ["running", "running"]
    # `windows` seeds the window the first run opened: tmux destroys a session when its last
    # window closes, so a LIVE session with no windows is not a state that exists — and the stop
    # path now reads that pairing as a failed listing rather than as an empty one.
    stopper, _ = _tmux(sessions="glyph-p1\n", windows="dev")  # compose reports it down once stopped
    stopped = await stop_environment(db, "p1", [("", root)], run_command=stopper)
    assert stopped["ok"] is True
    assert (await db.list_processes())["running"] == []


# ---- readiness budget ---------------------------------------------------------------------------

async def test_the_readiness_budget_is_real_elapsed_time_not_a_count_of_sleeps(db, tmp_path):
    """`check_ready` itself costs time (an http smoke, a `docker compose ps`); counting only the
    sleeps let a declared budget run far past it while holding the HTTP request open."""
    import asyncio as _asyncio
    captures = []

    async def rc(argv, cwd):
        if argv[:2] == ["tmux", "capture-pane"]:
            captures.append(argv)
            await _asyncio.sleep(0.05)
            return "compiling…\n"
        return ""

    res = await start_environment(db, "p1", [("", _repo(tmp_path))], run_command=rc, smoke=_no_smoke,
                                  poll_interval=0, timeout_override=0.02)
    assert res["services"][0]["state"] == "timeout"
    assert len(captures) == 1, captures


_VITE_PANE = "  ➜  Local:   http://localhost:5273/\nready in 1ms\n"


async def test_the_url_the_dev_server_printed_becomes_the_preview_url(db, tmp_path):
    """Spec §3.2: Glyph already starts the app and already reads its terminal. The dev server prints
    its own URL there — observing it is a fact, deriving it is a guess."""
    rc, _ = _tmux(pane=_VITE_PANE)
    await db.create_project("p1", "P")
    res = await start_environment(db, "p1", [("", _repo(tmp_path))], run_command=rc, smoke=_no_smoke)
    assert res["services"][0]["url"] == "http://localhost:5273/"
    assert res["preview"] == {"written": True, "url": "http://localhost:5273/",
                              "reason": "observed at http://localhost:5273/", "lan_url": ""}
    assert (await db.get_project("p1"))["preview_url"] == "http://localhost:5273/"


async def test_a_hand_entered_preview_url_survives_a_start(db, tmp_path):
    rc, _ = _tmux(pane=_VITE_PANE)
    await db.create_project("p1", "P")
    await db.set_project_preview_url("p1", "http://localhost:9999")
    res = await start_environment(db, "p1", [("", _repo(tmp_path))], run_command=rc, smoke=_no_smoke)
    assert res["preview"]["written"] is False
    assert (await db.get_project("p1"))["preview_url"] == "http://localhost:9999"


async def test_a_service_that_never_became_ready_contributes_no_url(db, tmp_path):
    """The banner is in the pane, but `_repo` declares `ready: {log: 'ready in'}` and this pane
    never says it — so nothing was watched serving, and nothing is written."""
    rc, _ = _tmux(pane="  ➜  Local:   http://localhost:5273/\n")
    await db.create_project("p1", "P")
    res = await start_environment(db, "p1", [("", _repo(tmp_path))], run_command=rc, smoke=_no_smoke,
                                  poll_interval=0.01, timeout_override=0)
    assert res["services"][0]["state"] == "timeout"
    assert res["services"][0]["url"] == ""
    assert res["preview"]["written"] is False
    assert (await db.get_project("p1"))["preview_url"] == ""


async def test_a_compose_service_is_never_asked_for_a_pane(db, tmp_path):
    """A compose service has no tmux window (`_in_tmux`), so there is no pane to read. Asking for
    one would capture a window that does not exist and read someone else's output or nothing."""
    rc, calls = _tmux(pane=_VITE_PANE, compose_ps='{"Service": "web", "State": "running"}')
    await db.create_project("p1", "P")
    res = await start_environment(db, "p1", [("", _repo_mixed(tmp_path))], run_command=rc, smoke=_no_smoke,
                                  poll_interval=0.01, timeout_override=1)
    web = [s for s in res["services"] if s["name"] == "web"][0]
    assert web["url"] == ""
    assert [c for c in calls if c[:2] == ["tmux", "capture-pane"] and c[-1].endswith(":web")] == []


async def test_a_capture_that_blows_up_costs_the_url_not_the_start(db, tmp_path):
    """The environment is running either way — a failed capture must never turn a successful start
    into an exception. The readiness poll's own capture succeeds (so the service really does reach
    ready); it is the observation capture that follows which blows up."""
    captures = []

    async def rc(argv, cwd):
        if argv[:2] == ["tmux", "capture-pane"]:
            captures.append(argv)
            if len(captures) > 1:
                raise RuntimeError("pane is gone")
            return "ready in 1ms\n"
        return ""

    await db.create_project("p1", "P")
    res = await start_environment(db, "p1", [("", _repo(tmp_path))], run_command=rc, smoke=_no_smoke)
    assert res["services"][0]["state"] == "ready"
    assert res["services"][0]["url"] == ""
    assert res["preview"]["written"] is False


_VITE_PANE_LAN = ("  ➜  Local:   http://localhost:5273/\n"
                  "  ➜  Network: http://192.168.1.5:5273/\n"
                  "ready in 1ms\n")


async def test_a_lan_url_the_server_printed_rides_along(db, tmp_path):
    """Glyph is meant to run on a different machine from the person using it. The loopback URL
    serves Glyph's own smoke and screenshots, which run on the Glyph host; the LAN one is the link
    that person can actually open. Both are observed; neither replaces the other."""
    rc, _ = _tmux(pane=_VITE_PANE_LAN)
    await db.create_project("p1", "P")
    res = await start_environment(db, "p1", [("", _repo(tmp_path))], run_command=rc, smoke=_no_smoke)
    assert res["services"][0]["url"] == "http://localhost:5273/"
    assert res["services"][0]["lan_url"] == "http://192.168.1.5:5273/"
    assert res["preview"]["lan_url"] == "http://192.168.1.5:5273/"
    # The LAN address is never what gets stored.
    assert (await db.get_project("p1"))["preview_url"] == "http://localhost:5273/"


async def test_a_loopback_only_server_reports_no_lan_url(db, tmp_path):
    """Vite binds loopback-only unless `--host` is passed, and then prints no Network line. The
    empty string is the EVIDENCE that no remote client can reach this server, not a parse failure."""
    rc, _ = _tmux(pane=_VITE_PANE)
    await db.create_project("p1", "P")
    res = await start_environment(db, "p1", [("", _repo(tmp_path))], run_command=rc, smoke=_no_smoke)
    assert res["services"][0]["url"] == "http://localhost:5273/"
    assert res["services"][0]["lan_url"] == ""
    assert res["preview"]["lan_url"] == ""


async def test_an_in_container_service_contributes_no_url(db, tmp_path):
    """An in-container service prints URLs in the CONTAINER's network namespace — both its wildcard
    binds and its loopback ones. `load_override` (`plan.py:150-153`) is the only producer of such a
    service and it never sets `port`, so `Service.port` is 0 and Task 1's `published_port` is
    unreachable from here: there is no mapping data at this seam. Translating anyway would be
    deriving. The pane below contains a perfectly good URL and none of it is reported."""
    (tmp_path / ".glyph").mkdir()
    (tmp_path / ".glyph" / "dev-env.yaml").write_text(
        "services:\n"
        "  - name: web\n"
        "    where: in-container\n"
        "    container: app\n"
        "    start: npm run dev\n"
        "    ready: {log: 'ready in'}\n")
    rc, _ = _tmux(pane=_VITE_PANE_LAN)
    await db.create_project("p1", "P")
    res = await start_environment(db, "p1", [("", str(tmp_path))], run_command=rc, smoke=_no_smoke)
    web = [s for s in res["services"] if s["name"] == "web"][0]
    assert web["state"] == "ready"
    assert web["url"] == "" and web["lan_url"] == ""
    assert (await db.get_project("p1"))["preview_url"] == ""


async def test_a_tooling_link_ahead_of_the_apps_own_bare_mention_writes_nothing(db, tmp_path):
    """End-to-end reproduction of the reviewer's finding: Node's inspector prints a JSON endpoint
    that answers 200, ahead of the app's own line, and neither carries a readiness word -- so
    `find_url` has two candidates and no ordering signal. Before the fix this stored the inspector's
    URL (which answers 200 forever, making `http_boot_smoke` pass for the wrong server); after the
    fix `preview_url` stays empty, the honest answer when nothing here says which URL is the app."""
    pane = ("Debugger listening on ws://127.0.0.1:9229/33dd6bce\n"
            "For help, see: https://nodejs.org/en/docs/inspector\n"
            "Open chrome://inspect or visit http://localhost:9229/json/list to attach\n"
            "App available at http://localhost:4000\n"
            "ready in 1ms\n")
    rc, _ = _tmux(pane=pane)
    await db.create_project("p1", "P")
    res = await start_environment(db, "p1", [("", _repo(tmp_path))], run_command=rc, smoke=_no_smoke)
    assert res["services"][0]["url"] == ""
    assert res["preview"]["written"] is False
    assert res["preview"]["url"] == ""
    assert (await db.get_project("p1"))["preview_url"] == ""


async def test_a_lan_only_server_still_surfaces_its_address(db, tmp_path):
    """A server bound to one LAN interface only (`uvicorn --host 192.168.1.7`) prints no loopback
    line at all -- `find_url` is legitimately empty. Before the fix `first` was picked by loopback
    `url` alone, so it was `None` here and the LAN address that WAS observed never reached
    `preview` -- reproduces the reviewer's finding verbatim (pane text from their own repro)."""
    pane = "Serving HTTP on 192.168.1.7 port 8000 (http://192.168.1.7:8000/) ...\nready in 1ms\n"
    rc, _ = _tmux(pane=pane)
    await db.create_project("p1", "P")
    res = await start_environment(db, "p1", [("", _repo(tmp_path))], run_command=rc, smoke=_no_smoke)
    assert res["services"][0]["url"] == ""
    assert res["services"][0]["lan_url"] == "http://192.168.1.7:8000/"
    assert res["preview"]["url"] == ""
    assert res["preview"]["lan_url"] == "http://192.168.1.7:8000/"
    # The loopback side is legitimately never written -- adopt_preview_url refuses an empty url.
    assert (await db.get_project("p1"))["preview_url"] == ""


async def test_both_urls_come_off_the_same_service(db, tmp_path):
    """Taking the first loopback URL and the first LAN URL INDEPENDENTLY would pair one service's
    localhost with a DIFFERENT service's network address — a pair that existed nowhere, pointing at
    two different programs. Two services are the minimum that can show this: `web` printed only a
    loopback address and `api` only a LAN one, so the answer must come from `web` alone and
    `lan_url` must be empty. A one-service version of this test would pass either way."""
    (tmp_path / ".glyph").mkdir()
    (tmp_path / ".glyph" / "dev-env.yaml").write_text(
        "services:\n"
        "  - name: web\n    where: host\n    start: npm run dev\n    ready: {log: 'ready in'}\n"
        "  - name: api\n    where: host\n    start: npm run api\n    ready: {log: 'ready in'}\n")
    panes = {
        "web": "  Local:   http://localhost:5273/\nready in 1ms\n",
        "api": "  Network: http://192.168.1.5:7000/\nready in 1ms\n",
    }

    async def rc(argv, cwd):
        if argv[:2] == ["tmux", "capture-pane"]:
            return panes.get(argv[-1].split(":")[-1], "")
        return ""

    await db.create_project("p1", "P")
    res = await start_environment(db, "p1", [("", str(tmp_path))], run_command=rc, smoke=_no_smoke)
    assert res["services"][0]["url"] == "http://localhost:5273/"
    assert res["services"][1]["lan_url"] == "http://192.168.1.5:7000/"
    # `web` is the first service with a loopback URL, so BOTH answers are read off `web` — and web
    # printed no network address. Pairing across services would wrongly report api's.
    assert res["preview"]["url"] == "http://localhost:5273/"
    assert res["preview"]["lan_url"] == ""


async def test_the_declared_port_rides_along_on_the_service_result(db, tmp_path):
    """Task 2 recovers it; the result carries it so the Dev env tab and the README renderer can say
    what the repo declared without re-reading the repo."""
    import json as _json
    (tmp_path / "package.json").write_text(_json.dumps({"scripts": {"dev": "vite --port 3001"}}))
    rc, _ = _tmux(pane=_VITE_PANE)
    await db.create_project("p1", "P")

    async def yes_smoke(url):
        return {"passed": True, "output": f"200 from {url}"}

    res = await start_environment(db, "p1", [("", str(tmp_path))], run_command=rc, smoke=yes_smoke)
    assert res["services"][0]["port"] == 3001
    assert res["services"][0]["state"] == "ready"


# ---- a project's environment is the union of every part's own plan -------------------------------
# Running the API, the render node and the socket server TOGETHER is what the dev environment is —
# each in its own repository, not a single shared working_dir.

def _two_part_repos(tmp_path):
    """Two independent repositories, each with its own `npm run dev` — the shape that makes two
    services collide on the name "dev" if nothing qualifies them."""
    api = tmp_path / "api"
    web = tmp_path / "web"
    api.mkdir()
    web.mkdir()
    (api / "package.json").write_text(json.dumps({"scripts": {"dev": "uvicorn app:app"}}))
    (web / "package.json").write_text(json.dumps({"scripts": {"dev": "vite"}}))
    return [("api", str(api)), ("web", str(web))], str(api), str(web)


def _tmux_cwd(pane="ready in 1ms\n", sessions=""):
    """Like `_tmux`, but records the `cwd` every call was made with, not just the argv — needed to
    prove a multi-part start runs each service in ITS OWN repository rather than one shared dir."""
    calls: list[tuple[list[str], str]] = []
    livenames = {n for n in (sessions or "").split() if n}

    async def rc(argv, cwd):
        calls.append((argv, cwd))
        if argv[:2] == ["tmux", "capture-pane"]:
            return pane
        if argv[:2] == ["tmux", "new-session"]:
            livenames.add(argv[argv.index("-s") + 1])
            return ""
        if argv[:2] == ["tmux", "kill-session"]:
            livenames.discard(argv[argv.index("-t") + 1])
            return ""
        if argv[:2] == ["tmux", "list-sessions"]:
            return "".join(f"{n}\n" for n in sorted(livenames))
        return ""
    return rc, calls


async def test_a_two_part_plan_qualifies_both_services_by_part(db, tmp_path):
    parts, api, web = _two_part_repos(tmp_path)
    rc, _ = _tmux_cwd()
    res = await start_environment(db, "p1", parts, run_command=rc, smoke=_no_smoke)
    assert [s["name"] for s in res["services"]] == ["api/dev", "web/dev"]
    assert all(s["state"] == "ready" for s in res["services"])


async def test_each_service_starts_in_its_own_repository_not_a_shared_one(db, tmp_path):
    parts, api, web = _two_part_repos(tmp_path)
    rc, calls = _tmux_cwd()
    await start_environment(db, "p1", parts, run_command=rc, smoke=_no_smoke)
    started = {c[0][c[0].index("-n") + 1]: c[1] for c in calls
              if c[0][:2] in (["tmux", "new-session"], ["tmux", "new-window"])}
    assert started == {"api/dev": api, "web/dev": web}


async def test_a_two_part_start_records_each_row_with_its_own_repository_as_cwd(db, tmp_path):
    parts, api, web = _two_part_repos(tmp_path)
    rc, _ = _tmux_cwd()
    await start_environment(db, "p1", parts, run_command=rc, smoke=_no_smoke)
    rows = {r["service"]: r["cwd"] for r in (await db.list_processes())["running"]}
    assert rows == {"api/dev": api, "web/dev": web}


async def test_two_parts_sharing_a_script_name_do_not_collide_in_the_one_session(db, tmp_path):
    """The exact scenario the union makes possible: both repos detect an identically-named `dev`
    service, and a tmux window name must be unique within the one session both must share."""
    parts, api, web = _two_part_repos(tmp_path)
    rc, calls = _tmux_cwd()
    await start_environment(db, "p1", parts, run_command=rc, smoke=_no_smoke)
    windows = [c[0][c[0].index("-n") + 1] for c in calls
              if c[0][:2] in (["tmux", "new-session"], ["tmux", "new-window"])]
    assert windows == ["api/dev", "web/dev"]
    assert len(set(windows)) == len(windows)
    # exactly one session created (the second service gets a window, not a second session)
    assert sum(1 for c in calls if c[0][:2] == ["tmux", "new-session"]) == 1


async def test_a_two_part_environment_status_reports_both_with_qualified_names(db, tmp_path):
    parts, api, web = _two_part_repos(tmp_path)
    rc, _ = _tmux_cwd()
    await start_environment(db, "p1", parts, run_command=rc, smoke=_no_smoke)
    res = await environment_status(db, "p1", parts, run_command=rc)
    assert res["running"] is True
    assert {s["name"]: s["state"] for s in res["services"]} == {
        "api/dev": "running", "web/dev": "running"}


async def test_stopping_a_two_part_environment_stops_both_in_their_own_repositories(db, tmp_path):
    """Each part's declared `stop` must run with ITS OWN repository as cwd — `docker compose stop`
    resolves the compose file from cwd, and the two repos' compose files are not interchangeable."""
    tmp_path_api = tmp_path / "api"; tmp_path_api.mkdir()
    tmp_path_web = tmp_path / "web"; tmp_path_web.mkdir()
    (tmp_path_api / "docker-compose.yml").write_text("services:\n  db:\n    image: postgres\n")
    (tmp_path_web / "docker-compose.yml").write_text("services:\n  cache:\n    image: redis\n")
    parts = [("api", str(tmp_path_api)), ("web", str(tmp_path_web))]
    rc, calls = _tmux_cwd()
    res = await stop_environment(db, "p1", parts, run_command=rc)
    stop_calls = {tuple(c[0]): c[1] for c in calls if c[0][:2] == ["docker", "compose"] and c[0][2] == "stop"}
    assert stop_calls == {
        ("docker", "compose", "stop", "db"): str(tmp_path_api),
        ("docker", "compose", "stop", "cache"): str(tmp_path_web),
    }
    assert set(res["stopped"]) == {"api/db", "web/cache"}


async def test_a_single_named_part_still_produces_unqualified_names(db, tmp_path):
    """THE SINGLE-PART RULE: one usable repository behaves EXACTLY as today, whatever that lone
    part happens to be named — so an environment started before parts existed at all is still
    found and stopped under the same window name."""
    root = _repo(tmp_path)
    parts = [("this-name-must-not-appear", root)]
    rc, _ = _tmux()
    res = await start_environment(db, "p1", parts, run_command=rc, smoke=_no_smoke)
    assert res["services"][0]["name"] == "dev"
    rows = (await db.list_processes())["running"]
    assert rows[0]["service"] == "dev"
    assert rows[0]["cwd"] == root


async def test_an_unqualified_plan_asks_tmux_nothing_extra(db, tmp_path):
    """The single-part rule again, this time about the tmux traffic itself. A window ID has to be
    looked up before a DOTTED name can be captured (`window_target`); an unqualified name has no
    dot for tmux's `session:window.pane` grammar to split on, so resolving it would be a second
    tmux call per readiness poll bought for nothing."""
    rc, calls = _tmux()
    res = await start_environment(db, "p1", [("", _repo(tmp_path))], run_command=rc, smoke=_no_smoke)
    assert res["services"][0]["state"] == "ready"      # it really did capture the pane
    assert [c for c in calls if c[:2] == ["tmux", "list-windows"]] == []


async def test_start_environment_asks_fennara_about_the_editor(db, tmp_path, monkeypatch):
    """The injection has to survive the trip from the route through start_environment into
    check_ready — a `fennara` service with nothing wired reads as permanently not-ready."""
    monkeypatch.setattr("glyph.devenv.plan.default_binary", lambda: "/bin/godot")
    (tmp_path / "project.godot").write_text("config_version=5\n")
    asked = []

    async def status():
        asked.append(1)
        return f"Connected projects: 1\n1. p (active)\n   Path: {tmp_path}/\n"

    rc, _ = _tmux()
    res = await start_environment(db, "p1", [("", str(tmp_path))], run_command=rc,
                                  smoke=_no_smoke, fennara_status=status)
    editor = next(s for s in res["services"] if s["name"] == "godot-editor")
    assert editor["state"] == "ready"
    assert asked


# ---- start_service: start ONE service, live session or not (I4) ---------------------------------
#
# `_editor_starter`'s self-heal used to call `start_environment`, which (a) starts EVERY detected
# service just because one Fennara tool call failed, and (b) early-returns "already running" the
# moment the tmux SESSION exists at all — even when the one service that actually needs a nudge
# (the editor, after the user closed its window) is not up. `start_service` fixes both: it starts
# exactly the named service, and it works whether or not the session already exists.

async def test_starting_one_service_with_a_live_session_starts_only_that_service(db, tmp_path, monkeypatch):
    """The self-heal case: a tmux session already exists (`npm run dev` is running in it) but the
    Godot editor window was closed. Starting just the editor must succeed and report ready, and
    must create exactly ONE new window — "dev" is never touched."""
    monkeypatch.setattr("glyph.devenv.plan.default_binary", lambda: "/bin/godot")
    root = _repo(tmp_path)
    (tmp_path / "project.godot").write_text("config_version=5\n")
    rc, calls = _tmux(sessions="glyph-p1\n")
    await db.add_process("x", "p1", None, "npm run dev", root, None, None,
                         kind="tmux", service="dev")

    async def status():
        return f"Connected projects: 1\n1. p (active)\n   Path: {tmp_path}/\n"

    res = await start_service(db, "p1", [("", root)], "godot-editor",
                              run_command=rc, smoke=_no_smoke, poll_interval=0,
                              fennara_status=status)
    assert res["ok"] is True
    assert res["service"]["state"] == "ready"

    new_windows = [c for c in calls if c[:2] in (["tmux", "new-session"], ["tmux", "new-window"])]
    assert len(new_windows) == 1                          # only ONE window created
    assert new_windows[0][:2] == ["tmux", "new-window"]    # the session already existed
    assert new_windows[0][new_windows[0].index("-n") + 1] == "godot-editor"
    rows = (await db.list_processes())["running"]
    assert {r["service"] for r in rows} == {"dev", "godot-editor"}   # "dev"'s row is untouched


async def test_start_service_is_idempotent_when_the_service_is_already_running(db, tmp_path):
    """Mirrors `start_environment`'s own "refuses to start twice" guarantee, scoped to one
    service: asking to start something already up — its own window genuinely still open — must
    not add a second window or a second row."""
    root = _repo(tmp_path)
    rc, calls = _tmux(sessions="glyph-p1\n", windows="dev")
    await db.add_process("x", "p1", None, "npm run dev", root, None, None,
                         kind="tmux", service="dev")
    res = await start_service(db, "p1", [("", root)], "dev", run_command=rc, smoke=_no_smoke)
    assert res["ok"] is True
    assert res["already_running"] is True
    assert not any(c[:2] in (["tmux", "new-session"], ["tmux", "new-window"]) for c in calls)
    assert len((await db.list_processes())["running"]) == 1


async def test_a_stale_running_row_whose_window_is_gone_is_restarted(db, tmp_path, monkeypatch):
    """The bug this fixes: the editor was started earlier (a `running` row exists for it), the
    user closed just ITS window, and `npm run dev` in another window kept the session alive.
    `environment_status`'s liveness is session-level — the row alone used to read as `running`
    forever. The row must not be trusted once the window behind it is gone: starting it again has
    to actually open a new window and wait for readiness, not short-circuit."""
    monkeypatch.setattr("glyph.devenv.plan.default_binary", lambda: "/bin/godot")
    root = _repo(tmp_path)
    (tmp_path / "project.godot").write_text("config_version=5\n")
    rc, calls = _tmux(sessions="glyph-p1\n", windows="dev")   # no "godot-editor" window
    await db.add_process("x", "p1", None, "npm run dev", root, None, None,
                         kind="tmux", service="dev")
    await db.add_process("y", "p1", None, "/bin/godot --editor --path .", root, None, None,
                         kind="tmux", service="godot-editor")   # stale: its window is gone

    async def status():
        return f"Connected projects: 1\n1. p (active)\n   Path: {tmp_path}/\n"

    res = await start_service(db, "p1", [("", root)], "godot-editor",
                              run_command=rc, smoke=_no_smoke, poll_interval=0,
                              fennara_status=status)
    assert res["ok"] is True
    assert res["service"]["state"] == "ready"
    assert "already_running" not in res
    new_windows = [c for c in calls if c[:2] in (["tmux", "new-session"], ["tmux", "new-window"])]
    assert len(new_windows) == 1                          # exactly one restart, not a duplicate
    assert new_windows[0][:2] == ["tmux", "new-window"]    # the session itself was left alone
    assert new_windows[0][new_windows[0].index("-n") + 1] == "godot-editor"
    rows = (await db.list_processes())["running"]
    assert {r["service"] for r in rows} == {"dev", "godot-editor"}


async def test_a_running_row_whose_window_is_still_open_is_not_restarted(db, tmp_path, monkeypatch):
    """The other half, so the fix does not overcorrect: a service whose window IS present (up, or
    still booting inside a 180s Godot import) must still short-circuit — restarting it would race
    a second `godot --editor` into the same project, which is exactly the "two Godot editors are
    open" state `check_ready`'s own `fennara` branch has to warn about."""
    monkeypatch.setattr("glyph.devenv.plan.default_binary", lambda: "/bin/godot")
    root = _repo(tmp_path)
    (tmp_path / "project.godot").write_text("config_version=5\n")
    rc, calls = _tmux(sessions="glyph-p1\n", windows="dev godot-editor")
    await db.add_process("y", "p1", None, "/bin/godot --editor --path .", root, None, None,
                         kind="tmux", service="godot-editor")
    res = await start_service(db, "p1", [("", root)], "godot-editor",
                              run_command=rc, smoke=_no_smoke)
    assert res["ok"] is True
    assert res["already_running"] is True
    assert not any(c[:2] in (["tmux", "new-session"], ["tmux", "new-window"]) for c in calls)
    assert len((await db.list_processes())["running"]) == 1


async def test_concurrent_calls_for_the_same_service_open_only_one_window(db, tmp_path, monkeypatch):
    """FINDING 1 (review): two `start_service` calls for the SAME service can land concurrently —
    Glyph runs every session in one server process, and `_editor_starter` is reachable from any of
    them. Both used to be able to observe a stale row and both issue `new-window` for the same
    name; tmux does not itself refuse a duplicate window name, so that raced a second
    `godot --editor` into the same project — exactly the `ambiguous_project_binding` state only a
    person can resolve (`ready.py`). The `_start_lock` per (project, service) must serialise them:
    the loser sees the winner's own start (a fresh row AND its now-present window) and takes the
    harmless already-running branch instead of starting a second one."""
    monkeypatch.setattr("glyph.devenv.plan.default_binary", lambda: "/bin/godot")
    root = _repo(tmp_path)
    (tmp_path / "project.godot").write_text("config_version=5\n")
    rc, calls = _tmux(sessions="glyph-p1\n", windows="dev")   # stale: no godot-editor window
    await db.add_process("y", "p1", None, "/bin/godot --editor --path .", root, None, None,
                         kind="tmux", service="godot-editor")

    async def status():
        return f"Connected projects: 1\n1. p (active)\n   Path: {tmp_path}/\n"

    # Gate the WRITE (`new-window`), not the read: neither caller mutates anything before this
    # point, so whatever order their reads actually run in — one fully before the other, or
    # interleaved, it makes no difference — BOTH independently see the window absent and BOTH
    # decide "stale" as long as neither has written yet. Holding the first arrival here until a
    # second one shows up (or a timeout proves none is coming) is what forces that "both decided
    # stale before either committed" moment to actually happen, rather than hoping incidental
    # `asyncio` scheduling produces it — it usually does not: a fake `rc` with no real I/O never
    # truly suspends, so an earlier version of this test that merely sprinkled `asyncio.sleep(0)`
    # around the read passed identically whether or not `_start_lock` existed, proving nothing.
    # The bounded wait (not a plain `Event.wait()`) is what keeps this from hanging once the fix
    # is in: with the lock, the second caller cannot reach this point at all until the first has
    # entirely finished, so the first arrives alone, times out waiting for a partner that will
    # never come, and proceeds anyway — the correct, already-safe outcome, not a barrier bug.
    arrivals = [0]
    both_arrived = asyncio.Event()

    async def racing(argv, cwd):
        if argv[:2] == ["tmux", "new-window"]:
            arrivals[0] += 1
            if arrivals[0] >= 2:
                both_arrived.set()
            else:
                try:
                    await asyncio.wait_for(both_arrived.wait(), timeout=0.2)
                except asyncio.TimeoutError:
                    pass
        return await rc(argv, cwd)

    results = await asyncio.gather(
        start_service(db, "p1", [("", root)], "godot-editor",
                      run_command=racing, smoke=_no_smoke, poll_interval=0, fennara_status=status),
        start_service(db, "p1", [("", root)], "godot-editor",
                      run_command=racing, smoke=_no_smoke, poll_interval=0, fennara_status=status),
    )
    assert all(r["ok"] for r in results)
    new_windows = [c for c in calls if c[:2] in (["tmux", "new-session"], ["tmux", "new-window"])]
    assert len(new_windows) == 1                       # only ONE editor was ever started
    already_running_flags = [r.get("already_running", False) for r in results]
    assert already_running_flags.count(True) == 1      # the loser took the harmless branch
    assert already_running_flags.count(False) == 1     # the winner actually did the restart


async def test_an_empty_window_listing_trusts_the_row_instead_of_restarting(db, tmp_path):
    """FINDING 2 (review): `run_command` discards stderr and returns "" both for a call that
    glitched or timed out and for a genuine "nothing to report" — indistinguishable from here. A
    LIVE tmux session always has at least one window, so an EMPTY listing arriving right after
    `have_session` was just observed true is far more likely a failed call than tmux truthfully
    reporting zero windows. Failing toward NOT restarting is the safe side — a genuinely gone
    window still shows up as a NON-empty listing that simply lacks this service's name
    (`test_a_stale_running_row_whose_window_is_gone_is_restarted`, unaffected by this change)."""
    root = _repo(tmp_path)
    rc, calls = _tmux(sessions="glyph-p1\n")   # live session, but NO window ever recorded at all
    await db.add_process("x", "p1", None, "npm run dev", root, None, None,
                         kind="tmux", service="dev")
    res = await start_service(db, "p1", [("", root)], "dev", run_command=rc, smoke=_no_smoke)
    assert res["ok"] is True
    assert res["already_running"] is True
    assert not any(c[:2] in (["tmux", "new-session"], ["tmux", "new-window"]) for c in calls)


async def test_start_service_creates_the_session_when_none_exists_yet(db, tmp_path):
    """The other half of "whether or not the session already exists": no session at all still
    works, the ordinary way (`new-session`, not `new-window`) — and never even asks tmux about
    windows, since there is no live session to have any."""
    root = _repo(tmp_path)
    rc, calls = _tmux()
    res = await start_service(db, "p1", [("", root)], "dev", run_command=rc, smoke=_no_smoke)
    assert res["ok"] is True
    assert any(c[:2] == ["tmux", "new-session"] for c in calls)
    assert not any(c[:2] == ["tmux", "list-windows"] for c in calls)


async def test_start_service_reports_an_error_for_an_unknown_name(db, tmp_path):
    root = _repo(tmp_path)
    rc, _ = _tmux()
    res = await start_service(db, "p1", [("", root)], "no-such-service",
                              run_command=rc, smoke=_no_smoke)
    assert res["ok"] is False
    assert "no such service" in res["error"]


def _repo_two_host(tmp_path):
    """Two host services in one project — the shape the session-creation race needs."""
    (tmp_path / ".glyph").mkdir(exist_ok=True)
    (tmp_path / ".glyph" / "dev-env.yaml").write_text(
        "services:\n"
        "  - name: dev\n    where: host\n    start: npm run dev\n    ready: { log: 'ready in' }\n"
        "  - name: api\n    where: host\n    start: npm run api\n    ready: { log: 'ready in' }\n")
    return str(tmp_path)


async def test_environment_status_reports_stopped_when_the_services_window_is_gone(db, tmp_path):
    """A tmux session outlives any one of its windows: `dev` can crash out of a session that stays
    up around its siblings. Session-level liveness answered "running" for a service whose process
    was gone — and this is the answer the Dev-env tab shows."""
    root = _repo(tmp_path)
    rc, _ = _tmux()
    await start_environment(db, "p1", [("", root)], run_command=rc, smoke=_no_smoke)
    gone, _ = _tmux(sessions="glyph-p1", windows="something-else")
    res = await environment_status(db, "p1", [("", root)], run_command=gone)
    assert [s["state"] for s in res["services"]] == ["stopped"]
    assert res["running"] is False


async def test_environment_status_trusts_the_row_when_the_window_listing_is_empty(db, tmp_path):
    """`_stale_running_row`'s rule, applied here too: `run_command` answers "" both for a failure it
    swallowed and for a session with no windows, and a live session always has at least one — so an
    empty listing is a misread, not proof the service is gone."""
    root = _repo(tmp_path)
    rc, _ = _tmux()
    await start_environment(db, "p1", [("", root)], run_command=rc, smoke=_no_smoke)
    blind, _ = _tmux(sessions="glyph-p1")                    # live session, listing came back empty
    res = await environment_status(db, "p1", [("", root)], run_command=blind)
    assert [s["state"] for s in res["services"]] == ["running"]


async def test_two_services_racing_to_start_create_the_session_only_once(db, tmp_path):
    """Two DIFFERENT services starting at once with no session yet each read `have_session = False`
    and each issue `new-session` under the same name. Real tmux refuses the second, `run_command`
    swallows the failure, and the loser still records a `running` row for a service that never
    started. A per-(project, service) lock could not see this; a per-project one does."""
    root = _repo_two_host(tmp_path)
    rc, calls = _tmux(slow=True)
    await asyncio.gather(
        start_service(db, "p1", [("", root)], "dev", run_command=rc, smoke=_no_smoke),
        start_service(db, "p1", [("", root)], "api", run_command=rc, smoke=_no_smoke))
    assert len([c for c in calls if c[:2] == ["tmux", "new-session"]]) == 1
    assert len([c for c in calls if c[:2] == ["tmux", "new-window"]]) == 1


async def test_stopping_one_service_leaves_its_siblings_running(db, tmp_path):
    """`stop_environment` kills the whole tmux session — every other window with it. Bringing a
    Godot editor back to recover a dead Fennara daemon must not take down the dev server beside
    it, so there is a narrow stop for exactly one service."""
    from glyph.devenv.runner import stop_service
    root = _repo_two_host(tmp_path)
    rc, calls = _tmux()
    await start_environment(db, "p1", [("", root)], run_command=rc, smoke=_no_smoke)

    res = await stop_service(db, "p1", [("", root)], "api", run_command=rc)

    assert res["ok"] is True and res["stopped"] == "api"
    status = await environment_status(db, "p1", [("", root)], run_command=rc)
    states = {s["name"]: s["state"] for s in status["services"]}
    assert states["api"] == "stopped" and states["dev"] == "running"
    assert not any(c[:2] == ["tmux", "kill-session"] for c in calls)   # the session survived


async def test_stopping_a_service_that_is_still_listed_is_not_reported_as_stopped(db, tmp_path):
    """`run_command` swallows exit codes, so a kill-window that failed returns normally. The
    listing afterwards is what decides — a row must never read `stopped` on a claim we did not
    witness."""
    from glyph.devenv.runner import stop_service
    root = _repo(tmp_path)
    rc, _ = _tmux()
    await start_environment(db, "p1", [("", root)], run_command=rc, smoke=_no_smoke)

    async def deaf(argv, cwd):
        if argv[:2] == ["tmux", "kill-window"]:
            return ""            # pretends to work, changes nothing
        return await rc(argv, cwd)

    res = await stop_service(db, "p1", [("", root)], "dev", run_command=deaf)
    assert res["ok"] is False and "still listed" in res["error"]
    rows = [r for r in (await db.list_processes())["running"] if r.get("service") == "dev"]
    assert rows, "the row must stay running when the stop could not be witnessed"


async def test_a_compose_service_is_refused_rather_than_half_stopped(db, tmp_path):
    """Its container outlives the session; quietly doing nothing under a name that says stop is
    worse than saying no."""
    from glyph.devenv.runner import stop_service
    root = _repo_mixed(tmp_path)
    rc, _ = _tmux()
    res = await stop_service(db, "p1", [("", root)], "web", run_command=rc)
    assert res["ok"] is False and "compose" in res["error"]


# ---- is a Godot editor open on this root, whoever started it? ----------------------------------

def _ps(lines):
    """Stands in for `ps -eo pid=,args=` — a pid, a space, then the whole command line."""
    async def rc(argv, cwd):
        if argv[:1] != ["ps"]:
            return ""
        return "".join(f"{100 + i} {l}\n" for i, l in enumerate(lines))
    return rc


async def test_it_finds_an_editor_the_user_launched_by_hand(tmp_path):
    """Godot's own project manager starts `--path <root> --editor`; Glyph starts
    `--editor --path <root>`. Both are an open editor and both must count, because an editor the
    user opened has no row and no tmux window here — reading that as "nothing is running" is how a
    second editor gets opened beside theirs."""
    from glyph.devenv.runner import godot_editor_running
    root = str(tmp_path)
    hand = f"/Applications/Godot.app/Contents/MacOS/Godot --path {root} --editor"
    glyph = f"/Applications/Godot.app/Contents/MacOS/Godot --editor --path {root}"
    assert await godot_editor_running(_ps(["/sbin/launchd", hand]), root) is True
    assert await godot_editor_running(_ps(["/sbin/launchd", glyph]), root) is True
    from glyph.devenv.runner import godot_editor_pids
    assert await godot_editor_pids(_ps(["/sbin/launchd", hand]), root) == ["101"]


async def test_it_ignores_a_headless_run_and_another_projects_editor(tmp_path):
    from glyph.devenv.runner import godot_editor_running
    root = str(tmp_path)
    headless = f"/Applications/Godot.app/Contents/MacOS/Godot --headless --path {root} --export-release"
    other = "/Applications/Godot.app/Contents/MacOS/Godot --editor --path /somewhere/else"
    assert await godot_editor_running(_ps(["/sbin/launchd", headless]), root) is False
    assert await godot_editor_running(_ps(["/sbin/launchd", other]), root) is False


async def test_an_answer_it_could_not_get_is_not_an_answer(tmp_path):
    """`run_command` swallows a non-raising failure into "", which is indistinguishable from "no
    process matched" — and a real `ps` always prints something. So empty means the call did not
    work, and the caller must not read it as "no editor"."""
    from glyph.devenv.runner import godot_editor_running

    async def raises(argv, cwd):
        raise RuntimeError("no ps")

    assert await godot_editor_running(_ps([]), str(tmp_path)) is None
    assert await godot_editor_running(raises, str(tmp_path)) is None


# ---- the Godot editor is not a tmux window (measured, not reasoned) ----------------------------

def test_the_editor_is_launched_as_a_mac_app_not_a_terminal_process(monkeypatch):
    """MEASURED on macOS, same machine and project, twice: inside a tmux window the daemon comes up
    but `fennara_status` still says `Godot plugin: not connected` after seven minutes; launched with
    `open -a` it reads `Godot plugin: connected / Active project: uogame` in ten seconds. An editor
    that never binds is an editor Fennara cannot use, so Glyph would open one, wait out the 180s
    readiness budget, and report a dead daemon it had just "fixed"."""
    import sys as _sys
    from glyph.devenv.plan import app_bundle, editor_command, editor_where
    binary = "/Applications/Godot.app/Contents/MacOS/Godot"
    assert app_bundle(binary) == "/Applications/Godot.app"
    assert app_bundle("/usr/local/bin/godot") == ""

    monkeypatch.setattr(_sys, "platform", "darwin")
    cmd = editor_command(binary, "/tmp/game")
    assert cmd.startswith("open -n -a /Applications/Godot.app --args")   # -n: a running Godot must not swallow it
    assert "--path /tmp/game" in cmd and "--editor" in cmd

    monkeypatch.setattr(_sys, "platform", "linux")
    # No measurement says Linux is affected, so it keeps running the binary directly.
    assert editor_command(binary, "/tmp/game").startswith(binary)
    assert editor_where() == "host"


def test_an_app_service_never_gets_a_tmux_window():
    from glyph.devenv.plan import Service
    from glyph.devenv.runner import _in_tmux
    assert _in_tmux(Service(name="godot-editor", where="app", start="open -a X")) is False
    assert _in_tmux(Service(name="dev", where="host", start="npm run dev")) is True


async def test_a_hand_opened_editor_reads_as_running_with_no_row(db, tmp_path):
    """`start_service` short-circuits on `running`, so this is what stops Glyph opening a second
    editor beside one the person opened themselves — they have no process row here."""
    from glyph.devenv.runner import environment_status
    root = str(tmp_path)
    (tmp_path / "project.godot").write_text("config_version=5\n")
    monkey = f"/Applications/Godot.app/Contents/MacOS/Godot --path {root} --editor"

    async def rc(argv, cwd):
        if argv[:1] == ["ps"]:
            return f"100 /sbin/launchd\n101 {monkey}\n"
        return ""

    res = await environment_status(db, "p1", [("", root)], run_command=rc)
    editor = next(s for s in res["services"] if s["name"] == "godot-editor")
    assert editor["state"] == "running"


async def test_stopping_the_editor_kills_the_process_and_clears_the_row(db, tmp_path):
    from glyph.devenv.runner import stop_service
    root = str(tmp_path)
    (tmp_path / "project.godot").write_text("config_version=5\n")
    line = f"/Applications/Godot.app/Contents/MacOS/Godot --path {root} --editor"
    state = {"alive": True, "killed": []}

    async def rc(argv, cwd):
        if argv[:1] == ["ps"]:
            return f"100 /sbin/launchd\n101 {line}\n" if state["alive"] else "100 /sbin/launchd\n"
        if argv[:1] == ["kill"]:
            state["killed"].append(argv[1]); state["alive"] = False
            return ""
        return ""

    await db.add_process("row-1", "p1", None, line, root, None, None, kind="tmux",
                         service="godot-editor")
    res = await stop_service(db, "p1", [("", root)], "godot-editor", run_command=rc)
    assert res["ok"] is True and state["killed"] == ["101"]
    assert not [r for r in (await db.list_processes())["running"]
                if r.get("service") == "godot-editor"]


async def test_an_editor_that_survives_the_kill_is_not_reported_stopped(db, tmp_path):
    """The caller starts a replacement on ok, so an unwitnessed stop becomes a second editor."""
    from glyph.devenv.runner import stop_service
    root = str(tmp_path)
    (tmp_path / "project.godot").write_text("config_version=5\n")
    line = f"/Applications/Godot.app/Contents/MacOS/Godot --path {root} --editor"

    async def stubborn(argv, cwd):
        return f"100 /sbin/launchd\n101 {line}\n" if argv[:1] == ["ps"] else ""

    res = await stop_service(db, "p1", [("", root)], "godot-editor", run_command=stubborn)
    assert res["ok"] is False and "still running" in res["error"]


async def test_a_process_table_we_could_not_read_stops_nothing(db, tmp_path):
    from glyph.devenv.runner import stop_service
    root = str(tmp_path)
    (tmp_path / "project.godot").write_text("config_version=5\n")

    async def blind(argv, cwd):
        return ""

    res = await stop_service(db, "p1", [("", root)], "godot-editor", run_command=blind)
    assert res["ok"] is False and "could not tell" in res["error"]


# ---------------------------------------------------------------------------------------------
# Reaping a host service's process tree, and proving it is gone.
#
# `tmux kill-session` SIGHUPs the pane's whole process group, so an ordinary `npm run dev` ->
# `vite` -> `esbuild` tree really does die with the session — measured against tmux 3.7c and a
# real Vite tree, not assumed. What escapes is a child that LEFT that group, which the `leak`
# option models. The last test in this file drives real processes, because a fake `run_command`
# cannot catch the class of bug that shipped here.
# ---------------------------------------------------------------------------------------------


def _repo_two_host(tmp_path):
    """Two host services, so `stop_service` on one leaves a window behind. Killing the LAST window
    destroys the session, and `list-windows` on a session that no longer exists prints nothing —
    which `stop_service` refuses as "could not tell", exactly as it did before this change."""
    (tmp_path / ".glyph").mkdir(exist_ok=True)
    (tmp_path / ".glyph" / "dev-env.yaml").write_text(
        "services:\n  - name: dev\n    where: host\n    start: npm run dev\n"
        "    ready: { log: 'ready in' }\n"
        "  - name: api\n    where: host\n    start: npm run api\n"
        "    ready: { log: 'ready in' }\n")
    return str(tmp_path)


def _repo_port(tmp_path, port=45321):
    """A host service that DECLARES a port, so the stop has a second signal to check and the start
    has something to collide with."""
    (tmp_path / "package.json").write_text(json.dumps({"scripts": {"dev": f"vite --port {port}"}}))
    return str(tmp_path)


async def test_the_processes_a_pane_held_are_killed_not_just_its_window(db, tmp_path):
    """The window going away is not the processes going away. A child that left the pane's group
    survives `kill-session`, keeps its port and reparents to init — so the stop must reach it."""
    rc, calls = _tmux(leak=("dev",))
    root = _repo(tmp_path)
    await start_environment(db, "p1", [("", root)], run_command=rc, smoke=_no_smoke)
    res = await stop_environment(db, "p1", [("", root)], run_command=rc, settle=0)
    assert res["ok"] is True
    killed = [c for c in calls if c[:1] == ["kill"]]
    assert killed, "the escaped child was never signalled"
    assert (await db.list_processes())["running"] == []


async def test_the_tree_is_read_before_the_session_is_killed(db, tmp_path):
    """A survivor's ppid link dies with its parent — afterwards it is indistinguishable from every
    other orphan on the machine. So the enumeration has to happen first."""
    rc, calls = _tmux(leak=("dev",))
    root = _repo(tmp_path)
    await start_environment(db, "p1", [("", root)], run_command=rc, smoke=_no_smoke)
    calls.clear()
    await stop_environment(db, "p1", [("", root)], run_command=rc, settle=0)
    panes = next(i for i, c in enumerate(calls) if c[:2] == ["tmux", "list-panes"])
    kill = next(i for i, c in enumerate(calls) if c[:2] == ["tmux", "kill-session"])
    assert panes < kill


async def test_a_service_still_running_after_the_reap_keeps_its_running_row(db, tmp_path):
    """`stopped` is the claim that nothing is running. A process that outlived SIGKILL makes that
    claim false, so the row stays `running` and the Processes view keeps showing it — the same rule
    the compose path has always followed."""
    rc, _ = _tmux(leak=("dev",), unkillable=("dev",))
    root = _repo(tmp_path)
    await start_environment(db, "p1", [("", root)], run_command=rc, smoke=_no_smoke)
    res = await stop_environment(db, "p1", [("", root)], run_command=rc, settle=0)
    assert res["ok"] is False
    assert "still running after stop" in res["failed"][0]["error"]
    assert [r.get("service") for r in (await db.list_processes())["running"]] == ["dev"]


async def test_a_stop_it_could_not_look_at_is_a_failure_not_a_pass(db, tmp_path):
    """The defect this whole change is about is a failed look reading as a clean result. A live
    session whose processes cannot be listed proves nothing either way."""
    for project, what in (("p1", "panes"), ("p2", "ps")):
        rc, _ = _tmux(blind=(what,))
        root = _repo(tmp_path)
        await start_environment(db, project, [("", root)], run_command=rc, smoke=_no_smoke)
        res = await stop_environment(db, project, [("", root)], run_command=rc, settle=0)
        assert res["ok"] is False, what
        assert "could not confirm" in res["failed"][0]["error"], what
        rows = [r for r in (await db.list_processes())["running"] if r["project_id"] == project]
        assert [r.get("service") for r in rows] == ["dev"], what


async def test_stopping_an_environment_that_is_already_down_still_succeeds(db, tmp_path):
    """Pressing Stop twice, or stopping an environment the person closed by hand. There were no
    panes to enumerate because there was nothing running — which is not the same as a look that
    failed, and must not be answered the same way."""
    rc, _ = _tmux()
    root = _repo(tmp_path)
    res = await stop_environment(db, "p1", [("", root)], run_command=rc, settle=0)
    assert res["ok"] is True and res["failed"] == []


async def test_a_service_with_no_window_in_a_live_session_stops_clean(db, tmp_path):
    """A listing that WORKED and simply lacks this service is evidence: it has no window, so it has
    nothing to reap. Only an EMPTY listing is "we could not tell"."""
    rc, _ = _tmux(sessions="glyph-p1", windows="other")
    root = _repo(tmp_path)
    res = await stop_environment(db, "p1", [("", root)], run_command=rc, settle=0)
    assert res["ok"] is True and res["failed"] == []


async def test_the_process_check_decides_the_verdict_not_the_port(db, tmp_path):
    """A survivor still holding the declared port is caught as a PROCESS — by descent and by
    process group — which is why the port never has to decide. Once the pids are confirmed gone
    there is no pid left that could be holding the socket, so anything still on the port is by
    construction something else."""
    root = _repo_port(tmp_path)
    rc, _ = _tmux()
    await start_environment(db, "p1", [("", root)], run_command=rc, smoke=_no_smoke,
                            poll_interval=0, timeout_override=0)
    # A second fake for the stop, so the port is free at start time and held at stop time — the
    # order a leak actually happens in. 500011 is the child the seeded `dev` window is given.
    stopper, _ = _tmux(sessions="glyph-p1", windows="dev", leak=("dev",), unkillable=("dev",),
                       ports={45321: [500011]})
    res = await stop_environment(db, "p1", [("", root)], run_command=stopper, settle=0)
    assert res["ok"] is False
    assert "still running after stop" in res["failed"][0]["error"]
    assert res.get("warnings") is None, "the port must not also report it as a stranger"
    assert [r.get("service") for r in (await db.list_processes())["running"]] == ["dev"]


async def test_a_stranger_on_the_port_is_a_warning_not_a_failed_stop(db, tmp_path):
    """Our own processes are demonstrably gone, so this service IS stopped and its row clears
    honestly — a neighbouring project's dev server on a shared port must not mark it `running`
    forever, which is a lie no amount of pressing Stop could clear. But the next start will not get
    that port, so it is said out loud rather than swallowed."""
    root = _repo_port(tmp_path)
    rc, _ = _tmux()
    await start_environment(db, "p1", [("", root)], run_command=rc, smoke=_no_smoke,
                            poll_interval=0, timeout_override=0)
    stopper, _ = _tmux(sessions="glyph-p1", windows="dev", ports={45321: [999999]})
    res = await stop_environment(db, "p1", [("", root)], run_command=stopper, settle=0)
    assert res["ok"] is True
    assert res["warnings"][0]["port"] == 45321
    assert "still held by PID 999999" in res["warnings"][0]["warning"]
    assert (await db.list_processes())["running"] == []


async def test_a_machine_without_lsof_still_stops_cleanly(db, tmp_path):
    """The port is the signal that can only ESCALATE; `ps` is the one that decides. A tool that is
    not installed must degrade to silence on the first, never to a stop that fails forever."""
    root = _repo_port(tmp_path)
    rc, _ = _tmux(blind=("lsof",))
    await start_environment(db, "p1", [("", root)], run_command=rc, smoke=_no_smoke,
                            poll_interval=0, timeout_override=0)
    res = await stop_environment(db, "p1", [("", root)], run_command=rc, settle=0)
    assert res["ok"] is True and res["failed"] == []


async def test_a_leaked_server_on_the_port_refuses_the_start_instead_of_racing_it(db, tmp_path):
    """A stale server serving the OLD build on the expected port is worse than a failure to start:
    readiness passes, a journey passes, and nothing tested the change. Reported, never killed — the
    holder may be any program on the machine."""
    root = _repo_port(tmp_path)
    rc, calls = _tmux(ports={45321: [999999]})
    res = await start_environment(db, "p1", [("", root)], run_command=rc, smoke=_no_smoke,
                                  poll_interval=0, timeout_override=0)
    assert res["ok"] is False
    assert res["services"][0]["state"] == "port-in-use"
    assert "999999" in res["services"][0]["reason"]
    assert not [c for c in calls if c[:2] == ["tmux", "new-session"]], "it started anyway"
    assert not [c for c in calls if c[:1] == ["kill"]], "it killed a process it does not own"


async def test_start_service_refuses_a_held_port_only_after_the_already_running_check(db, tmp_path):
    """A service Glyph itself has running is holding its own port — that is `already_running`, not
    a collision, and answering it the other way would break every self-heal."""
    root = _repo_port(tmp_path)
    rc, _ = _tmux()
    await start_environment(db, "p1", [("", root)], run_command=rc, smoke=_no_smoke,
                            poll_interval=0, timeout_override=0)
    again = await start_service(db, "p1", [("", root)], "dev", run_command=rc, smoke=_no_smoke,
                                poll_interval=0, timeout_override=0)
    assert again.get("already_running") is True


async def test_stop_service_reaps_and_confirms_its_own_window_too(db, tmp_path):
    """`stop_service` is the daemon-restart path: the caller starts a replacement on `ok`, so an
    unconfirmed stop becomes a second server beside the live one."""
    rc, calls = _tmux(leak=("dev",))
    root = _repo_two_host(tmp_path)
    await start_environment(db, "p1", [("", root)], run_command=rc, smoke=_no_smoke)
    res = await stop_service(db, "p1", [("", root)], "dev", run_command=rc, settle=0)
    assert res["ok"] is True
    assert [c for c in calls if c[:1] == ["kill"]], "the escaped child was never signalled"
    running = [r.get("service") for r in (await db.list_processes())["running"]]
    assert running == ["api"], "it stopped only the service it was asked to"


async def test_stop_service_refuses_when_its_processes_outlive_the_kill(db, tmp_path):
    rc, _ = _tmux(leak=("dev",), unkillable=("dev",))
    root = _repo_two_host(tmp_path)
    await start_environment(db, "p1", [("", root)], run_command=rc, smoke=_no_smoke)
    res = await stop_service(db, "p1", [("", root)], "dev", run_command=rc, settle=0)
    assert res["ok"] is False and "still running after stop" in res["error"]
    running = sorted(r.get("service") for r in (await db.list_processes())["running"])
    assert running == ["api", "dev"], "the row it could not stop must stay visible"


# ---------------------------------------------------------------------------------------------
# The real thing. Everything above runs against a fake `run_command`, and a fake is exactly what
# could not have caught the bug this section exists for: the fake was written from the same
# assumption as the code, so both agreed that killing a window ends what it started. This drives
# real processes through a real tmux session and asks the operating system instead.
# ---------------------------------------------------------------------------------------------


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def _real_run(argv, cwd, timeout=30):
    """A `run_command` that really execs, shaped like the server's own: stdout back, stderr
    dropped, a spawn failure raised."""
    proc = await asyncio.create_subprocess_exec(
        *argv, cwd=cwd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    return (out or b"").decode("utf-8", "replace")


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _port_taken(port: int) -> bool:
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) == 0


@pytest.mark.skipif(shutil.which("tmux") is None, reason="needs a real tmux")
async def test_a_real_escaped_child_does_not_survive_a_real_stop(db, tmp_path, private_tmux):
    """Start a real service whose server leaves the pane's process group, then stop it, and ask the
    operating system whether anything is left.

    The service is a `setsid` child holding a real port — the one shape `tmux kill-session` cannot
    reach, measured rather than supposed: an ordinary `npm run dev` -> `vite` -> `esbuild` tree
    shares the pane's group and does die with the session. This test therefore fails against the
    code as it was, where the stop was `kill-session` and a cleared row, and the child went on
    holding its port with PID 1 for a parent until somebody noticed it in Activity Monitor.

    It asserts the escape really happened before it asserts the reap, so it cannot quietly decay
    into a test of the easy case."""
    port = _free_port()
    root = str(tmp_path)
    (tmp_path / "server.py").write_text(
        "import os, socket, time\n"
        "os.setsid()\n"                       # leave the pane's group — what tmux cannot reach
        "s = socket.socket()\n"
        "s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)\n"
        f"s.bind(('127.0.0.1', {port}))\n"
        "s.listen(5)\n"
        "print('ready in 1ms', flush=True)\n"
        "time.sleep(300)\n")
    (tmp_path / ".glyph").mkdir()
    (tmp_path / ".glyph" / "dev-env.yaml").write_text(
        "services:\n  - name: dev\n    where: host\n"
        f"    start: sh -c '{sys.executable} server.py & sleep 300'\n"
        f"    port: {port}\n"
        "    ready: { log: 'ready in', timeout: 25 }\n")

    project = f"pytest-reap-{os.getpid()}"     # never a session name a real project could own
    run = private_tmux.wrap(_real_run)         # a tmux server of its own, never the person's
    escapee = None
    try:
        started = await start_environment(db, project, [("", root)], run_command=run,
                                          smoke=_no_smoke, poll_interval=0.2)
        assert started["services"][0]["state"] == "ready", started

        panes = reap.parse_panes(
            await run(reap.list_panes_argv(tmux.session_name(project)), root))
        rows = reap.parse_ps(await run(reap.ps_argv(), root))
        pane = panes["dev"]
        owned = reap.reapable(rows, [pane])
        by_pid = {pid: (ppid, pgid) for pid, ppid, pgid in rows}
        escapee = next((p for p in owned if p != pane and by_pid[p][1] != pane), None)
        # The premise of the test, checked rather than assumed: a process of ours in a process
        # group that is NOT the pane's is one `kill-session` provably cannot signal.
        assert escapee is not None, f"nothing escaped the pane's group: {owned} / {by_pid}"
        assert _port_taken(port), "the escaped server never came up"

        stopped = await stop_environment(db, project, [("", root)], run_command=run,
                                         settle=0.2)
        assert stopped["ok"] is True, stopped
        assert stopped["failed"] == []
        assert not _pid_alive(escapee), "the escaped child outlived the stop"
        assert not _port_taken(port), "the port is still held after the stop"
        assert (await db.list_processes())["running"] == []
    finally:
        # Never leave one behind, whatever the assertions did — that is the whole subject here.
        await asyncio.create_subprocess_exec(
            *private_tmux.argv(["tmux", "kill-session", "-t", tmux.session_name(project)]),
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        if escapee and _pid_alive(escapee):
            with contextlib.suppress(OSError):
                os.kill(escapee, signal.SIGKILL)
