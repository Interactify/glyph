"""Finding a project's beta deploy (steps 3–5 design §5): code lists the deploy scripts it can see —
never runs one — warns about a script made to run ON a server, suggests the beta address and the parts
a script covers; the person confirms one, and only a found command can be confirmed."""
from __future__ import annotations

import json

from fastapi.testclient import TestClient

from glyph import server
from glyph.github.desk_deploy import find_candidates, fingerprint

DEPLOY_SH = """#!/usr/bin/env bash
#
# Deploy the api and the hive to beta.
# Usage: ./deploy.sh
set -euo pipefail
tar czf - ../acme-api | ssh beta 'tar xzf -'
tar czf - ../acme-hive | ssh beta 'tar xzf -'
curl -s https://beta.example.com/app/health
"""


def _tree(tmp_path):
    root = tmp_path / "acme"
    for name in ("acme-api", "acme-hive", "site", "deploy-beta"):
        (root / name).mkdir(parents=True)
    (root / "deploy-beta" / "deploy.sh").write_text(DEPLOY_SH)
    (root / "deploy-beta" / "package.json").write_text(json.dumps({"scripts": {"deploy:beta": "./deploy.sh"}}))
    (root / "site" / "package.json").write_text(json.dumps(
        {"scripts": {"deploy": "npm run build && npm run pm2:restart", "build": "next build"}}))
    parts = [{"name": n, "root_dir": str(root / n)} for n in ("acme-api", "acme-hive", "site")]
    return root, parts


def test_finds_shell_script_with_about_url_and_covers(tmp_path):
    root, parts = _tree(tmp_path)
    got = {(c.folder, c.command): c for c in find_candidates(parts)}
    c = got[(str(root / "deploy-beta"), "./deploy.sh")]
    assert "Deploy the api and the hive to beta." in c.about
    assert c.suggested_url == "https://beta.example.com"
    assert c.covers == ["acme-api", "acme-hive"]
    assert c.warning == ""
    assert (str(root / "deploy-beta"), "npm run deploy:beta") in got


def test_warns_on_server_side_script(tmp_path):
    root, parts = _tree(tmp_path)
    c = next(c for c in find_candidates(parts) if c.folder == str(root / "site"))
    assert c.command == "npm run deploy" and "pm2" in c.warning and c.covers == ["site"]


def test_fingerprint_changes_with_script(tmp_path):
    root, _parts = _tree(tmp_path)
    folder = str(root / "deploy-beta")
    a = fingerprint(folder, "./deploy.sh")
    b = fingerprint(folder, "npm run deploy:beta")
    (root / "deploy-beta" / "deploy.sh").write_text(DEPLOY_SH + "echo more\n")
    assert fingerprint(folder, "./deploy.sh") != a
    assert fingerprint(folder, "npm run deploy:beta") != b        # the script line calls the file


def _client(monkeypatch, tmp_path):
    monkeypatch.setattr(server.config, "DB_PATH", str(tmp_path / "s.db"))
    monkeypatch.setattr(server.config, "GLYPH_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(server.config, "GLOBAL_DIR", str(tmp_path / "home"))
    return TestClient(server.app)


async def _project(db, parts):
    await db.create_project("p1", "Acme")
    for p in parts:
        await db.create_part("p1", p["name"], p["root_dir"])


def test_put_refuses_free_text_command_and_http_url_and_stores_fingerprint(monkeypatch, tmp_path):
    root, parts = _tree(tmp_path)
    folder = str(root / "deploy-beta")
    with _client(monkeypatch, tmp_path) as client:
        client.portal.call(_project, server.app.state.db, parts)
        cands = client.get("/api/projects/p1/deploy/candidates").json()["candidates"]
        assert any(c["command"] == "./deploy.sh" for c in cands)
        bad = client.put("/api/projects/p1/deploys", json={"folder": folder, "command": "rm -rf /",
                                                          "beta_url": "https://beta.example.com", "parts": []})
        assert bad.status_code == 400
        http = client.put("/api/projects/p1/deploys", json={"folder": folder, "command": "./deploy.sh",
                                                           "beta_url": "http://beta.example.com", "parts": []})
        assert http.status_code == 400
        unknown = client.put("/api/projects/p1/deploys", json={"folder": folder, "command": "./deploy.sh",
                                                              "beta_url": "https://beta.example.com",
                                                              "parts": ["nope"]})
        assert unknown.status_code == 400
        ok = client.put("/api/projects/p1/deploys", json={
            "folder": folder, "command": "./deploy.sh", "beta_url": "https://beta.example.com",
            "parts": ["acme-api", "acme-hive"]}).json()
        assert ok["ok"] and ok["deploy"]["fingerprint"] == fingerprint(folder, "./deploy.sh")
        again = client.put("/api/projects/p1/deploys", json={
            "folder": folder, "command": "./deploy.sh", "beta_url": "https://beta.example.com",
            "parts": ["acme-api"]}).json()
        listed = client.get("/api/projects/p1/deploys").json()["deploys"]
        assert len(listed) == 1 and listed[0]["parts"] == ["acme-api"] and again["deploy"]["id"] == ok["deploy"]["id"]
        assert listed[0]["changed"] is False
        # Changed after it was confirmed: said now, before any deploy is due; confirming clears it.
        script = root / "deploy-beta" / "deploy.sh"
        script.write_text(script.read_text() + "\necho changed\n")
        assert client.get("/api/projects/p1/deploys").json()["deploys"][0]["changed"] is True
        client.put("/api/projects/p1/deploys", json={"folder": folder, "command": "./deploy.sh",
                                                     "beta_url": "https://beta.example.com", "parts": ["acme-api"]})
        assert client.get("/api/projects/p1/deploys").json()["deploys"][0]["changed"] is False
        assert client.delete(f"/api/projects/p1/deploys/{ok['deploy']['id']}").json()["ok"]
        assert client.get("/api/projects/p1/deploys").json()["deploys"] == []
