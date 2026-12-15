import os

import pytest
import pytest_asyncio

from glyph import config
from glyph.persistence.db import Database


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "slow: boots a real process (a scratch Glyph); seconds, not milliseconds")
    config.addinivalue_line(
        "markers", "real_coordinator: run the plan coordinator's real agent turn, not the quiet default")


@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    try:
        yield d
    finally:
        await d.close()


@pytest.fixture(autouse=True)
def _coordinator_stays_quiet(request, monkeypatch):
    """A plan walk's coordinator runs an agent turn on the run's own model at every boundary. Engine
    tests script that model for their LEAVES — turns popped in order, or one canned answer — and a
    coordinator turn would take them. So by default its turn does nothing: a coordinator that left
    the plan as it is. Tests about the coordinator either script the turn themselves
    (`monkeypatch.setattr(coordinator, "agent_turn", …)`) or ask for the real one with
    `@pytest.mark.real_coordinator`."""
    if request.node.get_closest_marker("real_coordinator"):
        return
    from glyph.agent import coordinator as _co

    def _quiet(**_kw):
        async def _turn(task, registry, emit, history):
            return None
        return _turn

    monkeypatch.setattr(_co, "agent_turn", _quiet)


@pytest.fixture(autouse=True)
def _no_searxng_autostart(monkeypatch):
    """Keep tests from spawning the real SearXNG Docker container via the app lifespan.
    The ensure_searxng() unit tests re-enable it explicitly (last monkeypatch wins)."""
    monkeypatch.setattr(config, "SEARXNG_AUTOSTART", False)


@pytest.fixture(autouse=True)
def _no_search_browser_autostart(monkeypatch):
    """Same net for the search-browser container: a lifespan in a test must never reach Docker — its
    first start BUILDS an image. ensure_search_browser()'s own tests re-enable it explicitly."""
    monkeypatch.setattr(config, "SEARCH_BROWSER_AUTOSTART", False)


@pytest.fixture(autouse=True)
def _no_agent_browser_autostart(monkeypatch):
    """Same net for the agent-browser container: neither a lifespan nor a browser's fallback in a
    test may reach Docker — its first start BUILDS an image. ensure_agent_browser()'s own tests
    re-enable it explicitly, with a fake runner."""
    monkeypatch.setattr(config, "AGENT_BROWSER_AUTOSTART", False)


@pytest.fixture(autouse=True)
def _isolate_glyph_home(monkeypatch, tmp_path):
    """Never touch the real ~/.glyph database or home from tests. TestClient(app) opens
    config.DB_PATH in its lifespan and project files live under config.GLYPH_HOME — a test that only
    patched GLYPH_HOME (not DB_PATH) wrote real projects into the user's database. Point all three at
    a per-test temp dir so no test can pollute real data. Tests that set their own temp paths still win."""
    home = tmp_path / "glyph-home"
    home.mkdir()
    monkeypatch.setattr(config, "GLYPH_HOME", str(home))
    monkeypatch.setattr(config, "GLOBAL_DIR", str(home))
    monkeypatch.setattr(config, "DB_PATH", str(home / "glyph.db"))
    # Fixed at import from the real home: a No-project chat made in a test would get its folder there.
    monkeypatch.setattr(config, "CHATS_DIR", str(home / "chats"))
    # The boot's git check (toolchain.py) may put a working git first in THIS process's PATH when
    # the machine's first one is dead. Restored after every test, so no test inherits another's.
    monkeypatch.setenv("PATH", os.environ.get("PATH", ""))


