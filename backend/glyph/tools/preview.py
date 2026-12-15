"""`preview` — one call to see the running app.

Measured on 67 real verification runs: the verifier took 48 screenshots and opened a browser zero
times. Every one of those shots was in Godot, where looking at the scene is a single tool call
(`screenshot_scene`). For a web app the instruction is to start the dev server in the background,
find the changed page, read it, and screenshot an element — six steps, with no one saying what
address the app is on. It never did it, and a milestone shipped green on top of an app that did not
render.

The judgement was never the problem; the price was. This is the same thing in one call: start the
environment if it is not up, open the address the server printed FOR ITSELF, and hand back the
picture and the console together.

Both halves already existed and nothing joined them. `glyph.devenv` starts an environment, waits for
ready and captures the URL a service printed — but it is imported only from `server.py`, so it runs
only when a person presses Start. `BrowserTool` can be driven directly, without an agent
(`_capture_design`, `journeys/run.py`). A run could reach neither.
"""
from __future__ import annotations

import asyncio
from urllib.parse import urlsplit, urlunsplit

from pydantic import BaseModel, Field

from glyph import config
from glyph.tools.base import Tool

#: Comfortably inside the loop's per-tool timeout, so a slow cold start is reported by this tool
#: rather than cancelled by the loop with the environment left half up.
START_BUDGET = max(30.0, float(config.TOOL_TIMEOUT) - 40.0)
#: How long to wait for an address after a start that came back without one. A dev server's port
#: can open before its banner prints, so "ready" and "printed its address" are two moments.
ADDRESS_WAIT = 20.0
ADDRESS_POLL = 1.0


class PreviewArgs(BaseModel):
    path: str = Field(default="", description=(
        "The route to open, e.g. '/' or '/?war=crimea' or 'battle'. Leave empty for the front page."))
    width: int = Field(default=1280, description="Viewport width in pixels.")
    height: int = Field(default=800, description="Viewport height in pixels.")
    wait: float = Field(default=0.0, description=(
        "Extra seconds to wait after the page loads, for an app that animates or boots into a scene "
        "before there is anything to see. Keep it small; 10 is the most it will wait."))


def join_route(base: str, path: str) -> str:
    """The address the server printed, plus the route asked for.

    Deliberately not urljoin: urljoin('http://host/app', '/x') throws away '/app', and a project
    served under a sub-path is exactly the case where the address had to be observed rather than
    guessed in the first place.
    """
    base = (base or "").strip()
    path = (path or "").strip()
    parts = urlsplit(base)
    root = (parts.path or "").rstrip("/")
    if not path:
        return urlunsplit((parts.scheme, parts.netloc, root + "/", parts.query, parts.fragment))
    if path.startswith(("?", "#")):
        tail = root + "/" + path
    elif path.startswith("/"):
        tail = root + path
    else:
        tail = root + "/" + path
    split = urlsplit(tail)
    # A query the server printed survives a route that supplies none: "http://host/?debug" with
    # path "/" is still the address it told us to use.
    return urlunsplit((parts.scheme, parts.netloc, split.path or "/",
                       split.query or parts.query, split.fragment or parts.fragment))


def _preview_url(env: dict | None) -> str:
    return ((env or {}).get("preview") or {}).get("url") or ""


