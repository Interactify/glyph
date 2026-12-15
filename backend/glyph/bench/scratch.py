"""One scratch Glyph: booted from the code under test, on its own port, with its own database, home
and workspace — seeded with model settings only, and stopped with its process group and its tmux.

Why each piece is here:

* The environment is an ALLOWLIST: PATH, LANG/LC_*, TERM, TMPDIR, and what the scratch sets
  itself. Every command the agent runs inherits it, so anything else in the person's shell — an
  ssh agent socket, a GitHub token, a cloud key — would be one `env` away from a tool result.
* `ssh`, `scp`, `sftp`, `rsync` and `gh` are refusing shims first on PATH (and GIT_SSH_COMMAND is
  the ssh one): OpenSSH finds the person's keys through the passwd entry whatever HOME says.
* HOME is a scratch home under the root, with a minimal git identity, no credential helper, ssh off,
  and every push URL rewritten to a scheme git has no transport for. A run can commit in its clone
  and can push nowhere; `gh` finds no login.
* `GLYPH_DB` defaults to ``~/.glyph/glyph.db`` independently of `GLYPH_HOME`; both are set.
* Every container autostart is off, and `DOCKER_HOST` points at a socket that does not exist unless
  `allow_docker` — a Glyph built from other code, or a compose file in a clone, would otherwise
  REPLACE the person's running containers. Allowed, compose gets a project name of its own.
* The scratch has a private tmux server (`TMUX_TMPDIR` under its root). It never sees the person's
  dev environments, and `stop` kills it with everything it runs.
* The port must be free and must never be the person's: `main()` reclaims its port by killing a
  previous Glyph server on it.
* The child imports Glyph from `<code>/backend` and proves it before booting. The venv's editable
  install points at one checkout; without the proof a benchmark of one tree would measure another.
  It then removes the runner's variables from its own environment, so no command it runs sees the
  code path (a condition's identity) or the key.
* The child stops ITSELF when its runner is gone (a parent-pid watchdog) or its deadline passes: a
  runner killed with SIGKILL runs no cleanup, and a scratch in its own session gets no signal.
* `start_new_session=True` makes the child its own process group, and `stop` reaps that group on
  every path — the pgid is the child's pid by construction, never read back (glyph.procgroup).

The limit: a command the agent started in a session of its own (a background shell) is not in the
scratch's group or its tmux. The server's own shutdown stops the processes it manages; one started
around it can outlive the scratch.
"""
from __future__ import annotations

import asyncio
import json
import os
import secrets
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from glyph import config, portguard, procgroup

#: The person's Glyph. A scratch never runs there.
PERSONS_PORT = 8765

#: Container autostarts, all forced off (see the module docstring).
AUTOSTART_FLAGS = ("GLYPH_SEARXNG_AUTOSTART", "GLYPH_SEARCH_BROWSER_AUTOSTART",
                   "GLYPH_AGENT_BROWSER_AUTOSTART")

#: What the scratch inherits from the runner's environment. Nothing else.
ENV_ALLOW = frozenset({"PATH", "LANG", "TERM", "TMPDIR"})
ENV_ALLOW_PREFIXES = ("LC_",)
#: Every push URL starting with one of these is rewritten to `invalid://…`, a scheme git has no
#: transport for: the push fails before any connection is made.
PUSH_PREFIXES = ("https://", "http://", "ssh://", "git://", "git@", "file://", "ftp://", "ftps://",
                 "/")
#: Commands the scratch refuses outright: each reaches the person's own credentials (OpenSSH reads
#: ~/.ssh from the passwd entry, not $HOME; gh keeps its token in the keychain). A shim of the same
#: name comes first on the scratch's PATH, and GIT_SSH_COMMAND names the ssh one.
REFUSED_COMMANDS = ("ssh", "scp", "sftp", "rsync", "gh")
SHIM = """#!/bin/sh
echo "$(basename "$0"): not available in a benchmark scratch" >&2
exit 1
"""

#: The longest unix socket path the platforms allow is 104 bytes (macOS); a tmux socket is
#: `$TMUX_TMPDIR/tmux-<uid>/default`.
SOCKET_PATH_MAX = 100
#: How long the child's own watchdog waits for a graceful shutdown before killing its group.
STOP_GRACE = 20.0

