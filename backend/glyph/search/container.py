"""Best-effort autostart of the search browser container.

The `browser` search provider talks to a small service (`search-browser/` in this repository) that
drives ONE headful Chromium inside a virtual display — in Docker, so no window ever appears on the
person's machine and no search API is needed. Glyph builds that image from the repository and starts
the container itself, under the same rules as SearXNG (`glyph/searxng.py`): idempotent, never blocking
boot, never launching Docker Desktop, and bound to 127.0.0.1 only.

The image is tagged with a hash of the service's files, so a change to the service in the repository
is rebuilt and replaces the old container on the next boot — otherwise a fix to, say, the challenge
detection would never reach a person who already has the container.
"""
from __future__ import annotations

import asyncio
import hashlib
import os
from urllib.parse import urlsplit

from glyph import config

#: The service listens on this port INSIDE the container (search-browser/service.py).
CONTAINER_PORT = 8890

#: Bounds for the Docker CLI. A first build downloads the browser base image (~1 GB) — minutes on a
#: slow line, but not forever; everything else is a status call.
BUILD_TIMEOUT = 30 * 60
COMMAND_TIMEOUT = 120

#: Files that do not change what the image does.
_NOT_IN_TAG = {"README.md"}


#: The hosts that mean "this machine". A search browser anywhere else is the person's own to run.
_LOCAL_HOSTS = {"localhost", "127.0.0.1"}


def is_local_url(url: str) -> bool:
    """Is the search browser at `url` one Glyph runs itself — on localhost / 127.0.0.1?"""
    try:
        host = (urlsplit((url or "").strip()).hostname or "").lower()
    except ValueError:
        return False
    return host in _LOCAL_HOSTS


def published_port(url: str | None) -> str:
    """The host port the container is published on: the configured URL's (its scheme's default when
    it names none), else the configured default."""
    if not (url or "").strip():
        return str(config.SEARCH_BROWSER_PORT)
    parts = urlsplit(url.strip())
    port = parts.port or (443 if parts.scheme == "https" else 80)
    return str(port)


def service_dir() -> str:
    return os.path.join(config.GLYPH_ROOT, "search-browser")


def context_tag(directory: str | None = None) -> str:
    """A short hash of the files the image is built from (the README excluded)."""
    directory = directory or service_dir()
    h = hashlib.sha256()
    for root, dirs, files in os.walk(directory):
        dirs[:] = sorted(d for d in dirs if d != "__pycache__" and not d.startswith("."))
        for name in sorted(files):
            if name in _NOT_IN_TAG or name.endswith(".pyc") or name.startswith("."):
                continue
            path = os.path.join(root, name)
            h.update(os.path.relpath(path, directory).encode() + b"\0")
            with open(path, "rb") as fh:
                h.update(fh.read())
            h.update(b"\0")
    return h.hexdigest()[:12]


def _timeout_for(args: list[str]) -> float:
    return BUILD_TIMEOUT if len(args) > 1 and args[1] == "build" else COMMAND_TIMEOUT


