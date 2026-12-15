import os
import shutil
import subprocess
import tempfile
import time
import uuid
import pytest

from glyph.devenv.plan import Service
from tests.backend.private_tmux import PrivateTmux as _PrivateTmux
from glyph.devenv.tmux import (capture_argv, history_argv, kill_argv, list_sessions_argv,
                               list_windows_argv, parse_sessions, parse_windows, service_command,
                               session_name, window_argv)


@pytest.fixture
def tmux_project():
    """A private tmux server for the test (`_PrivateTmux`), torn down however the test ended.
    Unique project ids still: the session names are what the product addresses."""
    t = _PrivateTmux()
    try:
        yield t
    finally:
        t.close()


def _wait_for_pane(tmux: _PrivateTmux, session: str, window: str, needle: str,
                   timeout: float = 15.0) -> str:
    """Capture the pane once its command has actually written something.

    `new-session -d` returns as soon as the SESSION exists, which is before the pane's shell has
    exec'd and printed — so an immediate `capture-pane` can legitimately dump an empty pane. That
    race was a ~1-2% flake under load. Polling changes only when we look, never what we assert:
    `check=True` still requires tmux to accept the capture-pane argv shape on every attempt, and the
    caller's assertion runs against whatever the pane holds when the deadline passes."""
    deadline = time.monotonic() + timeout
    while True:
        out = tmux.run(capture_argv(session, window), capture_output=True, text=True,
                       check=True).stdout
        if needle in out or time.monotonic() >= deadline:
            return out
        time.sleep(0.05)


def test_every_real_tmux_call_here_names_a_private_socket(tmux_project):
    """The guard this module depends on (conftest `_tmux_names_its_socket`): a tmux spawned without
    `-S` is refused before it can reach the person's default server."""
    with pytest.raises(RuntimeError, match="-S"):
        subprocess.run(["tmux", "-V"], capture_output=True)   # harmless even were the guard gone
    assert tmux_project.argv(list_sessions_argv())[:3] == ["tmux", "-S", tmux_project.socket]
    assert not tmux_project.socket.startswith(f"/tmp/tmux-{os.getuid()}/")


def test_the_session_name_is_the_ownership_record():
    assert session_name("acme__app") == "glyph-acme__app"


def test_a_host_service_runs_its_command_directly():
    assert service_command(Service(name="dev", where="host", start="npm run dev")) == "npm run dev"


def test_an_in_container_service_execs_into_the_container():
    svc = Service(name="web", where="in-container", container="web", start="pnpm dev")
    assert service_command(svc) == "docker exec -it web sh -lc 'pnpm dev'"


def test_a_single_quote_in_the_command_cannot_break_out_of_the_exec():
    svc = Service(name="web", where="in-container", container="web", start="echo 'hi'")
    cmd = service_command(svc)
    assert cmd.startswith("docker exec -it web sh -lc ")
    # the inner quote is escaped, not left to terminate the outer one
    assert "'\"'\"'" in cmd or "\\'" in cmd


def test_argv_shapes():
    assert window_argv("glyph-p", "web", "npm run dev")[:3] == ["tmux", "new-window", "-d"]
    assert capture_argv("glyph-p", "web") == ["tmux", "capture-pane", "-p", "-t", "glyph-p:web"]
    assert kill_argv("glyph-p") == ["tmux", "kill-session", "-t", "glyph-p"]
    assert list_sessions_argv()[:2] == ["tmux", "list-sessions"]


def test_the_window_listing_argv_and_its_parse_agree():
    assert list_windows_argv("glyph-p")[:2] == ["tmux", "list-windows"]
    assert parse_windows("acme.example/dev\t@3\nacme-api/dev\t@1\n") == {
        "acme.example/dev": "@3", "acme-api/dev": "@1"}


