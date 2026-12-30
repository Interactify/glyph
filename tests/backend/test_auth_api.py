from fastapi.testclient import TestClient
from glyph import config, server


def _client(monkeypatch, tmp_path, *, loopback=False):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "s.db"))
    if loopback:
        return TestClient(server.app, client=("127.0.0.1", 50000))
    return TestClient(server.app)


def test_set_credentials_then_status(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as client:   # network_access off → no auth gate in tests
        r = client.put("/api/auth/credentials", json={"username": "tas", "password": "hemmelig123"})
        assert r.json()["ok"] is True
        st = client.get("/api/auth/status").json()
        assert st["has_credentials"] is True and st["network_access"] is False
        # the hash is stored, not the plaintext
        assert server.LLM_SETTINGS["auth_password_hash"].startswith("pbkdf2$")
        assert "hemmelig123" not in server.LLM_SETTINGS["auth_password_hash"]


def test_login_and_protected_access(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as client:
        client.put("/api/auth/credentials", json={"username": "tas", "password": "hemmelig123"})
        monkeypatch.setitem(server.LLM_SETTINGS, "network_access", True)   # turn the gate ON
        # TestClient is a NON-loopback client → a protected route now needs a session
        assert client.get("/api/projects").status_code == 401
        assert client.post("/api/login", json={"username": "tas", "password": "forkert"}).status_code == 401
        r = client.post("/api/login", json={"username": "tas", "password": "hemmelig123"})
        assert r.json()["ok"] is True   # sets the glyph_session cookie on the client
        assert client.get("/api/projects").status_code == 200   # now authorized via the cookie
        client.post("/api/logout")
        assert client.get("/api/projects").status_code == 401   # cookie cleared


def test_gate_off_means_no_auth(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as client:   # network_access stays False
        assert client.get("/api/projects").status_code == 200   # no auth required (default)


def test_exempt_paths_bypass_gate(monkeypatch, tmp_path):
    """With network_access on and no session, /api/auth/status and /api/logout must not 401."""
    with _client(monkeypatch, tmp_path) as client:
        monkeypatch.setitem(server.LLM_SETTINGS, "network_access", True)
        # exempt paths return 200
        assert client.get("/api/auth/status").status_code == 200
        assert client.post("/api/logout").status_code == 200
        # gate is still active for other /api/* routes
        assert client.get("/api/projects").status_code == 401


def test_set_credentials_loopback_only_when_network_on(monkeypatch, tmp_path):
    """PUT /api/auth/credentials must 403 when network_access is on and client is non-loopback."""
    with _client(monkeypatch, tmp_path) as client:
        monkeypatch.setitem(server.LLM_SETTINGS, "network_access", True)
        # TestClient sends requests that appear as testclient host (non-loopback)
        r = client.put("/api/auth/credentials", json={"username": "tas", "password": "hemmelig123"})
        assert r.status_code == 403
        assert r.json()["ok"] is False


def test_set_credentials_empty_username_rejected(monkeypatch, tmp_path):
    """PUT /api/auth/credentials with empty username must 400."""
    with _client(monkeypatch, tmp_path) as client:  # network_access off
        r = client.put("/api/auth/credentials", json={"username": "  ", "password": "hemmelig123"})
        assert r.status_code == 400
        assert r.json()["ok"] is False


def test_set_credentials_empty_password_rejected(monkeypatch, tmp_path):
    """PUT /api/auth/credentials with empty password must 400."""
    with _client(monkeypatch, tmp_path) as client:  # network_access off
        r = client.put("/api/auth/credentials", json={"username": "tas", "password": ""})
        assert r.status_code == 400
        assert r.json()["ok"] is False


def test_enable_network_requires_credentials(monkeypatch, tmp_path):
    monkeypatch.setitem(server.LLM_SETTINGS, "auth_username", "")
    monkeypatch.setitem(server.LLM_SETTINGS, "auth_password_hash", "")
    with _client(monkeypatch, tmp_path, loopback=True) as client:
        # no creds yet → enabling is refused
        assert client.put("/api/auth/network", json={"enabled": True}).status_code == 400
        client.put("/api/auth/credentials", json={"username": "tas", "password": "hemmelig123"})
        r = client.put("/api/auth/network", json={"enabled": True})
        assert r.json()["network_access"] is True
        assert server.LLM_SETTINGS["network_access"] is True
        # a local client can disable it
        assert client.put("/api/auth/network", json={"enabled": False}).json()["network_access"] is False


def test_network_setting_requires_local_or_authenticated_client(monkeypatch, tmp_path):
    from glyph.auth import hash_password

    with _client(monkeypatch, tmp_path) as client:
        monkeypatch.setitem(server.LLM_SETTINGS, "network_access", True)
        monkeypatch.setitem(server.LLM_SETTINGS, "auth_username", "tas")
        monkeypatch.setitem(server.LLM_SETTINGS, "auth_password_hash", hash_password("hemmelig123"))

        # TestClient's default peer is non-loopback, like a request from another LAN device.
        refused = client.put("/api/auth/network", json={"enabled": False})
        assert refused.status_code == 403
        assert server.LLM_SETTINGS["network_access"] is True
        assert client.get("/api/projects").status_code == 401

        # A valid session authorizes the same remote setting change.
        login = client.post("/api/login", json={"username": "tas", "password": "hemmelig123"})
        assert login.status_code == 200
        changed = client.put("/api/auth/network", json={"enabled": False})
        assert changed.status_code == 200
        assert changed.json()["network_access"] is False
        assert server.LLM_SETTINGS["network_access"] is False
