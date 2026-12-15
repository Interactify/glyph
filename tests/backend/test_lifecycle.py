"""Lifecycle: what is running, and stopping it. The bug that motivated this was a dev server whose
shell had died — reparented to init, invisible to port checks, unreachable by Ctrl+C, still printing
into the terminal it inherited."""
import os
import signal

import pytest

from glyph import config, lifecycle


def _fake_run(ps: str = "", lsof: str = "", docker: str = "", which_docker: bool = True):
    calls = []

    def run(argv):
        calls.append(argv)
        if argv[0] == "ps":
            return ps
        if argv[0] == "lsof":
            return lsof
        if argv[0] == "docker":
            return docker
        return ""
    run.calls = calls
    return run


PS_NOTHING = "  1     0 10-00:00:00 /sbin/launchd\n"


def _ps(*rows: str) -> str:
    return PS_NOTHING + "".join(rows)


# ---- the gateway ---------------------------------------------------------
def test_server_reported_down_when_the_port_is_free():
    p = lifecycle.server_status(_fake_run(ps=_ps(), lsof=""))
    assert p.running is False and str(config.SERVER_PORT) in p.detail


def test_server_reported_up_with_pid_and_uptime():
    ps = _ps("  4242  4200    01:23:45 /repo/.venv/bin/python -m glyph.server\n")
    p = lifecycle.server_status(_fake_run(ps=ps, lsof="4242\n"))
    assert p.running and p.pids == [4242] and "up 01:23:45" in p.detail
    assert p.orphaned is False


def test_an_unrelated_service_on_the_port_is_not_claimed_as_glyph():
    ps = _ps("  777  100  05:00 /usr/bin/some-other-server --port 8765\n")
    assert lifecycle.server_status(_fake_run(ps=ps, lsof="777\n")).running is False


def test_an_orphaned_gateway_is_flagged():
    ps = _ps("  4242     1    01:23:45 python -m glyph.server\n")
    assert lifecycle.server_status(_fake_run(ps=ps, lsof="4242\n")).orphaned is True


# ---- search --------------------------------------------------------------
def test_searxng_up_and_down():
    up = lifecycle.searxng_status(_fake_run(docker="Up 2 weeks\t0.0.0.0:8888->8080/tcp\n"))
    assert up.running and "Up 2 weeks" in up.detail and "8888" in up.detail
    assert lifecycle.searxng_status(_fake_run(docker="")).running is False


def test_searxng_without_docker_is_not_an_error(monkeypatch):
    monkeypatch.setattr(lifecycle.shutil, "which", lambda _n: None)
    p = lifecycle.searxng_status(_fake_run())
    assert p.running is False and "docker" in p.detail


# ---- the dev server, i.e. the one that stranded --------------------------
def test_dev_server_found_by_command_line_not_by_port():
    root = os.path.realpath(config.GLYPH_ROOT)
    ps = _ps(f"  39820  39790  05:33:16 node {root}/frontend/node_modules/.bin/vite\n")
    p = lifecycle.dev_server_status(_fake_run(ps=ps, lsof=""))     # nothing on any known port
    assert p.running and p.pids == [39820]
    assert p.owned is False                                        # Glyph never started it


def test_the_npm_parent_is_picked_up_even_though_its_command_line_is_bare():
    """The real shape: `npm run dev` (no path in its command line) spawns the vite node process.
    Only vite is matchable, so the parent must be found by walking up — and it is the parent that
    was orphaned, and the parent that keeps holding the terminal if you kill only the child."""
    root = os.path.realpath(config.GLYPH_ROOT)
    ps = _ps("  39790      1 01-05:33:16 npm run dev\n",
             f"  39820  39790 01-05:33:16 node {root}/frontend/node_modules/.bin/vite\n")
    p = lifecycle.dev_server_status(_fake_run(ps=ps))
    assert p.running and p.pids == [39790, 39820]
    assert p.orphaned is True
    assert "Ctrl+C" in p.detail and "shell is gone" in p.detail


def test_a_healthy_dev_server_is_not_flagged_as_orphaned():
    root = os.path.realpath(config.GLYPH_ROOT)
    ps = _ps("  39790  12345    00:10 npm run dev\n",
             f"  39820  39790    00:10 node {root}/frontend/node_modules/.bin/vite\n")
    p = lifecycle.dev_server_status(_fake_run(ps=ps))
    assert p.running and p.orphaned is False and "Ctrl+C" not in p.detail


def test_someone_elses_vite_is_not_ours():
    ps = _ps("  500  1  01:00 node /Users/alice/other-project/node_modules/.bin/vite\n")
    assert lifecycle.dev_server_status(_fake_run(ps=ps)).running is False


def test_status_reports_all_three():
    assert [p.name for p in lifecycle.status(_fake_run())] == \
        [lifecycle.SERVER, lifecycle.SEARXNG, lifecycle.DEV_SERVER]


def test_unparseable_ps_output_is_survivable():
    assert lifecycle._ps_lines(_fake_run(ps="garbage\n\n  x y z\n")) == []