async def _docker(args: list[str], timeout: float | None = None) -> tuple[int, str]:
    """Run a command, returning (returncode, combined output). Bounded; never raises."""
    timeout = _timeout_for(args) if timeout is None else timeout
    try:
        proc = await asyncio.create_subprocess_exec(
            *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    except FileNotFoundError:
        return 127, f"{args[0]} not installed"
    except Exception as exc:  # never let autostart crash the caller
        return 1, str(exc)
    try:
        async with asyncio.timeout(timeout):
            out, _ = await proc.communicate()
        return proc.returncode or 0, (out or b"").decode("utf-8", "replace")
    except (asyncio.TimeoutError, asyncio.CancelledError) as exc:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        try:
            async with asyncio.timeout(5):
                await proc.wait()
        except Exception:
            pass
        if isinstance(exc, asyncio.CancelledError):
            raise
        return 124, f"{' '.join(args[:3])} timed out after {timeout:g}s"
    except Exception as exc:
        return 1, str(exc)


# The one start in flight, if any. The first start builds a ~1 GB image for minutes; a search that
# arrives meanwhile finds nothing listening and asks for a start too — that must JOIN this one, never
# begin a second `docker build` of the same image beside it.
_inflight: asyncio.Task | None = None


async def ensure_search_browser(run=None, *, provider: str = "browser",
                                url: str | None = None) -> str:
    """Like `_ensure_search_browser`, but a call made while another is in flight waits for that one and
    returns its result instead of starting a second build."""
    global _inflight
    if _inflight is not None and not _inflight.done():
        return await asyncio.shield(_inflight)
    _inflight = asyncio.ensure_future(_ensure_search_browser(run, provider=provider, url=url))
    return await asyncio.shield(_inflight)


async def _ensure_search_browser(run=None, *, provider: str = "browser",
                                 url: str | None = None) -> str:
    """Idempotently ensure the search browser container is running. Returns
    'disabled' | 'remote' | 'docker-down' | 'started' | 'created' | 'error'.

    `run` is an injectable async runner (args) -> (returncode, output), so the logic is testable
    without Docker. `provider` is the chosen search provider: with another one chosen, nothing starts.
    `url` is the configured `search_browser_url`: the container is published on ITS port, and only a
    localhost / 127.0.0.1 address is started at all — a remote search browser is the person's own to
    run ('remote'). None means the default address (localhost, `config.SEARCH_BROWSER_PORT`).
    """
    if not config.SEARCH_BROWSER_AUTOSTART or (provider or "browser") != "browser":
        return "disabled"
    if url is not None and not is_local_url(url):
        return "remote"
    try:
        port = published_port(url)
    except ValueError:
        print(f"Glyph: the search browser address {url!r} has no usable port.")
        return "error"
    if (refused := config.reserved_port_refusal(port, "The search browser")):
        print(f"Glyph: {refused}.")
        return "error"
    run = run or _docker
    name = config.SEARCH_BROWSER_CONTAINER

    context = service_dir()
    if not os.path.isfile(os.path.join(context, "Dockerfile")):
        print(f"Glyph: the search browser cannot be built — {context} has no Dockerfile.")
        return "error"
    image = f"{config.SEARCH_BROWSER_IMAGE}:{context_tag(context)}"

    rc, _ = await run(["docker", "info"])
    if rc != 0:
        print("Glyph: Docker is not running — the search browser cannot be started; search falls "
              "back to the other providers. Start Docker and Glyph tries again the next time a search "
              "finds it not answering (at most every five minutes).")
        return "docker-down"

    rc, _ = await run(["docker", "image", "inspect", image])
    if rc != 0:
        print("Glyph: building the search browser image (a one-time download of about 1 GB) …")
        rc, out = await run(["docker", "build", "-t", image, context])
        if rc != 0:
            print(f"Glyph: could not build the search browser image: {out.strip()[-300:]}")
            return "error"

    rc, out = await run(["docker", "inspect", "--format", "{{.Config.Image}}", name])
    if rc == 0 and out.strip() == image:
        rc, out = await run(["docker", "start", name])
        if rc == 0:
            return "started"
        print(f"Glyph: could not start the search browser container: {out.strip()[:300]}")
        return "error"
    if rc == 0:
        # A container from an older version of the service: replace it.
        await run(["docker", "rm", "-f", name])

    rc, out = await run([
        "docker", "run", "-d", "--name", name,
        # --init reaps the zombie processes a browser leaves; unless-stopped brings it back after a
        # crash or a Docker restart, but not after the person stopped it themselves.
        "--init", "--restart", "unless-stopped",
        "-p", f"127.0.0.1:{port}:{CONTAINER_PORT}",
        "--shm-size=1g",
        image,
    ])
    if rc == 0:
        return "created"
    print(f"Glyph: could not start the search browser container: {out.strip()[:300]}")
    return "error"
