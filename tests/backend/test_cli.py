import json
import argparse

import httpx
import pytest

from glyph import cli
from glyph.cli import format_event


def _stub_client(monkeypatch, handler):
    """Point cli._client at an httpx.Client backed by a MockTransport, and
    pretend the server is up so require_server() passes."""
    monkeypatch.setattr(cli, "server_up", lambda: True)
    monkeypatch.setattr(
        cli, "_client",
        lambda: httpx.Client(base_url=cli.BASE, transport=httpx.MockTransport(handler)),
    )


def test_format_run_started_includes_model():
    line = format_event({"type": "run_started", "task": "do X", "model": "qwen"})
    assert "do X" in line and "qwen" in line


def test_format_tool_result_shows_mark_and_duration():
    line = format_event({"type": "tool_call_result", "tool": "shell", "ok": True,
                         "summary": "exit 0", "ms": 1200})
    assert "✓" in line and "shell" in line and "1200ms" in line


def test_format_tool_result_failure():
    line = format_event({"type": "tool_call_result", "tool": "browser", "ok": False,
                         "summary": "error", "ms": 50})
    assert "✗" in line


def test_format_ignores_noise():
    assert format_event({"type": "context_usage", "used": 10, "limit": 100}) is None
    assert format_event({"type": "session_status", "status": "running"}) is None


def test_format_learned():
    line = format_event({"type": "knowledge_learned", "skills": ["Deploy"], "memory": []})
    assert "Deploy" in line


def test_tools_list(monkeypatch, capsys):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/api/tools"
        return httpx.Response(200, json=[
            {"name": "files", "description": "Read/write files.",
             "category": "fs", "dangerous": False, "enabled": True},
            {"name": "python", "description": "Run python.",
             "category": "code", "dangerous": True, "enabled": False},
        ])

    _stub_client(monkeypatch, handler)
    cli.cmd_tools(argparse.Namespace(op=None, name=None, project="default"))
    out = capsys.readouterr().out
    assert "files" in out and "python" in out
    assert "on" in out and "off" in out


def test_tools_disable(monkeypatch, capsys):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "PATCH"
        assert request.url.path == "/api/tools"
        import json as _json
        seen.update(_json.loads(request.content))
        return httpx.Response(200, json={"ok": True})

    _stub_client(monkeypatch, handler)
    cli.cmd_tools(argparse.Namespace(op="disable", name="python", project="default"))
    out = capsys.readouterr().out
    assert seen == {"project_id": "default", "name": "python", "enabled": False}
    assert "python" in out


def test_skill_enable(monkeypatch, capsys):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "PATCH"
        assert request.url.path == "/api/skills"
        import json as _json
        seen.update(_json.loads(request.content))
        return httpx.Response(200, json={"ok": True})

    _stub_client(monkeypatch, handler)
    cli.cmd_skill(argparse.Namespace(op="enable", name="Deploy", project="default"))
    out = capsys.readouterr().out
    assert seen == {"project_id": "default", "name": "Deploy", "enabled": True}
    assert "Deploy" in out


def test_project_role(monkeypatch, capsys):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "PATCH"
        assert request.url.path == "/api/projects/proj1"
        import json as _json
        seen.update(_json.loads(request.content))
        return httpx.Response(200, json={"ok": True})

    _stub_client(monkeypatch, handler)
    cli.cmd_project(argparse.Namespace(op="role", project_id="proj1", value=["a", "helpful", "bot"]))
    assert seen == {"role": "a helpful bot"}


def test_session_pin(monkeypatch, capsys):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "PATCH"
        assert request.url.path == "/api/sessions/sid1"
        import json as _json
        seen.update(_json.loads(request.content))
        return httpx.Response(200, json={"ok": True})

    _stub_client(monkeypatch, handler)
    cli.cmd_session(argparse.Namespace(op="pin", session_id="sid1", value=[]))
    assert seen == {"pinned": True}


def test_session_rename(monkeypatch, capsys):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        import json as _json
        seen.update(_json.loads(request.content))
        return httpx.Response(200, json={"ok": True})

    _stub_client(monkeypatch, handler)
    cli.cmd_session(argparse.Namespace(op="rename", session_id="sid1", value=["New", "Name"]))
    assert seen == {"title": "New Name"}