async def look_at_app(*, parts, browser, status, start, path: str = "",
                      size: tuple[int, int] = (1280, 800), wait: float = 0.0) -> dict:
    """Open the project's running app and bring back what is on the screen.

    `status` and `start` are injected (the two `glyph.devenv.runner` entry points) so this is
    testable without tmux, and `browser` so it is testable without a browser — the same shape
    `accept_runner` uses for `run_command`/`http_get`.

    Every refusal below returns `ok: False` with the reason, and NONE of them offers a guessed
    address. A run that opens a URL nobody printed is looking at nothing and calling it evidence.
    """
    if not parts:
        return {"ok": False, "error": (
            "There is nothing to run: this session has no project directory, so there is no app to "
            "open. Say so rather than treating the change as unseen-but-fine.")}

    started = False
    partial = ""
    t0 = asyncio.get_running_loop().time()
    env = status()
    if hasattr(env, "__await__"):
        env = await env
    url = _preview_url(env)
    start_error = ""
    if not url:
        # Bounded: a cold `npm install && vite` can outrun the loop's 180s tool timeout, and being
        # cancelled there leaves the environment half up with nothing said about it. This returns
        # first and says what it was waiting for.
        try:
            async with asyncio.timeout(START_BUDGET):
                env = await start()
        except asyncio.TimeoutError:
            return {"ok": False, "started": True, "error": (
                f"the app was still starting after {int(START_BUDGET)}s, so there was nothing to "
                f"open yet. It may still be coming up — look again in a moment.")}
        if hasattr(env, "__await__"):
            env = await env
        started = True
        url = _preview_url(env)
        if not (env or {}).get("ok", True):
            down = [s.get("name") for s in (env or {}).get("services") or []
                    if s.get("state") not in ("ready", "running")]
            # A refusal is the answer, not "did not come up": the fix is the project's port.
            refused = [s.get("reason") for s in (env or {}).get("services") or []
                       if s.get("state") == "port-reserved" and s.get("reason")]
            start_error = ((env or {}).get("error") or "; ".join(refused)
                           or ("these did not come up: " + ", ".join(n for n in down if n) if down
                               else "the app would not start"))
            if url:
                # One service of four failing must not throw away a picture of the app.
                partial = start_error

    if not url and started and (env or {}).get("host_services", 1) != 0:
        # No address yet. The banner can lag readiness, and a start that half-worked may still have
        # brought the app's own service up — so ask again for a short, bounded while (the status
        # path reads the live windows). Not when nothing that runs here could print one, and not
        # past the moment the environment says it is down.
        loop = asyncio.get_running_loop()
        until = min(loop.time() + ADDRESS_WAIT, t0 + START_BUDGET)
        while not url and loop.time() < until:
            await asyncio.sleep(ADDRESS_POLL)
            again = status()
            if hasattr(again, "__await__"):
                again = await again
            url = _preview_url(again)
            if not url and (again or {}).get("running") is False:
                stopped = [s.get("name") for s in (again or {}).get("services") or []
                           if s.get("state") == "stopped"]
                return {"ok": False, "started": True, "error": (
                    "The app stopped after it was started"
                    + (f" ({', '.join(n for n in stopped if n)})" if stopped else "")
                    + (f": {start_error}" if start_error else "")
                    + ". Look at its output to see why.")}

    if not url and start_error:
        return {"ok": False, "started": True, "error": start_error}
    if not url:
        return {"ok": False, "started": started, "error": (
            "The app is running but never printed an address for itself, so there is nothing to "
            "open. Start it by hand and say which address it serves on, or fix the dev command so "
            "it prints one — this is not a URL to guess at.")}

    target = join_route(url, path)
    from glyph.tools.browser import BrowserArgs
    shot = con = None
    try:
        if size and tuple(size) != (1280, 800):
            await browser.run(BrowserArgs(action="resize", width=int(size[0]), height=int(size[1])))
        nav = await browser.run(BrowserArgs(action="navigate", url=target))
        if isinstance(nav, dict) and nav.get("ok") is False:
            return {"ok": False, "started": started, "url": target,
                    "error": f"could not open {target}: {nav.get('error') or 'it would not load'}"}
        if wait and wait > 0:
            # `wait` takes ms, and caps itself at 10s. Passing `seconds=` would have been accepted
            # and silently ignored — pydantic drops an unknown field — so the wait would not have
            # happened and nothing would have said so.
            await browser.run(BrowserArgs(action="wait", ms=int(min(float(wait), 10.0) * 1000)))
        shot = await browser.run(BrowserArgs(action="screenshot"))
        con = await browser.run(BrowserArgs(action="console"))
    except Exception as exc:
        # A browser that raises is a fact about the attempt, not a crash to hand the model as
        # "tool failed: TimeoutError". Whatever was captured before it blew up is kept.
        out = {"ok": False, "started": started, "url": target,
               "error": f"could not see {target}: {type(exc).__name__}: {exc}"}
        if isinstance(shot, dict) and shot.get("screenshot_b64"):
            out["screenshot_b64"] = shot["screenshot_b64"]
        return out
    finally:
        try:
            await browser.close()
        except Exception:
            pass          # a browser that will not close never costs the observation

    b64 = (shot or {}).get("screenshot_b64") if isinstance(shot, dict) else None
    errors = list((con or {}).get("errors") or []) if isinstance(con, dict) else []
    out = {"ok": True, "url": target, "started": started, "size": [int(size[0]), int(size[1])],
           "console_errors": errors}
    if partial:
        out["partial"] = partial             # you are looking at it, and something else is down
    if b64:
        out["screenshot_b64"] = b64          # the loop pops this and shows it to the model
    else:
        out["note"] = "the page opened but no picture could be taken"
    return out


class PreviewTool(Tool):
    name = "preview"
    description = (
        "SEE the project's running app: opens it in a real browser and returns a screenshot plus any "
        "console errors. It starts the dev environment itself if it is not already running, and uses "
        "the address the server printed for itself — you do not need a URL, a port or a dev command. "
        "One call. Use it whenever the work is something a person would LOOK at (a screen, a layout, "
        "a scene, anything that renders), before you say it works: a green test proves your code "
        "ran, not that anything appeared. `path` opens a specific route."
    )
    args_model = PreviewArgs

    def __init__(self, project=None, *, status=None, start=None, browser=None):
        #: () -> (parts, project_id) for the session's project — resolved per call, because a
        #: session's project directory can be set after the registry is built.
        self._project = project
        self._status = status
        self._start = start
        self._browser = browser

    async def run(self, args: PreviewArgs) -> dict:
        resolved = self._project() if self._project else ([], "")
        if hasattr(resolved, "__await__"):
            resolved = await resolved          # unpacking BEFORE this raised on every real call
        parts, project_id = resolved
        if self._status is None or self._start is None:
            return {"ok": False, "error": "the dev environment is not available in this session"}
        browser = self._browser() if self._browser else None
        if browser is None:
            from glyph.tools.browser import BrowserTool
            browser = BrowserTool(vision=True)
        return await look_at_app(
            parts=parts, browser=browser,
            status=lambda: self._status(project_id, parts),
            start=lambda: self._start(project_id, parts),
            path=args.path, size=(args.width, args.height), wait=args.wait)