@pytest.fixture(autouse=True)
def _forget_effort_support():
    """`reasoning_effort` capability is remembered per base_url for the whole PROCESS (so the lesson
    outlives the one-client-per-run lifecycle). That is right in production and poison in tests: one
    test teaching localhost "this server 400s on the field" would silently disable it for every later
    test. Reset around each test."""
    from glyph.agent import effort_calibration
    from glyph.agent.llm import _reset_effort_support, _reset_speed_samples
    _reset_effort_support()
    _reset_speed_samples()   # the per-server writing speed is process-wide too
    # A test that sets a level must not start a background measurement of a model it never had;
    # the calibration's own tests switch it back on.
    effort_calibration._reset()
    saved_auto, effort_calibration.AUTO = effort_calibration.AUTO, False
    yield
    effort_calibration.AUTO = saved_auto
    effort_calibration._reset()
    _reset_effort_support()
    _reset_speed_samples()


@pytest.fixture(autouse=True)
def _close_leaked_databases(monkeypatch):
    """Close any Database a test opened and forgot.

    aiosqlite runs each connection on a NON-DAEMON worker thread that blocks on an empty queue and
    only ever stops when `close()` posts its sentinel. So one forgotten connection means the pytest
    PROCESS hangs in `threading._shutdown` — *after* printing "N passed". It looks like a hung test
    run with no failing test, and `pytest -k improve` sat there for 45 minutes exactly this way.

    Nine test modules connect without closing, and asking every future one to remember is the same bet
    that already lost. This is the net instead: track what `Database.connect` hands out during a test
    and close whatever is still open afterwards. Closing needs a loop and the test's own is gone by
    teardown, so it runs on a fresh one — the worker thread only ever calls `future.get_loop()`, so a
    future created on the new loop is resolved on the new loop."""
    import asyncio
    from glyph.persistence.db import Database

    opened: list = []
    real = Database.connect.__func__

    async def tracking_connect(cls, path):
        db = await real(cls, path)
        opened.append(db)
        return db

    monkeypatch.setattr(Database, "connect", classmethod(tracking_connect))
    yield
    for db in opened:
        if not getattr(getattr(db, "conn", None), "_running", False):
            continue                       # already closed by the test — nothing to do
        try:
            asyncio.run(db.close())
        except Exception:
            pass                           # a stuck connection must never fail an otherwise-green test



@pytest.fixture(autouse=True)
def _agent_browser_stays_local(request, monkeypatch):
    """The agent's browser runs locally and headless in tests — never in the container — unless the
    test is marked `container_browser` (the one live check, which needs Docker and the image).
    `mode()` reads the variable at call time, so this reaches every BrowserTool the test makes."""
    if request.node.get_closest_marker("container_browser") is None:
        monkeypatch.setenv("GLYPH_AGENT_BROWSER", "local")


@pytest.fixture(autouse=True)
def _browsers_stay_invisible(monkeypatch):
    """A test's browser never opens a window. The product no longer launches headful on the host
    (its headful browser lives in the agent-browser container), but a window on macOS steals focus
    and bounces the Dock, and a suite that launches Chromium dozens of times once made the machine
    unusable — so every real launch in a test is forced headless here as well, belt and braces.
    Patched at Playwright's launch, so the unit tests of `_open_browser`, which use fakes, still see
    exactly what the product asks for."""
    try:
        from playwright.async_api import BrowserType
    except Exception:
        return
    real = BrowserType.launch

    async def launch(self, *args, **kwargs):
        kwargs["headless"] = True
        kwargs["args"] = [a for a in (kwargs.get("args") or []) if not a.startswith("--window-")]
        return await real(self, *args, **kwargs)
    monkeypatch.setattr(BrowserType, "launch", launch)


@pytest.fixture(scope="session")
def _gui_shims(tmp_path_factory):
    """Stub GUI programs for the desktop net (below): made once, OUTSIDE every test's tmp_path —
    a test that makes its tmp_path a git repository must not find them in it."""
    import os
    shims = tmp_path_factory.mktemp("gui-shims")
    for name in ("osascript", "osacompile", "open", "automator", "shortcuts", "cliclick"):
        stub = shims / name
        stub.write_text(f"#!/bin/sh\necho 'test net: {name} is blocked in the test suite' >&2\nexit 97\n")
        stub.chmod(0o755)
    return str(shims)


