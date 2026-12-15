"""One call to see the running app.

Measured across 67 real verification runs in the user's database: the verifier opened a browser
ZERO times, and took 48 screenshots — every one of them in Godot, through Fennara's
`screenshot_scene`, which is a single tool call. For a web app the playbook asks it to start the dev
server in the background, find the changed page, `read` it, then screenshot an element — six steps,
with nobody telling it what address the app is on. It has never done it once.

So the reason a green gate could sit on top of an app that did not render is not that anything
forbids looking. It is that looking costs six steps in one ecosystem and one in the other. This is
the one step: `preview` starts the environment if it is not up, reads the address the server printed
FOR ITSELF (never derived — see the observe-never-derive rule), opens it, and hands back the picture
and the console.

Both halves already existed and nothing joined them: `glyph/devenv/` starts an environment, waits
for ready and captures the URL a service printed, but is imported only from server.py — that is, it
runs only when a person presses Start. `BrowserTool` can be driven directly without an agent
(`_capture_design`, `journeys/run.py`). A run could reach neither.
"""
import asyncio

import pytest

from glyph.tools.preview import PreviewArgs, PreviewTool, look_at_app


@pytest.fixture(autouse=True)
def _short_address_wait(monkeypatch):
    """A start with no address now waits up to 20s for a late banner (test_the_three_open_ends
    pins that). Here it would only slow down tests that are about something else."""
    import glyph.tools.preview as preview_mod
    monkeypatch.setattr(preview_mod, "ADDRESS_WAIT", 0.05)
    monkeypatch.setattr(preview_mod, "ADDRESS_POLL", 0.01)


class FakeBrowser:
    """Records what it was asked to do, in order."""

    def __init__(self, *, shot="PNGBYTES", console=None, fail_on=None):
        self.calls = []
        self.shot = shot
        self.console = console if console is not None else {"errors": [], "messages": []}
        self.fail_on = fail_on or {}
        self.closed = False

    async def run(self, args):
        self.calls.append((args.action, getattr(args, "url", None)))
        if args.action in self.fail_on:
            return {"ok": False, "error": self.fail_on[args.action]}
        if args.action == "navigate":
            return {"ok": True, "url": args.url}
        if args.action == "screenshot":
            return {"ok": True, "screenshot_b64": self.shot}
        if args.action == "console":
            return {"ok": True, **self.console}
        return {"ok": True}

    async def close(self):
        self.closed = True


def _env(url="http://localhost:5173", running=True):
    return {"ok": True, "running": running, "services": [{"name": "web", "state": "running"}],
            "preview": {"url": url, "lan_url": ""}}


async def _no_start(*a, **k):
    raise AssertionError("the environment was already up — it must not be started again")


async def look(**kw):
    """look_at_app with the boring arguments filled in."""
    browser = kw.pop("browser", None) or FakeBrowser()
    kw.setdefault("status", lambda: _env())
    kw.setdefault("start", _no_start)
    kw.setdefault("parts", [("web", "/proj")])
    out = await look_at_app(browser=browser, **kw)
    return out, browser


# ── it opens what is already there ─────────────────────────────────────────────────────────────

async def test_it_shows_the_running_app_in_one_call():
    out, browser = await look()
    assert out["ok"] is True
    assert out["url"] == "http://localhost:5173/"
    assert out["screenshot_b64"] == "PNGBYTES"          # the loop turns this into a picture
    assert out["started"] is False                      # it was already up
    assert ("navigate", "http://localhost:5173/") in browser.calls
    assert browser.closed is True                       # never leaks a browser


async def test_it_starts_the_environment_when_nothing_is_running():
    started = []

    async def start():
        started.append(True)
        return _env("http://localhost:4321")

    out, browser = await look(status=lambda: _env(url="", running=False), start=start)
    assert started == [True]
    assert out["started"] is True
    assert out["url"] == "http://localhost:4321/"