def test_session_delete(monkeypatch, capsys):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        return httpx.Response(200, json={"ok": True})

    _stub_client(monkeypatch, handler)
    cli.cmd_session(argparse.Namespace(op="delete", session_id="sid1", value=[]))
    assert calls == [("DELETE", "/api/sessions/sid1")]


def test_session_stop(monkeypatch, capsys):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        return httpx.Response(200, json={"ok": True})

    _stub_client(monkeypatch, handler)
    cli.cmd_session(argparse.Namespace(op="stop", session_id="sid1", value=[]))
    assert calls == [("POST", "/api/sessions/sid1/stop")]


def test_vars_list(monkeypatch, capsys):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/api/projects/default/vars"
        return httpx.Response(200, json=[
            {"key": "API_URL", "secret": False, "value": "http://x"},
            {"key": "TOKEN", "secret": True, "value": ""},
        ])

    _stub_client(monkeypatch, handler)
    cli.cmd_vars(argparse.Namespace(op=None, key=None, value="", secret=False, project=None))
    out = capsys.readouterr().out
    assert "API_URL = http://x" in out
    assert "TOKEN = (secret)" in out


def test_vars_set_secret(monkeypatch, capsys):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "PUT"
        assert request.url.path == "/api/projects/proj1/vars"
        import json as _json
        seen.update(_json.loads(request.content))
        return httpx.Response(200, json={"ok": True})

    _stub_client(monkeypatch, handler)
    cli.cmd_vars(argparse.Namespace(op="set", key="TOKEN", value="abc", secret=True, project="proj1"))
    assert seen == {"key": "TOKEN", "value": "abc", "secret": True}


def test_vars_delete(monkeypatch, capsys):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        return httpx.Response(200, json={"ok": True})

    _stub_client(monkeypatch, handler)
    cli.cmd_vars(argparse.Namespace(op="delete", key="TOKEN", value="", secret=False, project=None))
    assert calls == [("DELETE", "/api/projects/default/vars/TOKEN")]


def test_parts_list(monkeypatch, capsys):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/api/projects/default/parts"
        return httpx.Response(200, json={"parts": [
            {"id": "abc123", "name": "backend", "root_dir": "/srv/backend", "is_default": 1},
            {"id": "def456", "name": "website", "root_dir": "/srv/website", "is_default": 0},
        ]})

    _stub_client(monkeypatch, handler)
    cli.cmd_parts(argparse.Namespace(op=None, name=None, dir=None, project=None))
    out = capsys.readouterr().out
    assert "backend" in out and "/srv/backend" in out and "(default)" in out
    assert "website" in out and "/srv/website" in out


def test_parts_add(monkeypatch, capsys):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/api/projects/proj1/parts"
        import json as _json
        seen.update(_json.loads(request.content))
        return httpx.Response(200, json={"ok": True, "part": {
            "id": "newid1", "name": "backend", "root_dir": "/srv/backend"}})

    _stub_client(monkeypatch, handler)
    cli.cmd_parts(argparse.Namespace(op="add", name="backend", dir="/srv/backend", project="proj1"))
    out = capsys.readouterr().out
    assert seen == {"name": "backend", "root_dir": "/srv/backend"}
    assert "backend" in out and "/srv/backend" in out


def test_parts_rm_resolves_name_to_id(monkeypatch, capsys):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.method == "GET":
            return httpx.Response(200, json={"parts": [
                {"id": "abc123", "name": "backend", "root_dir": "/srv/backend", "is_default": 1},
            ]})
        return httpx.Response(200, json={"ok": True, "parts": []})

    _stub_client(monkeypatch, handler)
    cli.cmd_parts(argparse.Namespace(op="rm", name="backend", dir=None, project=None))
    out = capsys.readouterr().out
    assert calls == [("GET", "/api/projects/default/parts"),
                     ("DELETE", "/api/projects/default/parts/abc123")]
    assert "backend" in out


def test_parts_default_resolves_name_to_id(monkeypatch, capsys):
    calls = []
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.method == "GET":
            return httpx.Response(200, json={"parts": [
                {"id": "abc123", "name": "backend", "root_dir": "/srv/backend", "is_default": 0},
                {"id": "def456", "name": "website", "root_dir": "/srv/website", "is_default": 1},
            ]})
        import json as _json
        seen.update(_json.loads(request.content))
        return httpx.Response(200, json={"ok": True, "parts": []})

    _stub_client(monkeypatch, handler)
    cli.cmd_parts(argparse.Namespace(op="default", name="backend", dir=None, project=None))
    assert calls == [("GET", "/api/projects/default/parts"),
                     ("PATCH", "/api/projects/default/parts/abc123")]
    assert seen == {"is_default": True}


