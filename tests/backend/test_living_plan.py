"""Tests for the lightweight Living Plan (rolling-wave milestones, single `plan` tool,
Plan Mode & Build Mode prompts, and HTTP endpoints)."""
from __future__ import annotations

import copy
import json

from fastapi.testclient import TestClient

from glyph.agent.engine import Engine, LEGACY_PLAN_TOOLS, PLAN_MODE_BLOCKED
from glyph.agent.llm import AssistantTurn, ToolCall
from glyph.builtin import builtin_tools
from glyph.builtin.plan_tool import PlanArgs, PlanMilestoneInput, PlanTaskInput, PlanTool
from glyph.knowledge.living_plan import LivingPlanStore, plan_stats, render_markdown, sanitize_plan
from glyph.knowledge.store import KnowledgeStore
from glyph.tools.base import ToolRegistry


def test_living_plan_store_saves_json_and_markdown_mirror(tmp_path):
    work = tmp_path / "repo"
    work.mkdir()
    store = LivingPlanStore(str(work / ".glyph"))

    plan = sanitize_plan(
        goal="Build a 2.5D boxy platformer in Three.js.",
        out_of_scope=["Multiplayer", "Nintendo assets"],
        milestones=[
            {
                "id": "m1",
                "title": "Playable boxy runner in one test level",
                "verify": "npm run build && npx vitest run",
                "tasks": [
                    {"id": "m1-scaffold", "title": "Scaffold Vite + TS + Three.js"},
                    {"id": "m1-physics", "title": "Tile-grid collision & movement"},
                ],
            },
            {
                "id": "m2",
                "title": "Enemies, blocks, and powerups",
                "verify": "All gameplay sim tests green",
                "tasks": [],
            },
        ],
    )
    store.save("s1", plan, work_dir=str(work))

    loaded = store.load("s1")
    assert loaded is not None
    assert loaded.goal == "Build a 2.5D boxy platformer in Three.js."
    assert len(loaded.milestones) == 2
    assert len(loaded.milestones[0].tasks) == 2
    assert loaded.milestones[1].tasks == []
    assert (work / ".glyph" / "PLAN.md").is_file()
    md = (work / ".glyph" / "PLAN.md").read_text(encoding="utf-8")
    assert "Playable boxy runner" in md
    assert "Tasks will be planned from real code" in md

    st = plan_stats(loaded)
    assert (st["milestones_total"], st["milestones_done"], st["tasks_total"], st["tasks_done"]) == (2, 0, 2, 0)
    assert st["active_milestone_id"] == "m1"

    assert store.delete("s1", work_dir=str(work)) is True
    assert store.load("s1") is None
    assert not (work / ".glyph" / "PLAN.md").exists()


async def test_plan_tool_supports_rolling_wave_updates_and_discovered_tasks(tmp_path):
    work = tmp_path / "repo"
    work.mkdir()
    broadcasts: list = []

    tool = PlanTool()
    tool.session_id = "s1"
    tool.plan_base = str(work / ".glyph")
    tool.work_dir = str(work)
    tool.in_plan_mode = True
    tool.on_change = broadcasts.append

    # 1. Draft rolling-wave plan
    r1 = await tool.run(PlanArgs(
        action="set",
        goal="Build a fast CLI tool.",
        milestones=[
            PlanMilestoneInput(id="m1", title="Core parser", verify="pytest passes",
                               tasks=[PlanTaskInput(id="t1", title="Implement lexer")]),
            PlanMilestoneInput(id="m2", title="Output formatter", verify="golden tests pass"),
        ],
    ))
    assert r1["ok"] is True
    assert r1["plan"]["approved"] is False

    # 2. Update task status + discover a new task during build
    tool.in_plan_mode = False
    r2 = await tool.run(PlanArgs(action="update_task", milestone_id="m1", task_id="t1", status="done", notes="lexer green"))
    assert r2["ok"] is True
    r3 = await tool.run(PlanArgs(action="update_task", milestone_id="m1", task_id="t2", title="Handle unicode escapes", status="in_progress"))
    assert r3["ok"] is True and "Added task" in r3["message"]

    # 3. Complete M1 and break down M2 from real code
    await tool.run(PlanArgs(action="update_milestone", milestone_id="m1", status="done"))
    r4 = await tool.run(PlanArgs(
        action="update_milestone",
        milestone_id="m2",
        status="in_progress",
        tasks=[
            PlanTaskInput(id="m2-json", title="JSON output"),
            PlanTaskInput(id="m2-table", title="Table output"),
        ],
    ))
    assert r4["ok"] is True
    assert r4["plan"]["stats"]["milestones_done"] == 1
    assert r4["plan"]["stats"]["active_milestone_id"] == "m2"
    assert len(r4["plan"]["milestones"][1]["tasks"]) == 2
    assert len(broadcasts) == 5


