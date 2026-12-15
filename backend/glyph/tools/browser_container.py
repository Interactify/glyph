"""The agent's browser container: built, started and restarted by Glyph itself.

`BrowserTool` (glyph/tools/browser.py) drives a Chromium that runs in a Docker container
(`agent-browser/` in this repository): Playwright's own `run-server`, under Xvfb, on the container's
own loopback behind a TCP forwarder, published on 127.0.0.1:8891, and reachable only on this
install's secret path (`secret_path`).
Every `BrowserTool` connects with `chromium.connect`, and the server launches one headful Chromium per
connection — drawn on the container's virtual display, never on the person's screen — and closes it
when the connection ends.

The container follows the search browser's rules (`glyph/search/container.py`, whose Docker runner
and tag hash this module imports rather than copies): the image is tagged with a hash of the files it
is built from, a start never blocks boot, Docker Desktop is never launched, a start already in flight
is joined rather than repeated, and the port is bound to loopback only. The tag also carries the
host's Playwright version, which the image is built with: client and server must share major.minor.

When the container does not answer, the tool runs a local HEADLESS browser instead and tells the
person once — through the session's event bus (`announcer`), naming the reason it actually has,
never a guess. The once-gate closes only when a session heard it.
"""
from __future__ import annotations

import asyncio
import contextvars
import hashlib
import importlib.metadata
import json
import os
import re
import secrets
import time
from typing import Callable

from glyph import config
from glyph.search.container import _docker, context_tag

#: The container's published port (agent-browser/Dockerfile): a plain TCP forwarder that hands every
#: connection to run-server on INNER_PORT, which listens on the container's own 127.0.0.1. Bound to
#: loopback, Playwright keeps its own guard: a WebSocket upgrade whose Origin is not a loopback host
#: is refused (403) and so is a request whose Host is not one (DNS rebinding). Bound to 0.0.0.0, as
#: the first version was, that guard is OFF and any web page could drive a browser in the container.
CONTAINER_PORT = 8891
INNER_PORT = 8892

#: A container that does not answer is started again at most once in this many seconds.
RESTART_EVERY_S = 300.0
#: After this many build failures in a row the interval doubles per failure, up to MAX_BACKOFF.
BACKOFF_AFTER = 2
MAX_BACKOFF_S = 6 * 3600.0

#: The last status `ensure_agent_browser` reached: None (never tried in this process), 'preparing'
#: (a start is running now), 'building' (its `docker build` is running now), or one of its return
#: values. The fallback notice reads it.
last_status: str | None = None
#: The first line of the last build failure, for the notice ("could not be built (…)").
last_error: str = ""
_build_failures = 0
#: What the last probe of the port found: 'ours', 'foreign' (something answers, but not Glyph's
#: container with Glyph's key), 'silent', or None (not probed yet).
last_probe: str | None = None

#: `docker run` restart policy. The live test runs its container without one, so a test killed
#: before its cleanup does not leave a container that Docker brings back on every restart.
RESTART_POLICY = ["--restart", "unless-stopped"]

_inflight: asyncio.Task | None = None
_last_start: float | None = None
_clock = time.monotonic
#: Background starts in flight, held so one cannot be garbage-collected mid-build.
_STARTS: set = set()

#: The mode the person was last TOLD about: None (nothing said yet), 'container' or 'fallback'.
_announced: str | None = None
#: Browsers alive right now that fell back to local headless. While any is open, a container
#: connect beside them does not reopen the gate — with the eight container slots full, successes
#: and fallbacks interleave, and each would otherwise announce again.
_live_fallbacks = 0

#: Who tells the person: set by whoever owns a session's event bus (the engine for a run;
#: `run_agent` itself when nothing outer did). Called with the sentence; returns True once it was
#: emitted to a session. Without one — a server helper with no session — nothing is announced and
#: the gate stays open, so the next browser that DOES have a session says it.
announcer: contextvars.ContextVar[Callable[[str], bool] | None] = contextvars.ContextVar(
    "glyph_browser_announcer", default=None)

