"""Best-effort autostart of the local SearXNG search container.

Glyph depends on web search, which talks to a SearXNG Docker container. On startup we
bring it up if we can — idempotently and WITHOUT ever blocking boot or launching Docker
Desktop. If the daemon is down we just log and move on; the search tool already shows a
clear "start Docker" message until it's reachable.
"""
from __future__ import annotations

import asyncio
import os

from glyph import config


async def _docker(args: list[str]) -> tuple[int, str]:
    """Run a docker command, returning (returncode, combined output). Never raises."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        )
        out, _ = await proc.communicate()
        return proc.returncode or 0, (out or b"").decode("utf-8", "replace")
    except FileNotFoundError:
        return 127, "docker not installed"
    except Exception as exc:  # never let autostart crash the caller
        return 1, str(exc)


async def ensure_searxng(run=None) -> str:
    """Idempotently ensure the SearXNG container is running. Returns a status string:
    'disabled' | 'docker-down' | 'started' | 'created' | 'error'. `run` is an injectable
    async runner (args) -> (returncode, output) so the logic is testable without Docker."""
    if not config.SEARXNG_AUTOSTART:
        return "disabled"
    if (refused := config.reserved_port_refusal(config.SEARXNG_PORT, "SearXNG (GLYPH_SEARXNG_PORT)")):
        print(f"Glyph: {refused}.")
        return "error"
    run = run or _docker

    rc, _ = await run(["docker", "info"])
    if rc != 0:
        print("Glyph: Docker is not running — SearXNG (web search) cannot be started. "
              "Start Docker and Glyph will bring it up automatically next time (or run "
              f"`docker start {config.SEARXNG_CONTAINER}`).")
        return "docker-down"

    rc, _ = await run(["docker", "start", config.SEARXNG_CONTAINER])
    if rc == 0:
        return "started"

    cfg_dir = os.path.join(config.GLYPH_ROOT, "searxng")
    rc, out = await run([
        "docker", "run", "-d", "--name", config.SEARXNG_CONTAINER,
        # Loopback only: nothing else on the network may use this machine's search engine.
        "-p", f"127.0.0.1:{config.SEARXNG_PORT}:8080",
        "-v", f"{cfg_dir}:/etc/searxng",
        config.SEARXNG_IMAGE,
    ])
    if rc == 0:
        return "created"
    print(f"Glyph: could not start the SearXNG container: {out.strip()[:300]}")
    return "error"
