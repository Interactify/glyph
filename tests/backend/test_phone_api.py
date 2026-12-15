"""The phone door's Settings endpoints. The real `tailscale` is never run: a stub script sits first
on PATH. The serve listener is a REAL socket on a free port, because a mocked listener cannot show
that the request it carries is the one the app treats as proxied."""
from __future__ import annotations

import json
import shutil
import socket
import stat
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from glyph import config, server
from glyph.phone import tailscale as ts_mod

FIX = Path(__file__).parent / "fixtures" / "tailscale"

STUB = """#!/bin/sh
echo "$@" >> "$TS_LOG"
if [ "$1 $2 $3" = "serve status --json" ]; then
  cat "$TS_STATUS_FILE"
  exit 0
fi
if [ "$1" = "serve" ]; then
  if [ "${TS_EXIT:-0}" = "0" ] && [ -n "$TS_AFTER_FILE" ]; then cp "$TS_AFTER_FILE" "$TS_STATUS_FILE"; fi
  exit "${TS_EXIT:-0}"
fi
exit 0
"""


def _ours(port: int) -> str:
    return json.dumps({"TCP": {"443": {"HTTPS": True}}, "Web": {"mac-a.tail1234.ts.net:443": {
        "Handlers": {"/": {"Proxy": f"http://127.0.0.1:{port}"}}}}})


class Stub:
    def __init__(self, tmp_path: Path, monkeypatch, port: int):
        self.mp = monkeypatch
        self.tmp = tmp_path
        self.port = port
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        cli = bin_dir / "tailscale"
        cli.write_text(STUB)
        cli.chmod(cli.stat().st_mode | stat.S_IXUSR)
        self.log = tmp_path / "argv.log"
        self.log.write_text("")
        self.status = tmp_path / "status.json"
        monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
        monkeypatch.setenv("TS_LOG", str(self.log))
        monkeypatch.setenv("TS_STATUS_FILE", str(self.status))
        shutil.copy(FIX / "empty.json", self.status)

    def use_fixture(self, name: str) -> None:
        shutil.copy(FIX / name, self.status)

    def after_ours(self) -> None:
        after = self.tmp / "after.json"
        after.write_text(_ours(self.port))
        self.mp.setenv("TS_AFTER_FILE", str(after))

    def calls(self) -> list[str]:
        return self.log.read_text().splitlines()


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def port(monkeypatch):
    p = _free_port()
    monkeypatch.setattr(config, "SERVE_PORT", p)
    return p


@pytest.fixture(autouse=True)
def _no_real_app(monkeypatch):
    monkeypatch.setattr(ts_mod, "MAC_APP_CLI", "/nonexistent/Tailscale")


@pytest.fixture
def ts(tmp_path, monkeypatch, port):
    return Stub(tmp_path, monkeypatch, port)


@pytest.fixture(autouse=True)
def _clean_credentials(monkeypatch):
    monkeypatch.setitem(server.LLM_SETTINGS, "auth_username", "")
    monkeypatch.setitem(server.LLM_SETTINGS, "auth_password_hash", "")
    monkeypatch.setitem(server.LLM_SETTINGS, "network_access", False)


@pytest.fixture
def client():
    # The local machine: peer_is_loopback needs a 127.0.0.1 peer, which TestClient's default is not.
    with TestClient(server.app, client=("127.0.0.1", 50000)) as c:
        yield c
        c.post("/api/phone/disable")                    # no listener outlives its test


def _creds(client):
    assert client.put("/api/auth/credentials", json={"username": "tas", "password": "hemmelig123"}).json()["ok"]


def test_enable_requires_credentials(client, ts):
    r = client.post("/api/phone/enable")
    assert r.status_code == 409 and r.json()["problem"] == "no_credentials"
    assert server.app.state.phone_listener.running is False
    assert ts.calls() == []


async def test_enable_starts_the_listener_then_serves(client, ts, port):
    _creds(client)
    ts.after_ours()
    r = client.post("/api/phone/enable")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["enabled"] and body["listener"] and body["has_credentials"]
    assert body["state"]["url"] == "https://mac-a.tail1234.ts.net"
    assert f"serve --bg --https=443 http://127.0.0.1:{port}" in ts.calls()
    assert client.portal.call(server.app.state.db.get_setting, "phone.enabled") == "1"
    async with httpx.AsyncClient() as http:
        got = await http.get(f"http://127.0.0.1:{port}/api/auth/status")
    assert got.status_code == 200 and got.json()["has_credentials"] is True


def test_enable_with_port_taken_leaves_everything_off(client, ts, port):
    _creds(client)
    ts.use_fixture("other.json")
    r = client.post("/api/phone/enable")
    assert r.status_code == 409
    assert r.json()["state"]["problem"] == "port_taken"
    assert r.json()["state"]["taken_by"] == "http://127.0.0.1:3000"
    assert server.app.state.phone_listener.running is False
    assert client.portal.call(server.app.state.db.get_setting, "phone.enabled") != "1"
    assert not any("serve --bg" in c for c in ts.calls())