def test_only_glyph_owned_sessions_are_recognised():
    out = "glyph-acme__app: 2 windows\nmy-own-work: 1 windows\nglyph-other: 1 windows\n"
    assert parse_sessions(out) == ["glyph-acme__app", "glyph-other"]


@pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux not installed")
def test_the_argv_shapes_are_what_tmux_actually_accepts(tmux_project):
    """Argv tests prove we call what we think we call; this proves tmux agrees. Without it the whole
    suite can be green while the shape is wrong — the trap the git --porcelain column offset hit."""
    name = session_name(tmux_project("selftest"))
    tmux_project.run(["tmux", "new-session", "-d", "-s", name, "-n", "w", "printf 'ready in 1ms\\n'; sleep 5"],
                   check=True, capture_output=True)
    out = _wait_for_pane(tmux_project, name, "w", "ready in")
    assert "ready in" in out, out
    assert name in parse_sessions(
        tmux_project.run(list_sessions_argv(), capture_output=True, text=True).stdout)


@pytest.mark.skipif(shutil.which("tmux") is None or shutil.which("docker") is None,
                    reason="needs both tmux and docker")
def test_docker_exec_it_gets_the_tty_it_needs_inside_tmux(tmux_project):
    """`docker exec -it` needs a TTY, and the whole in-container design assumes tmux provides one.
    The spec calls this out as load-bearing enough to verify rather than assume — a watch process
    that silently refuses to start without a TTY would look like a readiness timeout."""
    cid = subprocess.run(["docker", "run", "-d", "--rm", "alpine", "sleep", "30"],
                         capture_output=True, text=True)
    if cid.returncode != 0:
        pytest.skip("docker is installed but not running")
    container = cid.stdout.strip()
    name = session_name(tmux_project("ttytest"))
    # The trailing sleep keeps the pane alive to be read. Without it the exec exits at once, its
    # window's command exits, tmux destroys the session — and the capture that follows returns an
    # empty string from a dead session, which passes this assertion while verifying nothing.
    svc = Service(name="w", where="in-container", container=container,
                  start="tty; echo done; sleep 5")
    try:
        tmux_project.run(["tmux", "new-session", "-d", "-s", name, "-n", "w", service_command(svc)],
                       check=True, capture_output=True)
        out = _wait_for_pane(tmux_project, name, "w", "done")
        assert "done" in out, f"the pane never produced output, so nothing was verified: {out!r}"
        assert "not a tty" not in out.lower(), out
    finally:
        subprocess.run(["docker", "kill", container], capture_output=True)


@pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux not installed")
def test_a_window_whose_command_exits_destroys_the_whole_session(tmux_project):
    """The reason a compose service must never get a window. tmux tears down a session when its last
    window's command exits, so a `docker compose up -d` window kills the session it was created in —
    and the `dev` window that should have followed has nothing left to attach to. Asserted against
    real tmux, because this is a property of tmux, not of our argv."""
    name = session_name(tmux_project("exittest"))
    tmux_project.run(["tmux", "new-session", "-d", "-s", name, "-n", "db", "true"],
                   check=True, capture_output=True)
    # Wait for `true` to have exited rather than guessing at a sleep: under load the reaping can
    # outlast any fixed guess, and then `new-window` would succeed for a reason the test isn't about.
    deadline = time.monotonic() + 15.0
    while tmux_project.run(["tmux", "has-session", "-t", name], capture_output=True).returncode == 0:
        if time.monotonic() >= deadline:
            break
        time.sleep(0.05)
    second = tmux_project.run(["tmux", "new-window", "-d", "-t", name, "-n", "dev", "sleep 30"],
                            capture_output=True, text=True)
    assert second.returncode != 0, "expected the session to be gone once 'true' exited"


@pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux not installed")
def test_a_compose_then_host_plan_leaves_one_live_session_with_one_window(tmux_project):
    """The end-to-end shape of the fix, driven through `start_environment` against real tmux: the
    compose service runs outside tmux, so the session is created by the host service and survives
    with exactly the one window."""
    import asyncio
    from glyph.persistence.db import Database
    from glyph.devenv.runner import start_environment

    project_id = tmux_project("realtmux")
    session = session_name(project_id)

    async def smoke(url):
        return {"passed": False, "output": ""}

    async def go(tmpdir):
        db = await Database.connect(os.path.join(tmpdir, "t.db"))
        # `where: compose` with a start command that exits at once, exactly like `docker compose
        # up -d`, but without needing a docker daemon in this test. Its readiness check can never
        # pass, so the run spends a full second on it — long enough that `/usr/bin/true` has
        # certainly exited before the `dev` service is reached, which is what makes the old
        # behaviour fail here deterministically instead of racing.
        os.makedirs(os.path.join(tmpdir, ".glyph"), exist_ok=True)
        with open(os.path.join(tmpdir, ".glyph", "dev-env.yaml"), "w") as f:
            f.write("services:\n  - name: db\n    where: compose\n    start: /usr/bin/true\n"
                    "    ready: { http: 'http://127.0.0.1:1' }\n"
                    "  - name: dev\n    where: host\n    start: sleep 30\n")
        try:
            await start_environment(db, project_id, [("", tmpdir)], run_command=tmux_project.run_command, smoke=smoke,
                                    poll_interval=0.2, timeout_override=1)
        finally:
            await db.close()

    with tempfile.TemporaryDirectory() as tmpdir:
        asyncio.run(go(tmpdir))
        sessions = tmux_project.run(list_sessions_argv(), capture_output=True, text=True).stdout
        assert session in sessions, f"session died: {sessions!r}"
        windows = tmux_project.run(["tmux", "list-windows", "-t", session, "-F",
                                  "#{window_name}"], capture_output=True, text=True).stdout
        assert windows.split() == ["dev"], windows


@pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux not installed")
def test_a_real_dev_servers_own_banner_survives_the_pane(tmux_project):
    """Spec §5's named untested assumption, closed against a real server and a real capture.

    `python -m http.server` is a real HTTP server printing a real startup banner, and it is present
    wherever this suite runs. Its banner wraps the URL in parentheses — `(http://127.0.0.1:PORT/)` —
    which is the shape that would break a naive `\\S*` path match.

    Captured on 2026-08-26, tmux 3.7c:
        Serving HTTP on 127.0.0.1 port 51680 (http://127.0.0.1:51680/) ...
    """
    import socket
    import sys
    from glyph.devenv.observe import find_url

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    name = session_name(tmux_project("urltest"))
    tmux_project.run(["tmux", "new-session", "-d", "-s", name, "-n", "w",
                    f"{sys.executable} -m http.server {port} --bind 127.0.0.1"],
                   check=True, capture_output=True)
    out = _wait_for_pane(tmux_project, name, "w", "Serving HTTP")
    # Assert the banner is really there first: without this the URL assertion could pass vacuously
    # against an empty pane if the server failed to bind.
    assert "Serving HTTP" in out, f"the server never printed its banner: {out!r}"
    assert find_url(out) == f"http://127.0.0.1:{port}/", out


@pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux not installed")
def test_ansi_colour_inside_a_url_never_reaches_find_url(tmux_project):
    """The load-bearing assumption of the whole feature. Vite colours its banner and renders the
    PORT DIGITS bold, so escape bytes sit *inside* the URL. `capture_argv` passes no `-e`, so tmux
    is expected to strip them — asserted here against real tmux rather than believed."""
    from glyph.devenv.observe import find_url

    name = session_name(tmux_project("ansitest"))
    banner = ("printf '\\n  \\033[32m\\033[1mVITE\\033[22m v5.4.2\\033[39m  ready in 312 ms\\n\\n"
              "  \\033[32m\\033[39m  \\033[1mLocal\\033[22m:   "
              "\\033[36mhttp://localhost:\\033[1m5273\\033[22m/\\033[39m\\n'; sleep 5")
    tmux_project.run(["tmux", "new-session", "-d", "-s", name, "-n", "w", banner],
                   check=True, capture_output=True)
    out = _wait_for_pane(tmux_project, name, "w", "Local")
    assert "Local" in out, f"the pane never produced output, so nothing was verified: {out!r}"
    assert "\x1b" not in out, f"capture-pane returned escape bytes: {out!r}"
    assert find_url(out) == "http://localhost:5273/", out