NOTICE = ("The browser is running on this machine without a window (headless) because {reason}. "
          "Some sites block headless browsers. The next browser Glyph opens uses its container "
          "browser once that answers.")


def service_dir() -> str:
    return os.path.join(config.GLYPH_ROOT, "agent-browser")


def playwright_version() -> str:
    """The HOST's Playwright — the image is built with the same one, so the two always match."""
    return importlib.metadata.version("playwright")


def image_ref() -> str:
    return f"{config.AGENT_BROWSER_IMAGE}:{context_tag(service_dir())}-pw{playwright_version()}"


def mode() -> str:
    """'local' when GLYPH_AGENT_BROWSER=local (tests and development), else 'auto'. Read at call
    time, so a test's environment decides, not the environment at import."""
    return "local" if os.environ.get("GLYPH_AGENT_BROWSER", "auto").strip().lower() == "local" else "auto"


_TOKEN = re.compile(r"^[A-Za-z0-9_-]{24,128}$")


def key_file() -> str:
    return os.path.join(config.GLYPH_HOME, "agent-browser.key")


def secret_path() -> str:
    """The WebSocket path run-server is started with (`--path`): a secret generated once per install
    and kept in GLYPH_HOME, readable by the person only (0600). A connection without it is refused
    by run-server itself (400), and `answering` asks for it, so Glyph never asks a server that is not
    its own container for a browser."""
    path = key_file()
    for _ in range(3):
        try:
            with open(path, encoding="utf-8") as fh:
                token = fh.read().strip()
            if _TOKEN.match(token):
                if os.stat(path).st_mode & 0o077:
                    os.chmod(path, 0o600)
                return "/" + token
            os.unlink(path)                          # unreadable or damaged: make a new one
        except FileNotFoundError:
            pass
        os.makedirs(os.path.dirname(path), exist_ok=True)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            continue                                 # another process made it first: read theirs
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(secrets.token_urlsafe(32))
    raise RuntimeError(f"could not create the agent browser key at {path}")


def key_label() -> str:
    """What the container is labelled with: a hash of the path, never the path itself."""
    return hashlib.sha256(secret_path().encode()).hexdigest()[:16]


def endpoint() -> str:
    return f"ws://127.0.0.1:{config.AGENT_BROWSER_PORT}{secret_path()}"


async def _http_probe(url: str, timeout: float) -> tuple[int, str]:
    import httpx
    async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
        r = await client.get(url)
        return r.status_code, r.text


async def answering(timeout: float = 1.5, *, probe=None) -> bool:
    """Is Glyph's OWN container browser answering? run-server's `GET /json` returns
    `{"wsEndpointPath": <its --path>}`; only Glyph's secret path counts. Anything else on the port
    — the person's own Playwright server, another program — is 'foreign' and is never asked for a
    browser (it could open a window on this machine). Records `last_probe`; never raises."""
    global last_probe
    probe = probe or _http_probe
    try:
        async with asyncio.timeout(timeout + 0.5):
            status, body = await probe(f"http://127.0.0.1:{config.AGENT_BROWSER_PORT}/json", timeout)
    except Exception:
        last_probe = "silent"
        return False
    try:
        path = (json.loads(body) or {}).get("wsEndpointPath") if status == 200 else None
    except Exception:
        path = None
    last_probe = "ours" if (path is not None and path == secret_path()) else "foreign"
    return last_probe == "ours"


async def ensure_agent_browser(run=None) -> str:
    """Idempotently ensure the agent-browser container is running. Returns
    'disabled' | 'docker-down' | 'build-failed' | 'busy' | 'started' | 'created' | 'error'.

    A call made while another is in flight waits for that one and returns its result instead of
    starting a second `docker build` beside it. `run` is an injectable async runner
    (args) -> (returncode, output), so the steps are testable without Docker."""
    global _inflight
    loop = asyncio.get_running_loop()
    if _inflight is not None and not _inflight.done() and _inflight.get_loop() is loop:
        return await asyncio.shield(_inflight)
    _inflight = asyncio.ensure_future(_ensure(run))
    return await asyncio.shield(_inflight)


