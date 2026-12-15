"""Throwaway multi-repository fixtures for the whole-system tests (a helper module, not a test file).

Every repository is a real git repo under `tmp_path`; every process is a Python stdlib script run
with `sys.executable`, binds port 0 and prints the address it got, and carries `--marker <MARKER>` in
its argv so a test can prove none outlived the run (`leftover`). Nothing here names a product: the
parts are `api`, `site` and `worker`.
"""
from __future__ import annotations

import asyncio
import hashlib
import shlex
import subprocess
import sys
from pathlib import Path

PY = shlex.quote(sys.executable)

_GIT = ["git", "-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid",
        "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", "-c", "init.defaultBranch=main"]


def git(root, *args: str) -> str:
    return subprocess.run([*_GIT, "-C", str(root), *args], check=True, capture_output=True,
                          text=True).stdout


def _write(root: Path, files: dict[str, str | None]) -> None:
    for rel, text in files.items():
        p = Path(root) / rel
        if text is None:
            if p.exists():
                p.unlink()
            continue
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)


def make_repo(root, files: dict[str, str]) -> str:
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    git(root, "init", "-q", "-b", "main")
    _write(root, files)
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "init")
    return git(root, "rev-parse", "HEAD").strip()


def commit(root, files: dict[str, str | None], msg: str = "change") -> str:
    _write(Path(root), files)
    git(root, "add", "-A")
    git(root, "commit", "-q", "--allow-empty", "-m", msg)
    return git(root, "rev-parse", "HEAD").strip()


def marker_for(tmp_path) -> str:
    return "glyphwhole" + hashlib.sha1(str(tmp_path).encode()).hexdigest()[:12]


ROUTER = '''"""A tiny stdlib router: `@app.get(path)` over http.server."""
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class App:
    def __init__(self):
        self.routes = {}

    def get(self, path):
        def deco(fn):
            self.routes[path] = fn
            return fn
        return deco

    def serve(self):
        routes = self.routes

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                fn = routes.get(self.path.split("?")[0])
                if fn is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                body = json.dumps(fn()).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, fmt, *args):
                print("request " + (fmt % args), flush=True)

        srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        print(f"listening on http://127.0.0.1:{srv.server_address[1]}", flush=True)
        srv.serve_forever()


app = App()
'''


def api_server(routes=("/api/jobs",), payload: str = '{"jobs": [1, 2]}') -> str:
    lines = ["import sys", "from router import app", ""]
    for i, path in enumerate(routes):
        lines += [f'@app.get("{path}")', f"def route_{i}():", f"    return {payload}", ""]
    lines += ['if __name__ == "__main__":', "    app.serve()", ""]
    return "\n".join(lines)


def api_files(marker: str, *, routes=("/api/jobs",), payload: str = '{"jobs": [1, 2]}') -> dict:
    cmd = f"{PY} server.py --marker {marker}"
    return {
        "router.py": ROUTER,
        "server.py": api_server(routes, payload),
        "Procfile": f"web: {cmd}\n",
        # The start is repeated here because a declared entry with no `start` (and no stand-in)
        # replaces the detected command with nothing — the dev plan's rule, unchanged.
        ".glyph/dev-env.yaml": (f"services:\n  - name: web\n    start: {cmd}\n"
                                "    ready: {log: \"listening on\", timeout: 10}\n"),
    }


def api_repo(root, marker: str, *, routes=("/api/jobs",), payload: str = '{"jobs": [1, 2]}') -> str:
    make_repo(root, api_files(marker, routes=routes, payload=payload))
    return str(root)


CLIENT = '''import json
import urllib.request


def get(url):
    with urllib.request.urlopen(url, timeout=5) as r:
        return r.status, json.loads(r.read())
'''

SITE_SERVER = '''import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"site")

    def log_message(self, fmt, *args):
        pass


srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
print(f"listening on http://127.0.0.1:{srv.server_address[1]}", flush=True)
srv.serve_forever()
'''


def seam_script(path: str = "/api/jobs", expect: str = '{"jobs": [1, 2]}') -> str:
    fn = "load" if path == "/api/jobs" else "load_" + path.strip("/").replace("/", "_")
    return f'''import os
import sys

import main

try:
    status, body = main.{fn}(os.environ["GLYPH_PRODUCER_URL"])
except Exception as e:
    print(f"seam failed: {{e}}")
    sys.exit(1)
print("got", status, body)
sys.exit(0 if status == 200 and body == {expect} else 1)
'''


