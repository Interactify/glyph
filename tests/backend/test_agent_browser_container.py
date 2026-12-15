"""The agent's browser container: Glyph builds it, starts it, restarts it at most every five minutes,
and says once — honestly — when the browser runs without it.

No Docker here. The Docker CLI is an injected fake runner, exactly as `test_search_container.py` does
it; the lifespan's call is swapped for a recorder, and nothing in this module starts a browser.
"""
from __future__ import annotations

import asyncio
import json
import os
import threading
import time

import pytest

from glyph import config
from glyph.tools import browser_container as bc


class FakeRunner:
    """Records docker commands; replays scripted (rc, out) by the longest matching command prefix.
    A value may be an awaitable factory, so a test can hold a command (a build) open."""

    def __init__(self, results):
        self.results = {tuple(k): v for k, v in results.items()}
        self.calls = []

    async def __call__(self, args):
        self.calls.append(list(args))
        for k in sorted(self.results, key=len, reverse=True):
            if tuple(args[:len(k)]) == k:
                v = self.results[k]
                return (await v()) if callable(v) else v
        return (0, "")

    def verbs(self):
        return [" ".join(c[1:3]) if c[1] in ("image",) else c[1] for c in self.calls]


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setattr(config, "AGENT_BROWSER_AUTOSTART", True)
    monkeypatch.setattr(config, "AGENT_BROWSER_CONTAINER", "glyph-agent-browser")
    monkeypatch.setattr(config, "AGENT_BROWSER_IMAGE", "glyph-agent-browser")
    monkeypatch.setattr(config, "AGENT_BROWSER_PORT", "8891")
    monkeypatch.setattr(config, "AGENT_BROWSER_CPUS", "2")
    monkeypatch.setattr(bc, "_inflight", None)
    monkeypatch.setattr(bc, "last_status", None)
    monkeypatch.setattr(bc, "last_error", "", raising=False)
    monkeypatch.setattr(bc, "_build_failures", 0, raising=False)


@pytest.fixture(autouse=True)
def _fresh_gates(monkeypatch):
    monkeypatch.setattr(bc, "_announced", None)
    monkeypatch.setattr(bc, "_last_start", None)
    monkeypatch.setattr(bc, "_live_fallbacks", 0, raising=False)
    monkeypatch.setattr(bc, "last_probe", None, raising=False)


def _image():
    return f"glyph-agent-browser:{bc.context_tag(bc.service_dir())}-pw{bc.playwright_version()}"


def _ours(nano_cpus: int = 2_000_000_000):
    """What `docker inspect` prints for a container on the current image with this install's key."""
    return f"{_image()}|{bc.key_label()}|true|{nano_cpus}\n"


# ---- ensure_agent_browser: the Docker commands ----------------------------------------------------

def test_the_image_follows_the_hosts_playwright(enabled):
    import importlib.metadata
    assert bc.playwright_version() == importlib.metadata.version("playwright")
    assert bc.image_ref() == _image()
    assert bc.service_dir() == os.path.join(config.GLYPH_ROOT, "agent-browser")


async def test_first_start_builds_with_the_hosts_playwright_version(enabled):
    run = FakeRunner({
        ("docker", "image", "inspect"): (1, "No such image"),
        ("docker", "inspect"): (1, "No such object"),
        ("docker", "run"): (0, "deadbeef"),
    })
    assert await bc.ensure_agent_browser(run=run) == "created"
    build = next(c for c in run.calls if c[1] == "build")
    assert build == ["docker", "build", "--build-arg", f"PLAYWRIGHT_VERSION={bc.playwright_version()}",
                     "-t", _image(), bc.service_dir()]
    assert build[-2].endswith(f"-pw{bc.playwright_version()}")
    assert run.verbs() == ["info", "image inspect", "build", "inspect", "run"]
    assert bc.last_status == "created"


