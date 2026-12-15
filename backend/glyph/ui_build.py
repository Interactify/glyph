"""Whether the served interface (frontend/dist) was built from the frontend on disk — and rebuilding it.

The backend serves frontend/dist, and nothing ever rebuilt it: on 2026-10-09 four features merged
while dist was still the 2026-10-08 build, so a generated video had no player and the person opened
the MP4 by hand. Every `vite build` now writes dist/build.json with the commit it came from
(frontend/scripts/build-stamp.mjs); this module compares it with HEAD and runs the build on request.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import time
from dataclasses import dataclass, field

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

#: What the shipped interface is made of. Tests and the build's own scripts are not in the bundle, so
#: a commit touching only them must not tell the person to rebuild.
_UI_PATHSPEC = ["frontend", ":(exclude)frontend/scripts", ":(glob,exclude)frontend/**/*.test.*"]

_TAIL_LINES = 40


def frontend_dir(root: str = REPO_ROOT) -> str:
    return os.path.join(root, "frontend")


def dist_dir(root: str = REPO_ROOT) -> str:
    return os.path.join(frontend_dir(root), "dist")


def read_stamp(root: str = REPO_ROOT) -> dict | None:
    """dist/build.json, or None when it is missing or unreadable (a build from before stamping)."""
    try:
        with open(os.path.join(dist_dir(root), "build.json"), encoding="utf-8") as f:
            stamp = json.load(f)
        return stamp if isinstance(stamp, dict) else None
    except (OSError, ValueError):
        return None


def ui_changed_since(built: str | None, root: str = REPO_ROOT) -> bool | None:
    """True when the interface's sources differ between the built commit and HEAD; None when git
    cannot say (no git, unknown commit) — the caller then reports nothing rather than guessing."""
    if not built:
        return None
    try:
        out = subprocess.run(["git", "diff", "--name-only", built, "HEAD", "--", *_UI_PATHSPEC],
                             cwd=root, capture_output=True, text=True, timeout=3)
    except Exception:
        return None
    if out.returncode != 0:
        return None
    return bool(out.stdout.strip())


def ui_status(root: str = REPO_ROOT) -> dict:
    """`ui_built` — the short commit dist was built from (None when unstamped) — and `ui_stale`.

    Missing stamp with a dist present reads stale: that is exactly the build that predates this
    check. No dist at all is not "stale" — there is no interface being served to be wrong."""
    if not os.path.isdir(dist_dir(root)):
        return {"ui_built": None, "ui_stale": False}
    stamp = read_stamp(root)
    commit = stamp.get("commit") if stamp else None
    if not isinstance(commit, str) or not commit:
        return {"ui_built": None, "ui_stale": True}
    changed = ui_changed_since(commit, root)
    return {"ui_built": commit[:8], "ui_stale": bool(changed)}


def can_build(root: str = REPO_ROOT) -> str | None:
    """Why a build cannot run here, or None when it can."""
    if not os.path.isdir(os.path.join(frontend_dir(root), "node_modules")):
        return "frontend/node_modules is missing — run `npm install` in frontend/ once"
    if shutil.which("npm") is None:
        return "npm was not found on PATH"
    return None


@dataclass
class BuildState:
    state: str = "idle"           # idle | running | done | failed
    started_at: float | None = None
    finished_at: float | None = None
    error: str | None = None
    lines: list[str] = field(default_factory=list)

    def view(self) -> dict:
        return {"state": self.state, "started_at": self.started_at, "finished_at": self.finished_at,
                "error": self.error, "tail": self.lines[-_TAIL_LINES:]}


class UiBuilder:
    """One build at a time, run in the background; the state is what a polling client reads.

    The build goes to dist.next and is swapped in only when it succeeded, so a failed or running
    build never leaves the server with a half-written dist (vite empties its outDir first)."""

    def __init__(self, root: str = REPO_ROOT, command: list[str] | None = None):
        self.root = root
        self.command = command
        self.status = BuildState()
        self._task: asyncio.Task | None = None

    @property
    def running(self) -> bool:
        return self.status.state == "running"

    def start(self) -> str | None:
        """Start a build; returns why it did not start, or None."""
        if self.running:
            return "a rebuild is already running"
        if self.command is None and (why := can_build(self.root)):
            return why
        self.status = BuildState(state="running", started_at=time.time())
        self._task = asyncio.create_task(self._run())
        return None

    def _argv(self, out_dir: str) -> list[str]:
        if self.command is not None:
            return [*self.command, out_dir]
        # `npm run build` = `tsc -b && vite build`; the extra args reach vite build only.
        return ["npm", "run", "build", "--", "--outDir", out_dir, "--emptyOutDir"]

    async def _run(self) -> None:
        st = self.status
        dist = dist_dir(self.root)
        nxt, old = dist + ".next", dist + ".old"
        try:
            shutil.rmtree(nxt, ignore_errors=True)
            proc = await asyncio.create_subprocess_exec(
                *self._argv(nxt), cwd=frontend_dir(self.root),
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
            assert proc.stdout is not None
            async for raw in proc.stdout:
                st.lines.append(raw.decode("utf-8", "replace").rstrip())
                del st.lines[:-200]
            code = await proc.wait()
            if code != 0:
                raise RuntimeError(f"the build exited with code {code}")
            if not os.path.isfile(os.path.join(nxt, "index.html")):
                raise RuntimeError("the build finished without an index.html")
            shutil.rmtree(old, ignore_errors=True)
            if os.path.isdir(dist):
                os.rename(dist, old)
            os.rename(nxt, dist)
            shutil.rmtree(old, ignore_errors=True)
            st.state = "done"
        except BaseException as exc:  # noqa: BLE001 — a cancel must still leave a readable state
            st.state, st.error = "failed", str(exc) or type(exc).__name__
            shutil.rmtree(nxt, ignore_errors=True)
            if not isinstance(exc, Exception):
                raise
        finally:
            st.finished_at = time.time()


def build_blocking(root: str = REPO_ROOT, echo=print) -> bool:
    """Build dist synchronously, through the same swap as the button — for `glyph serve` before the
    server starts (an old server may still be serving dist until the port is reclaimed)."""
    async def run() -> BuildState:
        builder = UiBuilder(root)
        if why := builder.start():
            builder.status.state, builder.status.error = "failed", why
            return builder.status
        assert builder._task is not None
        await builder._task
        return builder.status

    st = asyncio.run(run())
    if st.state != "done":
        echo(f"  The interface was not rebuilt ({st.error}) — serving the previous build.")
        if st.lines:
            echo("\n".join(f"    {line}" for line in st.lines[-15:]))
        return False
    return True