async def test_it_starts_the_environment_only_once():
    calls = []

    async def start():
        calls.append(True)
        return _env("http://localhost:4321")

    await look(status=lambda: _env(url="", running=False), start=start)
    assert len(calls) == 1


@pytest.mark.parametrize("base, path, expected", [
    ("http://localhost:5173", "", "http://localhost:5173/"),
    ("http://localhost:5173", "/", "http://localhost:5173/"),
    ("http://localhost:5173/", "", "http://localhost:5173/"),
    ("http://localhost:5173", "/?war=crimea", "http://localhost:5173/?war=crimea"),
    ("http://localhost:5173/", "/?war=crimea", "http://localhost:5173/?war=crimea"),
    ("http://localhost:5173", "?war=crimea", "http://localhost:5173/?war=crimea"),
    ("http://localhost:5173", "battle", "http://localhost:5173/battle"),
    ("http://localhost:5173/app", "/x", "http://localhost:5173/app/x"),
])
async def test_the_route_is_joined_to_the_address_the_server_printed(base, path, expected):
    out, browser = await look(status=lambda: _env(base), path=path)
    assert out["url"] == expected
    assert ("navigate", expected) in browser.calls


# ── it never invents an address ────────────────────────────────────────────────────────────────

async def test_an_app_that_printed_no_address_is_said_so_not_guessed():
    """Deriving a URL is how a run ends up looking at nothing and calling it evidence. The rule in
    this repo is that the address is OBSERVED off the server's own output or it does not exist.
    (The environment reports itself running after the start — an app that STOPPED is a different
    answer, pinned in test_the_three_open_ends.)"""
    async def start():
        return _env(url="")

    answers = [_env(url="", running=False)]

    def status():
        return answers.pop(0) if answers else _env(url="", running=True)

    out, browser = await look(status=status, start=start)
    assert out["ok"] is False
    assert "address" in out["error"].lower()
    assert "localhost" not in out["error"]              # no guess offered as a consolation
    assert browser.calls == []                          # nothing was opened


async def test_a_project_with_nothing_to_run_says_what_is_missing():
    out, browser = await look(parts=[])
    assert out["ok"] is False
    assert "no project" in out["error"].lower() or "nothing to run" in out["error"].lower()
    assert browser.calls == []


async def test_an_environment_that_will_not_start_is_reported_honestly():
    async def start():
        return {"ok": False, "error": "vite exited with code 1", "services": [], "preview": {}}

    out, browser = await look(status=lambda: _env(url="", running=False), start=start)
    assert out["ok"] is False
    assert "vite exited" in out["error"]
    assert browser.calls == []


async def test_a_page_that_will_not_load_is_reported_rather_than_photographed():
    browser = FakeBrowser(fail_on={"navigate": "ERR_CONNECTION_REFUSED"})
    out, _ = await look(browser=browser)
    assert out["ok"] is False
    assert "ERR_CONNECTION_REFUSED" in out["error"]
    assert "screenshot_b64" not in out                  # a blank frame is not evidence
    assert browser.closed is True


# ── what it hands back ─────────────────────────────────────────────────────────────────────────

async def test_it_brings_back_the_console_errors_with_the_picture():
    """The Milestone 5 run read a clean console as proof the terrain layer was fine. Console and
    picture belong in the same answer, so neither can be quoted without the other."""
    browser = FakeBrowser(console={"errors": ["TypeError: rig is undefined"], "messages": []})
    out, _ = await look(browser=browser)
    assert out["console_errors"] == ["TypeError: rig is undefined"]
    assert out["screenshot_b64"] == "PNGBYTES"


async def test_the_size_it_is_asked_for_is_the_size_it_shows():
    out, browser = await look(size=(390, 844))
    assert ("resize", None) in browser.calls
    assert out["size"] == [390, 844]


async def test_a_wait_it_was_asked_for_actually_happens():
    """The browser's wait takes `ms`. Asking for `seconds=` was accepted and silently dropped —
    pydantic ignores an unknown field — so the wait an app needed to finish booting never happened
    and nothing said so."""
    recorded = []

    class Recording(FakeBrowser):
        async def run(self, args):
            recorded.append((args.action, getattr(args, "ms", None)))
            return await super().run(args)

    await look(browser=Recording(), wait=3)
    assert ("wait", 3000) in recorded