def test_integrations_list(monkeypatch, capsys):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/api/projects/default/integrations"
        return httpx.Response(200, json={"ok": True, "counts": {"matched": 1, "unused-producer": 1},
                                         "edges": [
            {"kind": "http", "method": "GET", "canonical": "/api/jobs", "state": "matched",
             "confidence": "medium", "producers": [], "consumers": []},
            {"kind": "http", "method": "GET", "canonical": "/api/unused", "state": "unused-producer",
             "confidence": "low", "producers": [], "consumers": []},
        ], "unchecked": {}, "parts": ["backend", "website"]})

    _stub_client(monkeypatch, handler)
    cli.cmd_integrations(argparse.Namespace(op=None, project=None))
    out = capsys.readouterr().out
    assert "matched: 1" in out
    assert "/api/jobs" in out and "matched" in out
    assert "/api/unused" in out and "unused-producer" in out


def test_integrations_list_empty(monkeypatch, capsys):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": True, "counts": {}, "edges": [], "unchecked": {},
                                         "parts": []})

    _stub_client(monkeypatch, handler)
    cli.cmd_integrations(argparse.Namespace(op=None, project=None))
    out = capsys.readouterr().out
    assert "(no edges)" in out


def test_integrations_scan(monkeypatch, capsys):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        return httpx.Response(200, json={"ok": True, "counts": {"matched": 1}, "edges": [
            {"kind": "http", "method": "GET", "canonical": "/api/jobs", "state": "matched",
             "confidence": "medium", "producers": [], "consumers": []},
        ], "unchecked": {}, "parts": ["backend", "website"]})

    _stub_client(monkeypatch, handler)
    cli.cmd_integrations(argparse.Namespace(op="scan", project="proj1"))
    assert calls == [("POST", "/api/projects/proj1/integrations/scan")]
    out = capsys.readouterr().out
    assert "matched: 1" in out


def test_integrations_scan_reports_the_servers_error(monkeypatch, capsys):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "ok": False, "error": "a scan needs at least two parts with existing directories"})

    _stub_client(monkeypatch, handler)
    try:
        cli.cmd_integrations(argparse.Namespace(op="scan", project=None))
        assert False, "expected SystemExit"
    except SystemExit as e:
        assert e.code == 1
    err = capsys.readouterr().err
    assert "at least two parts" in err


def _orientation_ns(**over):
    base = dict(op=None, part="backend", project=None,
               prefix=None, build_dir=None, own_host=None, evidence=None, note=None)
    base.update(over)
    return argparse.Namespace(**base)


def test_orientation_show_resolves_part_by_name_and_prints_the_claims(monkeypatch, capsys):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.method == "GET" and request.url.path == "/api/projects/default/parts":
            return httpx.Response(200, json={"parts": [
                {"id": "abc123", "name": "backend", "root_dir": "/srv/backend"}]})
        return httpx.Response(200, json={"ok": True, "stale": ["routes/api.php"], "orientation": {
            "part": "backend", "path_prefixes": [{"files": "routes/api*.php", "prefix": "/api"}],
            "build_dirs": ["out"], "own_hosts": ["api.example.com"],
            "evidence": [{"path": "routes/api.php", "sha": "deadbeef"}],
            "note": "RouteServiceProvider", "source": "declared"}})

    _stub_client(monkeypatch, handler)
    cli.cmd_orientation(_orientation_ns())
    out = capsys.readouterr().out
    assert calls == [("GET", "/api/projects/default/parts"),
                     ("GET", "/api/projects/default/parts/abc123/orientation")]
    assert "backend" in out and "source=declared" in out
    assert "routes/api*.php -> /api" in out
    assert "out" in out and "api.example.com" in out
    assert "routes/api.php" in out and "(stale)" in out
    assert "RouteServiceProvider" in out


