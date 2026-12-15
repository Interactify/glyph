"""Nothing Glyph starts may take its own ports: the server's, and the loopback port the phone door
(`tailscale serve`) forwards to. Each launcher is tested with the reserved port set to exactly the
port it would otherwise use."""
import json

import pytest

from glyph import config
from glyph.bench.scratch import ScratchError, check_port
from glyph.devenv.runner import start_environment, start_service
from glyph.search import container as search_container
from glyph.searxng import ensure_searxng
from glyph.tools import browser_container as bc
from tests.backend.test_devenv_runner import _no_smoke, _repo_port, _tmux, db  # noqa: F401


class Recorder:
    def __init__(self):
        self.calls = []

    async def __call__(self, args):
        self.calls.append(list(args))
        return 0, ""


@pytest.fixture(params=["SERVE_PORT", "SERVER_PORT"])
def reserve(request, monkeypatch):
    """Make `port` one of Glyph's own, by whichever name the parameter says."""
    def to(port: int) -> int:
        monkeypatch.setattr(config, request.param, int(port))
        return int(port)
    return to


def test_the_reserved_ports_are_the_servers_and_the_phone_doors(monkeypatch):
    monkeypatch.setattr(config, "SERVER_PORT", 1111)
    monkeypatch.setattr(config, "SERVE_PORT", 2222)
    assert config.reserved_ports() == frozenset({1111, 2222})
    assert config.reserved_port_refusal(3333, "x") == ""
    msg = config.reserved_port_refusal("2222", "the dev server")
    assert "2222" in msg and "phone" in msg and "the dev server" in msg


async def test_a_dev_server_that_declares_a_reserved_port_is_refused(db, tmp_path, reserve):
    port = reserve(45321)
    root = _repo_port(tmp_path, port)
    rc, calls = _tmux()
    res = await start_environment(db, "p1", [("", root)], run_command=rc, smoke=_no_smoke,
                                  poll_interval=0, timeout_override=0)
    assert res["ok"] is False
    svc = res["services"][0]
    assert svc["state"] == "port-reserved"
    assert str(port) in svc["reason"] and "Glyph" in svc["reason"]
    assert not [c for c in calls if c[:2] == ["tmux", "new-session"]], "it started anyway"


async def test_start_service_refuses_a_reserved_port_too(db, tmp_path, reserve):
    port = reserve(45321)
    root = _repo_port(tmp_path, port)
    rc, calls = _tmux()
    res = await start_service(db, "p1", [("", root)], "dev", run_command=rc, smoke=_no_smoke,
                              poll_interval=0, timeout_override=0)
    assert res["ok"] is False
    assert str(port) in res["error"]
    assert res["service"]["state"] == "port-reserved"
    assert not [c for c in calls if c[:1] == ["tmux"] and "new-session" in c]


async def test_a_compose_service_publishing_a_reserved_port_is_refused(db, tmp_path, reserve):
    port = reserve(45322)
    (tmp_path / "docker-compose.yml").write_text(
        f"services:\n  web:\n    image: nginx\n    ports:\n      - \"{port}:80\"\n")
    rc, calls = _tmux()
    res = await start_environment(db, "p1", [("", str(tmp_path))], run_command=rc, smoke=_no_smoke,
                                  poll_interval=0, timeout_override=0)
    assert res["ok"] is False
    assert res["services"][0]["state"] == "port-reserved"
    assert not [c for c in calls if c[:2] == ["docker", "compose"] and "up" in c]


async def test_an_unreserved_port_still_starts(db, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "SERVE_PORT", 45999)
    (tmp_path / "package.json").write_text(json.dumps({"scripts": {"dev": "vite --port 45321"}}))
    rc, calls = _tmux()
    res = await start_environment(db, "p1", [("", str(tmp_path))], run_command=rc, smoke=_no_smoke,
                                  poll_interval=0, timeout_override=0)
    assert res["services"][0]["state"] != "port-reserved"
    assert [c for c in calls if c[:2] == ["tmux", "new-session"]]


async def test_searxng_is_not_published_on_a_reserved_port(monkeypatch, reserve):
    monkeypatch.setattr(config, "SEARXNG_AUTOSTART", True)
    monkeypatch.setattr(config, "SEARXNG_PORT", str(reserve(int(config.SEARXNG_PORT))))
    run = Recorder()
    assert await ensure_searxng(run=run) == "error"
    assert run.calls == []


async def test_the_search_browser_is_not_published_on_a_reserved_port(monkeypatch, reserve):
    monkeypatch.setattr(config, "SEARCH_BROWSER_AUTOSTART", True)
    port = reserve(int(config.SEARCH_BROWSER_PORT))
    run = Recorder()
    assert await search_container._ensure_search_browser(run, url=None) == "error"
    assert await search_container._ensure_search_browser(
        run, url=f"http://localhost:{port}") == "error"
    assert run.calls == []


async def test_the_agent_browser_is_not_published_on_a_reserved_port(monkeypatch, reserve):
    monkeypatch.setattr(config, "AGENT_BROWSER_AUTOSTART", True)
    monkeypatch.setattr(config, "AGENT_BROWSER_PORT", str(reserve(int(config.AGENT_BROWSER_PORT))))
    monkeypatch.setattr(bc, "_inflight", None)
    monkeypatch.setattr(bc, "last_status", None)
    run = Recorder()
    assert await bc.ensure_agent_browser(run=run) == "error"
    assert run.calls == []


def test_a_scratch_instance_never_runs_on_a_reserved_port(reserve):
    port = reserve(8799)                      # the bench's default --port
    with pytest.raises(ScratchError, match=str(port)):
        check_port(port)


async def test_a_whole_system_run_does_not_start_a_service_on_a_reserved_port(tmp_path, reserve):
    from tests.backend.test_whole_run import _check, _row
    from tests.backend.whole_fixtures import PY, api_repo, make_repo, marker_for
    port = reserve(45323)
    m = marker_for(tmp_path)
    make_repo(tmp_path / "svc", {"Procfile": f"web: {PY} -m http.server --port {port} --marker {m}\n"})
    parts = [("api", api_repo(tmp_path / "api", m)), ("svc", str(tmp_path / "svc"))]
    snap, _gaps, _ = await _check(tmp_path, parts)
    row = _row(snap, "svc/web")
    assert row["state"] == "port-in-use"
    assert str(port) in row["reason"] and "Glyph" in row["reason"]
    assert row["log_path"] == ""


async def test_preview_says_why_a_reserved_port_was_refused():
    from glyph.tools.preview import look_at_app
    why = "the service 'dev' asks for port 8767, which is Glyph's phone door (GLYPH_SERVE_PORT)"

    async def status():
        return {"running": False, "services": []}

    async def start():
        return {"ok": False, "host_services": 0,
                "services": [{"name": "dev", "state": "port-reserved", "reason": why}]}
    res = await look_at_app(parts=[("", "/tmp")], browser=None, status=status, start=start)
    assert res["ok"] is False and why in res["error"]