#: Where the docker CLI keeps its plugins (`compose`, `buildx`) besides the runner's own
#: ~/.docker/cli-plugins: Docker Desktop on macOS, Homebrew, and the Linux packages.
DOCKER_PLUGIN_DIRS = ("/Applications/Docker.app/Contents/Resources/cli-plugins",
                      "/opt/homebrew/lib/docker/cli-plugins", "/usr/local/lib/docker/cli-plugins",
                      "/usr/local/libexec/docker/cli-plugins", "/usr/lib/docker/cli-plugins",
                      "/usr/libexec/docker/cli-plugins")


def docker_plugin_dirs() -> list[str]:
    """The plugin directories the runner's docker CLI finds, that exist."""
    dirs = [str(Path.home() / ".docker" / "cli-plugins"), *DOCKER_PLUGIN_DIRS]
    return [d for d in dirs if Path(d).is_dir()]


GITCONFIG = """\
[user]
\tname = Glyph benchmark
\temail = benchmark@glyph.invalid
[credential]
\thelper =
[core]
\tsshCommand = false
\taskPass =
[url "invalid://"]
""" + "".join(f"\tpushInsteadOf = {p}\n" for p in PUSH_PREFIXES)

#: A detached cleaner the scratch starts when it stops ITSELF. uvicorn re-raises the SIGTERM it
#: caught once it has shut down, so the dying process runs no `finally` of its own: the cleaner
#: (in a session of its own) waits for it to be gone, then kills what is left of its group, its
#: tmux server, and a short tmux socket directory.
CLEANER = """\
import os, shutil, signal, subprocess, sys, time
pid, grace = int(sys.argv[1]), float(sys.argv[2])

def alive():
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    st = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True)
    return bool(st.stdout.strip()) and not st.stdout.strip().startswith("Z")

end = time.time() + grace
while alive() and time.time() < end:
    time.sleep(0.2)
try:
    os.killpg(pid, signal.SIGKILL)
except OSError:
    pass
tmp = os.environ.get("TMUX_TMPDIR", "")
# The socket is named explicitly: with TMUX_TMPDIR gone, tmux falls back to /tmp's default socket,
# which is the person's own server.
sock = os.path.join(tmp, "tmux-%d" % os.getuid(), "default") if tmp else ""
if sock and os.path.exists(sock):
    try:
        subprocess.run(["tmux", "-S", sock, "kill-server"], capture_output=True, timeout=10)
    except Exception:
        pass
if os.path.basename(tmp).startswith("glyph-bench-tmux-"):
    shutil.rmtree(tmp, ignore_errors=True)
"""

#: What the child runs: prove where Glyph is imported from, drop the runner's variables, start a
#: watchdog that stops the scratch when its runner is gone or its deadline passes, then serve.
BOOT = """\
import os, signal, subprocess, sys, threading, time
import glyph
code = os.path.realpath(os.environ.pop("GLYPH_BENCH_CODE"))
where = os.path.realpath(glyph.__file__)
if not where.startswith(os.path.join(code, "backend") + os.sep):
    sys.stderr.write("glyph.bench: glyph imported from %s, not inside %s/backend\\n" % (where, code))
    sys.exit(3)
os.environ.pop("PYTHONPATH", None)
parent = int(os.environ.pop("GLYPH_BENCH_PARENT", "0") or 0)
deadline = float(os.environ.pop("GLYPH_BENCH_DEADLINE", "0") or 0)
grace = float(os.environ.pop("GLYPH_BENCH_STOP_GRACE", "") or @GRACE@)
CLEANER = @CLEANER@

def watch():
    while True:
        time.sleep(0.5)
        why = ("its runner is gone" if parent and os.getppid() != parent else
               "its deadline passed" if deadline and time.time() > deadline else "")
        if why:
            sys.stderr.write("glyph.bench: the scratch stops itself: %s\\n" % why)
            sys.stderr.flush()
            subprocess.Popen([sys.executable, "-c", CLEANER, str(os.getpid()), str(grace + 5)],
                             start_new_session=True, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            os.kill(os.getpid(), signal.SIGTERM)       # a graceful shutdown closes the database
            time.sleep(grace)
            os.killpg(os.getpgrp(), signal.SIGKILL)    # it did not finish in time
            return

threading.Thread(target=watch, daemon=True).start()
from glyph.server import main
main()
""".replace("@GRACE@", repr(STOP_GRACE)).replace("@CLEANER@", repr(CLEANER))


