from fastapi.testclient import TestClient

from glyph.server import app


def test_health_includes_server_name():
    with TestClient(app) as client:
        body = client.get("/health").json()
    assert body["status"] == "ok"
    assert isinstance(body.get("name"), str) and body["name"]  # a friendly server name
