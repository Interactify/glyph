"""The live proof of the agent's container browser — run only when Docker answers AND the image is
already built. It never builds: a build is a download, and a test run must not start one.

It runs its OWN container (`glyph-agent-browser-test-<pid>`, on a free port) and removes only that
one. The person's containers (`glyph-agent-browser`, `glyph-search-browser`, `glyph-searxng`) are
never touched. Nothing launches a browser on the host: `BrowserType.launch` is spied on and fails the
test if called. The only Chromium is the container's, on its virtual display.

To build the image once (it is what Glyph builds at boot):
    docker build --build-arg PLAYWRIGHT_VERSION=<host playwright> -t <image_ref()> agent-browser
"""
from __future__ import annotations

import asyncio
import base64
import os
import socket
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from glyph import config
from glyph.tools import browser_container as bc

pytestmark = pytest.mark.container_browser

BUILD_HINT = ("docker build --build-arg PLAYWRIGHT_VERSION={v} -t {ref} agent-browser "
              "(from the repository root)")


def _docker_ok(args: list[str]) -> bool:
    try:
        return subprocess.run(args, capture_output=True, timeout=15).returncode == 0
    except Exception:
        return False


def _skip_unless_ready() -> str:
    ref = bc.image_ref()
    if not _docker_ok(["docker", "info"]):
        pytest.skip("Docker is not running — the live container-browser check needs it")
    if not _docker_ok(["docker", "image", "inspect", ref]):
        pytest.skip(f"the agent-browser image {ref} is not built; this test never builds it. "
                    f"Build it with: {BUILD_HINT.format(v=bc.playwright_version(), ref=ref)}")
    return ref


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
FILE_BYTES = b"GLYPH-DOWNLOAD-" + os.urandom(16).hex().encode()


class _Site(BaseHTTPRequestHandler):
    """A dev server on the host's loopback, as the person's would be."""
    received: dict = {}

    def log_message(self, *a):
        pass

    def _send(self, body: bytes, ctype="text/html", headers=()):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/set":
            self._send(b"<title>set</title><p>cookie set</p>", headers=[("Set-Cookie", "who=A; Path=/")])
        elif path == "/echo":
            self._send(b"<title>echo</title><p id=c></p>"
                       b"<script>document.getElementById('c').textContent='cookie=['+document.cookie+']'</script>")
        elif path == "/login":
            self._send(b"<title>login</title><form method=post action=/login>"
                       b"<input type=email name=email><input type=password name=pw>"
                       b"<button>Sign in</button></form>")
        elif path == "/files":
            self._send(b"<title>files</title><img src=/img.png alt=pic width=20 height=20>"
                       b"<a href=/file.bin download=file.bin>get the file</a>"
                       b"<form method=post action=/upload enctype=multipart/form-data>"
                       b"<input type=file name=f onchange='this.form.submit()'></form>")
        elif path == "/styled":
            self._send(b"<title>styled</title><form method=post action=/upload2 enctype=multipart/form-data>"
                       b"<input id=f type=file name=f style='display:none' onchange='this.form.submit()'>"
                       b"<button type=button onclick=\"document.getElementById('f').click()\">Attach</button></form>")
        elif path == "/file.bin":
            self._send(FILE_BYTES, "application/octet-stream",
                       [("Content-Disposition", "attachment; filename=file.bin")])
        elif path == "/img.png":
            self._send(PNG, "image/png")
        else:
            self._send(b"<title>home</title><p>home</p>")

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        _Site.received[self.path] = body
        self._send(b"<title>posted</title><p>thanks</p>")


def _index(elements, needle):
    for el in elements:
        blob = " ".join(str(v) for v in el.values()).lower()
        if needle in blob:
            return el["index"]
    raise AssertionError(f"no element matching {needle!r} in {elements}")


