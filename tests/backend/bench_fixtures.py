"""Fixtures for the benchmark-runner tests: a FAKE source database full of sentinel secrets, and
throwaway git repositories. Nothing here reads ~/.glyph or a real project."""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
from pathlib import Path

SENTINEL = "SENTINEL-SECRET-4b1d"

#: Every place a secret lives in a source database, each carrying a distinct sentinel.
SECRET_SETTINGS = {
    "llm_api_key": f"{SENTINEL}-primary",
    "llm_brave_api_key": f"{SENTINEL}-brave",
    "llm_image_gen_api_key": f"{SENTINEL}-image",
    "llm_mail_app_password": f"{SENTINEL}-mail",
    "llm_github_bot_token": f"{SENTINEL}-github",
    "llm_auth_password_hash": f"{SENTINEL}-hash",
}


def git(cwd, *args, check=True) -> str:
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, env=env)
    if check and r.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {r.stderr}")
    return r.stdout.strip()


def make_repo(path: Path, files: dict[str, str] | None = None, origin: str | None = None) -> Path:
    """A throwaway git repository with one commit."""
    path.mkdir(parents=True, exist_ok=True)
    git(path, "init", "-q", "-b", "main")
    for name, text in (files or {"README.md": "hello\n"}).items():
        f = path / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "init")
    if origin:
        git(path, "remote", "add", "origin", origin)
    return path


def build_source_db(path: Path, *, parts: list[tuple[str, str]] = (), project_root: str = "",
                    project_name: str = "Proj", extra_projects: list[tuple[str, str]] = (),
                    model: str = "test-model", base_url: str = "http://127.0.0.1:9/v1") -> str:
    """A source database with the real schema, model settings, and a secret in every place Glyph
    keeps one. Returns the project's id."""
    from glyph.persistence.db import Database

    async def go() -> str:
        db = await Database.connect(str(path))
        try:
            await db.set_setting("llm_base_url", base_url)
            await db.set_setting("llm_model", model)
            await db.set_setting("llm_utility_model", "util-model")
            await db.set_setting("llm_temperature", "0.3")
            await db.set_setting("ctx_window_test-model", "32768")
            await db.set_setting("ctx_learned_test-model", "30000")
            await db.set_setting("ctx_provenance_v1", "1")
            await db.set_setting("llm_model_servers", json.dumps([
                {"id": "primary", "name": "Primary", "base_url": base_url,
                 "api_key": f"{SENTINEL}-primary", "parallel": 2, "kv_pool": 100000},
                {"id": "mac", "name": "Mac", "base_url": "http://127.0.0.1:10/v1",
                 "api_key": f"{SENTINEL}-mac", "parallel": 1, "kv_pool": None,
                 # a field a later version might add: copied by allowlist, it never is
                 "headers": {"Authorization": f"Bearer {SENTINEL}-header"}},
                {"id": "free", "name": "Free",
                 "base_url": f"http://user:{SENTINEL}-userinfo@127.0.0.1:11/v1",
                 "api_key": "", "parallel": 1}]))
            await db.set_setting("llm_searxng_url", f"http://u:{SENTINEL}-searx@127.0.0.1:12")
            for k, v in SECRET_SETTINGS.items():
                await db.set_setting(k, v)
            await db.create_project("p1", project_name, "a role", project_root)
            await db.set_project_goal("p1", "the goal")
            await db.set_project_reasoning_effort("p1", "high")
            await db.set_project_preview_url("p1", f"http://u:{SENTINEL}-preview@example.invalid")
            await db.set_project_surfaces("p1", json.dumps({
                "surfaces": [{"name": "site", "url": "http://example.invalid"}],
                "accounts": [{"surface": "site", "username": "u",
                              "password": f"{SENTINEL}-surface"}]}))
            await db.set_project_var("p1", "DB_PASSWORD", f"{SENTINEL}-var", secret=True)
            for i, (name, root) in enumerate(parts):
                await db.create_part("p1", name, root, repo_slug=f"org/{name}",
                                     kind="backend", is_default=(i == len(parts) - 1))
            for pid, name in extra_projects:
                await db.create_project(pid, name)
            return "p1"
        finally:
            await db.close()
    return asyncio.run(go())


def walk_values(obj):
    """Every scalar inside a nested structure (dataclasses included)."""
    import dataclasses
    if dataclasses.is_dataclass(obj):
        yield from walk_values(dataclasses.asdict(obj))
    elif isinstance(obj, dict):
        for k, v in obj.items():
            yield k
            yield from walk_values(v)
    elif isinstance(obj, (list, tuple, set, frozenset)):
        for v in obj:
            yield from walk_values(v)
    else:
        yield obj


class StubModelServer:
    """An in-process OpenAI-compatible model server on a free loopback port. Every chat completion
    is answered with `reply(request_json)`: a str is plain content, a (name, arguments) tuple is one
    tool call (streamed when asked). Nothing real is ever contacted. Records each request's path and Authorization header."""

    def __init__(self, reply=None, model: str = "stub-model"):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        self.model = model
        self.reply = reply or (lambda req: "STUB ANSWER: nothing to change.")
        self.requests: list[dict] = []
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _json(self, code, obj):
                data = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                stub.requests.append({"path": self.path, "auth": self.headers.get("Authorization")})
                if self.path.rstrip("/").endswith("/models"):
                    return self._json(200, {"object": "list", "data": [
                        {"id": stub.model, "object": "model", "max_model_len": 32768}]})
                return self._json(404, {"error": "not found"})

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                stub.requests.append({"path": self.path, "auth": self.headers.get("Authorization"),
                                      "body": body})
                if not self.path.rstrip("/").endswith("/chat/completions"):
                    return self._json(404, {"error": "not found"})
                got = stub.reply(body)
                base = {"id": "chatcmpl-stub", "object": "chat.completion", "created": 0,
                        "model": body.get("model") or stub.model}
                usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
                if isinstance(got, tuple):          # (tool name, arguments): one tool call
                    call = {"id": "call_stub", "type": "function",
                            "function": {"name": got[0], "arguments": json.dumps(got[1])}}
                    message, delta, finish = ({"role": "assistant", "content": None,
                                               "tool_calls": [call]},
                                              {"role": "assistant",
                                               "tool_calls": [{"index": 0, **call}]}, "tool_calls")
                else:
                    message = {"role": "assistant", "content": got}
                    delta, finish = message, "stop"
                if not body.get("stream"):
                    return self._json(200, {**base, "choices": [{
                        "index": 0, "finish_reason": finish, "message": message}], "usage": usage})
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                chunk = {**base, "object": "chat.completion.chunk"}
                for piece in (
                        {"choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
                        {"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]},
                        {"choices": [], "usage": usage}):
                    self.wfile.write(f"data: {json.dumps({**chunk, **piece})}\n\n".encode())
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}/v1"
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()