# ---- stopping ------------------------------------------------------------
def test_stop_pids_is_graceful_then_hard():
    sent = []
    living = {10}

    def kill(pid, sig):
        sent.append((pid, sig))
        if sig == signal.SIGKILL:
            living.discard(pid)

    lifecycle.stop_pids([10], timeout=0.3, kill=kill,
                        alive=lambda p: p in living, sleep=lambda _s: None)
    assert (10, signal.SIGTERM) in sent
    assert (10, signal.SIGKILL) in sent          # it refused to die politely


def test_stop_pids_does_not_escalate_on_a_polite_process():
    sent = []
    living = {10}

    def kill(pid, sig):
        sent.append((pid, sig))
        living.discard(pid)                       # exits on SIGTERM, as it should

    lifecycle.stop_pids([10], timeout=0.3, kill=kill,
                        alive=lambda p: p in living, sleep=lambda _s: None)
    assert sent == [(10, signal.SIGTERM)]


def test_stop_pids_survives_a_process_that_is_already_gone():
    def kill(_pid, _sig):
        raise ProcessLookupError
    assert lifecycle.stop_pids([99], kill=kill, alive=lambda _p: False,
                               sleep=lambda _s: None) == []


def test_stop_all_leaves_the_dev_server_alone_by_default(monkeypatch):
    root = os.path.realpath(config.GLYPH_ROOT)
    run = _fake_run(ps=_ps(f"  1  1  01:00 node {root}/frontend/node_modules/.bin/vite\n"))
    monkeypatch.setattr(lifecycle, "stop_server", lambda: [])
    stopped = []
    monkeypatch.setattr(lifecycle, "stop_pids", lambda pids, **k: stopped.extend(pids) or pids)

    lifecycle.stop_all(run=run)
    assert stopped == []                          # Glyph did not start it — do not surprise the user

    lifecycle.stop_all(include_unowned=True, run=run)
    assert stopped == [1]                         # asked for explicitly


def test_stop_searxng_only_acts_when_it_is_up(monkeypatch):
    run = _fake_run(docker="")
    assert lifecycle.stop_searxng(run) is False
    assert not any(a[:2] == ["docker", "stop"] for a in run.calls)

    run2 = _fake_run(docker="Up 2 weeks\t\n")
    assert lifecycle.stop_searxng(run2) is True
    assert ["docker", "stop", "glyph-searxng"] in run2.calls


# ---- the CLI surface -----------------------------------------------------
def test_status_command_prints_the_three_lines_and_a_next_step(capsys, monkeypatch):
    from glyph import cli
    monkeypatch.setattr(lifecycle, "status", lambda: [
        lifecycle.Proc(lifecycle.SERVER, False, detail="not running (port 8765 is free)"),
        lifecycle.Proc(lifecycle.SEARXNG, True, detail="Up 2 weeks"),
        lifecycle.Proc(lifecycle.DEV_SERVER, False, detail="not running", owned=False),
    ])
    cli.cmd_status(None)
    out = capsys.readouterr().out
    assert "server" in out and "searxng" in out and "dev-server" in out
    assert "glyph serve" in out and "glyph chat" in out       # the terminal UI is discoverable


def test_status_command_explains_an_orphan(capsys, monkeypatch):
    from glyph import cli
    monkeypatch.setattr(lifecycle, "status", lambda: [
        lifecycle.Proc(lifecycle.SERVER, True, pids=[1], detail="up 1:00"),
        lifecycle.Proc(lifecycle.SEARXNG, False, detail="not running"),
        lifecycle.Proc(lifecycle.DEV_SERVER, True, pids=[2], detail="orphaned", orphaned=True),
    ])
    cli.cmd_status(None)
    out = capsys.readouterr().out
    assert "Orphaned: dev-server" in out            # names WHICH one, not just that there is one
    assert "⚠ orphaned" in out                       # and marks it on its own line
    assert "Ctrl+C" in out and "glyph stop --all" in out


def test_stop_command_points_at_all_when_a_dev_server_lingers(capsys, monkeypatch):
    from glyph import cli
    monkeypatch.setattr(lifecycle, "stop_all", lambda **k: {lifecycle.SERVER: [42],
                                                            lifecycle.SEARXNG: False})
    monkeypatch.setattr(lifecycle, "dev_server_status",
                        lambda *a, **k: lifecycle.Proc(lifecycle.DEV_SERVER, True, pids=[9]))

    class A:
        all = False
    cli.cmd_stop(A())
    out = capsys.readouterr().out
    assert "Stopped the gateway (PID 42)" in out
    assert "glyph stop --all" in out


def test_stop_all_reports_each_thing_it_took(capsys, monkeypatch):
    from glyph import cli
    monkeypatch.setattr(lifecycle, "stop_all", lambda **k: {
        lifecycle.SERVER: [42], lifecycle.SEARXNG: True, lifecycle.DEV_SERVER: [9]})

    class A:
        all = True
    cli.cmd_stop(A())
    out = capsys.readouterr().out
    assert "Stopped the gateway" in out
    assert "Stopped the search container." in out
    assert "Stopped the frontend dev server (PID 9)." in out


def test_the_repo_shim_exists_and_is_executable():
    """Everything above is unreachable if `glyph` cannot be found — which was the real problem."""
    shim = os.path.join(config.GLYPH_ROOT, "glyph")
    assert os.path.isfile(shim) and os.access(shim, os.X_OK)
    body = open(shim, encoding="utf-8").read()
    assert "backend/.venv/bin/glyph" in body