async def test_run_is_loopback_only_with_init_restart_and_shm(enabled):
    run = FakeRunner({
        ("docker", "image", "inspect"): (0, "[]"),
        ("docker", "inspect"): (1, "No such object"),
        ("docker", "run"): (0, "deadbeef"),
    })
    assert await bc.ensure_agent_browser(run=run) == "created"
    docker_run = next(c for c in run.calls if c[1] == "run")
    assert docker_run == ["docker", "run", "-d", "--name", "glyph-agent-browser",
                          "--init", "--restart", "unless-stopped",
                          "-p", "127.0.0.1:8891:8891", "--shm-size=2g", "--cpus=2",
                          "-e", f"GLYPH_BROWSER_PATH={bc.secret_path()}",
                          "--label", f"glyph.agent-browser.key={bc.key_label()}", _image()]
    assert "build" not in run.verbs()
    # The label is a hash of the secret, never the secret itself.
    assert bc.secret_path().lstrip("/") not in bc.key_label()


async def test_the_published_port_follows_the_setting(enabled, monkeypatch):
    monkeypatch.setattr(config, "AGENT_BROWSER_PORT", "9123")
    run = FakeRunner({("docker", "image", "inspect"): (0, "[]"),
                      ("docker", "inspect"): (1, "No such object")})
    await bc.ensure_agent_browser(run=run)
    docker_run = next(c for c in run.calls if c[1] == "run")
    assert "127.0.0.1:9123:8891" in docker_run
    assert bc.endpoint() == "ws://127.0.0.1:9123" + bc.secret_path()


async def test_an_older_image_is_replaced(enabled):
    run = FakeRunner({
        ("docker", "image", "inspect"): (0, "[]"),
        ("docker", "inspect"): (0, f"glyph-agent-browser:000000000000-pw1.59.0|{bc.key_label()}|false\n"),
        ("docker", "run"): (0, "deadbeef"),
    })
    assert await bc.ensure_agent_browser(run=run) == "created"
    assert run.verbs() == ["info", "image inspect", "inspect", "rm", "run"]
    assert ["docker", "rm", "-f", "glyph-agent-browser"] in run.calls


async def test_a_container_with_another_installs_key_is_replaced_when_idle(enabled):
    run = FakeRunner({
        ("docker", "image", "inspect"): (0, "[]"),
        ("docker", "inspect"): (0, f"{_image()}|0000000000000000|true\n"),
        ("docker", "exec"): (0, "0\n"),
        ("docker", "run"): (0, "deadbeef"),
    })
    assert await bc.ensure_agent_browser(run=run) == "created"
    assert run.verbs() == ["info", "image inspect", "inspect", "exec", "rm", "run"]


async def test_a_container_another_glyph_is_using_is_left_running(enabled):
    # M9: two Glyphs on one machine (a worktree, a scratch instance) compute different tags or keys.
    # Replacing a container whose browsers are in use would close the other Glyph's pages under it.
    run = FakeRunner({
        ("docker", "image", "inspect"): (0, "[]"),
        ("docker", "inspect"): (0, "glyph-agent-browser:other-pw1.60.0|feedfeedfeedfeed|true\n"),
        ("docker", "exec"): (0, "3\n"),
    })
    assert await bc.ensure_agent_browser(run=run) == "busy"
    assert "rm" not in run.verbs() and "run" not in run.verbs()
    assert "in use by another Glyph" in bc.reason_text("busy", None)


async def test_same_image_is_started_not_recreated(enabled):
    run = FakeRunner({
        ("docker", "image", "inspect"): (0, "[]"),
        ("docker", "inspect"): (0, _ours()),
        ("docker", "start"): (0, "glyph-agent-browser"),
    })
    assert await bc.ensure_agent_browser(run=run) == "started"
    assert run.verbs() == ["info", "image inspect", "inspect", "start"]


async def test_existing_uncapped_container_gets_cpu_limit_updated_in_place(enabled):
    run = FakeRunner({
        ("docker", "image", "inspect"): (0, "[]"),
        ("docker", "inspect"): (0, _ours(nano_cpus=0)),
        ("docker", "update"): (0, "glyph-agent-browser"),
        ("docker", "start"): (0, "glyph-agent-browser"),
    })
    assert await bc.ensure_agent_browser(run=run) == "started"
    assert run.verbs() == ["info", "image inspect", "inspect", "update", "start"]
    assert ["docker", "update", "--cpus=2", "glyph-agent-browser"] in run.calls


async def test_zero_cpu_setting_omits_cpus_flag(enabled, monkeypatch):
    monkeypatch.setattr(config, "AGENT_BROWSER_CPUS", "0")
    run = FakeRunner({
        ("docker", "image", "inspect"): (0, "[]"),
        ("docker", "inspect"): (1, "No such object"),
        ("docker", "run"): (0, "deadbeef"),
    })
    assert await bc.ensure_agent_browser(run=run) == "created"
    docker_run = next(c for c in run.calls if c[1] == "run")
    assert not any(a.startswith("--cpus") for a in docker_run)


