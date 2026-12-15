"""The container's run-server refuses clients that are not Glyph — measured on the real server.

The container runs Playwright's `run-server` on its own 127.0.0.1 with Glyph's secret `--path`, behind
a plain TCP forwarder (socat) on the published port. This test runs the SAME server from the host's
Playwright driver, the same way, behind a Python stand-in for socat, and knocks on it the way a
hostile web page or program would. Nothing here makes a connection the server accepts, so no browser
is ever launched: every request below is refused before run-server would start one.
"""
from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import time

import pytest

from glyph import config
from glyph.tools import browser_container as bc


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def _forward(listen_port: int, target_port: int):
    """What socat does in the container: bytes both ways, headers untouched."""
    async def pipe(r, w):
        try:
            while data := await r.read(65536):
                w.write(data)
                await w.drain()
        except Exception:
            pass
        finally:
            w.close()

    async def handle(cr, cw):
        try:
            sr, sw = await asyncio.open_connection("127.0.0.1", target_port)
        except OSError:
            cw.close()
            return
        await asyncio.gather(pipe(cr, sw), pipe(sr, cw))
    return await asyncio.start_server(handle, "127.0.0.1", listen_port)


async def _raw(port: int, request: str) -> str:
    r, w = await asyncio.open_connection("127.0.0.1", port)
    w.write(request.encode())
    await w.drain()
    try:
        async with asyncio.timeout(5):
            data = await r.read(4096)
    finally:
        w.close()
    return data.decode("latin-1")


def _upgrade(path: str, origin: str | None = None, host: str = "127.0.0.1:8891") -> str:
    lines = [f"GET {path} HTTP/1.1", f"Host: {host}", "Upgrade: websocket", "Connection: Upgrade",
             "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==", "Sec-WebSocket-Version: 13",
             # A browser's user agent: run-server's version check lets it through (not Playwright/).
             "User-Agent: Mozilla/5.0"]
    if origin:
        lines.append(f"Origin: {origin}")
    return "\r\n".join(lines) + "\r\n\r\n"


@pytest.fixture
async def guarded_server(monkeypatch, tmp_path):
    from playwright._impl._driver import compute_driver_executable
    node, cli = compute_driver_executable()
    if not (os.path.exists(node) and os.path.exists(cli)):
        pytest.skip("the Playwright driver is not installed")
    monkeypatch.setattr(config, "GLYPH_HOME", str(tmp_path / "home"))
    secret = bc.secret_path()
    inner, outer = _free_port(), _free_port()
    proc = subprocess.Popen([node, cli, "run-server", "--port", str(inner), "--host", "127.0.0.1",
                             "--path", secret, "--max-clients", "1"],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    fwd = await _forward(outer, inner)
    try:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            try:
                reply = await _raw(outer, f"GET /json HTTP/1.1\r\nHost: 127.0.0.1:{outer}\r\n\r\n")
                if " 200 " in reply.split("\r\n", 1)[0]:
                    break
            except OSError:
                pass
            await asyncio.sleep(0.2)
        else:
            pytest.fail("run-server did not come up")
        monkeypatch.setattr(config, "AGENT_BROWSER_PORT", str(outer))
        yield outer, secret
    finally:
        fwd.close()
        proc.kill()
        proc.wait(timeout=10)


async def test_glyph_itself_recognises_its_server_through_the_forwarder(guarded_server):
    # The forwarder's port differs from run-server's: the Host check compares names, not ports.
    port, secret = guarded_server
    reply = await _raw(port, f"GET /json HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n\r\n")
    assert json.loads(reply.split("\r\n\r\n", 1)[1]) == {"wsEndpointPath": secret}
    assert await bc.answering() is True


async def test_a_client_without_the_secret_path_is_refused(guarded_server):
    port, _ = guarded_server
    for path in ("/", "/?browser=chromium", "/wrong-path"):
        reply = await _raw(port, _upgrade(path))
        assert reply.startswith("HTTP/1.1 400"), (path, reply[:80])


async def test_a_web_page_is_refused_even_with_the_path(guarded_server):
    # A page in Safari, or in the container's own Chromium, sends its Origin with the upgrade.
    port, secret = guarded_server
    reply = await _raw(port, _upgrade(secret, origin="https://evil.example"))
    assert reply.startswith("HTTP/1.1 403"), reply[:80]


async def test_a_dns_rebinding_page_cannot_read_the_path(guarded_server):
    port, _ = guarded_server
    reply = await _raw(port, f"GET /json HTTP/1.1\r\nHost: evil.example:{port}\r\n\r\n")
    assert reply.startswith("HTTP/1.1 403"), reply[:80]


async def test_another_installs_key_does_not_count_as_ours(guarded_server, monkeypatch, tmp_path):
    monkeypatch.setattr(config, "GLYPH_HOME", str(tmp_path / "another-install"))
    assert await bc.answering() is False and bc.last_probe == "foreign"