def test_orientation_show_reports_no_orientation_without_error(monkeypatch, capsys):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == "/api/projects/default/parts":
            return httpx.Response(200, json={"parts": [
                {"id": "abc123", "name": "backend", "root_dir": "/srv/backend"}]})
        return httpx.Response(200, json={"ok": True, "orientation": None, "stale": []})

    _stub_client(monkeypatch, handler)
    cli.cmd_orientation(_orientation_ns())
    out = capsys.readouterr().out
    assert "no orientation for backend" in out


def test_orientation_set_resolves_part_and_puts_the_body(monkeypatch, capsys):
    calls = []
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.method == "GET":
            return httpx.Response(200, json={"parts": [
                {"id": "abc123", "name": "backend", "root_dir": "/srv/backend"}]})
        import json as _json
        seen.update(_json.loads(request.content))
        return httpx.Response(200, json={"ok": True, "stale": [], "orientation": {
            "part": "backend", "path_prefixes": seen["path_prefixes"],
            "build_dirs": seen["build_dirs"], "own_hosts": seen["own_hosts"],
            "evidence": [{"path": p, "sha": "x"} for p in [e["path"] for e in seen["evidence"]]],
            "note": seen["note"], "source": "declared"}})

    _stub_client(monkeypatch, handler)
    cli.cmd_orientation(_orientation_ns(
        op="set", part="backend",
        prefix=["routes/api*.php=/api"], build_dir=["out"], own_host=["api.example.com"],
        evidence=["routes/api.php"], note="RouteServiceProvider"))
    assert calls == [("GET", "/api/projects/default/parts"),
                     ("PUT", "/api/projects/default/parts/abc123/orientation")]
    assert seen == {
        "path_prefixes": [{"files": "routes/api*.php", "prefix": "/api"}],
        "build_dirs": ["out"], "own_hosts": ["api.example.com"],
        "evidence": [{"path": "routes/api.php"}], "note": "RouteServiceProvider"}
    out = capsys.readouterr().out
    assert "backend" in out and "routes/api*.php -> /api" in out


def test_orientation_unknown_part_is_refused(monkeypatch, capsys):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"parts": []})

    _stub_client(monkeypatch, handler)
    try:
        cli.cmd_orientation(_orientation_ns(part="nope"))
        assert False, "expected SystemExit"
    except SystemExit as e:
        assert e.code == 1
    err = capsys.readouterr().err
    assert "nope" in err


def test_messages(monkeypatch, capsys):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/sessions/sid1/messages"
        return httpx.Response(200, json=[
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "hello"},
        ])

    _stub_client(monkeypatch, handler)
    cli.cmd_messages(argparse.Namespace(session="sid1"))
    out = capsys.readouterr().out
    assert "[user] hi" in out and "[assistant] hello" in out


def test_compress(monkeypatch, capsys):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/api/sessions/sid1/compress"
        return httpx.Response(200, json={"ok": True, "compressed": True})

    _stub_client(monkeypatch, handler)
    cli.cmd_compress(argparse.Namespace(session="sid1"))
    out = capsys.readouterr().out
    assert "compressed" in out


def test_deliver_status(monkeypatch, capsys):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/api/sessions/sid1/delivery"
        return httpx.Response(200, json={"ok": True, "parts": [
            {"part": "api", "root_dir": "/r/api", "examined": True, "branch": "fix/x",
             "default_branch": "main", "ahead": 1, "dirty": False, "has_repo": True,
             "deliverable": True, "reason": None, "pr": {"exists": False}},
            {"part": "web", "root_dir": "/r/web", "examined": True, "branch": "main",
             "default_branch": "main", "ahead": 0, "dirty": True, "has_repo": True,
             "deliverable": False, "reason": "nothing to deliver", "pr": None},
            {"part": "broken", "root_dir": "/r/broken", "examined": False, "branch": None,
             "default_branch": None, "ahead": None, "dirty": None, "has_repo": False,
             "deliverable": False, "reason": "could not read git state for this repository",
             "pr": None},
        ]})

    _stub_client(monkeypatch, handler)
    cli.cmd_deliver(argparse.Namespace(session_id="sid1", part=None, issue=False))
    out = capsys.readouterr().out
    assert "api" in out and "ahead=1" in out
    assert "web" in out and "nothing to deliver" in out
    assert "broken" in out and "not examined" in out
    assert "could not read git state" in out