async def test_docker_down_is_reported_and_nothing_else_runs(enabled):
    run = FakeRunner({("docker", "info"): (1, "Cannot connect to the Docker daemon")})
    assert await bc.ensure_agent_browser(run=run) == "docker-down"
    assert run.calls == [["docker", "info"]]
    assert bc.last_status == "docker-down"


async def test_a_failed_build_runs_nothing_and_is_named(enabled):
    run = FakeRunner({("docker", "image", "inspect"): (1, "No such image"),
                      ("docker", "build"): (1, "step 1/4\nfailed to fetch base image v9.9.9-jammy")})
    assert await bc.ensure_agent_browser(run=run) == "build-failed"
    assert "run" not in run.verbs() and "start" not in run.verbs()
    assert bc.reason_text(bc.last_status, None) == (
        "the container browser's image could not be built (failed to fetch base image v9.9.9-jammy)")


async def test_a_build_that_keeps_failing_backs_off(enabled, monkeypatch):
    # M4: a deterministic failure (no network, no base image for this Playwright) is not retried
    # every five minutes for ever.
    run = FakeRunner({("docker", "image", "inspect"): (1, "No such image"),
                      ("docker", "build"): (1, "no network")})
    intervals = []
    for _ in range(5):
        await bc.ensure_agent_browser(run=run)
        intervals.append(bc.restart_interval())
    assert intervals == [300.0, 300.0, 600.0, 1200.0, 2400.0]
    monkeypatch.setattr(bc, "_build_failures", 50)
    assert bc.restart_interval() == bc.MAX_BACKOFF_S
    ok = FakeRunner({("docker", "image", "inspect"): (1, "No such image"),
                     ("docker", "inspect"): (1, "No such object")})
    monkeypatch.setattr(bc, "_build_failures", 4)
    await bc.ensure_agent_browser(run=ok)
    assert bc.restart_interval() == 300.0 and bc.last_error == ""


async def test_a_missing_service_directory_is_an_error_without_docker(enabled, monkeypatch, tmp_path):
    monkeypatch.setattr(config, "GLYPH_ROOT", str(tmp_path))
    run = FakeRunner({})
    assert await bc.ensure_agent_browser(run=run) == "error"
    assert run.calls == []


async def test_a_second_caller_joins_the_build_in_flight(enabled):
    # I5: both callers get the SAME runner, so a second, unjoined start would show up in it.
    release = asyncio.Event()

    async def slow_build():
        await release.wait()
        return (0, "built")

    run = FakeRunner({
        ("docker", "image", "inspect"): (1, "No such image"),
        ("docker", "build"): slow_build,
        ("docker", "inspect"): (1, "No such object"),
        ("docker", "run"): (0, "deadbeef"),
    })
    first = asyncio.ensure_future(bc.ensure_agent_browser(run=run))
    for _ in range(50):
        await asyncio.sleep(0)
        if "build" in run.verbs():
            break
    assert bc.last_status == "building"           # what the notice reads while this runs
    second = asyncio.ensure_future(bc.ensure_agent_browser(run=run))
    for _ in range(20):
        await asyncio.sleep(0)
    release.set()
    assert await first == "created" and await second == "created"
    assert run.verbs() == ["info", "image inspect", "build", "inspect", "run"]


async def test_autostart_off_means_disabled_and_no_schedule(enabled, monkeypatch):
    monkeypatch.setattr(config, "AGENT_BROWSER_AUTOSTART", False)
    run = FakeRunner({})
    assert await bc.ensure_agent_browser(run=run) == "disabled"
    assert run.calls == []
    called = []

    async def ensure(run=None):
        called.append(1)
        return "created"
    monkeypatch.setattr(bc, "ensure_agent_browser", ensure)
    bc.schedule_start()
    await asyncio.sleep(0.01)
    assert called == []


def test_the_test_suite_never_autostarts_it():
    # conftest's autouse net: a lifespan or a fallback in any test must never reach Docker.
    assert config.AGENT_BROWSER_AUTOSTART is False


