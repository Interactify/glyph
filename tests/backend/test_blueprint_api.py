# tests/backend/test_blueprint_api.py
import os

import pytest
from fastapi.testclient import TestClient

from glyph import config
from glyph.knowledge.blueprint import BlueprintStore, TaskNode
from glyph.server import app


def test_blueprint_endpoint_returns_the_tree(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "GLYPH_HOME", str(tmp_path))
    with TestClient(app) as client:
        pid = client.post("/api/projects", json={"name": "P"}).json()["id"]
        resp = client.post(f"/api/projects/{pid}/sessions", json={"title": "S"})
        sid = resp.json()["id"]
        # seed a node directly in the project's blueprint store (slug = session id)
        store = BlueprintStore(os.path.join(config.GLYPH_HOME, "projects", pid))
        store.write_node(sid, TaskNode(id="root", title="Build", acceptance="loads"))
        data = client.get(f"/api/sessions/{sid}/blueprint").json()
        assert any(n["id"] == "root" and n["title"] == "Build" for n in data["nodes"])


def test_blueprint_endpoint_returns_empty_for_no_nodes(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "GLYPH_HOME", str(tmp_path))
    with TestClient(app) as client:
        pid = client.post("/api/projects", json={"name": "P"}).json()["id"]
        resp = client.post(f"/api/projects/{pid}/sessions", json={"title": "S"})
        sid = resp.json()["id"]
        data = client.get(f"/api/sessions/{sid}/blueprint").json()
        assert data["nodes"] == []


def test_blueprint_endpoint_unknown_session_returns_empty():
    with TestClient(app) as client:
        data = client.get("/api/sessions/nonexistent-session/blueprint").json()
        assert data["nodes"] == []


def test_blueprint_endpoint_prefers_working_dir_glyph(tmp_path, monkeypatch):
    """When a session has working_dir set, the blueprint endpoint reads from
    <working_dir>/.glyph/ (not the global project dir)."""
    monkeypatch.setattr(config, "GLYPH_HOME", str(tmp_path))
    wd = str(tmp_path / "myproject")
    os.makedirs(wd, exist_ok=True)
    with TestClient(app) as client:
        pid = client.post("/api/projects", json={"name": "P"}).json()["id"]
        resp = client.post(f"/api/projects/{pid}/sessions", json={"title": "S"})
        sid = resp.json()["id"]
        # Set working_dir on the session
        client.patch(f"/api/sessions/{sid}", json={"working_dir": wd})
        # Seed a node in the working_dir/.glyph store (not the global project store)
        local_store = BlueprintStore(os.path.join(wd, ".glyph"))
        local_store.write_node(sid, TaskNode(id="local-task", title="Local", acceptance="works"))
        # The endpoint should read from the .glyph store, not the global project store
        data = client.get(f"/api/sessions/{sid}/blueprint").json()
        assert any(n["id"] == "local-task" for n in data["nodes"])


def test_blueprint_endpoint_global_when_no_working_dir(tmp_path, monkeypatch):
    """When working_dir is NOT set, the blueprint endpoint falls back to the global project dir."""
    monkeypatch.setattr(config, "GLYPH_HOME", str(tmp_path))
    with TestClient(app) as client:
        pid = client.post("/api/projects", json={"name": "P"}).json()["id"]
        resp = client.post(f"/api/projects/{pid}/sessions", json={"title": "S"})
        sid = resp.json()["id"]
        # Seed a node in the global project dir (no working_dir set)
        global_store = BlueprintStore(os.path.join(config.GLYPH_HOME, "projects", pid))
        global_store.write_node(sid, TaskNode(id="global-task", title="Global", acceptance="ok"))
        data = client.get(f"/api/sessions/{sid}/blueprint").json()
        assert any(n["id"] == "global-task" for n in data["nodes"])


class _FakeDB:
    def __init__(self, working_dir=""): self._wd = working_dir
    async def get_session(self, sid): return {"id": sid, "working_dir": self._wd}


def _wire(tool, fallback_dir, working_dir=""):
    tool.db = _FakeDB(working_dir)
    tool.session_id = "s1"
    tool.fallback_dir = fallback_dir
    return tool


async def _scope_all(fallback_dir, working_dir=""):
    """Seed all 8 scope dimensions so task tools are unblocked."""
    from glyph.builtin.tools import ScopeSetTool, ScopeSetArgs
    from glyph.knowledge.scope import SCOPE_DIMENSIONS
    for k, _ in SCOPE_DIMENSIONS:
        await _wire(ScopeSetTool(), fallback_dir, working_dir=working_dir).run(
            ScopeSetArgs(dimension=k, value="x"))