async def test_engine_plan_mode_and_build_mode_wire_living_plan_cleanly(db, tmp_path):
    work = tmp_path / "empty-game"
    work.mkdir()
    await db.create_project("p1", "Game", root_dir=str(work))
    await db.create_session("s1", "p1", "Plan")
    await db.set_session_working_dir("s1", str(work))
    await db.set_plan_mode("s1", True)

    seen_calls: list[tuple[str, set[str]]] = []

    class _LLM:
        def __init__(self, turns):
            self.turns = list(turns)
            self.model = "GLM-5.3-Flash-2.5bpw"

        async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
            tool_names = {t["function"]["name"] for t in (tools or [])}
            seen_calls.append((messages[0]["content"], tool_names))
            if self.turns:
                return self.turns.pop(0)
            return AssistantTurn("Plan drafted — ready for your approval.", [])

    plan_call = ToolCall("c1", "plan", json.dumps({
        "action": "set",
        "goal": "Boxy platformer",
        "milestones": [
            {"id": "m1", "title": "Playable box", "verify": "npm run build",
             "tasks": [{"id": "t1", "title": "Scaffold project"}]},
            {"id": "m2", "title": "Enemies", "verify": "vitest"},
        ],
    }))
    llm = _LLM([AssistantTurn("", [plan_call]), AssistantTurn("Drafted 2 milestones.", [])])

    def reg_factory(store=None, disabled=None):
        dis = set(disabled or ())
        return ToolRegistry([cls() for meta, cls in builtin_tools() if meta.name not in dis])

    events: list[dict] = []
    eng = Engine(
        db=db,
        llm_factory=lambda model=None: llm,
        registry_factory=reg_factory,
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        model_resolver=lambda s: ("GLM-5.3-Flash-2.5bpw", "Qwen4-35B-A3B"),
        broadcast=events.append,
        reflect_enabled=lambda: False,
        llm_settings={"model": "GLM-5.3-Flash-2.5bpw", "execution_model": "Qwen4-35B-A3B",
                      "base_url": "http://x/v1"},
    )
    eng.start()
    await eng.enqueue("s1", "p1", "Plan a platformer game")
    await eng.resume()
    await eng.queue_idle()

    # Plan mode: exposed `plan` + `clarify`, blocked ALL legacy planning tools, included greenfield hint
    sys_prompt, tool_names = seen_calls[0]
    assert "PLAN MODE is active" in sys_prompt
    assert "empty (greenfield)" in sys_prompt
    assert "plan" in tool_names and "clarify" in tool_names
    assert not (LEGACY_PLAN_TOOLS & tool_names)
    assert any(e.get("type") == "plan_updated" for e in events)

    # Now approve the plan and run Build Mode
    lp_store = LivingPlanStore(str(work / ".glyph"))
    saved = lp_store.load("s1")
    assert saved is not None and not saved.approved
    saved.approved = True
    lp_store.save("s1", saved, work_dir=str(work))
    await db.set_plan_mode("s1", False)

    seen_calls.clear()
    llm.turns = [AssistantTurn("Building Milestone 1 now.", [])]
    await eng.enqueue("s1", "p1", "Start building")
    await eng.queue_idle()

    build_prompt, build_tools = seen_calls[0]
    assert "LIVING PLAN — BUILD MODE" in build_prompt
    assert "Qwen4-35B-A3B" in build_prompt
    assert "non-interactive" in build_prompt and "git init" in build_prompt
    assert "plan" in build_tools and "delegate" in build_tools