def site_main(paths=("/api/jobs",)) -> str:
    lines = ["import client", ""]
    for p in paths:
        fn = "load" if p == "/api/jobs" else "load_" + p.strip("/").replace("/", "_")
        lines += [f"def {fn}(base):", f'    return client.get(f"{{base}}{p}")', ""]
    return "\n".join(lines)


def seam_yaml(name: str, seam: str, script: str, extra: str = "") -> str:
    return f"name: {name}\nseam: {seam}\nrun: {PY} {script}\n{extra}"


def site_files(marker: str, *, paths=("/api/jobs",), seams: bool = True) -> dict:
    files = {
        "client.py": CLIENT,
        "main.py": site_main(paths),
        "site_server.py": SITE_SERVER,
        "Procfile": f"web: {PY} site_server.py --marker {marker}\n",
    }
    if seams:
        files["seam_jobs.py"] = seam_script(paths[0])
        files[".glyph/seams/jobs.yaml"] = seam_yaml("jobs list", f"GET {paths[0]}", "seam_jobs.py")
    return files


def site_repo(root, marker: str, *, paths=("/api/jobs",), seams: bool = True) -> str:
    make_repo(root, site_files(marker, paths=paths, seams=seams))
    return str(root)


NEEDS_LICENCE = '''import sys
print("booting", flush=True)
print("licence server not reachable", flush=True)
sys.exit(1)
'''

FAKE_WORKER = '''import sys
import time
print("ready for work", flush=True)
while True:
    time.sleep(1)
'''

WHY = "the real worker needs a licensed program a test machine does not have"


def stand_in_yaml(marker: str) -> str:
    return ("services:\n  - name: worker\n    stand_in:\n"
            f"      start: {PY} fake_worker.py --marker {marker}\n"
            "      ready: {log: \"ready for work\", timeout: 10}\n"
            f"      why: {WHY}\n")


def worker_files(marker: str, *, stand_in: bool) -> dict:
    files = {
        "needs_licence.py": NEEDS_LICENCE,
        "fake_worker.py": FAKE_WORKER,
        "Procfile": f"worker: {PY} needs_licence.py --marker {marker}\n",
    }
    if stand_in:
        files[".glyph/dev-env.yaml"] = stand_in_yaml(marker)
    return files


def worker_repo(root, marker: str, *, stand_in: bool) -> str:
    make_repo(root, worker_files(marker, stand_in=stand_in))
    return str(root)


def system(tmp_path, *, stand_in: bool = True, worker: bool = True) -> list[tuple[str, str]]:
    """api + site (+ worker): the parts list a project would hand the runner."""
    m = marker_for(tmp_path)
    parts = [("api", api_repo(tmp_path / "api", m)), ("site", site_repo(tmp_path / "site", m))]
    if worker:
        parts.append(("worker", worker_repo(tmp_path / "worker", m, stand_in=stand_in)))
    return parts


def leftover(marker: str) -> list[str]:
    out = subprocess.run(["ps", "-eo", "pid,command"], capture_output=True, text=True).stdout
    return [ln.strip() for ln in out.splitlines() if marker in ln]


def snapshot(root) -> dict:
    """What must not change in a person's checkout: status, HEAD, refs, worktrees, the file list."""
    files = sorted(str(p.relative_to(root)) for p in Path(root).rglob("*")
                   if ".git" not in p.relative_to(root).parts)
    return {"status": git(root, "status", "--porcelain", "--ignored"),
            "head": git(root, "rev-parse", "HEAD"),
            "refs": git(root, "for-each-ref"),
            "worktrees": git(root, "worktree", "list", "--porcelain"),
            "files": files}


class Commands:
    """A real `run_command` (argv, cwd) -> stdout that records every argv and refuses tmux and
    docker outright — a test run must never reach either."""

    def __init__(self, fake: dict | None = None):
        self.calls: list[list[str]] = []
        self.fake = fake or {}

    async def __call__(self, argv, cwd, timeout: float = 30):
        argv = [str(a) for a in argv]
        self.calls.append(argv)
        for prefix, answer in self.fake.items():
            if tuple(argv[:len(prefix)]) == prefix:
                return answer(argv) if callable(answer) else answer
        if argv and argv[0] in ("tmux", "docker"):
            raise AssertionError(f"a test run reached {argv[0]}: {argv}")
        proc = await asyncio.create_subprocess_exec(*argv, cwd=cwd or None,
                                                    stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.DEVNULL)
        async with asyncio.timeout(timeout):
            out, _ = await proc.communicate()
        return (out or b"").decode("utf-8", "replace")


async def smoke(url: str) -> dict:
    from glyph.improve.smoke import http_boot_smoke
    return await http_boot_smoke(url)