# ---- schedule_start: the background restart --------------------------------------------------------

async def test_schedule_start_is_rate_limited(enabled, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(bc, "_clock", lambda: now[0])
    calls = []

    async def ensure(run=None):
        calls.append(now[0])
        return "started"
    monkeypatch.setattr(bc, "ensure_agent_browser", ensure)
    bc.schedule_start()
    await asyncio.sleep(0.01)
    now[0] += 120
    bc.schedule_start()                    # within 300 s: nothing
    await asyncio.sleep(0.01)
    assert calls == [1000.0]
    now[0] += 200                          # 320 s after the first
    bc.schedule_start()
    await asyncio.sleep(0.01)
    assert calls == [1000.0, 1320.0]


def test_schedule_start_outside_a_loop_does_nothing_and_does_not_raise(enabled):
    bc.schedule_start()
    assert bc._last_start is None


async def test_schedule_start_survives_an_ensure_that_raises(enabled, monkeypatch, capsys):
    async def boom(run=None):
        raise RuntimeError("nope")
    monkeypatch.setattr(bc, "ensure_agent_browser", boom)
    bc.schedule_start()
    await asyncio.sleep(0.01)
    assert "error (RuntimeError)" in capsys.readouterr().out


# ---- the notice: told once to a SESSION per change of mode, naming the real reason ------------------

def _told(monkeypatch=None):
    heard = []

    def hook(sentence):
        heard.append(sentence)
        return True
    return heard, hook


def test_the_fallback_notice_is_said_once_until_the_container_answers_again(capsys):
    heard, hook = _told()
    token = bc.announcer.set(hook)
    try:
        first = bc.fallback_notice("Docker is not running")
        assert first == ("The browser is running on this machine without a window (headless) because "
                         "Docker is not running. Some sites block headless browsers. The next browser "
                         "Glyph opens uses its container browser once that answers.")
        assert bc.announce(first) is True and heard == [first]
        assert first in capsys.readouterr().out            # the server log hears it too
        assert bc.fallback_notice("Docker is not running") is None
        bc.note_container()
        again = bc.fallback_notice("the container browser could not be started")
        assert again and "could not be started" in again
    finally:
        bc.announcer.reset(token)


def test_the_gate_stays_open_until_a_session_was_told():
    # I3: a caller with no session (a server helper, a preview's own result) must not use it up.
    sentence = bc.fallback_notice("Docker is not running")
    assert bc.announce(sentence) is False                 # nobody to tell
    assert bc.fallback_notice("Docker is not running") == sentence

    token = bc.announcer.set(lambda s: False)             # a hook that could not emit
    try:
        assert bc.announce(sentence) is False
    finally:
        bc.announcer.reset(token)
    assert bc.fallback_notice("Docker is not running") == sentence


def test_a_container_connect_beside_live_fallbacks_does_not_reopen_the_gate():
    # M2: eight slots full — successes and fallbacks interleave, and each fallback would announce.
    heard, hook = _told()
    token = bc.announcer.set(hook)
    try:
        bc.announce(bc.fallback_notice("x"))
        bc.fallback_opened()
        bc.note_container()                                # a ninth-slot neighbour got in
        assert bc.fallback_notice("x") is None
        bc.fallback_closed()
        bc.note_container()
        assert bc.fallback_notice("x") is not None
    finally:
        bc.announcer.reset(token)


@pytest.mark.parametrize("status,error,expected", [
    ("docker-down", None, "Docker is not running"),
    (None, None, "the container browser has not been started yet"),
    ("preparing", None, "the container browser is being started"),
    ("building", None, "the container browser's image is being built (a one-time download)"),
    ("error", None, "the container browser could not be started"),
    ("created", None, "the container browser is not answering yet"),
    ("started", None, "the container browser is not answering yet"),
])
def test_reason_text_names_what_happened(status, error, expected):
    assert bc.reason_text(status, error) == expected


async def test_preparing_is_not_called_a_download_while_docker_is_merely_slow(enabled):
    # M1: `docker info` can take 13 s with Docker Desktop down; nothing is downloading then.
    gate = asyncio.Event()

    async def slow_info():
        await gate.wait()
        return (1, "Cannot connect")
    run = FakeRunner({("docker", "info"): slow_info})
    task = asyncio.ensure_future(bc.ensure_agent_browser(run=run))
    await asyncio.sleep(0.01)
    assert bc.last_status == "preparing"
    assert "download" not in bc.reason_text(bc.last_status, None)
    gate.set()
    assert await task == "docker-down"


def test_a_foreign_answer_on_the_port_is_named():
    assert bc.reason_text("started", None, probe="foreign") == (
        "something other than Glyph's container browser is answering on 127.0.0.1:"
        f"{config.AGENT_BROWSER_PORT}")


def test_a_connect_error_is_named_by_its_first_line():
    err = "BrowserType.connect: WebSocket error: connect ECONNREFUSED 127.0.0.1:8891\nCall log:\n  - x"
    r = bc.reason_text("started", err)
    assert "ECONNREFUSED 127.0.0.1:8891" in r and "Call log" not in r


def test_a_428_is_named_a_version_mismatch():
    err = ("BrowserType.connect: WebSocket error: 428 Precondition Required\n"
           "Playwright version mismatch: server version: v1.59")
    assert "version mismatch between Glyph's Playwright and the container's" in bc.reason_text("started", err)


def test_disabled_autostart_is_named_not_guessed():
    assert "autostart is off" in bc.reason_text("disabled", None)


# ---- mode and the endpoint ------------------------------------------------------------------------

def test_mode_is_read_when_asked_not_at_import(monkeypatch):
    monkeypatch.setenv("GLYPH_AGENT_BROWSER", "local")
    assert bc.mode() == "local"
    monkeypatch.setenv("GLYPH_AGENT_BROWSER", "auto")
    assert bc.mode() == "auto"
    monkeypatch.delenv("GLYPH_AGENT_BROWSER")
    assert bc.mode() == "auto"


async def test_answering_needs_this_installs_secret_path(enabled):
    # I1: only Glyph's own container, started with this install's key, counts as answering.
    async def ours(url, timeout):
        assert url == "http://127.0.0.1:8891/json"
        return 200, json.dumps({"wsEndpointPath": bc.secret_path()})

    async def foreign(url, timeout):
        return 200, '{"wsEndpointPath": "/"}'           # the person's own `playwright run-server`

    async def other(url, timeout):
        return 200, "Running"

    async def down(url, timeout):
        raise OSError("connection refused")

    assert await bc.answering(probe=ours) is True and bc.last_probe == "ours"
    assert await bc.answering(probe=foreign) is False and bc.last_probe == "foreign"
    assert await bc.answering(probe=other) is False and bc.last_probe == "foreign"
    assert await bc.answering(probe=down) is False and bc.last_probe == "silent"


async def test_a_foreign_server_on_the_port_is_never_asked_for_a_browser(enabled):
    # I1: a real HTTP server on the port that speaks run-server's /json, but is not Glyph's.
    import http.server
    import socket

    class Foreign(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            body = b'{"wsEndpointPath": "/"}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Foreign)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        config.AGENT_BROWSER_PORT = str(srv.server_address[1])
        assert await bc.answering() is False
        assert bc.last_probe == "foreign"
    finally:
        srv.shutdown()
        config.AGENT_BROWSER_PORT = "8891"


def test_the_secret_path_is_made_once_per_install_and_private(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "GLYPH_HOME", str(tmp_path / "home"))
    first = bc.secret_path()
    assert first.startswith("/") and len(first) > 30
    assert bc.secret_path() == first                         # stable
    mode = os.stat(bc.key_file()).st_mode & 0o777
    assert mode == 0o600
    os.chmod(bc.key_file(), 0o644)
    assert bc.secret_path() == first
    assert os.stat(bc.key_file()).st_mode & 0o777 == 0o600    # tightened again
    monkeypatch.setattr(config, "GLYPH_HOME", str(tmp_path / "other"))
    assert bc.secret_path() != first                         # another install, another key


# ---- the Dockerfile --------------------------------------------------------------------------------

def test_the_dockerfile_keeps_stdin_open_and_never_passes_unsafe():
    with open(os.path.join(config.GLYPH_ROOT, "agent-browser", "Dockerfile"), encoding="utf-8") as fh:
        text = fh.read()
    cmd = next(line for line in text.splitlines() if line.startswith("CMD"))
    assert "tail -f /dev/null |" in cmd              # run-server exits when stdin closes
    assert "--unsafe" not in text                    # clients may not pass launch args
    assert "xvfb-run" in cmd and "run-server" in cmd
    assert "--max-clients 8" in cmd
    assert "ARG PLAYWRIGHT_VERSION" in text and "v${PLAYWRIGHT_VERSION}" in text
    assert "USER pwuser" in text


def test_the_server_listens_on_loopback_behind_a_forwarder_with_the_secret_path():
    # I1: bound to 0.0.0.0, Playwright's Origin/Host guard is off (computeAllowedHosts returns null).
    with open(os.path.join(config.GLYPH_ROOT, "agent-browser", "Dockerfile"), encoding="utf-8") as fh:
        text = fh.read()
    cmd = next(line for line in text.splitlines() if line.startswith("CMD"))
    assert f"run-server --port {bc.INNER_PORT} --host 127.0.0.1" in cmd
    assert "0.0.0.0" not in cmd
    assert f"socat TCP-LISTEN:{bc.CONTAINER_PORT},fork,reuseaddr TCP:127.0.0.1:{bc.INNER_PORT}" in cmd
    assert "socat" in text.split("RUN apt-get", 1)[1].split("\n\n", 1)[0]
    assert '--path \\"${GLYPH_BROWSER_PATH:?' in cmd  # no key, no server


def test_the_image_installs_the_playwright_package_it_runs_at_the_hosts_version():
    # The base image carries the browsers, not the Python package: `python3 -m playwright
    # run-server` died "No module named playwright" and the container restarted forever. An ARG
    # declared before FROM is invisible after it, so the version is re-declared to reach the pin.
    with open(os.path.join(config.GLYPH_ROOT, "agent-browser", "Dockerfile"), encoding="utf-8") as fh:
        text = fh.read()
    after_from = text.split("\nFROM ", 1)[1]
    assert "\nARG PLAYWRIGHT_VERSION" in after_from
    install = next(line for line in after_from.splitlines() if "pip" in line and "install" in line)
    assert "playwright==${PLAYWRIGHT_VERSION}" in install
    assert after_from.index("pip") < after_from.index("USER pwuser")   # installed for everyone


# ---- the lifespan ----------------------------------------------------------------------------------

def _recorder(monkeypatch):
    seen, done = [], threading.Event()

    async def fake(run=None):
        seen.append(1)
        done.set()
        return "disabled"
    monkeypatch.setattr(bc, "ensure_agent_browser", fake)
    return seen, done


@pytest.mark.parametrize("env", ["auto", "local"])
def test_lifespan_starts_the_agent_browser_unless_local(monkeypatch, tmp_path, env):
    from fastapi.testclient import TestClient
    from glyph import server

    seen, done = _recorder(monkeypatch)
    monkeypatch.setenv("GLYPH_AGENT_BROWSER", env)
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "s.db"))
    with TestClient(server.app) as c:
        if env == "auto":
            assert done.wait(5)
            assert isinstance(c.app.state.agent_browser_task, asyncio.Task)
        else:
            time.sleep(0.1)
            assert c.app.state.agent_browser_task is None
    assert seen == ([1] if env == "auto" else [])


async def test_browser_tool_closes_after_idle_timeout_and_sets_note():
    from glyph.tools.browser import BrowserTool, IDLE_CLOSED_NOTE

    closed = []

    class _FakeBrowser:
        def is_connected(self):
            return True

        async def close(self):
            closed.append("browser")

    class _FakePage:
        url = "http://localhost:5199/"

        def is_closed(self):
            return False

    tool = BrowserTool()
    tool.idle_close_s = 0.05
    tool._browser = _FakeBrowser()
    tool._page = _FakePage()
    tool._pages = [tool._page]

    tool._arm_idle_timer()
    await asyncio.sleep(0.15)
    assert closed == ["browser"]
    assert tool._browser is None
    assert tool._page is None
    assert tool._restart_note == IDLE_CLOSED_NOTE


async def test_browser_tool_idle_timer_cancels_on_close():
    from glyph.tools.browser import BrowserTool

    class _FakeBrowser:
        async def close(self):
            pass

    tool = BrowserTool()
    tool.idle_close_s = 60.0
    tool._browser = _FakeBrowser()
    tool._arm_idle_timer()
    assert tool._idle_timer is not None
    await tool.close()
    assert tool._idle_timer is None
    assert tool._browser is None

