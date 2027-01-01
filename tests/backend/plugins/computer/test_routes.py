"""`/api/computer/*`: the status, the install plan, the Install button and the permissions button —
each reading the host late, and none running a process when the driver is not installed."""
from __future__ import annotations

import subprocess

import pytest
from fastapi.testclient import TestClient

from glyph import server
from glyph.plugins.computer import driver
from tests.backend.route_listing import app_routes

ROUTES = [("/api/computer/status", "GET", "computer_status"),
          ("/api/computer/install/plan", "GET", "computer_install_plan"),
          ("/api/computer/install", "POST", "computer_install"),
          ("/api/computer/permissions/request", "POST", "computer_request_permissions")]


def test_the_four_routes_are_the_packages():
    routes = {(r.path, m): r for r in app_routes(server.app) if r.is_api for m in r.methods}
    for path, method, name in ROUTES:
        r = routes[(path, method)]
        assert r.endpoint.__name__ == name
        assert r.endpoint.__module__ == "glyph.plugins.computer.routes"


class FakeSetup:
    def __init__(self):
        self.started: list[str] = []

    def status(self):
        return {"state": "not_installed", "phase": "idle", "bytes_done": 0, "bytes_total": 0,
                "error": None, "installed": None, "fake": True}

    async def plan(self):
        return {"ok": True, "sha256": "ab" * 32, "fake": True}

    async def start(self, sha):
        self.started.append(sha)
        return {"state": "installing", "fake": True}


class FakeController:
    def operating(self):
        return [{"session_id": "s1", "app": "Calculator"}]


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setattr(server.config, "DB_PATH", str(tmp_path / "s.db"))
    with TestClient(server.app) as c:
        yield c


def test_the_routes_read_the_host_late(client, monkeypatch):
    fake = FakeSetup()
    monkeypatch.setattr(server, "computer_setup", fake)
    monkeypatch.setattr(server, "computer_controller", FakeController())
    st = client.get("/api/computer/status").json()
    assert st["fake"] is True and st["operating"] == [{"session_id": "s1", "app": "Calculator"}]
    assert client.get("/api/computer/install/plan").json()["fake"] is True
    assert client.post("/api/computer/install", json={"sha256": "ab" * 32}).json()["fake"] is True
    assert fake.started == ["ab" * 32]


def test_install_needs_the_sha_the_person_saw(client, monkeypatch):
    monkeypatch.setattr(server, "computer_setup", FakeSetup())
    assert client.post("/api/computer/install", json={}).status_code == 422


def test_status_under_the_net_is_not_installed_and_runs_no_process(client, monkeypatch):
    monkeypatch.setattr(driver, "platform_ok", lambda: True)
    spawned: list = []
    real = subprocess.Popen.__init__

    def spy(self, args, *a, **k):
        spawned.append(args)
        return real(self, args, *a, **k)
    monkeypatch.setattr(subprocess.Popen, "__init__", spy)
    st = client.get("/api/computer/status").json()
    assert st["state"] == "not_installed"
    assert st["permissions"] is None
    assert st["operating"] == []
    assert spawned == []


def test_the_permissions_button_without_the_driver_says_so(client):
    res = client.post("/api/computer/permissions/request").json()
    assert res["ok"] is False and "not installed" in res["error"]


def test_the_permissions_button_runs_the_grant_command(client, monkeypatch):
    calls: list = []

    async def grant():
        calls.append("grant")
        return {"ok": True}
    monkeypatch.setattr(driver, "installed", lambda: True)
    monkeypatch.setattr(driver, "request_permissions", grant)
    assert client.post("/api/computer/permissions/request").json()["ok"] is True
    assert calls == ["grant"]


def test_status_reads_permissions_only_when_installed(client, monkeypatch):
    async def perms():
        return {"accessibility": True, "screen_recording": None, "source": "cli"}
    monkeypatch.setattr(driver, "installed", lambda: True)
    monkeypatch.setattr(driver, "permissions", perms)
    st = client.get("/api/computer/status").json()
    assert st["permissions"] == {"accessibility": True, "screen_recording": None, "source": "cli"}