@pytest.fixture(autouse=True)
def _computer_never_touches_the_desktop(monkeypatch, tmp_path, _gui_shims):
    """Nothing in a test run may act on the person's desktop (computer use, decision in the plan
    docs/superpowers/plans/2026-09-25-computer-use.md). The person works on this Mac while the suite
    runs: a real Cua Driver started here would see their screen and could click in their apps.

    - `driver.ALLOW_REAL_DRIVER = False`: every function that would spawn the binary, `open` the
      app or write under /Applications calls `driver.fence()` first, which now raises.
    - `driver.APPLICATIONS` is an empty temp folder, so `installed()` is False and the `computer`
      tool is never registered, whatever this Mac has installed.
    - `evidence.APP_DIRS = ()`: the installed-app names are never read from the real folders.
    - Belt and braces, at `subprocess.Popen` (which asyncio's and anyio's subprocesses go through):
      a `cua-driver` binary, anything inside a CuaDriver.app bundle, `open` and `osascript` are
      refused before they spawn — `open` can launch any app and `osascript` can drive one.

    The one live test (test_live_driver.py) lifts this for its own module only, and only with
    GLYPH_LIVE_COMPUTER=1 set by the person."""
    import os
    import subprocess

    from glyph.plugins.computer import driver, evidence
    monkeypatch.setattr(driver, "ALLOW_REAL_DRIVER", False)
    monkeypatch.setattr(driver, "APPLICATIONS", tmp_path / "Applications")
    monkeypatch.setattr(evidence, "APP_DIRS", ())
    evidence._forget_app_names()

    real = subprocess.Popen.__init__

    def guarded(self, args, *a, **k):
        argv = args.split() if isinstance(args, str) else \
            [os.fsdecode(x) for x in args] if isinstance(args, (list, tuple)) else []
        # `open` and `osascript` are refused always; the driver binary while the fence is up (the
        # live test lifts it for its own module, with GLYPH_LIVE_COMPUTER=1 set by the person).
        if argv and driver.touches_the_desktop(argv) and (
                not driver.ALLOW_REAL_DRIVER or os.path.basename(argv[0]).casefold() in ("open", "osascript")):
            raise RuntimeError(f"a test tried to reach the desktop (computer use): {argv!r}")
        return real(self, args, *a, **k)
    monkeypatch.setattr(subprocess.Popen, "__init__", guarded)

    # The Popen guard sees only the program PYTHON starts. A shell a test runs starts its own
    # children — on 2026-09-26 a test ran `bash x.sh` before the gate read script files, and the
    # osascript inside it reached the person's Calculator. So every GUI-driving program a child
    # might call by name is shadowed, at the front of PATH, by a stub that refuses and does nothing.
    monkeypatch.setenv("PATH", f"{_gui_shims}{os.pathsep}{os.environ.get('PATH', '')}")


@pytest.fixture(autouse=True)
def _tmux_names_its_socket(monkeypatch):
    """No test reaches a tmux server it did not name. tmux without `-S` talks to the person's
    default server (`/tmp/tmux-$UID/default`, or wherever $TMUX points) — where Glyph's own dev
    environments live — and TMUX_TMPDIR alone falls back to it silently once its directory is gone
    (memory tmux-tmpdir-falls-back-to-default). So a tmux process started from a test must say
    `tmux -S <socket> ...` or it is refused before it spawns.

    Checked at `subprocess.Popen`, which `subprocess.run` and asyncio's subprocesses both go
    through, so the product's own `run_command` is covered as well as a test's direct call. A
    process a test starts (a scratch Glyph) makes its own calls in its own process: not covered."""
    import os
    import subprocess
    real = subprocess.Popen.__init__

    def guarded(self, args, *a, **k):
        argv = args.split() if isinstance(args, str) else \
            [os.fsdecode(x) for x in args] if isinstance(args, (list, tuple)) else []
        if argv and os.path.basename(argv[0]) == "tmux" and (len(argv) < 3 or argv[1] != "-S"
                                                             or not argv[2]):
            raise RuntimeError(f"a test ran tmux without naming its socket (-S): {argv!r}")
        return real(self, args, *a, **k)
    monkeypatch.setattr(subprocess.Popen, "__init__", guarded)