def browsers_path() -> str:
    """Where Playwright's browsers are, read with the RUNNER's home: the scratch's HOME is empty,
    and without this its browser tool finds no Chromium."""
    if os.environ.get("PLAYWRIGHT_BROWSERS_PATH"):
        return os.environ["PLAYWRIGHT_BROWSERS_PATH"]
    home = Path.home()
    for cand in (home / "Library" / "Caches" / "ms-playwright", home / ".cache" / "ms-playwright"):
        if cand.is_dir():
            return str(cand)
    return ""


class ScratchError(RuntimeError):
    """A scratch instance could not be booted, seeded or placed where it was asked to be."""


def check_port(port: int) -> None:
    """Refuse the person's port (8765, or the `GLYPH_PORT` this runner was started with) and any
    port something already listens on."""
    theirs = {PERSONS_PORT}
    try:
        theirs.add(int(os.environ.get("GLYPH_PORT", "") or PERSONS_PORT))
    except ValueError:
        pass
    if int(port) in theirs:
        raise ScratchError(f"port {port} is the person's Glyph; a scratch never runs there")
    if (refused := config.reserved_port_refusal(port, "This scratch instance")):
        raise ScratchError(refused)
    if not portguard.port_is_free(int(port)):
        raise ScratchError(f"port {port} is in use; a scratch needs a free port")


@dataclass
class ScratchSpec:
    code: Path       # the checkout under test (its backend/ is imported)
    python: Path     # the interpreter to run it with
    port: int
    root: Path       # everything the instance writes lives under here
    #: Epoch seconds after which the scratch stops itself, whatever its runner does. None = none.
    deadline: float | None = None
    #: Let the scratch reach the runner's Docker (compose gets a project name of its own).
    allow_docker: bool = False