def test_enable_with_the_local_port_busy_says_port_busy(client, ts, port):
    _creds(client)
    with socket.socket() as hog:
        hog.bind(("127.0.0.1", port))
        r = client.post("/api/phone/enable")
    assert r.status_code == 409 and r.json()["problem"] == "port_busy"
    assert ts.calls() == []                              # tailscale was never pointed at a port we lack


def test_disable_stops_both(client, ts, port):
    _creds(client)
    ts.after_ours()
    client.post("/api/phone/enable")
    ts.mp.setenv("TS_AFTER_FILE", str(FIX / "empty.json"))
    r = client.post("/api/phone/disable")
    assert r.status_code == 200
    body = r.json()
    assert body["enabled"] is False and body["listener"] is False
    assert "serve --https=443 off" in ts.calls()
    assert server.app.state.phone_listener.running is False
    assert client.portal.call(server.app.state.db.get_setting, "phone.enabled") == "0"


def test_status_starts_nothing(client, ts):
    r = client.get("/api/phone")
    assert r.status_code == 200
    assert r.json()["listener"] is False and r.json()["enabled"] is False
    assert not any("serve --bg" in c for c in ts.calls())


def test_qr_is_svg_of_the_url(client, ts):
    ts.use_fixture("ours.json")
    ts.mp.setattr(config, "SERVE_PORT", 8767)
    r = client.get("/api/phone/qr.svg")
    assert r.status_code == 200 and r.headers["content-type"].startswith("image/svg+xml")
    assert r.text.lstrip().startswith("<svg")


def test_qr_is_404_without_a_url(client, ts):
    assert client.get("/api/phone/qr.svg").status_code == 404


async def test_enable_is_refused_through_the_proxied_listener(client, ts, port):
    _creds(client)
    ts.after_ours()
    assert client.post("/api/phone/enable").status_code == 200
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as phone:
        # The phone is logged in (the listener always demands it) and still may not change the door.
        login = await phone.post("/api/login", json={"username": "tas", "password": "hemmelig123"})
        assert login.json()["ok"]
        # The cookie is Secure (the real door is https); this test talks plain http, so carry it by hand.
        phone.headers["cookie"] = f"glyph_session={login.cookies['glyph_session']}"
        assert (await phone.post("/api/phone/enable")).status_code == 403
        assert (await phone.post("/api/phone/disable")).status_code == 403
    assert server.app.state.phone_listener.running is True


def test_the_listener_comes_back_after_a_restart(monkeypatch, tmp_path, ts, port):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "restart.db"))
    ts.after_ours()
    with TestClient(server.app, client=("127.0.0.1", 50000)) as first:
        _creds(first)
        assert first.post("/api/phone/enable").status_code == 200
        first.portal.call(server.app.state.phone_listener.stop)   # what a process exit does
    assert server.app.state.phone_listener.running is False
    with TestClient(server.app, client=("127.0.0.1", 50000)) as second:
        # What the lifespan built, not what a request says: the person has not touched Settings.
        assert server.app.state.phone_listener.running is True
        second.post("/api/phone/disable")
    assert server.app.state.phone_listener.running is False


def _concurrently(*calls):
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(len(calls)) as pool:
        return [f.result() for f in [pool.submit(c) for c in calls]]


def test_two_enables_at_once_leave_one_listener(client, ts, port):
    _creds(client)
    ts.after_ours()
    rs = _concurrently(lambda: client.post("/api/phone/enable"), lambda: client.post("/api/phone/enable"))
    assert [r.status_code for r in rs] == [200, 200]
    assert server.app.state.phone_listener.running is True
    assert sum("serve --bg" in c for c in ts.calls()) <= 1
    assert all(r.json()["listener"] for r in rs)
    assert client.portal.call(server.app.state.db.get_setting, "phone.enabled") == "1"


def test_enable_racing_disable_ends_consistent(client, ts, port):
    _creds(client)
    ts.after_ours()
    _concurrently(lambda: client.post("/api/phone/enable"), lambda: client.post("/api/phone/disable"))
    on = client.portal.call(server.app.state.db.get_setting, "phone.enabled") == "1"
    assert on == server.app.state.phone_listener.running


@pytest.mark.parametrize("world", ["no_cli", "foreign_443"])
def test_disable_closes_the_door_locally_whatever_tailscale_says(client, ts, port, world, monkeypatch):
    _creds(client)
    ts.after_ours()
    assert client.post("/api/phone/enable").status_code == 200
    if world == "no_cli":
        monkeypatch.setenv("PATH", "/usr/bin:/bin")
    else:
        ts.use_fixture("other.json")
    r = client.post("/api/phone/disable")
    assert r.status_code == 200
    assert server.app.state.phone_listener.running is False
    assert client.portal.call(server.app.state.db.get_setting, "phone.enabled") == "0"