async def test_a_silly_wait_is_capped_rather_than_obeyed():
    recorded = []

    class Recording(FakeBrowser):
        async def run(self, args):
            recorded.append((args.action, getattr(args, "ms", None)))
            return await super().run(args)

    await look(browser=Recording(), wait=600)
    assert ("wait", 10000) in recorded


# ── the tool around it ─────────────────────────────────────────────────────────────────────────

def test_the_tool_says_plainly_what_it_is_for():
    """It has to read, in the tool list, as cheaper than the six steps it replaces — that asymmetry
    is the whole reason the verifier screenshots in Godot and never in a browser."""
    tool = PreviewTool(project=lambda: ([], ""), status=None, start=None)
    assert tool.name == "preview"
    low = tool.description.lower()
    assert "screenshot" in low or "see" in low
    assert "starts" in low or "start" in low            # it says it will start the app
    assert "console" in low


async def test_the_tool_needs_no_arguments_at_all():
    """A tool you must configure is a tool that does not get called."""
    args = PreviewArgs()
    assert args.path == ""


# ── it has to actually REACH the runs that need it ─────────────────────────────────────────────
#
# The most common shipped defect in this repo is work that is complete in the backend with no
# control that reaches it. An eye nobody is handed is the same failure as no eye.

def test_a_run_is_actually_handed_the_eye():
    from glyph.server import build_registry
    assert "preview" in build_registry(project_id=None).names()


def test_the_verifier_and_the_sub_agents_keep_it():
    """The verifier is the judge this was built for: it is the one that has to say whether the
    thing works, and it has never once opened a browser."""
    from glyph.agent.engine import PLAN_LEAF_DISABLED, SUB_AGENT_DISABLED
    assert "preview" not in SUB_AGENT_DISABLED
    assert "preview" not in PLAN_LEAF_DISABLED


def test_the_verifier_is_told_that_looking_is_one_call():
    """It was told to start a dev server in the background, find the page, read it and crop a
    screenshot — six steps — and it did that zero times in 67 runs while taking 48 screenshots in
    Godot, where it is one call. The instruction is what has to change, not the judgement."""
    from glyph.agent.verification import VERIFICATION_PLAYBOOK
    assert "`preview`" in VERIFICATION_PLAYBOOK
    assert "npm run dev" not in VERIFICATION_PLAYBOOK        # no six-step recipe left to follow
    low = VERIFICATION_PLAYBOOK.lower()
    assert "stub" in low                                     # and it is told why a green test is not a look


def test_the_eye_says_when_to_look_in_its_own_description():
    """The persona's tool list is gone (tools are on demand); the rule "look before you say visible
    work works" travels with `preview` itself, so it arrives whenever the tool does."""
    from glyph.tools.preview import PreviewTool
    assert "before you say it works" in PreviewTool.description
    assert "green test" in PreviewTool.description


def test_a_planning_run_may_not_start_the_app():
    """PLAN MODE means the run may not act, and starting a dev environment is an action. Planning
    does not need the app running. PLAN_MODE_BLOCKED is module-level (glyph.agent.engine) — the ONE
    place `_run` and `Engine.facts_and_registry` (a session's plugin listing, outside a run) both
    read it from."""
    from glyph.agent.engine import PLAN_MODE_BLOCKED
    assert "preview" in PLAN_MODE_BLOCKED


# ── the wiring the registry actually hands it ──────────────────────────────────────────────────
#
# Both of this file's first bugs lived here and every test above passed through them: the tool was
# only ever built with a SYNC lambda and `run()` was never called, and the fake status carried a
# `preview` key that the real `environment_status` does not return. Green tests over an invented
# shape are how a tool ships dead.