class Scratch:
    def __init__(self, spec: ScratchSpec):
        self.spec = ScratchSpec(Path(spec.code).resolve(), Path(spec.python), int(spec.port),
                                Path(spec.root).resolve(), spec.deadline, bool(spec.allow_docker))
        self.token = secrets.token_hex(4)
        tmux = self.spec.root / "tmux"
        if len(str(tmux)) + len("/tmux-4294967295/default") > SOCKET_PATH_MAX:
            tmux = Path("/tmp") / f"glyph-bench-tmux-{self.token}"
        self.tmux_dir = tmux
        self.proc: asyncio.subprocess.Process | None = None
        self.pgid: int | None = None
        self._log = None

    # ---- where things are --------------------------------------------------------------------
    @property
    def db_path(self) -> Path:
        return self.spec.root / "glyph.db"

    @property
    def home(self) -> Path:
        return self.spec.root / "home"

    @property
    def user_home(self) -> Path:
        """HOME for the scratch and everything it runs: not the person's."""
        return self.spec.root / "user"

    @property
    def bin_dir(self) -> Path:
        """First on the scratch's PATH: the refusing shims."""
        return self.spec.root / "bin"

    @property
    def workspace(self) -> Path:
        return self.spec.root / "workspace"

    @property
    def log_path(self) -> Path:
        return self.spec.root / "server.log"

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.spec.port}"

    def running(self) -> bool:
        return self.proc is not None and self.proc.returncode is None

    def env(self) -> dict[str, str]:
        """The child's environment: an allowlist of the runner's (PATH, LANG/LC_*, TERM, TMPDIR)
        plus the scratch's own. `GLYPH_API_KEYS` is copied through when the runner has it — the
        only way a key reaches a scratch — and the child removes it the moment it reads it."""
        env = {k: v for k, v in os.environ.items()
               if k in ENV_ALLOW or k.startswith(ENV_ALLOW_PREFIXES)}
        env["PATH"] = os.pathsep.join([str(self.bin_dir)] + ([env["PATH"]] if env.get("PATH") else []))
        env.update({
            "GIT_SSH_COMMAND": str(self.bin_dir / "ssh"),
            "HOME": str(self.user_home),
            "GIT_CONFIG_NOSYSTEM": "1",       # a system credential helper (osxkeychain) included
            "GIT_TERMINAL_PROMPT": "0",
            "TMUX_TMPDIR": str(self.tmux_dir),
            "GLYPH_PORT": str(self.spec.port),
            "GLYPH_HOST": "127.0.0.1",
            "GLYPH_DB": str(self.db_path),
            "GLYPH_HOME": str(self.home),
            "GLYPH_WORKSPACE": str(self.workspace),
            "GLYPH_BENCH_SCRATCH": "1",
            "GLYPH_BENCH_PARENT": str(os.getpid()),
            "PYTHONPATH": str(self.spec.code / "backend"),
            "GLYPH_BENCH_CODE": str(self.spec.code),
        })
        for flag in AUTOSTART_FLAGS:
            env[flag] = "0"
        if self.spec.deadline:
            env["GLYPH_BENCH_DEADLINE"] = f"{self.spec.deadline:.0f}"
        if self.spec.allow_docker:
            if os.environ.get("DOCKER_HOST"):
                env["DOCKER_HOST"] = os.environ["DOCKER_HOST"]
            env["COMPOSE_PROJECT_NAME"] = f"glyph-bench-{self.token}"
        else:
            env["DOCKER_HOST"] = f"unix://{self.spec.root / 'no-docker.sock'}"
        browsers = browsers_path()
        if browsers:
            env["PLAYWRIGHT_BROWSERS_PATH"] = browsers
        keys = os.environ.get("GLYPH_API_KEYS")
        if keys:
            env["GLYPH_API_KEYS"] = keys
        return env

    def prepare_dirs(self) -> None:
        """The directories the scratch writes in, and its HOME's git identity."""
        for d in (self.spec.root, self.home, self.workspace, self.user_home, self.tmux_dir):
            d.mkdir(parents=True, exist_ok=True)
        os.chmod(self.tmux_dir, 0o700)
        (self.user_home / ".gitconfig").write_text(GITCONFIG)
        if self.spec.allow_docker:
            # HOME is the scratch's own, so the docker CLI would not find its plugins (`docker
            # compose` would not exist). Their directories, and nothing else of the runner's
            # docker config: no auths, no credential store.
            (self.user_home / ".docker").mkdir(exist_ok=True)
            (self.user_home / ".docker" / "config.json").write_text(
                json.dumps({"cliPluginsExtraDirs": docker_plugin_dirs()}, indent=1))
        self.bin_dir.mkdir(parents=True, exist_ok=True)
        for name in REFUSED_COMMANDS:
            shim = self.bin_dir / name
            shim.write_text(SHIM)
            shim.chmod(0o755)

    def kill_tmux_dir(self) -> None:
        """Remove the short /tmp socket directory used when the root's path was too long."""
        if self.tmux_dir.parent == Path("/tmp") and self.tmux_dir.name.startswith("glyph-bench-"):
            shutil.rmtree(self.tmux_dir, ignore_errors=True)

    @property
    def tmux_socket(self) -> Path:
        return self.tmux_dir / f"tmux-{os.getuid()}" / "default"

    def kill_tmux(self) -> None:
        """Kill the scratch's private tmux server, and every dev environment it runs. The socket
        is named explicitly and must exist: with TMUX_TMPDIR gone, tmux falls back to
        /tmp/tmux-<uid>/default — the person's own server."""
        if not self.tmux_socket.exists():
            return
        try:
            subprocess.run(["tmux", "-S", str(self.tmux_socket), "kill-server"],
                           env={"PATH": os.environ.get("PATH", "/usr/bin:/bin")},
                           capture_output=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            pass

    def log_tail(self, n: int = 40) -> str:
        try:
            return "\n".join(self.log_path.read_text(errors="replace").splitlines()[-n:])
        except OSError:
            return ""

    # ---- lifecycle ---------------------------------------------------------------------------
    async def boot(self, timeout: float = 90) -> None:
        """Start the server and wait until it answers. On any failure the instance is stopped and
        the error carries the tail of its log."""
        if self.running():
            raise ScratchError("this scratch instance is already running")
        check_port(self.spec.port)
        self.prepare_dirs()
        self._log = open(self.log_path, "ab")
        self.proc = await asyncio.create_subprocess_exec(
            str(self.spec.python), "-c", BOOT, cwd=str(self.spec.code), env=self.env(),
            stdin=asyncio.subprocess.DEVNULL, stdout=self._log, stderr=self._log,
            start_new_session=True)
        self.pgid = procgroup.group_pgid(self.proc)
        try:
            await self._wait_ready(timeout)
        except BaseException as exc:
            await self.stop()
            if isinstance(exc, ScratchError):
                raise ScratchError(f"{exc}\n--- server.log ---\n{self.log_tail()}") from None
            raise

    async def _wait_ready(self, timeout: float) -> None:
        import httpx
        deadline = time.monotonic() + timeout
        async with httpx.AsyncClient(base_url=self.base_url, timeout=2.0) as http:
            while True:
                if self.proc.returncode is not None:
                    raise ScratchError(f"the scratch server exited with {self.proc.returncode} "
                                       f"before answering{self._not_inside()}")
                try:
                    if (await http.get("/api/auth/status")).status_code == 200:
                        return
                except httpx.HTTPError:
                    pass
                if time.monotonic() >= deadline:
                    raise ScratchError(f"the scratch server did not answer on port "
                                       f"{self.spec.port} within {timeout:.0f}s")
                await asyncio.sleep(0.25)

    def _not_inside(self) -> str:
        return ": glyph was imported from a path not inside the code under test" \
            if "not inside" in self.log_tail() else ""

    async def stop(self, timeout: float = 30) -> None:
        """SIGTERM the whole group (a graceful shutdown closes the database), wait, then reap
        whatever is left. Safe to call on every path, any number of times."""
        proc, pgid = self.proc, self.pgid
        try:
            if proc is not None and proc.returncode is None and pgid is not None:
                try:
                    os.killpg(pgid, signal.SIGTERM)
                except (ProcessLookupError, PermissionError):
                    pass
                try:
                    async with asyncio.timeout(timeout):
                        await proc.wait()
                except TimeoutError:
                    procgroup.reap_group(pgid)
                    await proc.wait()
            elif proc is not None and proc.returncode is None:
                proc.kill()
                await proc.wait()
        finally:
            procgroup.reap_group(pgid)      # children the server left behind
            self.kill_tmux()                # and what it ran in tmux, outside every group
            self.kill_tmux_dir()
            if self._log is not None:
                self._log.close()
                self._log = None

    def seed_settings(self, rows: dict[str, str]) -> None:
        """Write settings rows into the scratch database. Only while the server is stopped: a
        running server holds its settings in memory and would write its own back over them."""
        if self.running():
            raise ScratchError("seed a scratch database only while its server is stopped")
        con = sqlite3.connect(self.db_path)
        try:
            con.executemany("INSERT INTO settings (key, value) VALUES (?, ?) "
                            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                            [(str(k), str(v)) for k, v in rows.items()])
            con.commit()
        finally:
            con.close()

    def seed_effort_calibration(self, data: dict[str, dict]) -> None:
        """Write the runner's measured effort levels into the scratch's GLYPH_HOME, so the run does
        not measure them in the background on the server it is being timed on. Only while stopped,
        like the settings; nothing to carry writes nothing."""
        if self.running():
            raise ScratchError("seed a scratch home only while its server is stopped")
        if data:
            self.home.mkdir(parents=True, exist_ok=True)
            (self.home / "effort_calibration.json").write_text(json.dumps(data, indent=1, sort_keys=True))

    async def prepare(self, model_rows: dict[str, str], timeout: float = 90,
                      effort_calibration: dict[str, dict] | None = None) -> None:
        """Boot → stop → seed → boot. The code under test creates its own schema first, so the
        seed fits whatever schema that code has."""
        await self.boot(timeout)
        await self.stop()
        self.seed_settings(model_rows)
        self.seed_effort_calibration(effort_calibration or {})
        await self.boot(timeout)