def test_deliver_status_error(monkeypatch, capsys):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": False, "error": "no such session"})

    _stub_client(monkeypatch, handler)
    try:
        cli.cmd_deliver(argparse.Namespace(session_id="sid1", part=None, issue=False))
        assert False, "expected SystemExit"
    except SystemExit as e:
        assert e.code == 1
    err = capsys.readouterr().err
    assert "no such session" in err


def test_deliver_push(monkeypatch, capsys):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/api/sessions/sid1/deliver"
        import json as _json
        seen.update(_json.loads(request.content))
        return httpx.Response(200, json={"ok": True, "pr_url": "https://gh/pr/1",
                                         "issue_url": None, "issue_number": None,
                                         "issue_error": None})

    _stub_client(monkeypatch, handler)
    cli.cmd_deliver(argparse.Namespace(session_id="sid1", part="api", issue=True))
    out = capsys.readouterr().out
    assert seen == {"part": "api", "open_issue": True}
    assert "https://gh/pr/1" in out


def test_deliver_push_error(monkeypatch, capsys):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": False, "error": "'api' is on its default branch"})

    _stub_client(monkeypatch, handler)
    try:
        cli.cmd_deliver(argparse.Namespace(session_id="sid1", part="api", issue=False))
        assert False, "expected SystemExit"
    except SystemExit as e:
        assert e.code == 1
    err = capsys.readouterr().err
    assert "default branch" in err


def test_memory_list(monkeypatch, capsys):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/knowledge"
        return httpx.Response(200, json={
            "skills": [],
            "memory": {"global": ["g fact"], "project": ["p fact"]},
        })

    _stub_client(monkeypatch, handler)
    cli.cmd_memory(argparse.Namespace(op=None, fact=None, tier="project", project=None))
    out = capsys.readouterr().out
    assert "[global] g fact" in out and "[project] p fact" in out


def test_memory_delete(monkeypatch, capsys):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "DELETE"
        assert request.url.path == "/api/memory"
        import json as _json
        seen.update(_json.loads(request.content))
        return httpx.Response(200, json={"ok": True})

    _stub_client(monkeypatch, handler)
    cli.cmd_memory(argparse.Namespace(op="delete", fact="bad fact", tier="global", project="proj1"))
    assert seen == {"fact": "bad fact", "tier": "global", "project_id": "proj1"}


def test_cron_add(monkeypatch, capsys):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/api/crons"
        import json as _json
        seen.update(_json.loads(request.content))
        return httpx.Response(200, json={"id": "cronid123"})

    _stub_client(monkeypatch, handler)
    cli.cmd_cron(argparse.Namespace(op="add", cron_id="check", task=["the", "feed"],
                                    every=3600, project=None))
    assert seen == {"project_id": "default", "task_text": "check the feed",
                    "interval_seconds": 3600}


def test_cron_toggle(monkeypatch, capsys):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "PATCH"
        assert request.url.path == "/api/crons/cid1"
        import json as _json
        seen.update(_json.loads(request.content))
        return httpx.Response(200, json={"ok": True})

    _stub_client(monkeypatch, handler)
    cli.cmd_cron(argparse.Namespace(op="off", cron_id="cid1", task=[], every=None, project=None))
    assert seen == {"enabled": False}


def test_cron_delete(monkeypatch, capsys):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        return httpx.Response(200, json={"ok": True})

    _stub_client(monkeypatch, handler)
    cli.cmd_cron(argparse.Namespace(op="delete", cron_id="cid1", task=[], every=None, project=None))
    assert calls == [("DELETE", "/api/crons/cid1")]


def test_settings_set_merges(monkeypatch, capsys):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        import json as _json
        if request.method == "GET":
            return httpx.Response(200, json={
                "base_url": "http://old", "model": "old-model", "api_key": "k",
                "temperature": 0.2, "utility_model": "util", "categories": [{"name": "x", "model": "y"}],
                "approve_risky": False, "browser_vision": True,
                "searxng_url": "http://sx", "model_routing": True, "self_improve": True,
            })
        assert request.method == "PUT"
        seen.update(_json.loads(request.content))
        return httpx.Response(200, json={"ok": True})

    _stub_client(monkeypatch, handler)
    cli.cmd_settings_set(argparse.Namespace(
        op="set", base_url=None, model="new-model", utility_model=None, searxng_url=None,
        vision=False, routing=None, self_improve=None, approve_risky=None))
    # overridden field changed; untouched fields preserved from GET
    assert seen["model"] == "new-model"
    assert seen["base_url"] == "http://old"
    assert seen["browser_vision"] is False
    assert seen["categories"] == [{"name": "x", "model": "y"}]
    assert seen["model_routing"] is True