async def test_the_container_browser_is_isolated_reaches_the_host_and_sees(monkeypatch, tmp_path):
    ref = _skip_unless_ready()
    from playwright.async_api import BrowserType

    from glyph.knowledge.surfaces import Account
    from glyph.tools.browser import BrowserArgs, BrowserTool

    launches: list = []

    async def no_launch(self, *a, **k):
        launches.append(k)
        raise AssertionError("a browser was launched on the host")
    monkeypatch.setattr(BrowserType, "launch", no_launch)

    name = f"glyph-agent-browser-test-{os.getpid()}"
    port = _free_port()
    monkeypatch.setattr(config, "AGENT_BROWSER_PORT", str(port))
    monkeypatch.setattr(config, "AGENT_BROWSER_CONTAINER", name)
    monkeypatch.setattr(config, "AGENT_BROWSER_AUTOSTART", True)
    monkeypatch.setattr(bc, "_inflight", None)
    monkeypatch.setattr(bc, "schedule_start", lambda: None)   # never a start of the real container
    # No restart policy: a test killed before its `finally` must not leave a container Docker brings
    # back on every restart. And any such leftover from an earlier killed run is removed first — the
    # test-only prefix makes that safe (the person's containers never carry it).
    monkeypatch.setattr(bc, "RESTART_POLICY", [])
    stale = subprocess.run(["docker", "ps", "-a", "--filter", "name=^glyph-agent-browser-test-",
                            "--format", "{{.Names}}"], capture_output=True, text=True, timeout=30)
    for old in stale.stdout.split():
        if old.startswith("glyph-agent-browser-test-"):
            subprocess.run(["docker", "rm", "-f", old], capture_output=True, timeout=60)

    async def never_builds(args):
        assert args[:2] != ["docker", "build"], "the live test must never build the image"
        assert name in args or args[:2] in (["docker", "info"], ["docker", "image"]), args
        return await bc._docker(args)

    _Site.received = {}
    site = ThreadingHTTPServer(("127.0.0.1", 0), _Site)
    threading.Thread(target=site.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{site.server_address[1]}"

    project = tmp_path / "project"
    project.mkdir()
    (project / "site").mkdir()
    (project / "site" / "index.html").write_text(
        "<title>project page</title><link rel=stylesheet href=style.css>"
        "<p id=p>from the project folder</p>"
        "<script>fetch('/.env').then(r => document.title += ' env=' + r.status)</script>")
    (project / "site" / "style.css").write_text("#p { color: rgb(1, 2, 3) }")
    (project / ".env").write_text("SECRET=never")
    upload_bytes = b"UPLOAD-" + os.urandom(8).hex().encode()
    (project / "up.txt").write_bytes(upload_bytes)

    account = Account(name="dev", username="tester@example.com", password="pw-" + os.urandom(4).hex(),
                      sign_in_url=f"{base}/login")
    a = BrowserTool(vision=True, accounts=[account])
    b = BrowserTool()
    a.base_dir = b.base_dir = str(project)
    try:
        assert image_ref_matches(ref)
        assert await bc.ensure_agent_browser(run=never_builds) in ("created", "started")
        for _ in range(120):
            if await bc.answering():
                break
            await asyncio.sleep(0.5)
        assert await bc.answering(), "the test container never answered"

        # (a) the host's loopback, through expose_network
        res = await a.run(BrowserArgs(action="navigate", url=f"{base}/set"))
        assert res["ok"] is True, res
        assert a.browser_mode == "container"

        # (b) another tool, another Chromium: no cookie of A's
        res_b = await b.run(BrowserArgs(action="navigate", url=f"{base}/echo"))
        assert b.browser_mode == "container"
        assert "cookie=[]" in res_b["text"], res_b["text"]
        res_a = await a.run(BrowserArgs(action="navigate", url=f"{base}/echo"))
        assert "who=A" in res_a["text"]

        # (c) sign-in types the stored credential into the host's page
        res = await a.run(BrowserArgs(action="sign_in", account="dev"))
        assert res["ok"] is True, res
        posted = _Site.received.get("/login", b"")
        assert b"tester%40example.com" in posted or b"tester@example.com" in posted

        # (d) a screenshot reaches the vision path, and its file is on the host
        res = await a.run(BrowserArgs(action="screenshot"))
        png = base64.b64decode(res["screenshot_b64"])
        assert png[:8] == b"\x89PNG\r\n\x1a\n" and len(png) > 1024
        assert os.path.exists(res["path"])

        # (e) an upload of a project file arrives with the same bytes
        res = await a.run(BrowserArgs(action="navigate", url=f"{base}/files"))
        assert res["ok"] is True, res
        # By its type: `_index(..., "file")` matched the "get the file" DOWNLOAD link first, and an
        # upload to a link waits for a chooser that never opens.
        file_input = next(e["index"] for e in res["elements"] if e.get("type") == "file")
        res = await a.run(BrowserArgs(action="upload", element_index=file_input, path="up.txt"))
        assert res["ok"] is True, res
        for _ in range(40):
            if "/upload" in _Site.received:
                break
            await asyncio.sleep(0.25)
        assert upload_bytes in _Site.received.get("/upload", b"")

        # (e2) a styled button that opens the chooser from script: the `filechooser` event does
        # arrive from the container's remote, headful Chromium
        res = await a.run(BrowserArgs(action="navigate", url=f"{base}/styled"))
        btn = _index(res["elements"], "attach")
        res = await a.run(BrowserArgs(action="upload", element_index=btn, path="up.txt"))
        assert res["ok"] is True, res
        for _ in range(40):
            if "/upload2" in _Site.received:
                break
            await asyncio.sleep(0.25)
        assert upload_bytes in _Site.received.get("/upload2", b"")

        # (f) a click download is saved into the project
        res = await a.run(BrowserArgs(action="navigate", url=f"{base}/files"))
        link = _index(res["elements"], "get the file")
        res = await a.run(BrowserArgs(action="download", element_index=link, path="got.bin"))
        assert res["ok"] is True, res
        assert (project / res["saved_to"]).read_bytes() == FILE_BYTES

        # (g) a download by url goes through context.request to the host's loopback
        await a.run(BrowserArgs(action="images"))
        res = await a.run(BrowserArgs(action="download", url=f"{base}/img.png", path="pic.png"))
        assert res["ok"] is True, ("context.request did not reach the host's loopback — Task 3's "
                                   f"contingency (fetch through the page) is needed: {res}")
        assert (project / res["saved_to"]).read_bytes() == PNG

        # (h) closing A leaves B's browser working
        await a.close()
        res = await b.run(BrowserArgs(action="read"))
        assert res["ok"] is True and "cookie=" in res["text"]

        # (j) a project file opens on its own address, loads its folder, and cannot read .env
        res = await b.run(BrowserArgs(action="navigate", url=(project / "site" / "index.html").as_uri()))
        assert res["ok"] is True, res
        assert res["opened_as"].startswith("http://project.glyph.localhost/")
        assert "from the project folder" in res["text"]
        await asyncio.sleep(1)
        color = await b._page.evaluate("getComputedStyle(document.getElementById('p')).color")
        assert color == "rgb(1, 2, 3)"                       # its stylesheet came through the route
        title = await b._page.title()
        assert "env=403" in title or "env=404" in title, title   # never 200

        # (k) a web page cannot drive the container browser, even knowing the path
        r, w = await asyncio.open_connection("127.0.0.1", port)
        w.write((f"GET {bc.secret_path()} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\n"
                 "Connection: Upgrade\r\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n"
                 "Sec-WebSocket-Version: 13\r\nOrigin: https://example.com\r\n\r\n").encode())
        await w.drain()
        reply = (await r.read(200)).decode("latin-1")
        w.close()
        assert reply.startswith("HTTP/1.1 403"), reply

        # (i) nothing launched on the host
        assert launches == []
    finally:
        for t in (a, b):
            try:
                await t.close()
            except Exception:
                pass
        site.shutdown()
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=60)


def image_ref_matches(ref: str) -> bool:
    """The container is started from the image the skip check found, not a rebuilt one."""
    return bc.image_ref() == ref
