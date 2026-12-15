# tests/backend/test_run_plan_api.py
from fastapi.testclient import TestClient
from glyph import config, server


def _client(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "GLYPH_HOME", str(tmp_path))
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "s.db"))
    return TestClient(server.app)


def test_run_plan_enqueues_execute_plan(monkeypatch, tmp_path):
    captured = {}
    with _client(monkeypatch, tmp_path) as client:
        pid = client.post("/api/projects", json={"name": "P"}).json()["id"]
        sid = client.post(f"/api/projects/{pid}/sessions", json={"title": "S"}).json()["id"]
        async def fake_enqueue(session_id, project_id, text, **kw):
            captured["run_mode"] = kw.get("run_mode")
        monkeypatch.setattr(server.engine, "enqueue", fake_enqueue)
        # A session with no task tree has nothing to run, and is refused (test_plan_self_deadlock).
        from glyph.knowledge.blueprint import BlueprintStore, TaskNode
        BlueprintStore(str(server.engine.store_factory(pid).project_dir)).write_node(
            sid, TaskNode(id="t1", title="root"))
        r = client.post(f"/api/sessions/{sid}/run-plan", json={})
        assert r.json()["ok"] is True
        assert captured["run_mode"] == "execute_plan"


def test_resolving_a_card_no_longer_answers_a_coroutine(monkeypatch, tmp_path):
    """Nothing awaits a blocked card any more — the run records the block and carries on — so
    `approvals.resolve` would answer nobody. A card whose task the engine no longer knows must say
    so rather than report success and change nothing; the behaviour that replaced it is covered by
    `test_an_answer_to_a_card_lands_on_the_task`."""
    with _client(monkeypatch, tmp_path) as client:
        resolved = []
        monkeypatch.setattr(server.approvals, "resolve", lambda bid, val: resolved.append(bid))
        r = client.post("/api/blocked-tasks/b1", json={"action": "skip"}).json()
        assert r["ok"] is False
        assert resolved == []


def _seed_tree(client, monkeypatch, tmp_path, pid, sid, *, nodes, scoped=True, work_dir=None):
    """Write a tree + (optionally) a complete scope the way the real flow would."""
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode, resolve_blueprint_base
    from glyph.knowledge.scope import SCOPE_DIMENSIONS
    from glyph import server as srv
    proj_dir = srv.project_dir(pid)
    bp = BlueprintStore(resolve_blueprint_base(work_dir or "", proj_dir, sid))
    for n in nodes:
        bp.write_node(sid, n)
    if scoped:
        scope_bp = BlueprintStore(proj_dir)
        for key, _ in SCOPE_DIMENSIONS:
            scope_bp.set_scope(sid, key, f"value for {key}")
    return bp


def test_a_degenerate_scoped_plan_is_refused_with_the_problems(monkeypatch, tmp_path):
    from glyph.knowledge.blueprint import TaskNode
    with _client(monkeypatch, tmp_path) as client:
        pid = client.post("/api/projects", json={"name": "P"}).json()["id"]
        sid = client.post(f"/api/projects/{pid}/sessions", json={"title": "S"}).json()["id"]
        _seed_tree(client, monkeypatch, tmp_path, pid, sid,
                   nodes=[TaskNode(id="01-architecture", title="Write the doc",
                                   acceptance="docs/architecture.md exists")])
        called = {}
        async def fake_enqueue(*a, **kw):
            called["yes"] = True
        monkeypatch.setattr(server.engine, "enqueue", fake_enqueue)

        r = client.post(f"/api/sessions/{sid}/run-plan", json={}).json()
        assert r["ok"] is False and r["blocked"] is True
        assert any(p["code"] == "degenerate-tree" for p in r["review"]["problems"])
        assert "yes" not in called                       # nothing was enqueued

        # the human's explicit override runs it anyway
        r2 = client.post(f"/api/sessions/{sid}/run-plan", json={"override": True}).json()
        assert r2["ok"] is True and called.get("yes")


def test_an_unscoped_plan_task_tree_is_never_gated(monkeypatch, tmp_path):
    # plan-task trees have no scope — the gate must not touch them even when degenerate
    from glyph.knowledge.blueprint import TaskNode
    with _client(monkeypatch, tmp_path) as client:
        pid = client.post("/api/projects", json={"name": "P"}).json()["id"]
        sid = client.post(f"/api/projects/{pid}/sessions", json={"title": "S"}).json()["id"]
        _seed_tree(client, monkeypatch, tmp_path, pid, sid, scoped=False,
                   nodes=[TaskNode(id="only", title="One errand")])
        called = {}
        async def fake_enqueue(*a, **kw):
            called["yes"] = True
        monkeypatch.setattr(server.engine, "enqueue", fake_enqueue)
        assert client.post(f"/api/sessions/{sid}/run-plan", json={}).json()["ok"] is True
        assert called.get("yes")