def _discover_lan_ipv4() -> str:
    """Best-effort non-loopback private IPv4 address for THIS TEST ONLY, or "".

    The global ban on reading the host's own network interfaces binds `observe.py` — production
    code may only report what a server printed about itself. It does not bind a test: here we need
    a real address to bind a real server to, so that the assertion below checks the parser against
    a genuine banner instead of a guess. Nothing production-facing reads this function's result;
    `find_network_url` never learns of it except by reading it back out of the pane the server
    itself wrote.

    Connecting a UDP socket sends no packet — it only asks the kernel which local address would be
    used to route to that destination, which is the standard trick for finding "the" outbound
    address on a multi-homed machine without parsing `ifconfig`/`ip addr` output."""
    import ipaddress
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("8.8.8.8", 80))
            addr = s.getsockname()[0]
        except OSError:
            return ""
    try:
        ip = ipaddress.IPv4Address(addr)
    except ValueError:
        return ""
    if not ip.is_private or ip.is_loopback or ip.is_link_local:
        return ""
    return addr


@pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux not installed")
def test_a_real_dev_servers_network_banner_survives_the_pane(tmux_project):
    """Closes the same gap `find_url` closed above, for `find_network_url`.

    `python -m http.server --bind <address>` prints a banner naming the address it actually bound
    to. Bound to this machine's own LAN address, that banner is a real private-range URL from a
    real server, captured through a real pane — the same class of evidence as the test above, for
    the accessor the brief did not yet know existed.

    Captured on 2026-08-26, tmux 3.7c:
        Serving HTTP on 192.168.1.7 port 58231 (http://192.168.1.7:58231/) ...
    """
    import socket
    import sys
    from glyph.devenv.observe import find_network_url, find_url

    addr = _discover_lan_ipv4()
    if not addr:
        pytest.skip("no non-loopback private IPv4 address found on this machine")

    try:
        with socket.socket() as s:
            s.bind((addr, 0))
            port = s.getsockname()[1]
    except OSError as e:
        pytest.skip(f"could not reserve a port on {addr}: {e}")

    name = session_name(tmux_project("networktest"))
    started = tmux_project.run(["tmux", "new-session", "-d", "-s", name, "-n", "w",
                              f"{sys.executable} -m http.server {port} --bind {addr}"],
                             capture_output=True)
    if started.returncode != 0:
        pytest.skip(f"tmux could not start the server: {started.stderr!r}")
    out = _wait_for_pane(tmux_project, name, "w", "Serving HTTP")
    if "Serving HTTP" not in out:
        # Measuring the parser, not the network: a bind race (the port or the interface itself
        # disappearing between discovery and bind) is a real possibility here, unlike the fixed
        # loopback address the test above uses. A missing banner means the server never came up,
        # not that the parser is wrong -- skip rather than fail.
        pytest.skip(f"the server never printed its banner: {out!r}")
    expected = f"http://{addr}:{port}/"
    assert find_network_url(out) == expected, out
    # The two accessors answer different questions and must not collapse into each other: a LAN
    # address is never a loopback address, so find_url must not also claim it.
    assert find_url(out) != expected, out


@pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux not installed")
def test_a_window_name_with_a_dot_is_reachable_only_by_its_id(tmux_project):
    """Why `list_windows_argv` exists at all. tmux's target grammar is `session:window.pane` and it
    splits on the FIRST dot, so `session:acme.example/dev` asks for window `acme`, pane
    `com/dev`. That is not a hypothetical name: `resolve_project_plan` names every service
    `<part>/<service>` on a multi-part project and the real four-repo Acme project has a part
    called `acme.example`, so the part was unreadable — and reported silent — on every run.

    A property of tmux rather than of our argv, so it is asserted against real tmux, exactly like
    the session-teardown property above.

    Captured 2026-09-02, tmux 3.7c:
        can't find pane: com/dev
    """
    name = session_name(tmux_project("dotted"))
    window = "acme.example/dev"
    tmux_project.run(["tmux", "new-session", "-d", "-s", name, "-n", window,
                    "printf 'ready in 1ms\\n'; sleep 15"], check=True, capture_output=True)
    by_name = tmux_project.run(capture_argv(name, window), capture_output=True, text=True)
    assert by_name.returncode != 0, f"expected tmux to reject the dotted name: {by_name.stdout!r}"
    assert "can't find" in by_name.stderr, by_name.stderr

    listed = tmux_project.run(list_windows_argv(name), capture_output=True, text=True,
                            check=True).stdout
    window_id = parse_windows(listed).get(window)
    assert window_id, f"the window listing did not name it: {listed!r}"
    # Same polling reason as `_wait_for_pane`: `new-session -d` returns before the pane has printed.
    deadline = time.monotonic() + 15.0
    while True:
        out = tmux_project.run(history_argv(name, window_id), capture_output=True, text=True,
                             check=True).stdout
        if "ready in" in out or time.monotonic() >= deadline:
            break
        time.sleep(0.05)
    assert "ready in" in out, out


@pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux not installed")
def test_only_the_scrollback_capture_sees_more_than_one_screenful(tmux_project):
    """What `-S` is worth, measured rather than assumed. A detached pane is 24 lines tall, so a
    service that has printed more than that has already lost the rest to the visible pane — and a
    journey's `logs:` assertion against anything above the fold would simply be absent, reported as
    a false negative rather than as a failed read.

    Captured 2026-09-02, tmux 3.7c, on a pane that printed 300 lines: `capture-pane -p` returned
    23, `capture-pane -p -S -2000` returned 300.
    """
    name = session_name(tmux_project("scrollback"))
    tmux_project.run(["tmux", "new-session", "-d", "-s", name, "-n", "w",
                    "for i in $(seq 1 300); do echo line-$i; done; sleep 15"],
                   check=True, capture_output=True)
    deadline = time.monotonic() + 15.0
    while True:
        deep = tmux_project.run(history_argv(name, "w"), capture_output=True, text=True,
                              check=True).stdout
        if "line-300" in deep or time.monotonic() >= deadline:
            break
        time.sleep(0.05)
    visible = tmux_project.run(capture_argv(name, "w"), capture_output=True, text=True,
                             check=True).stdout
    assert "line-300" in deep, f"the pane never finished printing: {deep[-200:]!r}"
    assert "line-1\n" in deep, "the scrollback capture lost the top of the run"
    assert "line-1\n" not in visible, \
        f"a 24-line pane cannot still be showing line 1 of 300: {visible[:200]!r}"


async def _no_smoke(url):
    return {"passed": False, "output": "no answer"}


def _part(root: str, services: str) -> str:
    os.makedirs(os.path.join(root, ".glyph"), exist_ok=True)
    with open(os.path.join(root, ".glyph", "dev-env.yaml"), "w") as f:
        f.write(services)
    return root


@pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux not installed")
def test_a_dotted_part_becomes_ready_and_surfaces_its_url(tmux_project):
    """The defect, end to end through `start_environment` against real tmux.

    `resolve_project_plan` names every service `<part>/<service>` on a multi-part project, and the
    real Acme project has a part called `acme.example` — so its window is
    `acme.example/dev`, which tmux reads as window `acme`, pane `com/dev`. Both readiness
    (`log`) and the URL observation go through the same capture, so that part could only ever time
    out and never contribute a preview URL. Both halves are asserted here, because a fix that
    resolves the window for only one of the two callers would leave the other exactly as broken.

    Real tmux rather than argv: the shape looks perfectly reasonable, and only tmux's answer to it
    (`can't find pane: com/dev`, 3.7c) shows the bug."""
    import asyncio
    import socket
    import sys
    from glyph.persistence.db import Database
    from glyph.devenv.runner import start_environment

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    project_id = tmux_project("dottedready")

    async def go(a, b):
        db = await Database.connect(os.path.join(b, "t.db"))
        _part(a, "services:\n  - name: dev\n    where: host\n"
                 f"    start: {sys.executable} -m http.server {port} --bind 127.0.0.1\n"
                  "    ready: { log: 'Serving HTTP' }\n")
        try:
            # Two usable parts is what qualifies the names at all (the single-part rule keeps them
            # bare), so the second one is a real part with nothing in it to detect.
            return await start_environment(db, project_id, [("acme.example", a), ("other", b)],
                                           run_command=tmux_project.run_command, smoke=_no_smoke,
                                           poll_interval=0.2, timeout_override=10)
        finally:
            await db.close()

    with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
        res = asyncio.run(go(a, b))
    dev = next(s for s in res["services"] if s["name"] == "acme.example/dev")
    assert dev["state"] == "ready", f"the dotted window was never read: {dev['reason']!r}"
    assert dev["url"] == f"http://127.0.0.1:{port}/", dev


@pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux not installed")
def test_a_dotted_window_is_still_read_one_screenful_at_a_time(tmux_project):
    """Reaching the window must not quietly widen what readiness sees.

    `log` matches against the VISIBLE pane; give it the scrollback instead — the obvious shortcut,
    since `journeys.collect` resolves the same window id and then calls `history_argv` — and a
    needle that scrolled away hours ago, or belongs to a previous run, starts reading as ready.

    The pane state is BUILT AND PROVED before readiness may look at it. The earlier version ran the
    marker and 300 lines as a service's own start command and let `start_environment` poll it: a
    mid-spew pane genuinely shows the marker alone (measured 2026-09-25 on a private server: a 10 ms
    poll of that spew saw `TOP-MARKER` in 18 of 20 runs), so whether the first 0.2 s poll landed in
    that window decided the verdict — readiness matched the visible pane, exactly as specified, and
    the test called it a scrollback read. The other side of the same race passed vacuously: a poll
    of an empty pane has no marker either. (Also stranded on an unmerged branch as b81b61fc.)

    So: spew first, poll until the visible pane has the last line and no longer the marker, assert
    that, assert the scrollback STILL has the marker (or a reader widened to it would pass below for
    the wrong reason), and only then read through `_pane` + `check_ready` — the callable
    `start_environment` builds at runner.py:366. A dotted name throughout: tmux reads
    `acme.example/head` as window `acme`, pane `com/head`."""
    import asyncio
    from glyph.devenv.ready import check_ready
    from glyph.devenv.runner import _pane

    session = session_name(tmux_project("dottedvisible"))
    window = "acme.example/head"
    rows = 24
    # `-x`/`-y`, not whatever `default-size` says: how much a screenful holds is this test's premise.
    tmux_project.run(["tmux", "new-session", "-d", "-s", session, "-x", "80", "-y", str(rows),
                      "-n", window,
                      "echo TOP-MARKER; for i in $(seq 1 300); do echo line-$i; done; sleep 30"],
                     check=True, capture_output=True)
    wid = parse_windows(tmux_project.run(list_windows_argv(session), capture_output=True,
                                         text=True, check=True).stdout)[window]
    deadline = time.monotonic() + 15.0
    while True:
        visible = tmux_project.run(capture_argv(session, wid), capture_output=True, text=True,
                                   check=True).stdout
        if "line-300" in visible and "TOP-MARKER" not in visible:
            break
        assert time.monotonic() < deadline, \
            f"the marker never scrolled off a {rows}-row pane, so nothing below means anything: " \
            f"{visible!r}"
        time.sleep(0.05)
    history = tmux_project.run(history_argv(session, wid), capture_output=True, text=True,
                               check=True).stdout
    assert "TOP-MARKER" in history, \
        "the scrollback lost the marker too — a reader that widened to it would pass below for the " \
        "wrong reason, so this test would prove nothing"

    async def go():
        def svc(needle):
            return Service(name=window, where="host", start="", ready={"log": needle})
        rc = tmux_project.run_command
        kw = dict(cwd=".", pane_text=lambda: _pane(rc, session, window), run_command=rc,
                  smoke=_no_smoke)
        return await check_ready(svc("line-300"), **kw), await check_ready(svc("TOP-MARKER"), **kw)

    seeing, blind = asyncio.run(go())
    assert seeing["ready"], \
        f"the dotted window was never read at all, so the next assertion cannot mean anything: {seeing}"
    assert not blind["ready"], \
        "readiness saw a line that had scrolled off the pane, so it is matching the scrollback"


@pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux not installed")
def test_starting_an_environment_never_reads_readiness_out_of_the_scrollback(tmux_project):
    """The wiring one level above `_pane`, which the pane test cannot reach: `start_environment`
    CHOOSES what `pane_text` is (runner.py:366), and swapping it for a history read would widen
    readiness with `_pane` untouched. Argv, deliberately: the two shapes differ in the argv itself
    (`history_argv` is `capture_argv` plus `-S -<lines>`), and an outcome test of it is the race the
    test above describes. The argv recorded is the product's, before this test's private socket is
    added to it (that `-S` names the server, not the scrollback)."""
    import asyncio
    import sys
    from glyph.persistence.db import Database
    from glyph.devenv.runner import start_environment

    issued: list[list[str]] = []

    async def recording(argv, cwd):
        issued.append(list(argv))
        return await tmux_project.run_command(argv, cwd)

    project_id = tmux_project("noscrollback")

    async def go(a, b):
        db = await Database.connect(os.path.join(b, "t.db"))
        _part(a, "services:\n  - name: dev\n    where: host\n"
                 f"    start: {sys.executable} -c 'print(\"UP\", flush=True); import time; time.sleep(30)'\n"
                  "    ready: { log: 'UP' }\n")
        try:
            return await start_environment(db, project_id, [("acme.example", a), ("other", b)],
                                           run_command=recording, smoke=_no_smoke,
                                           poll_interval=0.2, timeout_override=10)
        finally:
            await db.close()

    with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
        res = asyncio.run(go(a, b))
    dev = next(s for s in res["services"] if s["name"] == "acme.example/dev")
    assert dev["state"] == "ready", dev          # without it the check below guards nothing
    captures = [argv for argv in issued if argv[:2] == ["tmux", "capture-pane"]]
    assert captures, f"no pane was ever captured, so nothing below is being guarded: {issued}"
    widened = [argv for argv in captures if "-S" in argv]
    assert not widened, f"a readiness capture reached into the scrollback: {widened}"


@pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux not installed")
def test_a_dotted_window_in_a_session_that_does_not_exist_reads_as_empty(tmux_project):
    """Nothing about resolving the window may turn a benign "no session yet" into a raise.

    `_pane` is called from inside the readiness poll (`runner.py:110`), where an exception ends the
    whole start rather than one poll; today a capture against a missing session simply returns "",
    because tmux writes its complaint to stderr and the `run_command` contract keeps only stdout.
    The extra `list-windows` a dotted name now needs fails the same way, so the name is used
    unresolved and the capture answers the same "" it always did. Called at the seam the runner
    calls it at, which is the only place this asymmetry is observable."""
    import asyncio
    from glyph.devenv.runner import _pane

    # Never created: the fixture still records it, so a future change that starts creating one
    # cannot leave it behind.
    session = session_name(tmux_project("nosession"))
    assert asyncio.run(_pane(tmux_project.run_command, session, "acme.example/dev")) == ""


@pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux not installed")
def test_the_output_panel_of_a_dotted_service_reads_that_services_pane(tmux_project, monkeypatch):
    """The THIRD reader that addressed a tmux window by its name.

    `_pane` (readiness and the URL observation) and `journeys.collect._read_one` both resolve a
    dotted window to its id first; the Dev-env tab's Output route did not — and its `name` comes
    from `resolve_project_plan`, the very function that mints `<part>/<service>`. On the real
    Acme project the service is `acme.example/dev`, so tmux splits the target on the
    FIRST dot, asks for window `acme` pane `com/dev`, and writes `can't find pane: com/dev`
    to stderr — which the `_run_command` contract discards. The panel showed an empty box, which
    reads as a service with nothing to say rather than a service nobody could read.

    Against real tmux, because the previous round measured that a pure-argv test does NOT catch
    this class of bug: the argv looks perfectly reasonable and only tmux's answer to it shows the
    defect. Same precedent as `test_a_dotted_part_becomes_ready_and_surfaces_its_url`, one reader
    over.

    Captured 2026-09-03, tmux 3.7c: `{"output": ""}` for a pane that had printed `listening on 4711`.
    """
    import asyncio
    from glyph import server
    from glyph.persistence.db import Database

    project_id = tmux_project("dottedpanel")
    session = session_name(project_id)
    window = "acme.example/dev"
    # The route reads through the production `_run_command`, unchanged but for the server it asks:
    # this test's own, never the person's.
    real_run = server._run_command

    async def on_private(argv, cwd, timeout: float = 120):
        return await real_run(tmux_project.argv(argv), cwd, timeout)
    monkeypatch.setattr(server, "_run_command", on_private)

    async def go(a: str, b: str) -> dict:
        db = await Database.connect(os.path.join(b, "t.db"))
        server.app.state.db = db
        await db.create_project(project_id, "P")
        # Two usable parts is what qualifies the service names at all (the single-part rule keeps
        # them bare), and the dot lives in the PART name exactly as it does on the real project.
        await db.create_part(project_id, "acme.example", a)
        await db.create_part(project_id, "other", b)
        try:
            return await server.devenv_output(project_id, window)
        finally:
            await db.close()

    with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
        _part(a, "services:\n  - name: dev\n    where: host\n    start: sleep 30\n")
        tmux_project.run(["tmux", "new-session", "-d", "-s", session, "-n", window,
                        "printf 'listening on 4711\\n'; sleep 30"], check=True, capture_output=True)
        try:
            # Polled by window ID, not by name — the name is the thing under test, and
            # `_wait_for_pane`'s `check=True` capture cannot address it at all. Same race as there:
            # `new-session -d` returns before the pane's shell has printed, so an assertion against
            # an unpolled pane would fail for a reason this test is not about.
            listed = tmux_project.run(list_windows_argv(session), capture_output=True, text=True,
                                    check=True).stdout
            wid = parse_windows(listed).get(window)
            assert wid, f"the window listing did not name it: {listed!r}"
            deadline = time.monotonic() + 15.0
            while True:
                pane = tmux_project.run(capture_argv(session, wid), capture_output=True, text=True,
                                      check=True).stdout
                if "listening on 4711" in pane or time.monotonic() >= deadline:
                    break
                time.sleep(0.05)
            assert "listening on 4711" in pane, f"the pane never printed: {pane!r}"
            res = asyncio.run(go(a, b))
        finally:
            tmux_project.run(kill_argv(session), capture_output=True)
            assert tmux_project.run(["tmux", "has-session", "-t", session],
                                  capture_output=True).returncode != 0, "the session outlived the test"

    assert not res.get("error"), res
    assert "listening on 4711" in res["output"], res
