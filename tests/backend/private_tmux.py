"""A private tmux server for a test — never the person's default one (conftest `_tmux_names_its_socket`
refuses any tmux a test spawns without `-S`)."""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import uuid

from glyph.devenv.tmux import session_name


class PrivateTmux:
    """One test's own tmux server, and a unique project id per call.

    Every call names the server's socket with `-S` — never the person's default server
    (`/tmp/tmux-$UID/default`, where Glyph's own dev environments live), and never by TMUX_TMPDIR
    alone, which silently falls back to that default when its directory is gone (memory
    tmux-tmpdir-falls-back-to-default). `-f /dev/null`: the person's ~/.tmux.conf is not this test's
    configuration. One server per TEST, not per module: under `-n auto` the module's tests run on
    several workers at once, and a shared server is shared state.

    The socket lives in a short directory under /tmp: a Unix socket path is capped at 104 bytes on
    macOS, and pytest's tmp_path is longer than that."""

    def __init__(self) -> None:
        self.dir = tempfile.mkdtemp(prefix="gtx-", dir="/tmp")
        self.socket = os.path.join(self.dir, "s")
        self.created: list[str] = []

    def __call__(self, label: str) -> str:
        project_id = f"{label}-{os.getpid()}-{uuid.uuid4().hex[:8]}"
        self.created.append(session_name(project_id))
        return project_id

    def argv(self, argv: list[str]) -> list[str]:
        """A tmux argv as the product builds it (`["tmux", <command>, ...]`), sent to this server."""
        if argv and argv[0] == "tmux":
            return ["tmux", "-S", self.socket, "-f", "/dev/null", *argv[1:]]
        return list(argv)

    def run(self, argv: list[str], **kw) -> subprocess.CompletedProcess:
        return subprocess.run(self.argv(argv), **kw)

    async def run_command(self, argv, cwd):
        """The production `run_command` contract, in miniature: stdout only, stderr discarded, no
        returncode check — so a tmux failure comes back as `""` rather than raising, exactly as
        `server._run_command` hands it to the runner. A spawn failure raises."""
        import asyncio
        proc = await asyncio.create_subprocess_exec(
            *self.argv(argv), cwd=cwd, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL)
        out, _ = await proc.communicate()
        return out.decode()

    def close(self) -> None:
        # kill-server ends every session on it, and the pane processes with them (SIGHUP). Only
        # ever this socket: when it is already gone there is nothing to kill, and no fallback.
        if os.path.exists(self.socket):
            subprocess.run(["tmux", "-S", self.socket, "kill-server"], capture_output=True)
        shutil.rmtree(self.dir, ignore_errors=True)

    def wrap(self, run_command):
        """`run_command` (argv, cwd, ...) with every tmux argv sent to this server — for a real
        runner a test hands the product, or the server's own `_run_command`."""
        async def routed(argv, cwd, *a, **kw):
            return await run_command(self.argv(argv), cwd, *a, **kw)
        return routed

    def route_server(self, monkeypatch) -> None:
        """The server's own `_run_command` (and so `_tmux_optional_run_command`, which calls it) sends
        tmux here for the rest of the test."""
        from glyph import server
        monkeypatch.setattr(server, "_run_command", self.wrap(server._run_command))