def test_a_partially_executed_tree_stays_resumable(monkeypatch, tmp_path):
    from glyph.knowledge.blueprint import TaskNode
    with _client(monkeypatch, tmp_path) as client:
        pid = client.post("/api/projects", json={"name": "P"}).json()["id"]
        sid = client.post(f"/api/projects/{pid}/sessions", json={"title": "S"}).json()["id"]
        _seed_tree(client, monkeypatch, tmp_path, pid, sid,
                   nodes=[TaskNode(id="01-a", title="Done already", status="done")])
        called = {}
        async def fake_enqueue(*a, **kw):
            called["yes"] = True
        monkeypatch.setattr(server.engine, "enqueue", fake_enqueue)
        assert client.post(f"/api/sessions/{sid}/run-plan", json={}).json()["ok"] is True
        assert called.get("yes")


def test_plan_review_endpoint_reports_without_running(monkeypatch, tmp_path):
    from glyph.knowledge.blueprint import TaskNode
    with _client(monkeypatch, tmp_path) as client:
        pid = client.post("/api/projects", json={"name": "P"}).json()["id"]
        sid = client.post(f"/api/projects/{pid}/sessions", json={"title": "S"}).json()["id"]
        _seed_tree(client, monkeypatch, tmp_path, pid, sid,
                   nodes=[TaskNode(id="only", title="One errand")])
        r = client.get(f"/api/sessions/{sid}/plan-review").json()
        assert r["ok"] is True and r["nodes"] == 1
        assert any(p["code"] == "degenerate-tree" for p in r["review"]["problems"])


# ---- putting one task back in line -------------------------------------------------------------

async def _tree(client, tmp_path, statuses):
    """A session with a working dir and a tree whose leaves carry the given statuses."""
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode, resolve_blueprint_base
    work = tmp_path / "code"
    work.mkdir(exist_ok=True)
    pid = client.post("/api/projects", json={"name": "P"}).json()["id"]
    sid = client.post(f"/api/projects/{pid}/sessions", json={"title": "S"}).json()["id"]
    await server.app.state.db.set_session_working_dir(sid, str(work))
    base = resolve_blueprint_base(str(work), server.project_dir(pid), sid)
    bp = BlueprintStore(base)
    bp.write_node(sid, TaskNode(id="root", title="root", children=list(statuses)))
    for nid, st in statuses.items():
        bp.write_node(sid, TaskNode(id=nid, title=nid, parent="root", status=st))
    return sid, bp


async def test_reset_puts_a_blocked_task_back_in_line(monkeypatch, tmp_path):
    """A blocked task no longer holds the run, so an answer can arrive long after the card is gone.
    Reset is the durable way back: the task becomes todo and the next run's `next_leaf` walk picks
    it up when it reaches it."""
    with _client(monkeypatch, tmp_path) as client:
        sid, bp = await _tree(client, tmp_path, {"a": "blocked", "b": "done"})

        r = client.post(f"/api/sessions/{sid}/tasks/a/reset").json()

        assert r["ok"] is True and r["status"] == "todo"
        assert bp.get_node(sid, "a").status == "todo"
        assert bp.get_node(sid, "b").status == "done"      # nothing else is disturbed


async def test_reset_refuses_a_task_that_is_running_right_now(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as client:
        sid, bp = await _tree(client, tmp_path, {"a": "in_progress"})
        await server.app.state.db.set_session_status(sid, "running")

        r = client.post(f"/api/sessions/{sid}/tasks/a/reset").json()

        assert r["ok"] is False and "running right now" in r["error"]
        assert bp.get_node(sid, "a").status == "in_progress"


async def test_an_answer_to_a_card_lands_on_the_task(monkeypatch, tmp_path):
    """`approvals.resolve` would answer nobody now. The engine remembers which task each card
    belongs to, so a decision arriving after the run moved on still changes something."""
    with _client(monkeypatch, tmp_path) as client:
        sid, bp = await _tree(client, tmp_path, {"a": "blocked"})
        server.engine._blocked_cards["card-1"] = (sid, "a")

        assert client.post("/api/blocked-tasks/card-1",
                           json={"action": "retry"}).json()["ok"] is True
        assert bp.get_node(sid, "a").status == "todo"


async def test_an_unknown_card_says_so_instead_of_silently_doing_nothing(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as client:
        r = client.post("/api/blocked-tasks/gone", json={"action": "retry"}).json()
        assert r["ok"] is False and "Reset" in r["error"]