def test_deleting_a_session_forgets_its_grants(client, monkeypatch):
    from glyph.plugins.computer.client import AppRow
    ctl = server.computer_controller
    ctl._grants["s-del"] = {"com.apple.calculator": AppRow(101, "com.apple.calculator", "Calculator", True)}
    assert client.delete("/api/sessions/s-del").json()["ok"] is True
    assert not ctl.granted("s-del", "com.apple.calculator")


# ---- CSRF (final review I1): a web page may not press Glyph's buttons ------------------------
STATE_CHANGING = [("/api/computer/install", {"sha256": "ab" * 32}),
                  ("/api/computer/permissions/request", None)]


@pytest.fixture
def loopback_client(monkeypatch, tmp_path):
    """A caller on this Mac, as a browser tab on it is: from 127.0.0.1, to localhost:8765."""
    monkeypatch.setattr(server.config, "DB_PATH", str(tmp_path / "s.db"))
    with TestClient(server.app, base_url=f"http://localhost:{server.config.SERVER_PORT}",
                    client=("127.0.0.1", 50000)) as c:
        yield c


def _spy_routes(monkeypatch):
    fake = FakeSetup()
    monkeypatch.setattr(server, "computer_setup", fake)
    grants: list = []

    async def grant():
        grants.append(1)
        return {"ok": True}
    monkeypatch.setattr(driver, "installed", lambda: True)
    monkeypatch.setattr(driver, "request_permissions", grant)
    return fake, grants


@pytest.mark.parametrize("origin", ["https://evil.example", "http://evil.example:8765", "null",
                                    "http://localhost:3000", "http://127.0.0.1.evil.example:8765"])
@pytest.mark.parametrize("path, body", STATE_CHANGING)
def test_a_foreign_origin_is_refused(loopback_client, monkeypatch, origin, path, body):
    fake, grants = _spy_routes(monkeypatch)
    r = loopback_client.post(path, json=body, headers={"Origin": origin})
    assert r.status_code == 403, r.text
    assert "origin" in r.json()["error"].casefold()
    assert fake.started == [] and grants == []


def test_a_rebound_host_is_not_glyphs_own(monkeypatch, tmp_path):
    """DNS rebinding: evil.example resolves to 127.0.0.1, so the page's Origin and the Host header
    agree — and the caller is loopback. Same-origin is not enough on loopback."""
    monkeypatch.setattr(server.config, "DB_PATH", str(tmp_path / "s.db"))
    with TestClient(server.app, base_url="http://evil.example:8765", client=("127.0.0.1", 1)) as c:
        fake, _grants = _spy_routes(monkeypatch)       # after the lifespan built the real one
        r = c.post("/api/computer/install", json={"sha256": "ab" * 32},
                   headers={"Origin": "http://evil.example:8765"})
    assert r.status_code == 403 and fake.started == []


@pytest.mark.parametrize("origin", [None, "http://localhost:8765", "http://127.0.0.1:8765",
                                    "http://[::1]:8765", "http://localhost:5273"])
@pytest.mark.parametrize("path, body", STATE_CHANGING)
def test_glyphs_own_origin_and_the_cli_pass(loopback_client, monkeypatch, origin, path, body):
    fake, grants = _spy_routes(monkeypatch)
    headers = {"Origin": origin} if origin else {}
    r = loopback_client.post(path, json=body, headers=headers)
    assert r.status_code == 200, r.text
    assert fake.started == ["ab" * 32] if path.endswith("/install") else grants == [1]


def test_the_same_origin_over_the_network_passes(monkeypatch, tmp_path):
    """Network access: a browser on another device opens Glyph at its LAN address — its Origin is
    the page it was served from (the Host it asks). The login middleware vouches for the caller."""
    monkeypatch.setattr(server.config, "DB_PATH", str(tmp_path / "s.db"))
    with TestClient(server.app, base_url="http://192.168.1.5:8765", client=("192.168.1.9", 1)) as c:
        fake, _grants = _spy_routes(monkeypatch)       # after the lifespan built the real one
        r = c.post("/api/computer/install", json={"sha256": "ab" * 32},
                   headers={"Origin": "http://192.168.1.5:8765"})
    assert r.status_code == 200 and fake.started == ["ab" * 32]