async def test_the_tool_runs_with_the_wiring_the_registry_gives_it():
    """`_preview_project` is an async def. Unpacking its coroutine before awaiting raised TypeError
    on every real call, and the model saw only 'tool failed: TypeError'."""
    import glyph.server as server

    async def status(project_id, parts):
        return {"ok": True, "running": True, "services": [],
                "preview": {"url": "http://localhost:5173"}}

    async def start(project_id, parts):
        raise AssertionError("already running")

    browser = FakeBrowser()
    tool = PreviewTool(project=server._preview_project(None), status=status, start=start,
                       browser=lambda: browser)
    out = await tool.run(PreviewArgs())
    # No project directory in this wiring, so it refuses — the point is that it REFUSES rather
    # than raising, which is what every production call did.
    assert isinstance(out, dict) and out["ok"] is False
    assert "nothing to run" in out["error"].lower()


async def test_an_app_that_is_already_running_is_opened_not_refused():
    """`environment_status` returns {ok, running, services} and no address — the URL is observed at
    START time and adopted into projects.preview_url. Reading only the status meant a perfectly
    running app was reported as having printed no address, for ever."""
    from glyph.devenv.runner import environment_status
    import inspect
    # The shape this file's fakes must not drift from.
    assert "preview" not in inspect.getsource(environment_status).split("return {")[-1]

    async def status(project_id, parts):
        # what _preview_status now builds: the real status, plus the adopted address
        return {"ok": True, "running": True, "services": [{"name": "web", "state": "running"}],
                "preview": {"url": "http://localhost:5173"}}

    async def start(project_id, parts):
        raise AssertionError("it is already running — starting it again is the bug")

    browser = FakeBrowser()
    tool = PreviewTool(project=lambda: ([("web", "/proj")], "p1"), status=status, start=start,
                       browser=lambda: browser)
    out = await tool.run(PreviewArgs(path="/?war=crimea"))
    assert out["ok"] is True
    assert out["url"] == "http://localhost:5173/?war=crimea"
    assert out["started"] is False


async def test_the_status_path_carries_the_address_the_server_printed():
    """_preview_status is where the two are joined: it must answer with the project's adopted
    preview_url, because the status call it wraps says nothing about addresses."""
    import inspect
    import glyph.server as server
    src = inspect.getsource(server._preview_status)
    assert "preview_url" in src and '"preview"' in src


async def test_a_start_that_only_half_worked_still_shows_what_came_up():
    """One service of four failing must not throw away a picture of the app: the address was
    observed, so there is something to look at, and the caveat travels with it."""
    async def start():
        return {"ok": False, "error": "db did not come up",
                "services": [], "preview": {"url": "http://localhost:5173"}}

    out, browser = await look(status=lambda: _env(url="", running=False), start=start)
    assert out["ok"] is True and out["partial"] == "db did not come up"
    assert out["screenshot_b64"] == "PNGBYTES"


async def test_a_browser_that_raises_is_a_reason_not_a_crash():
    class Exploding(FakeBrowser):
        async def run(self, args):
            if args.action == "console":
                raise TimeoutError("page went away")
            return await super().run(args)

    browser = Exploding()
    out, _ = await look(browser=browser)
    assert out["ok"] is False and "page went away" in out["error"]
    assert out["screenshot_b64"] == "PNGBYTES"     # what was captured before it blew up is kept
    assert browser.closed is True


async def test_a_start_that_never_finishes_is_reported_not_cancelled():
    """A cold `npm install && vite` can outrun the loop's tool timeout; being cancelled there leaves
    the environment half up with nothing said about it."""
    import glyph.tools.preview as preview_mod

    async def start():
        await asyncio.sleep(9)

    monkey = preview_mod.START_BUDGET
    preview_mod.START_BUDGET = 0.05
    try:
        out, browser = await look(status=lambda: _env(url="", running=False), start=start)
    finally:
        preview_mod.START_BUDGET = monkey
    assert out["ok"] is False and "still starting" in out["error"]
    assert browser.calls == []