async def _ensure(run=None) -> str:
    global last_status
    if not config.AGENT_BROWSER_AUTOSTART:
        last_status = "disabled"
        return "disabled"
    last_status = "preparing"
    try:
        status = await _ensure_steps(run or _docker)
    except BaseException:
        last_status = "error"
        raise
    last_status = status
    return status


#: Counts the connections run-server is serving (state ESTABLISHED on INNER_PORT) — run inside the
#: container with its own python3, since the image has no `ss`.
_CLIENTS_SCRIPT = (
    "n=0\n"
    "for f in ('/proc/net/tcp','/proc/net/tcp6'):\n"
    "  try:\n"
    "    for l in open(f).read().splitlines()[1:]:\n"
    "      p=l.split()\n"
    f"      n+=p[1].rsplit(':',1)[1]=='{INNER_PORT:04X}' and p[3]=='01'\n"
    "  except OSError: pass\n"
    "print(n)")


async def _live_clients(run, name: str) -> int:
    rc, out = await run(["docker", "exec", name, "python3", "-c", _CLIENTS_SCRIPT])
    try:
        return int(out.strip().splitlines()[-1]) if rc == 0 else 0
    except (ValueError, IndexError):
        return 0


def _cpu_limit() -> tuple[str, int] | None:
    """Configured CPU cap as ``(flag_value, nano_cpus)``, or None when uncapped (0 / empty)."""
    raw = str(getattr(config, "AGENT_BROWSER_CPUS", "") or "").strip()
    if not raw:
        return None
    try:
        val = float(raw)
    except ValueError:
        return None
    if val <= 0:
        return None
    return raw, int(round(val * 1_000_000_000))


async def _ensure_steps(run) -> str:
    global last_status, last_error, _build_failures
    if (refused := config.reserved_port_refusal(config.AGENT_BROWSER_PORT,
                                                "The agent browser (GLYPH_AGENT_BROWSER_PORT)")):
        print(f"Glyph: {refused}.")
        return "error"
    name = config.AGENT_BROWSER_CONTAINER
    context = service_dir()
    if not os.path.isfile(os.path.join(context, "Dockerfile")):
        print(f"Glyph: the agent browser cannot be built — {context} has no Dockerfile.")
        return "error"
    version = playwright_version()
    image = image_ref()
    path, label = secret_path(), key_label()
    cpu_cap = _cpu_limit()
    cpu_args = [f"--cpus={cpu_cap[0]}"] if cpu_cap is not None else []

    rc, _ = await run(["docker", "info"])
    if rc != 0:
        print("Glyph: Docker is not running — the agent's browser runs on this machine, headless, "
              "until it is. Glyph tries again when a browser starts (at most every five minutes).")
        return "docker-down"

    rc, _ = await run(["docker", "image", "inspect", image])
    if rc != 0:
        print("Glyph: building the agent browser image (a one-time download; the Playwright base "
              "image is mostly shared with the search browser) …")
        last_status = "building"
        rc, out = await run(["docker", "build", "--build-arg", f"PLAYWRIGHT_VERSION={version}",
                             "-t", image, context])
        last_status = "preparing"
        if rc != 0:
            _build_failures += 1
            tail = [ln.strip() for ln in (out or "").strip().splitlines() if ln.strip()]
            last_error = (tail[-1] if tail else f"exit {rc}")[:200]
            print(f"Glyph: could not build the agent browser image (failure {_build_failures} in a "
                  f"row): {out.strip()[-300:]}")
            return "build-failed"
        _build_failures, last_error = 0, ""

    rc, out = await run(["docker", "inspect", "--format",
                         '{{.Config.Image}}|{{index .Config.Labels "glyph.agent-browser.key"}}'
                         "|{{.State.Running}}|{{.HostConfig.NanoCpus}}", name])
    fields = (out.strip().split("|") + ["", "", "", ""])[:4] if rc == 0 else ["", "", "", ""]
    if rc == 0 and fields[0] == image and fields[1] == label:
        # Apply CPU cap in-place if an existing container was created before AGENT_BROWSER_CPUS
        # (or with a different cap) — avoids recreating the container or disturbing open tabs.
        if cpu_cap is not None and fields[3] != "":
            try:
                cur_nano = int(fields[3])
            except ValueError:
                cur_nano = -1
            if cur_nano != cpu_cap[1]:
                await run(["docker", "update", *cpu_args, name])
        rc, out = await run(["docker", "start", name])
        if rc == 0:
            return "started"
        print(f"Glyph: could not start the agent browser container: {out.strip()[:300]}")
        return "error"
    if rc == 0:
        # Another image (the files or the host's Playwright changed) or another key (another Glyph
        # install on this machine). Replaced — but never while its browsers are in use: that would
        # close another Glyph's pages under it. The next start tries again.
        if fields[2] == "true" and await _live_clients(run, name) > 0:
            print("Glyph: the agent browser container is in use by another Glyph on this machine "
                  "(another version or install); it is left running, and this one uses a local "
                  "headless browser until it is free.")
            return "busy"
        await run(["docker", "rm", "-f", name])

    rc, out = await run([
        "docker", "run", "-d", "--name", name,
        # --init reaps the zombies browsers leave; unless-stopped brings it back after a crash or a
        # Docker restart, but not after the person stopped it themselves.
        "--init", *RESTART_POLICY,
        "-p", f"127.0.0.1:{config.AGENT_BROWSER_PORT}:{CONTAINER_PORT}",
        # Up to eight Chromiums share /dev/shm; Docker's 64 MB default crashes tabs.
        "--shm-size=2g",
        *cpu_args,
        # The secret path run-server requires; the label lets a later start see whose it is.
        "-e", f"GLYPH_BROWSER_PATH={path}",
        "--label", f"glyph.agent-browser.key={label}",
        image,
    ])
    if rc == 0:
        return "created"
    print(f"Glyph: could not start the agent browser container: {out.strip()[:300]}")
    return "error"