def test_settings_set_base_url_moves_the_primary_and_keeps_the_other_servers(monkeypatch, capsys):
    """The servers decide when they are sent, so `--base-url` must move the primary's row too —
    otherwise the flag would be silently overruled by the row it carried through unchanged."""
    seen = {}
    servers = [{"id": "primary", "name": "Sparks", "base_url": "http://old", "parallel": 4,
                "api_key": "••••••••", "api_key_set": True},
               {"id": "mac", "name": "Mac", "base_url": "http://mac:1234/v1", "parallel": 1,
                "api_key": "", "api_key_set": False}]

    def handler(request: httpx.Request) -> httpx.Response:
        import json as _json
        if request.method == "GET":
            return httpx.Response(200, json={"base_url": "http://old", "model": "m",
                                             "model_servers": servers})
        seen.update(_json.loads(request.content))
        return httpx.Response(200, json={"ok": True})

    _stub_client(monkeypatch, handler)
    cli.cmd_settings_set(argparse.Namespace(
        op="set", base_url="http://new/v1", model=None, utility_model=None, searxng_url=None,
        vision=None, routing=None, self_improve=None, approve_risky=None))
    assert seen["base_url"] == "http://new/v1"
    assert [(r["id"], r["base_url"], r["parallel"]) for r in seen["model_servers"]] == [
        ("primary", "http://new/v1", 4), ("mac", "http://mac:1234/v1", 1)]
    # the mask goes back as it came, which keeps the stored key
    assert [r["api_key"] for r in seen["model_servers"]] == ["••••••••", ""]


def test_settings_set_does_not_reset_godot_backend(monkeypatch, capsys):
    # `godot_backend` defaults to "both" on the PUT model — a body that omits it silently
    # discards a user's "fennara" or "cli" choice on every unrelated `glyph settings set`.
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        import json as _json
        if request.method == "GET":
            return httpx.Response(200, json={
                "base_url": "http://old", "model": "old-model", "api_key": "k",
                "temperature": 0.2, "utility_model": "util", "categories": [],
                "approve_risky": False, "browser_vision": False,
                "searxng_url": "http://sx", "model_routing": True, "self_improve": True,
                "godot_backend": "fennara",
            })
        assert request.method == "PUT"
        seen.update(_json.loads(request.content))
        return httpx.Response(200, json={"ok": True})

    _stub_client(monkeypatch, handler)
    cli.cmd_settings_set(argparse.Namespace(
        op="set", base_url=None, model="new-model", utility_model=None, searxng_url=None,
        vision=None, routing=None, self_improve=None, approve_risky=None))
    assert seen["godot_backend"] == "fennara"


def test_settings_set_carries_through_every_settings_body_field(monkeypatch, capsys):
    """`cmd_settings_set` builds its PUT body from scratch, so every field of the API's
    `SettingsBody` it forgets to list is silently reset to that model's own default the next
    time a user runs ANY `glyph settings set`. This pins the full field-by-field comparison —
    a non-default value for every field the GET can return must survive a save that only
    touches `model`."""
    from glyph.server import SettingsBody
    non_default = {
        "execution_model": "exec-m",
        "decomposition_model": "decomp-m",
        "verification_model": "verify-m",
        "escalation_model": "escalate-m",
        "single_model": True,
        "godot_backend": "cli",
        "workspace": "/custom/workspace",
        "verify_before_done": True,
        "skill_archive_days": 30,
        "max_steps": 42,
        "auto_decompose": False,
        "loop_nudge": 9,
        "loop_stop": 11,
        "search_provider": "brave",
        "search_browser_url": "http://box:8890",
        "brave_api_key": "••••••••",
    }
    # Every one of these must actually differ from the model's own default, or the test would
    # pass even without carrying the field through.
    for key, value in non_default.items():
        assert SettingsBody.model_fields[key].default != value, key

    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        import json as _json
        if request.method == "GET":
            return httpx.Response(200, json={
                "base_url": "http://old", "model": "old-model", "api_key": "k",
                "temperature": 0.2, "utility_model": "util", "categories": [],
                "approve_risky": False, "browser_vision": False,
                "searxng_url": "http://sx", "model_routing": True, "self_improve": True,
                **non_default,
            })
        assert request.method == "PUT"
        seen.update(_json.loads(request.content))
        return httpx.Response(200, json={"ok": True})

    _stub_client(monkeypatch, handler)
    cli.cmd_settings_set(argparse.Namespace(
        op="set", base_url=None, model="new-model", utility_model=None, searxng_url=None,
        vision=None, routing=None, self_improve=None, approve_risky=None))
    for key, value in non_default.items():
        assert seen.get(key) == value, f"{key} was reset to {seen.get(key)!r}"


