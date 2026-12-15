# tests/backend/test_scope_api.py
from fastapi.testclient import TestClient
from glyph import config, server
from glyph.knowledge.blueprint import BlueprintStore


def test_scope_endpoint_returns_eight_dimensions(tmp_path, monkeypatch):
    import os
    monkeypatch.setattr(config, "GLYPH_HOME", str(tmp_path))
    with TestClient(server.app) as client:
        pid = client.post("/api/projects", json={"name": "P"}).json()["id"]
        sid = client.post(f"/api/projects/{pid}/sessions", json={"title": "S"}).json()["id"]
        store = BlueprintStore(os.path.join(config.GLYPH_HOME, "projects", pid))
        store.set_scope(sid, "purpose", "build a website")
        store.set_scope(sid, "design", "n/a", skipped=True)
        data = client.get(f"/api/sessions/{sid}/scope").json()
        dims = {d["key"]: d for d in data["dimensions"]}
        assert len(data["dimensions"]) == 8
        assert dims["purpose"]["status"] == "covered" and dims["purpose"]["value"] == "build a website"
        assert dims["design"]["status"] == "skipped"
        assert dims["audience"]["status"] == "missing"
        assert dims["purpose"]["label"]  # has a human label


def test_scope_endpoint_says_whether_a_requirements_ledger_scopes_the_session(tmp_path, monkeypatch):
    import os
    from glyph.knowledge.requirements import LedgerStore
    monkeypatch.setattr(config, "GLYPH_HOME", str(tmp_path))
    with TestClient(server.app) as client:
        pid = client.post("/api/projects", json={"name": "P"}).json()["id"]
        sid = client.post(f"/api/projects/{pid}/sessions", json={"title": "S"}).json()["id"]
        assert client.get(f"/api/sessions/{sid}/scope").json()["ledger"] == {"active": False, "confirmed": False}
        ls = LedgerStore(os.path.join(config.GLYPH_HOME, "projects", pid))
        ls.add(sid, [{"area": "Admin", "text": "clean up", "kind": "feature", "source": "interview"}])
        assert client.get(f"/api/sessions/{sid}/scope").json()["ledger"] == {"active": True, "confirmed": False}
        led = ls.load(sid); led.confirmed = True; ls.save(sid, led)
        assert client.get(f"/api/sessions/{sid}/scope").json()["ledger"] == {"active": True, "confirmed": True}
