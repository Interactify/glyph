"""A conversation can keep its own model: stored on the session, validated against what the
servers actually list (fakes only, no network)."""
import argparse
import json

import httpx
import pytest
from fastapi.testclient import TestClient

import glyph.server as server
from glyph import cli, model_servers
from glyph.model_servers import ChatModel, ServerModels
from glyph.phone.proxied import ProxiedApp


def _fake_listing(monkeypatch, reachable=True):
    async def fake(servers, **kw):
        return [ServerModels("primary", "Primary", True, [ChatModel("qwen", "primary::qwen", "ready", None, None)]),
                ServerModels("gpu", "GPU box", reachable,
                             [ChatModel("glm", "gpu::glm", "ready", None, None)] if reachable else [])]
    monkeypatch.setattr(model_servers, "list_chat_models", fake)


@pytest.fixture
def client(monkeypatch):
    _fake_listing(monkeypatch)
    with TestClient(server.app) as c:
        yield c


def _make(c):
    pid = c.post("/api/projects", json={"name": "p"}).json()["id"]
    sid = c.post(f"/api/projects/{pid}/sessions", json={"title": "t"}).json()["id"]
    return pid, sid


def _sessions(c, pid):
    return {s["id"]: s for s in c.get(f"/api/projects/{pid}/sessions").json()}


async def test_the_column_exists_and_defaults_to_empty(db):
    await db.create_session("s1", "p1", "t")
    assert (await db.get_session("s1"))["model"] == ""
    await db.set_session_model("s1", "gpu::glm")
    assert (await db.get_session("s1"))["model"] == "gpu::glm"


def test_patch_sets_a_listed_model(client):
    pid, sid = _make(client)
    r = client.patch(f"/api/sessions/{sid}", json={"model": "gpu::glm"})
    assert r.status_code == 200
    assert _sessions(client, pid)[sid]["model"] == "gpu::glm"


@pytest.mark.parametrize("ref", ["glm", "nope::glm", "gpu::missing", "gpu::"])
def test_patch_refuses_an_unknown_ref_and_stores_nothing(client, ref):
    pid, sid = _make(client)
    r = client.patch(f"/api/sessions/{sid}", json={"model": ref, "title": "renamed"})
    assert r.status_code == 400 and r.json()["error"]
    s = _sessions(client, pid)[sid]
    assert (s["model"] or "") == "" and s["title"] == "t"


def test_patch_names_the_server_and_model_in_the_refusal(client):
    _, sid = _make(client)
    assert "is not listed on GPU box" in client.patch(
        f"/api/sessions/{sid}", json={"model": "gpu::missing"}).json()["error"]


def test_an_unreachable_server_is_refused(monkeypatch):
    _fake_listing(monkeypatch, reachable=False)
    with TestClient(server.app) as c:
        _, sid = _make(c)
        r = c.patch(f"/api/sessions/{sid}", json={"model": "gpu::glm"})
        assert r.status_code == 400 and r.json()["error"] == "could not reach GPU box"


def test_patch_with_empty_clears_the_choice(client):
    pid, sid = _make(client)
    client.patch(f"/api/sessions/{sid}", json={"model": "gpu::glm"})
    assert client.patch(f"/api/sessions/{sid}", json={"model": ""}).status_code == 200
    assert _sessions(client, pid)[sid]["model"] == ""


def test_the_route_is_behind_login_through_the_phone_listener(monkeypatch):
    _fake_listing(monkeypatch)
    from glyph.auth import hash_password
    monkeypatch.setitem(server.LLM_SETTINGS, "auth_username", "u")
    monkeypatch.setitem(server.LLM_SETTINGS, "auth_password_hash", hash_password("pw"))
    with TestClient(server.app) as plain:
        _, sid = _make(plain)
        prox = TestClient(ProxiedApp(server.app), base_url="https://testserver")
        assert prox.patch(f"/api/sessions/{sid}", json={"model": "gpu::glm"}).status_code == 401
        assert prox.post("/api/login", json={"username": "u", "password": "pw"}).status_code == 200
        assert prox.patch(f"/api/sessions/{sid}", json={"model": "gpu::glm"}).status_code == 200


def _stub(monkeypatch, handler):
    monkeypatch.setattr(cli, "server_up", lambda: True)
    monkeypatch.setattr(cli, "_client", lambda: httpx.Client(
        base_url=cli.BASE, transport=httpx.MockTransport(handler)))


def test_cli_sets_and_clears(monkeypatch):
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path, json.loads(request.content)))
        return httpx.Response(200, json={"ok": True})

    _stub(monkeypatch, handler)
    cli.cmd_session(argparse.Namespace(op="model", session_id="sid12345", value=["gpu::glm"]))
    cli.cmd_session(argparse.Namespace(op="model", session_id="sid12345", value=["default"]))
    assert seen == [("PATCH", "/api/sessions/sid12345", {"model": "gpu::glm"}),
                    ("PATCH", "/api/sessions/sid12345", {"model": ""})]


def test_cli_reports_a_refusal(monkeypatch, capsys):
    _stub(monkeypatch, lambda r: httpx.Response(400, json={"error": "could not reach GPU box"}))
    with pytest.raises(SystemExit) as e:
        cli.cmd_session(argparse.Namespace(op="model", session_id="sid12345", value=["gpu::glm"]))
    assert e.value.code == 1 and "could not reach GPU box" in capsys.readouterr().err
