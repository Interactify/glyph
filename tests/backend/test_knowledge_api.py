import os

import pytest
from fastapi.testclient import TestClient

from glyph import server
from glyph.knowledge.models import Skill
from glyph.knowledge.store import KnowledgeStore


@pytest.fixture
def store(monkeypatch, tmp_path):
    home = str(tmp_path / "home")
    monkeypatch.setattr(server.config, "GLYPH_HOME", home)
    monkeypatch.setattr(server.config, "GLOBAL_DIR", home)
    # mirrors server.project_store("p1")
    return KnowledgeStore(home, os.path.join(home, "projects", "p1"))


def test_get_knowledge_lists_skills_and_memory(store):
    store.save_skill(Skill(name="Deploy", description="d", body="rsync", tier="project"))
    store.append_memory("Server at example.com", "global")

    client = TestClient(server.app)
    data = client.get("/api/knowledge", params={"project_id": "p1"}).json()

    assert any(s["name"] == "Deploy" for s in data["skills"])
    assert "Server at example.com" in data["memory"]["global"]


def test_delete_skill_endpoint(store):
    store.save_skill(Skill(name="Temp", description="d", body="b", tier="project"))
    client = TestClient(server.app)
    resp = client.request("DELETE", "/api/skills",
                          json={"name": "Temp", "tier": "project", "project_id": "p1"})
    assert resp.status_code == 200
    assert [s for s in store.list_skills() if s.tier != "builtin"] == []


def test_save_skill_endpoint_edits(store):
    store.save_skill(Skill(name="Deploy", description="old", body="old body", tier="project"))
    client = TestClient(server.app)
    resp = client.put("/api/skills", json={
        "name": "Deploy", "description": "new", "body": "new body",
        "tier": "project", "project_id": "p1",
    })
    assert resp.status_code == 200
    skills = store.list_skills()
    assert skills[0].body == "new body"
    assert skills[0].description == "new"


def test_edit_memory_endpoint(store):
    store.append_memory("old fact", "global")
    client = TestClient(server.app)
    resp = client.put("/api/memory", json={
        "old_fact": "old fact", "new_fact": "new fact",
        "tier": "global", "project_id": "p1",
    })
    assert resp.status_code == 200
    mem = store.read_memory()["global"]
    assert "new fact" in mem
    assert "old fact" not in mem


def test_delete_memory_endpoint(store):
    store.append_memory("junk fact", "project")
    client = TestClient(server.app)
    resp = client.request("DELETE", "/api/memory",
                          json={"fact": "junk fact", "tier": "project", "project_id": "p1"})
    assert resp.status_code == 200
    assert "junk fact" not in store.read_memory()["project"]