def restart_interval() -> float:
    """Five minutes — doubled for each build failure in a row past the second, up to six hours: a
    build that fails the same way every time (no network, no base image for this Playwright) is
    not retried every five minutes for ever."""
    extra = max(0, _build_failures - BACKOFF_AFTER)
    return min(RESTART_EVERY_S * (2 ** extra), MAX_BACKOFF_S)


def schedule_start() -> None:
    """Start the container in the background — unless autostart is off, there is no running loop,
    or a start was scheduled within `restart_interval()`. Never waits and never raises."""
    global _last_start
    if not config.AGENT_BROWSER_AUTOSTART:
        return
    now = _clock()
    if _last_start is not None and now - _last_start < restart_interval():
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    _last_start = now

    async def _go():
        try:
            status = await ensure_agent_browser()
        except Exception as exc:          # best-effort, like the lifespan's start
            status = f"error ({type(exc).__name__})"
        print(f"Glyph: agent browser start (it did not answer) → {status}")
    task = loop.create_task(_go())
    _STARTS.add(task)
    task.add_done_callback(_STARTS.discard)


def reason_text(status: str | None, error: str | None, probe: str | None = None) -> str:
    """Why the browser is not in its container, from what is actually known: a connect error's own
    first line, a foreign answer on the port, else the last start's status."""
    if error:
        first = next((ln.strip() for ln in str(error).splitlines() if ln.strip()), "")
        if "428" in first or "version mismatch" in str(error).lower():
            return "of a version mismatch between Glyph's Playwright and the container's"
        return f"connecting to the container browser failed ({first[:200]})"
    if probe == "foreign":
        return (f"something other than Glyph's container browser is answering on "
                f"127.0.0.1:{config.AGENT_BROWSER_PORT}")
    if status == "docker-down":
        return "Docker is not running"
    if status == "building":
        return "the container browser's image is being built (a one-time download)"
    if status == "preparing":
        return "the container browser is being started"
    if status is None:
        return "the container browser has not been started yet"
    if status == "build-failed":
        return f"the container browser's image could not be built ({last_error or 'no output'})"
    if status == "busy":
        return "the container browser is in use by another Glyph on this machine"
    if status in ("started", "created"):
        return "the container browser is not answering yet"
    if status == "disabled":
        return "the container browser's autostart is off (GLYPH_AGENT_BROWSER_AUTOSTART)"
    return "the container browser could not be started"