def test_settings_set_sends_every_settingsbody_field(monkeypatch, capsys):
    """Structural, not a hand-copied list: `cmd_settings_set` builds its PUT body from scratch, so
    any `SettingsBody` field it forgets to carry from `cur` is silently reset to the API model's
    own default on every `glyph settings set` — the trap the function's own comment describes, and
    the one that let `image_gen_*` slip through (found by hand-diffing, same as `godot_backend`
    before it). This compares the KEYS of the body actually sent over the wire against
    `SettingsBody.model_fields` directly, so a future field can't repeat it silently."""
    from glyph.server import SettingsBody

    # Fields `cmd_settings_set` may legitimately omit from `cur` because nothing needs them carried
    # (there are none today — keep this empty rather than growing it to make a real gap "pass").
    ALLOWED_MISSING: set[str] = set()

    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        import json as _json
        if request.method == "GET":
            # base_url/model are read with plain indexing (`cur["base_url"]`); everything else is
            # read with `.get(..., default)`, so a minimal GET body is enough to prove PRESENCE of
            # every key in the PUT — this test is about keys, not about round-tripping values
            # (that's `test_settings_set_carries_through_every_settings_body_field` above).
            return httpx.Response(200, json={"base_url": "http://old", "model": "old-model"})
        assert request.method == "PUT"
        seen.update(_json.loads(request.content))
        return httpx.Response(200, json={"ok": True})

    _stub_client(monkeypatch, handler)
    cli.cmd_settings_set(argparse.Namespace(
        op="set", base_url=None, model="new-model", utility_model=None, searxng_url=None,
        vision=None, routing=None, self_improve=None, approve_risky=None))

    expected = set(SettingsBody.model_fields) - ALLOWED_MISSING
    missing = expected - set(seen)
    assert not missing, f"cmd_settings_set silently drops these SettingsBody fields: {sorted(missing)}"


def test_settings_set_does_not_reset_image_generation(monkeypatch, capsys):
    """Behavioural companion to the structural test above: with image generation already on and
    a save that only touches something unrelated (here: `model`, via the CLI's usual `--model`
    path) must not switch it back off."""
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        import json as _json
        if request.method == "GET":
            return httpx.Response(200, json={
                "base_url": "http://old", "model": "old-model", "api_key": "k",
                "temperature": 0.2, "utility_model": "util", "categories": [],
                "approve_risky": False, "browser_vision": False,
                "searxng_url": "http://sx", "model_routing": True, "self_improve": True,
                "image_gen_enabled": True,
            })
        assert request.method == "PUT"
        seen.update(_json.loads(request.content))
        return httpx.Response(200, json={"ok": True})

    _stub_client(monkeypatch, handler)
    cli.cmd_settings_set(argparse.Namespace(
        op="set", base_url=None, model="new-model", utility_model=None, searxng_url=None,
        vision=None, routing=None, self_improve=None, approve_risky=None))
    assert seen["image_gen_enabled"] is True
    assert not {"image_gen_url", "image_gen_api_key", "image_gen_model"} & set(seen)


# Learned skills are archived after `skill_archive_days` unused days (0 = never). The body above has
# carried the value through a save for a while; nothing in any client could CHANGE it.
@pytest.mark.parametrize("given, sent", [("0", 0), ("30", 30)])
def test_settings_set_changes_the_skill_archive_window(monkeypatch, capsys, given, sent):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        import json as _json
        if request.method == "GET":
            return httpx.Response(200, json={
                "base_url": "http://old", "model": "old-model", "api_key": "k", "temperature": 0.2,
                "utility_model": "", "categories": [], "approve_risky": False, "browser_vision": False,
                "searxng_url": "http://sx", "model_routing": True, "self_improve": True,
                "skill_archive_days": 7,
            })
        seen.update(_json.loads(request.content))
        return httpx.Response(200, json={"ok": True})

    _stub_client(monkeypatch, handler)
    args = cli.build_parser().parse_args(["settings", "set", "--skill-archive-days", given])
    args.func(args)
    assert seen["skill_archive_days"] == sent