async def test_task_write_emits_blueprint_updated_when_emit_set(tmp_path):
    """task_write calls self.emit(BlueprintUpdated()) after a successful write when emit is set."""
    from glyph.builtin.tools import TaskWriteTool, TaskWriteArgs

    fd = str(tmp_path / "p")
    await _scope_all(fd)
    tool = _wire(TaskWriteTool(), fd)
    emitted = []
    tool.emit = lambda event: emitted.append(event)

    result = await tool.run(TaskWriteArgs(id="t1", title="Do something", acceptance="works"))
    assert result["ok"] is True
    assert len(emitted) == 1
    assert emitted[0].type == "blueprint_updated"


async def test_task_write_does_not_emit_when_emit_not_set(tmp_path):
    """task_write with no emit set doesn't fail — emit is optional."""
    from glyph.builtin.tools import TaskWriteTool, TaskWriteArgs

    fd = str(tmp_path / "p")
    await _scope_all(fd)
    tool = _wire(TaskWriteTool(), fd)
    # emit is None by default — should not raise

    result = await tool.run(TaskWriteArgs(id="t1", title="Do something"))
    assert result["ok"] is True


async def test_task_status_emits_blueprint_updated(tmp_path):
    from glyph.builtin.tools import TaskWriteTool, TaskWriteArgs, TaskStatusTool, TaskStatusArgs

    fd = str(tmp_path / "p")
    await _scope_all(fd)
    await _wire(TaskWriteTool(), fd).run(TaskWriteArgs(id="t1", title="X"))

    status_tool = _wire(TaskStatusTool(), fd)
    emitted = []
    status_tool.emit = lambda event: emitted.append(event)

    await status_tool.run(TaskStatusArgs(id="t1", status="done"))
    assert len(emitted) == 1
    assert emitted[0].type == "blueprint_updated"


async def test_task_decompose_emits_blueprint_updated(tmp_path):
    from glyph.builtin.tools import TaskWriteTool, TaskWriteArgs, TaskDecomposeTool, TaskDecomposeArgs

    fd = str(tmp_path / "p")
    await _scope_all(fd)
    await _wire(TaskWriteTool(), fd).run(TaskWriteArgs(id="root", title="Root"))

    decompose_tool = _wire(TaskDecomposeTool(), fd)
    emitted = []
    decompose_tool.emit = lambda event: emitted.append(event)

    await decompose_tool.run(TaskDecomposeArgs(
        parent="root",
        children=[{"id": "c1", "title": "Child 1"}]
    ))
    assert len(emitted) == 1
    assert emitted[0].type == "blueprint_updated"


def test_blueprint_endpoint_includes_delegation_id(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "GLYPH_HOME", str(tmp_path))
    with TestClient(app) as client:
        pid = client.post("/api/projects", json={"name": "P"}).json()["id"]
        sid = client.post(f"/api/projects/{pid}/sessions", json={"title": "S"}).json()["id"]
        store = BlueprintStore(os.path.join(config.GLYPH_HOME, "projects", pid))
        store.write_node(sid, TaskNode(id="t1", title="X", delegation_id="del-1"))
        node = client.get(f"/api/sessions/{sid}/blueprint").json()["nodes"][0]
        assert node["delegation_id"] == "del-1"


def test_blueprint_endpoint_includes_check_results(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "GLYPH_HOME", str(tmp_path))
    with TestClient(app) as client:
        pid = client.post("/api/projects", json={"name": "P"}).json()["id"]
        sid = client.post(f"/api/projects/{pid}/sessions", json={"title": "S"}).json()["id"]
        store = BlueprintStore(os.path.join(config.GLYPH_HOME, "projects", pid))
        cr = [{"name": "npm test", "passed": True, "output": "ok"}]
        store.write_node(sid, TaskNode(id="t1", title="X", check_results=cr))
        node = client.get(f"/api/sessions/{sid}/blueprint").json()["nodes"][0]
        assert node["check_results"] == cr


def test_blueprint_endpoint_includes_after(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "GLYPH_HOME", str(tmp_path))
    with TestClient(app) as client:
        pid = client.post("/api/projects", json={"name": "P"}).json()["id"]
        sid = client.post(f"/api/projects/{pid}/sessions", json={"title": "S"}).json()["id"]
        store = BlueprintStore(os.path.join(config.GLYPH_HOME, "projects", pid))
        store.write_node(sid, TaskNode(id="a", title="A"))
        store.write_node(sid, TaskNode(id="b", title="B", after=["a"]))
        nodes = {n["id"]: n for n in client.get(f"/api/sessions/{sid}/blueprint").json()["nodes"]}
        assert nodes["a"]["after"] is None
        assert nodes["b"]["after"] == ["a"]
