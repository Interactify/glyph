"""A request that came through `tailscale serve` arrives from 127.0.0.1 — and Glyph trusted
127.0.0.1 completely: no login, and the right to change the password. The serve listener marks
its requests proxied, and nothing proxied is loopback."""
import pytest
from fastapi.testclient import TestClient

import glyph.server as server
from glyph.phone.proxied import ProxiedApp, is_proxied

LOOPBACK_GUARDED = [
    ("put", "/api/auth/credentials", {"username": "x", "password": "y"}),
    ("put", "/api/auth/network", {"enabled": False}),
]


@pytest.fixture
def proxied():
    with TestClient(server.app) as plain:              # runs the lifespan once
        # https like the real door: the proxied login cookie is Secure and a browser only sends it back there.
        yield plain, TestClient(ProxiedApp(server.app), base_url="https://testserver")


def test_the_wrapper_marks_the_scope():
    seen = {}

    async def app(scope, receive, send):
        seen["p"] = is_proxied(scope)
    import asyncio
    asyncio.run(ProxiedApp(app)({"type": "http"}, None, None))
    assert seen["p"] is True
    assert is_proxied({"type": "http"}) is False


def test_every_loopback_guard_refuses_a_proxied_request(proxied):
    plain, prox = proxied
    for method, path, body in LOOPBACK_GUARDED:
        r = getattr(prox, method)(path, json=body)
        assert r.status_code in (401, 403), (path, r.status_code)


def test_proxied_requests_need_login_even_with_network_access_off(proxied, monkeypatch):
    plain, prox = proxied
    monkeypatch.setitem(server.LLM_SETTINGS, "network_access", False)
    assert prox.get("/api/projects").status_code == 401
    assert plain.get("/api/projects").status_code == 200      # the local app is unchanged


def test_auth_status_never_calls_a_proxied_caller_authed(proxied):
    plain, prox = proxied
    assert prox.get("/api/auth/status").json()["authed"] is False


def test_the_socket_refuses_a_proxied_caller_without_a_session(proxied):
    plain, prox = proxied
    from starlette.websockets import WebSocketDisconnect
    with pytest.raises(WebSocketDisconnect):
        with prox.websocket_connect("/ws") as ws:
            ws.receive_json()


def test_settings_never_return_the_password_hash(proxied, monkeypatch):
    plain, _ = proxied
    monkeypatch.setitem(server.LLM_SETTINGS, "auth_password_hash", "pbkdf2$1$a$b")
    assert "auth_password_hash" not in plain.get("/api/settings").json()


def test_a_settings_save_keeps_the_stored_hash(proxied, monkeypatch):
    plain, _ = proxied
    monkeypatch.setitem(server.LLM_SETTINGS, "auth_password_hash", "pbkdf2$1$a$b")
    body = plain.get("/api/settings").json()
    plain.put("/api/settings", json={"base_url": body["base_url"], "model": body["model"]})
    assert server.LLM_SETTINGS["auth_password_hash"] == "pbkdf2$1$a$b"


def test_a_logged_in_proxied_client_is_let_in(proxied, monkeypatch):
    # Guards against a refuse-everything regression: proxied is not loopback, but a session works.
    from glyph.auth import hash_password
    plain, prox = proxied
    monkeypatch.setitem(server.LLM_SETTINGS, "auth_username", "u")
    monkeypatch.setitem(server.LLM_SETTINGS, "auth_password_hash", hash_password("pw"))
    assert prox.get("/api/projects").status_code == 401
    login = prox.post("/api/login", json={"username": "u", "password": "pw"})
    assert login.status_code == 200
    assert prox.get("/api/projects").status_code == 200
    assert prox.get("/api/auth/status").json()["authed"] is True
    # The test client's websocket is plain ws, which never carries a Secure cookie; hand it over.
    with prox.websocket_connect("/ws", headers={"cookie": f"glyph_session={login.cookies['glyph_session']}"}):
        pass


async def _tiny(scope, receive, send):
    if scope["type"] == "http":
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})


def _free_port():
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_a_busy_port_raises_oserror_and_the_loop_survives():
    import asyncio
    import socket
    from glyph.phone.proxied import ServeListener

    async def go():
        holder = socket.socket()
        holder.bind(("127.0.0.1", 0))
        holder.listen()
        busy = holder.getsockname()[1]
        lst = ServeListener()
        with pytest.raises(OSError):
            await lst.start(_tiny, busy)
        assert lst.running is False
        holder.close()
        await asyncio.sleep(0)                      # the loop is still ours
        free = _free_port()
        await lst.start(_tiny, free)
        assert lst.running is True
        await lst.start(_tiny, free)                # a second start is a no-op
        await lst.stop()
        assert lst.running is False
        with socket.socket() as s:                  # the port is free again
            s.bind(("127.0.0.1", free))
    asyncio.run(go())


def test_starting_does_not_touch_the_main_servers_log_level():
    import asyncio
    import logging
    from glyph.phone.proxied import ServeListener
    before = logging.getLogger("uvicorn.error").level

    async def go():
        lst = ServeListener()
        await lst.start(_tiny, _free_port())
        await lst.stop()
    asyncio.run(go())
    assert logging.getLogger("uvicorn.error").level == before


def test_the_proxied_login_cookie_is_secure_and_a_plain_one_is_not(proxied, monkeypatch):
    from glyph.auth import hash_password
    plain, prox = proxied
    monkeypatch.setitem(server.LLM_SETTINGS, "auth_username", "u")
    monkeypatch.setitem(server.LLM_SETTINGS, "auth_password_hash", hash_password("pw"))
    body = {"username": "u", "password": "pw"}
    assert "secure" in prox.post("/api/login", json=body).headers["set-cookie"].lower()
    assert "secure" not in plain.post("/api/login", json=body).headers["set-cookie"].lower()


def test_a_wrong_username_still_pays_for_a_password_check(proxied, monkeypatch):
    # Without it a wrong username answers ~100 ms faster and tells an attacker which names exist.
    import glyph.auth as auth
    from glyph.auth import hash_password
    plain, _ = proxied
    monkeypatch.setitem(server.LLM_SETTINGS, "auth_username", "u")
    monkeypatch.setitem(server.LLM_SETTINGS, "auth_password_hash", hash_password("pw"))
    calls = []
    real = auth.verify_password
    monkeypatch.setattr(auth, "verify_password", lambda p, h: calls.append(h) or real(p, h))
    assert plain.post("/api/login", json={"username": "nobody", "password": "pw"}).status_code == 401
    assert len(calls) == 1
