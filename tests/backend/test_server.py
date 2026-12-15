from fastapi.testclient import TestClient

from glyph import server
from glyph.agent.llm import AssistantTurn, ToolCall
from glyph.tools.base import ToolRegistry
from glyph.tools.shell import ShellTool


class ScriptedLLM:
    def __init__(self, turns):
        self.turns = list(turns)
        self.calls = 0

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        turn = self.turns[self.calls]
        self.calls += 1
        return turn


def _fresh_llm(model=None):
    return ScriptedLLM([
        AssistantTurn(content="",
                      tool_calls=[ToolCall("c1", "shell", '{"command": "echo hi"}')]),
        AssistantTurn(content="All done.", tool_calls=[]),
        AssistantTurn(content='{"skills":[],"memory":[]}', tool_calls=[]),  # reflection
    ])


def test_enqueue_runs_and_broadcasts(monkeypatch, tmp_path):
    monkeypatch.setattr(server.config, "DB_PATH", str(tmp_path / "t.db"))
    monkeypatch.setattr(server.config, "GLYPH_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(server.config, "GLOBAL_DIR", str(tmp_path / "home"))
    monkeypatch.setattr(server, "build_llm", _fresh_llm)
    monkeypatch.setattr(server, "build_registry", lambda store=None, disabled=None: ToolRegistry([ShellTool()]))

    with TestClient(server.app) as client:
        pid = client.post("/api/projects", json={"name": "P"}).json()["id"]
        sid = client.post(f"/api/projects/{pid}/sessions", json={"title": "S"}).json()["id"]

        with client.websocket_connect("/ws") as ws:
            client.post(f"/api/sessions/{sid}/tasks", json={"text": "say hi"})
            client.post("/api/queue/resume")
            seen = []
            while True:
                e = ws.receive_json()
                seen.append(e)
                if e.get("type") == "session_status" and e.get("status") == "done":
                    break

        types = [e.get("type") for e in seen]
        assert "run_started" in types
        assert "tool_call_result" in types
        # every streamed event is tagged with the session it belongs to
        assert all(e.get("session_id") == sid for e in seen if "session_id" in e)

        # history persisted
        msgs = client.get(f"/api/sessions/{sid}/messages").json()
        roles = [m["role"] for m in msgs]
        assert "user" in roles and "assistant" in roles


def test_health():
    client = TestClient(server.app)
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


def test_list_tools_includes_learn(monkeypatch, tmp_path):
    monkeypatch.setattr(server.config, "DB_PATH", str(tmp_path / "t.db"))
    monkeypatch.setattr(server.config, "GLYPH_HOME", str(tmp_path / "home"))
    with TestClient(server.app) as client:
        tools = client.get("/api/tools").json()
        names = {t["name"] for t in tools}
        assert "learn" in names
        assert "remember" in names


def test_settings_roundtrip_verify_before_done(monkeypatch, tmp_path):
    monkeypatch.setattr(server.config, "DB_PATH", str(tmp_path / "t.db"))
    monkeypatch.setattr(server.config, "GLYPH_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(server.config, "GLOBAL_DIR", str(tmp_path / "home"))
    with TestClient(server.app) as client:
        base = {"base_url": "http://localhost:1234/v1", "model": "m"}
        assert client.put("/api/settings", json={**base, "verify_before_done": False}).json()["ok"] is True
        assert client.get("/api/settings").json()["verify_before_done"] is False
        assert client.put("/api/settings", json={**base, "verify_before_done": True}).json()["ok"] is True
        assert client.get("/api/settings").json()["verify_before_done"] is True


def test_settings_roundtrip_skill_archive_days(monkeypatch, tmp_path):
    monkeypatch.setattr(server.config, "DB_PATH", str(tmp_path / "t.db"))
    monkeypatch.setattr(server.config, "GLYPH_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(server.config, "GLOBAL_DIR", str(tmp_path / "home"))
    with TestClient(server.app) as client:
        base = {"base_url": "http://localhost:1234/v1", "model": "m"}
        assert client.put("/api/settings", json={**base, "skill_archive_days": 14}).json()["ok"] is True
        assert client.get("/api/settings").json()["skill_archive_days"] == 14


def test_settings_roundtrip_max_steps(monkeypatch, tmp_path):
    monkeypatch.setattr(server.config, "DB_PATH", str(tmp_path / "t.db"))
    monkeypatch.setattr(server.config, "GLYPH_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(server.config, "GLOBAL_DIR", str(tmp_path / "home"))
    with TestClient(server.app) as client:
        base = {"base_url": "http://localhost:1234/v1", "model": "m"}
        assert client.put("/api/settings", json={**base, "max_steps": 40}).json()["ok"] is True
        assert client.get("/api/settings").json()["max_steps"] == 40
        assert client.put("/api/settings", json={**base, "max_steps": 0}).json()["ok"] is True
        assert client.get("/api/settings").json()["max_steps"] == 0


def test_archived_skills_list_and_restore(monkeypatch, tmp_path):
    monkeypatch.setattr(server.config, "DB_PATH", str(tmp_path / "t.db"))
    monkeypatch.setattr(server.config, "GLYPH_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(server.config, "GLOBAL_DIR", str(tmp_path / "home"))
    with TestClient(server.app) as client:
        pid = client.post("/api/projects", json={"name": "P"}).json()["id"]
        from glyph.knowledge.models import Skill
        store = server.project_store(pid)
        store.save_skill(Skill(name="Brew", description="d", body="b", tier="project", origin="agent"))
        store.archive_skill("Brew", "project")

        archived = client.get(f"/api/skills/archived?project_id={pid}").json()["skills"]
        assert any(s["name"] == "Brew" for s in archived)

        assert client.post("/api/skills/restore",
                           json={"name": "Brew", "tier": "project", "project_id": pid}).json()["ok"] is True
        names = {s["name"] for s in client.get(f"/api/knowledge?project_id={pid}").json()["skills"]}
        assert "Brew" in names
        assert client.get(f"/api/skills/archived?project_id={pid}").json()["skills"] == []


def test_queue_pause_resume_and_shape(monkeypatch, tmp_path):
    monkeypatch.setattr(server.config, "DB_PATH", str(tmp_path / "t.db"))
    monkeypatch.setattr(server.config, "GLYPH_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(server.config, "GLOBAL_DIR", str(tmp_path / "home"))
    with TestClient(server.app) as client:
        q = client.get("/api/queue").json()
        assert "paused" in q and "items" in q
        assert q["paused"] is False  # default running — the queue auto-runs on startup
        assert client.post("/api/queue/resume").json()["paused"] is False
        assert client.get("/api/queue").json()["paused"] is False
        assert client.post("/api/queue/pause").json()["paused"] is True


def test_queue_remove(monkeypatch, tmp_path):
    monkeypatch.setattr(server.config, "DB_PATH", str(tmp_path / "t.db"))
    monkeypatch.setattr(server.config, "GLYPH_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(server.config, "GLOBAL_DIR", str(tmp_path / "home"))
    with TestClient(server.app) as client:
        pid = client.post("/api/projects", json={"name": "P"}).json()["id"]
        sid = client.post(f"/api/projects/{pid}/sessions", json={"title": "S"}).json()["id"]
        client.post("/api/queue/pause")  # pause so the task stays queued long enough to test removal
        client.post(f"/api/sessions/{sid}/tasks", json={"text": "later"})  # queued (paused)
        assert any(i["session_id"] == sid for i in client.get("/api/queue").json()["items"])
        assert client.post("/api/queue/remove", json={"session_id": sid}).json()["ok"] is True
        assert all(i["session_id"] != sid for i in client.get("/api/queue").json()["items"])


def test_notifications_and_overview(monkeypatch, tmp_path):
    monkeypatch.setattr(server.config, "DB_PATH", str(tmp_path / "t.db"))
    monkeypatch.setattr(server.config, "GLYPH_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(server.config, "GLOBAL_DIR", str(tmp_path / "home"))
    with TestClient(server.app) as client:
        pid = client.post("/api/projects", json={"name": "Co"}).json()["id"]
        nf = client.get("/api/notifications").json()
        assert nf["items"] == [] and nf["unread"] == 0
        ov = client.get("/api/overview").json()
        assert "paused" in ov and any(p["id"] == pid for p in ov["projects"])
        # mutators are idempotent / safe on any id
        assert client.post("/api/notifications/none/read").json()["ok"] is True
        assert client.post("/api/notifications/read-all").json()["ok"] is True
        assert client.request("DELETE", "/api/notifications/none").json()["ok"] is True


def test_lifespan_creates_the_engine_and_process_manager(monkeypatch, tmp_path):
    monkeypatch.setattr(server.config, "DB_PATH", str(tmp_path / "t.db"))
    monkeypatch.setattr(server.config, "GLYPH_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(server.config, "GLOBAL_DIR", str(tmp_path / "home"))
    with TestClient(server.app) as client:
        client.get("/health")
        pm = server.app.state.process_manager
        assert pm is not None
        assert server.engine.process_manager is pm
        # Some twenty endpoints serialise their shared-checkout git work on the repository's lock in
        # `app.state.engine.repo_locks` and would 500 without it. Their own tests stand a minimal
        # engine in, so this — the real lifespan — is the only place that proves it exists at runtime.
        from glyph.agent.locks import RepoLocks, TaskReentrantLock
        assert isinstance(server.app.state.engine.repo_locks, RepoLocks)
        assert isinstance(server._repo_lock(str(tmp_path)), TaskReentrantLock)


def test_process_routes_delegate_to_manager(monkeypatch, tmp_path):
    monkeypatch.setattr(server.config, "DB_PATH", str(tmp_path / "t.db"))
    monkeypatch.setattr(server.config, "GLYPH_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(server.config, "GLOBAL_DIR", str(tmp_path / "home"))
    with TestClient(server.app) as client:
        class FakePM:
            async def list(self):
                return {"running": [{"id": "p1", "command": "npm run dev"}], "history": []}
            async def stop(self, pid):
                self.stopped = pid
                return True
            async def read_log(self, pid, lines=200):
                return {"log": "hello-log\n", "missing": False}
            async def delete(self, pid):
                return True
        server.app.state.process_manager = FakePM()
        r = client.get("/api/processes").json()
        assert r["running"][0]["id"] == "p1"
        assert client.post("/api/processes/p1/stop").json()["ok"] is True
        assert "hello-log" in client.get("/api/processes/p1/log").json()["log"]
        assert client.delete("/api/processes/p1").json()["ok"] is True


def test_auto_approve_endpoint(monkeypatch, tmp_path):
    monkeypatch.setattr(server.config, "DB_PATH", str(tmp_path / "t.db"))
    monkeypatch.setattr(server.config, "GLYPH_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(server.config, "GLOBAL_DIR", str(tmp_path / "home"))
    with TestClient(server.app) as client:
        pid = client.post("/api/projects", json={"name": "P"}).json()["id"]
        sid = client.post(f"/api/projects/{pid}/sessions", json={"title": "S"}).json()["id"]

        r = client.post(f"/api/sessions/{sid}/auto-approve", json={"enabled": True})
        assert r.json() == {"ok": True, "auto_approve": True}

        sessions = client.get(f"/api/projects/{pid}/sessions").json()
        assert next(s for s in sessions if s["id"] == sid)["auto_approve"] == 1
        assert server.app.state.engine.is_auto_approved(sid) is True

        client.post(f"/api/sessions/{sid}/auto-approve", json={"enabled": False})
        assert server.app.state.engine.is_auto_approved(sid) is False


def test_there_is_one_way_to_plan_in_the_tool_list(monkeypatch, tmp_path):
    # The small checklist is `checklist`, and nothing else offers to plan beside the task tree.
    monkeypatch.setattr(server.config, "DB_PATH", str(tmp_path / "t.db"))
    monkeypatch.setattr(server.config, "GLYPH_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(server.config, "GLOBAL_DIR", str(tmp_path / "home"))
    with TestClient(server.app) as client:
        pid = client.post("/api/projects", json={"name": "P"}).json()["id"]
        names = [t["name"] for t in client.get(f"/api/tools?project_id={pid}").json()]
        assert "checklist" in names
        assert "propose_plan" not in names and "plan" not in names


def test_delegation_routes_exist(monkeypatch, tmp_path):
    monkeypatch.setattr(server.config, "DB_PATH", str(tmp_path / "t.db"))
    monkeypatch.setattr(server.config, "GLYPH_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(server.config, "GLOBAL_DIR", str(tmp_path / "home"))
    with TestClient(server.app) as client:
        pid = client.post("/api/projects", json={"name": "P"}).json()["id"]
        sid = client.post(f"/api/projects/{pid}/sessions", json={"title": "Exec"}).json()["id"]
        r = client.get(f"/api/sessions/{sid}/delegations")
        assert r.status_code == 200 and isinstance(r.json(), list)
        r2 = client.get("/api/delegations/none/events")
        assert r2.status_code == 200 and isinstance(r2.json(), list)




def test_normalize_working_dir_makes_paths_absolute(tmp_path, monkeypatch):
    import os as _os
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(_os.path, "expanduser", lambda p: p.replace("~", str(tmp_path), 1) if p.startswith("~") else p)
    # bare/relative name → resolved under home, absolute, and created
    out = server._normalize_working_dir("Diablo")
    assert _os.path.isabs(out) and out == _os.path.join(str(tmp_path), "Diablo")
    assert _os.path.isdir(out)                       # the folder is created
    # ~ is expanded
    assert server._normalize_working_dir("~/proj") == _os.path.join(str(tmp_path), "proj")
    # an absolute path is kept as-is (and created)
    abs_p = str(tmp_path / "abs")
    assert server._normalize_working_dir(abs_p) == abs_p and _os.path.isdir(abs_p)
    # empty stays empty (engine default), None stays None (no change)
    assert server._normalize_working_dir("") == ""
    assert server._normalize_working_dir(None) is None