@pytest.fixture(autouse=True)
def _no_inherited_app_state():
    """No test starts with the `app.state` a previous test left behind.

    `app.state.db` and `app.state.engine` are process-wide: the app lifespan fills them in
    production, and a test that calls an endpoint function directly has to supply them itself.
    Hundreds do — by assigning the module-level `server.app.state.*` and never clearing it. So a
    test that FORGETS to set one still passed, borrowing whatever ran before it in the same worker,
    and its verdict depended on the order xdist happened to pick. `test_improve_proposal_root.py`'s
    merge test did exactly that: green under `-n auto`, `'State' object has no attribute 'engine'`
    when run alone, and one genuine failure in a slowed-down full run.

    Clearing the two keys before every test makes that borrowing impossible: a test that needs an
    engine or a database now says so, and says it before the call that uses it. Nothing else in
    `app.state` is touched — only these two are set from tests.

    Imported lazily via `sys.modules`: most test modules never import `glyph.server`, and importing
    it here to clear it would make every one of them pay for the import."""
    import sys
    srv = sys.modules.get("glyph.server")
    if srv is None:
        return                               # this test never brought the server in — nothing to clear
    for key in ("db", "engine"):
        srv.app.state._state.pop(key, None)
    # The same leak one level up: the lifespan sets the module-global `mcp_manager` and its shutdown
    # leaves it set, holding every server that TestClient's run connected — each with the folder
    # (`cwd`) of that test's tmp_path. `editor._server_folder` asks the live manager first, so a
    # restarter test that ran after a lifespan test on the same worker was handed the previous
    # test's folder and answered "no editor service is bound" (test_mcp_api, only under -n auto).
    srv.mcp_manager = None

#: How long interpreter shutdown may take before it is treated as a hang rather than as slow. Exit
#: is sub-second; anything near this is wedged, not busy.
_SHUTDOWN_GRACE = 120.0


def pytest_sessionfinish(session, exitstatus):
    """Arm a watchdog over interpreter SHUTDOWN — the hang no test timeout can reach.

    `timeout` in the root pytest.ini ends a test that hangs. It cannot end this one: every test has
    finished, the plugin has stood down, the summary is printed — and the process then hangs in
    `threading._shutdown`, joining a non-daemon thread that will never end. An aiosqlite connection
    nobody closed is the shape this repository has already hit; `_close_leaked_databases` above is
    the net for that one, and it exists because `pytest -k improve` sat there for 45 minutes.

    The tell is that it prints "N passed" and then never exits, so it does not read as a hang at
    all. Under `-n auto` it is worse: the controller and the other fifteen workers wait forever on a
    session that is, as far as pytest is concerned, already over.

    `faulthandler` rather than a thread of our own, because the dump is the whole point — it prints
    EVERY thread's stack, the C frames of whatever is blocking included, which is what turns a
    silent park into a diagnosis. It costs nothing when shutdown is normal: the timer is cancelled
    as the interpreter finalises, and an armed one never keeps a process alive.
    """
    import faulthandler
    import sys

    faulthandler.dump_traceback_later(_SHUTDOWN_GRACE, exit=True, file=sys.stderr)


@pytest.fixture
def private_tmux():
    """A tmux server of the test's own (tests/backend/private_tmux.py), killed however it ended."""
    from tests.backend.private_tmux import PrivateTmux
    t = PrivateTmux()
    try:
        yield t
    finally:
        t.close()