def test_living_plan_http_endpoints_and_start_flow(monkeypatch):
    from glyph import server

    enqueued: list[tuple] = []

    async def fake_enqueue(sid, pid, text, **kw) -> bool:
        enqueued.append((sid, pid, text))
        return True

    with TestClient(server.app) as c:
        monkeypatch.setattr(server.engine, "enqueue", fake_enqueue)
        proj = c.post("/api/projects", json={"name": "PlanProj"}).json()
        sess = c.post(f"/api/projects/{proj['id']}/sessions", json={"title": "S"}).json()
        sid = sess["id"]

        # Initially null
        g0 = c.get(f"/api/sessions/{sid}/plan")
        assert g0.status_code == 200 and g0.json()["plan"] is None

        # PUT creates/updates the plan
        p1 = c.put(f"/api/sessions/{sid}/plan", json={
            "goal": "Ship v1",
            "milestones": [{"id": "m1", "title": "MVP", "verify": "tests green",
                            "tasks": [{"id": "t1", "title": "Init"}]}],
            "pause_between_milestones": True,
        })
        assert p1.status_code == 200
        assert p1.json()["plan"]["approved"] is False
        assert p1.json()["plan"]["pause_between_milestones"] is True

        # POST /plan/start approves, disables plan_mode, and enqueues normal Tech Lead run
        c.post(f"/api/sessions/{sid}/plan-mode", json={"enabled": True})
        st = c.post(f"/api/sessions/{sid}/plan/start", json={})
        assert st.status_code == 200
        assert st.json()["ok"] is True
        assert st.json()["queued"] is True
        assert st.json()["plan"]["approved"] is True
        assert len(enqueued) == 1 and "m1" in enqueued[0][2]

        # Continuing after a completed milestone clears carried session_context so the next
        # milestone starts fresh instead of dragging earlier tool traces along.
        cleared: list[str] = []

        async def spy_delete_ctx(s_id: str) -> None:
            cleared.append(s_id)

        monkeypatch.setattr(server.app.state.db, "delete_session_context", spy_delete_ctx)
        # Initial start (0 milestones done) does NOT clear session_context
        c.post(f"/api/sessions/{sid}/plan/start", json={})
        assert cleared == []

        # Mark m1 done and add m2 -> Continue plan DOES clear session_context
        c.put(f"/api/sessions/{sid}/plan", json={
            "goal": "Ship v1",
            "milestones": [
                {"id": "m1", "title": "MVP", "verify": "tests green", "status": "done",
                 "tasks": [{"id": "t1", "title": "Init", "status": "done"}]},
                {"id": "m2", "title": "Next", "verify": "m2 green", "status": "todo", "tasks": []},
            ],
            "approved": True,
        })
        st_m2 = c.post(f"/api/sessions/{sid}/plan/start", json={})
        assert st_m2.status_code == 200
        assert cleared == [sid]
        assert "m2" in enqueued[-1][2]

        # If enqueue returns False (already queued), return 409 cleanly instead of 500
        async def refuse_enqueue(sid, pid, text, **kw) -> bool:
            return False

        monkeypatch.setattr(server.engine, "enqueue", refuse_enqueue)
        st2 = c.post(f"/api/sessions/{sid}/plan/start", json={})
        assert st2.status_code == 409
        assert st2.json()["ok"] is False

        # DELETE removes plan
        d = c.delete(f"/api/sessions/{sid}/plan")
        assert d.status_code == 200
        assert c.get(f"/api/sessions/{sid}/plan").json()["plan"] is None


def test_living_plan_prompts_enforce_vertical_slice_craft_and_honest_fallbacks():
    from glyph.agent.living_plan_prompt import build_mode_instruction, plan_mode_instruction

    plan_prompt = plan_mode_instruction(empty_repo=True)
    assert "vertical slices" in plan_prompt
    assert "placeholder boxes" in plan_prompt
    assert "NEVER put visual craft" in plan_prompt
    assert "2–5 cohesive items" in plan_prompt

    plan = sanitize_plan(
        goal="Build a 2.5D platformer with warm stylized lighting and custom 3D models.",
        milestones=[
            {"id": "m1", "title": "Playable styled vertical slice", "verify": "Looks polished in browser"},
            {"id": "m2", "title": "Full level & enemies", "verify": "Playable end-to-end"},
        ],
        approved=True,
    )
    build_prompt = build_mode_instruction(plan, worker_model="Qwen4-35B-A3B")
    assert "shared visual foundation" in build_prompt
    assert "NEVER ask workers for 'placeholder boxes'" in build_prompt
    assert "NEVER mark a task `done` if it was skipped or silently downgraded to placeholders" in build_prompt
    assert "blender --background" in build_prompt
    assert "visually inspect" in build_prompt
    assert "2–5 cohesive tasks" in build_prompt