def fallback_notice(reason: str) -> str | None:
    """The sentence for the person — or None when a fallback was already TOLD to a session and
    nothing has changed since. Does not close the gate: only `announce` does, once a session heard
    it."""
    if _announced == "fallback":
        return None
    return NOTICE.format(reason=reason)


def announce(sentence: str) -> bool:
    """Tell the person, through the session's event bus (`announcer`). True once a session was told;
    only then is the gate closed and the sentence printed for the server log. Never raises."""
    global _announced
    hook = announcer.get()
    if hook is None:
        return False
    try:
        told = bool(hook(sentence))
    except Exception:
        told = False
    if told:
        _announced = "fallback"
        print(f"Glyph: {sentence}")
    return told


_told_once: set[str] = set()


def announce_once(key: str, sentence: str) -> bool:
    """Tell the person something that is not the fallback gate's (a browser moved local for one
    host), once per `key` per process — once a session heard it. Never raises."""
    if key in _told_once:
        return False
    hook = announcer.get()
    if hook is None:
        return False
    try:
        told = bool(hook(sentence))
    except Exception:
        told = False
    if told:
        _told_once.add(key)
        print(f"Glyph: {sentence}")
    return told


def fallback_opened() -> None:
    global _live_fallbacks
    _live_fallbacks += 1


def fallback_closed() -> None:
    global _live_fallbacks
    _live_fallbacks = max(0, _live_fallbacks - 1)


def note_container() -> None:
    """A browser connected to the container: a later fallback is announced again — unless browsers
    that fell back are still open beside it (the eight slots full), which is the same episode."""
    global _announced
    if _live_fallbacks > 0:
        return
    if _announced == "fallback":
        print("Glyph: the agent's browser is running in its container again.")
    _announced = "container"


#: At most this many /etc/hosts names are exposed; the rule travels as one request header.
MAX_EXPOSED_NAMES = 200
_NOT_EXPOSED = {"localhost", "broadcasthost"}
#: Addresses a hosts file maps a name to in order to BLOCK it (ad-block lists run to thousands).
_BLOCKING = {"0.0.0.0", "::", "::0", "0:0:0:0:0:0:0:0"}
_HOSTNAME = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9_.-]*[A-Za-z0-9])?$")


def expose_rules(hosts_file: str = "/etc/hosts") -> str:
    """The hosts the container's browser reaches through THIS machine's network (Playwright's
    `expose_network`): its loopback — so the person's dev server on `localhost` opens as it does
    here — and every name the person put in their hosts file, so `myapp.test` resolves the way it
    does on their machine. Read when a browser connects; derived, never kept up by anyone.

    Skipped: comments, `localhost`/`broadcasthost` (loopback covers them), names mapped to 0.0.0.0 or
    :: (blocklists), and anything that is not a plain host name (a comma would split the rule list).
    De-duplicated, in file order, capped at `MAX_EXPOSED_NAMES`."""
    names: list[str] = []
    seen: set[str] = set()
    try:
        with open(hosts_file, encoding="utf-8", errors="replace") as fh:
            lines = fh.read().splitlines()
    except OSError:
        lines = []
    for line in lines:
        fields = line.split("#", 1)[0].split()
        if len(fields) < 2 or fields[0] in _BLOCKING:
            continue
        for name in fields[1:]:
            key = name.lower()
            if key in _NOT_EXPOSED or key in seen or not _HOSTNAME.match(name):
                continue
            seen.add(key)
            names.append(name)
            if len(names) >= MAX_EXPOSED_NAMES:
                break
        if len(names) >= MAX_EXPOSED_NAMES:
            break
    return ",".join(["<loopback>", *names])