def test_picture_prints_each_leg_in_the_servers_words_and_its_claims(monkeypatch, capsys):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        return httpx.Response(200, json={
            "ok": True, "has_repository": True, "updating": False, "stale": False,
            "website": {"part": "site", "source": "derived: 90% of its files are pages"},
            "legs": {"website": {"status": "ok", "why": ""},
                     "web": {"status": "unavailable", "why": "browser: challenged"}},
            "claims": [{"id": "c-1", "side": "promise", "text": "Model sentence never shown",
                        "sources": [{"ref": "site/index.html:3", "quote": "Sync every file in seconds"}]}],
            "dropped": {"website": 2}})

    _stub_client(monkeypatch, handler)
    cli.cmd_picture(argparse.Namespace(project="p1"))
    assert calls == [("GET", "/api/projects/p1/picture")]
    out = capsys.readouterr().out
    assert "website: site" in out
    assert "c-1  \u201cSync every file in seconds\u201d  [site/index.html:3]" in out
    assert "Model sentence never shown" not in out          # a claim is its quote (final review C1)
    assert "web: unavailable — browser: challenged" in out
    assert "2 proposed claims dropped" in out
    assert "product: not read yet" in out


def test_picture_answer_and_forget(monkeypatch, capsys):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path, request.content.decode() or ""))
        if request.method == "POST":
            return httpx.Response(200, json={"ok": True, "key": "audience", "value": "design studios",
                                             "source": "the person said on 2026-09-25 in the project overview"})
        return httpx.Response(200, json={"ok": True})

    _stub_client(monkeypatch, handler)
    cli.cmd_picture(argparse.Namespace(project="p1", op="answer", key="audience",
                                       words=["design", "studios"]))
    cli.cmd_picture(argparse.Namespace(project="p1", op="forget", key="audience", words=[]))
    assert calls[0][:2] == ("POST", "/api/projects/p1/picture/answers")
    # M5: a CLI answer says it was given on the command line, not "in the project overview".
    assert json.loads(calls[0][2]) == {"key": "audience", "value": "design studios",
                                       "where": "on the command line"}
    assert calls[1][:2] == ("DELETE", "/api/projects/p1/picture/answers/audience")
    out = capsys.readouterr().out
    assert "remembered audience: design studios" in out and "forgot audience" in out


def test_cron_add_when_posts_the_words(monkeypatch, capsys):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert (request.method, request.url.path) == ("POST", "/api/crons")
        seen.update(json.loads(request.content))
        return httpx.Response(200, json={"id": "cronid123", "describe": "Mondays at 08:00 (UTC)",
                                         "next_runs": ["Mon 2026-09-28 08:00 UTC"]})

    _stub_client(monkeypatch, handler)
    cli.cmd_cron(argparse.Namespace(op="add", cron_id="look", task=["for", "ideas"], every=None,
                                    when="every Monday morning", work="ideas", project=None))
    assert seen == {"project_id": "default", "task_text": "look for ideas",
                    "words": "every Monday morning", "work": "ideas"}
    out = capsys.readouterr().out
    assert "Mondays at 08:00 (UTC)" in out and "next: Mon 2026-09-28 08:00 UTC" in out


def test_cron_add_when_reports_what_is_missing(monkeypatch, capsys):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"ok": False, "missing": "how often",
                                         "error": "the words do not say how often"})

    _stub_client(monkeypatch, handler)
    with pytest.raises(SystemExit):
        cli.cmd_cron(argparse.Namespace(op="add", cron_id="x", task=[], every=None,
                                        when="sometimes", work="task", project=None))
    assert "how often" in capsys.readouterr().err


def test_cron_run_now(monkeypatch, capsys):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        return httpx.Response(200, json={"ok": True, "session_id": "sess12345678"})

    _stub_client(monkeypatch, handler)
    cli.cmd_cron(argparse.Namespace(op="run", cron_id="cid1", task=[], every=None, project=None))
    assert calls == [("POST", "/api/crons/cid1/run")]
