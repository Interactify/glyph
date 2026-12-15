"""Tests for the unified Project Lead planner (ProjectSpec -> interview -> atomic submit_plan)."""
import json
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from glyph.agent.engine import Engine
from glyph.agent.planner import (
    INTERVIEW_TOOLS,
    PLAN_TOOLS,
    lock_planner_registry,
    planner_instruction,
    planner_phase,
)
from glyph.builtin.planner_tools import (
    AskUserArgs,
    AskUserTool,
    ConfirmSpecArgs,
    ConfirmSpecTool,
    PlannerQuestion,
    SkipToPlanArgs,
    SkipToPlanTool,
    SubmitPlanArgs,
    SubmitPlanTool,
    UpdateSpecArgs,
    UpdateSpecTool,
)
from glyph.builtin.tools import FilesTool, TaskStatusArgs, TaskStatusTool, TaskWriteArgs, TaskWriteTool
from glyph.knowledge.blueprint import BlueprintStore, TaskNode
from glyph.knowledge.project_spec import (
    ProjectSpec,
    SpecItem,
    SpecStore,
    spec_to_brief,
    validate_spec_plan,
)
from glyph.tools.base import ToolRegistry


def test_spec_store_global_dedup_across_areas(tmp_path):
    st = SpecStore(str(tmp_path))
    st.save("s1", ProjectSpec(goal="Super Mario"))
    added1, dupes1 = st.add_items("s1", [
        {"area": "Spil", "text": "AAA kvalitet", "kind": "quality"},
        {"area": "Kvalitet", "text": "  aaa   kvalitet  ", "kind": "quality"},
        {"area": "Generelt", "text": "32 levels across 8 worlds", "kind": "feature"},
    ])
    assert [a.id for a in added1] == ["S1", "S2"]
    assert len(dupes1) == 1 and dupes1[0].id == "S1"
    # Markdown file is rendered alongside JSON
    md = (tmp_path / "specs" / "s1.md").read_text(encoding="utf-8")
    assert "# Project Spec" in md and "S1" in md and "S2" in md


def test_validate_spec_plan_catches_all_structural_and_coverage_errors():
    spec = ProjectSpec(
        goal="Super Mario game",
        reference="docs/smb1-reference.png — compare sprite proportions and palette",
        items=[
            SpecItem(id="S1", area="Core", text="2D platformer engine", kind="feature"),
            SpecItem(id="S2", area="Levels", text="World 1-1", kind="feature"),
        ],
    )
    # Bad tree: literal "null" parent, cyclic after, uncovered S2, missing reference
    bad_nodes = [
        TaskNode(id="01-setup", title="Setup", parent="null", covers=["S1"], after=["02-loop"]),
        TaskNode(id="02-loop", title="Loop", parent="null", covers=[], after=["01-setup"]),
    ]
    rev = validate_spec_plan(bad_nodes, spec)
    assert not rev.ok
    codes = {p.code for p in rev.errors}
    assert "invalid-parent" in codes
    assert "dependency-cycle" in codes
    assert "spec-item-uncovered" in codes
    assert "reference-missing" in codes

    # Clean hierarchical tree passes completely
    good_nodes = [
        TaskNode(id="01-foundation", title="Foundation & Setup", children=["01a-ref", "01b-engine"]),
        TaskNode(
            id="01a-ref", title="Create NES visual reference", parent="01-foundation",
            makes_reference=True, acceptance="Reference sheet saved at docs/smb1-reference.png",
            checks=[{"type": "file_exists", "path": "docs/smb1-reference.png"}],
        ),
        TaskNode(
            id="01b-engine", title="Build 2D canvas engine", parent="01-foundation",
            covers=["S1"], after=["01a-ref"],
            reference="docs/smb1-reference.png — pixel-perfect 16x16 tiles",
            acceptance="Engine loop renders tiles cleanly",
        ),
        TaskNode(id="02-levels", title="Levels & Verification", after=["01-foundation"], children=["02a-w1-1"]),
        TaskNode(
            id="02a-w1-1", title="Build World 1-1", parent="02-levels",
            covers=["S2"], after=["01b-engine"],
            acceptance="World 1-1 is playable start to flagpole",
        ),
    ]
    ok_rev = validate_spec_plan(good_nodes, spec)
    assert ok_rev.ok, [p.message for p in ok_rev.errors]


def test_lock_planner_registry_removes_code_writing_and_reentry_tools():
    from glyph.builtin.plan_chat_tools import PlanProjectTool
    from glyph.tools.shell import ShellTool

    reg = ToolRegistry([
        FilesTool(),
        ShellTool(),
        PlanProjectTool(),
        TaskWriteTool(),
        TaskStatusTool(),
        AskUserTool(),
        UpdateSpecTool(),
        ConfirmSpecTool(),
        SkipToPlanTool(),
        SubmitPlanTool(),
    ])
    lock_planner_registry(reg, "interview")
    assert set(reg.names()) <= INTERVIEW_TOOLS
    assert reg.get("shell") is None
    assert reg.get("plan_project") is None
    assert reg.get("task_write") is None
    assert reg.get("task_status") is None
    assert reg.get("submit_plan") is None
    assert reg.get("files").read_only is True

    reg2 = ToolRegistry([
        FilesTool(),
        ShellTool(),
        PlanProjectTool(),
        TaskWriteTool(),
        TaskStatusTool(),
        AskUserTool(),
        SubmitPlanTool(),
    ])
    lock_planner_registry(reg2, "plan")
    assert set(reg2.names()) <= PLAN_TOOLS
    assert reg2.get("shell") is None
    assert reg2.get("ask_user") is None
    assert reg2.get("task_status") is None
    assert reg2.get("submit_plan") is not None
    assert reg2.get("files").read_only is True


async def test_interview_to_confirm_and_skip_tools(tmp_path):
    st = SpecStore(str(tmp_path))
    st.save("s1", ProjectSpec())

    upd = UpdateSpecTool()
    upd.session_id, upd.fallback_dir = "s1", str(tmp_path)
    res = await upd.run(UpdateSpecArgs(
        goal="Build a classic 2D Super Mario platformer",
        tech_stack="HTML5 Canvas + TypeScript + Vite",
        quality_bar="Tight 60fps NES-accurate jump physics and pixel art",
        open_topics=["Levels", "Audio"],
        add_items=[
            {"area": "Gameplay", "text": "Mario movement, jumping, stomping", "kind": "feature"},
            {"area": "Levels", "text": "8 worlds x 4 levels", "kind": "feature"},
        ],
    ))
    assert res["ok"] and len(res["added"]) == 2
    assert res["added"][0]["id"] == "S1"

    # Ask user with skip button clicked
    ask = AskUserTool()
    ask.session_id, ask.fallback_dir = "s1", str(tmp_path)
    seen_extra = {}

    async def fake_asker(q, opts, multi, extra):
        seen_extra.update(extra or {})
        return json.dumps({"skip_to_plan": True, "answers": [{"question": "Audio?", "answer": "Web Audio 8-bit"}]})

    ask.asker = fake_asker
    ares = await ask.run(AskUserArgs(
        topic="Audio",
        intro="Pick audio style",
        questions=[PlannerQuestion(question="Audio?", options=["Web Audio 8-bit", "Silent"], recommended="Web Audio 8-bit")],
    ))
    assert ares["ok"] and ares["skip_to_plan"] is True
    assert seen_extra.get("can_skip") is True
    assert "Audio" not in st.load("s1").open_topics

    # Confirm spec: first user says change -> end_turn False; then user confirms -> end_turn True
    conf = ConfirmSpecTool()
    conf.session_id, conf.fallback_dir = "s1", str(tmp_path)

    async def ask_change(q, opts, multi, extra):
        return "Add secret pipes"

    conf.asker = ask_change
    c1 = await conf.run(ConfirmSpecArgs(summary="Spec summary", confirm_label="Looks good", change_label="Change"))
    assert c1["ok"] and c1["confirmed"] is False and c1["end_turn"] is False
    assert not st.load("s1").confirmed

    async def ask_ok(q, opts, multi, extra):
        return "Looks good"

    conf.asker = ask_ok
    c2 = await conf.run(ConfirmSpecArgs(summary="Spec summary", confirm_label="Looks good", change_label="Change"))
    assert c2["ok"] and c2["confirmed"] is True and c2["end_turn"] is True
    assert st.load("s1").confirmed is True
    assert "HTML5 Canvas" in spec_to_brief(st.load("s1"))


async def test_submit_plan_validates_atomically_and_replaces_stale_drafts(tmp_path):
    st = SpecStore(str(tmp_path))
    spec = ProjectSpec(
        goal="Build Super Mario",
        confirmed=True,
        items=[
            SpecItem(id="S1", area="Core", text="Engine & Mario movement", kind="feature"),
            SpecItem(id="S2", area="Levels", text="World 1-1", kind="feature"),
        ],
    )
    st.save("s1", spec)

    tool = SubmitPlanTool()
    tool.session_id, tool.fallback_dir = "s1", str(tmp_path)

    # First attempt misses S2 (note: tests "cover" alias on S1 too!)
    r1 = await tool.run(SubmitPlanArgs(phases=[
        {
            "id": "01-core",
            "title": "Core engine",
            "tasks": [
                {"id": "01a-setup", "title": "Setup Vite", "body": "Init", "acceptance": "Builds", "cover": ["S1"]},
                {"id": "01b-extra", "title": "Temporary draft task", "body": "Tmp", "acceptance": "Tmp"},
            ],
        },
    ]))
    assert r1["ok"] is False and r1["saved"] is True
    assert any("S2" in err for err in r1["errors"])

    # Second attempt fixes S2 and drops 01b-extra — stale todo node must be cleaned up!
    r2 = await tool.run(SubmitPlanArgs(phases=[
        {
            "id": "01-foundation",
            "title": "Foundation",
            "tasks": [
                {"id": "01a-setup", "title": "Setup Vite & engine", "body": "Init", "acceptance": "Builds", "covers": ["S1"]},
            ],
        },
        {
            "id": "02-levels",
            "title": "Levels & Verification",
            "after": ["01-foundation"],
            "tasks": [
                {"id": "02a-w1", "title": "Build World 1-1", "body": "Level", "acceptance": "Playable", "covers": ["S2"], "after": ["01a-setup"]},
            ],
        },
    ]))
    assert r2["ok"] is True and r2["end_turn"] is True
    bp = BlueprintStore(str(tmp_path))
    ids = {n.id for n in bp.list_nodes("s1")}
    assert ids == {"01-foundation", "01a-setup", "02-levels", "02a-w1"}
    assert "01b-extra" not in ids


def test_task_write_args_cleans_literal_null_parent_and_accepts_cover_alias():
    args = TaskWriteArgs(id="01-setup", title="Setup", parent="null", cover=["S1"])
    assert args.parent is None
    assert args.covers == ["S1"]


async def test_task_status_blocks_done_during_planning(tmp_path):
    class _DB:
        async def get_session(self, sid):
            return {"id": sid, "working_dir": ""}

    bp = BlueprintStore(str(tmp_path))
    bp.write_node("s1", TaskNode(id="01-setup", title="Setup"))
    t = TaskStatusTool()
    t.db, t.session_id, t.fallback_dir, t.planning_only = _DB(), "s1", str(tmp_path), True
    res = await t.run(TaskStatusArgs(id="01-setup", status="done"))
    assert res["ok"] is False
    assert "planning" in res["error"].lower()


async def test_engine_arms_spec_on_fresh_project_build_and_transitions(tmp_path):
    class _DB:
        async def get_session(self, sid):
            return {"id": sid, "working_dir": "", "brief": ""}

    e = Engine.__new__(Engine)
    e.db = _DB()
    e._llm_settings = {}
    e._safe_detect_engine = lambda *a, **k: ""
    item = SimpleNamespace(session_id="s1")
    store = SimpleNamespace(project_dir=tmp_path)

    # Fresh project build arms ProjectSpec -> interview phase
    phase, problems, ledger_active = await e._project_build_phase(item, store)
    assert phase == "interview" and problems == "" and ledger_active is False
    assert SpecStore(str(tmp_path)).exists("s1")

    # Confirm spec -> plan phase
    st = SpecStore(str(tmp_path))
    spec = st.load("s1")
    spec.goal = "Game"
    spec.items = [SpecItem(id="S1", area="Core", text="Playable loop", kind="feature")]
    spec.confirmed = True
    st.save("s1", spec)
    phase, problems, _ = await e._project_build_phase(item, store)
    assert phase == "plan"

    # Invalid tree -> still plan phase WITH concrete problems (never silent empty problems!)
    bp = BlueprintStore(str(tmp_path))
    bp.write_node("s1", TaskNode(id="01-only", title="Only task", covers=[]))
    phase, problems, _ = await e._project_build_phase(item, store)
    assert phase == "plan" and "S1" in problems


def test_validate_spec_plan_rejects_component_check_conflict():
    from glyph.knowledge.components import Component
    from glyph.knowledge.plan_review import plan_review

    comps = [
        Component(id="infra", name="Infra", purpose="Build config", paths=["package.json", "index.html"]),
        Component(id="core", name="Core", purpose="Engine", paths=["src/engine"]),
    ]
    spec = ProjectSpec(
        goal="Game",
        confirmed=True,
        items=[
            SpecItem(id="S1", area="Core", text="Scaffold", kind="feature"),
            SpecItem(id="S2", area="Core", text="Engine", kind="feature"),
        ],
    )
    nodes = [
        TaskNode(id="01-foundation", title="Foundation", children=["01a-scaffold", "01b-engine"]),
        TaskNode(
            id="01a-scaffold", title="Scaffold", parent="01-foundation",
            components=["infra"], covers=["S1"],
            checks=[
                {"type": "file_exists", "path": "package.json"},
                {"type": "file_exists", "path": "src/engine/scenes/BootScene.ts"},
            ],
        ),
        TaskNode(
            id="01b-engine", title="Engine", parent="01-foundation",
            components=["core"], covers=["S2"],
            checks=[{"type": "file_exists", "path": "src/engine/Game.ts"}],
        ),
    ]
    # Both validate_spec_plan and plan_review catch the Catch-22!
    rev1 = validate_spec_plan(nodes, spec, comps)
    assert not rev1.ok
    assert any(p.code == "component-check-conflict" and p.task_id == "01a-scaffold" for p in rev1.errors)

    rev2 = plan_review(nodes, components=comps)
    assert not rev2.ok
    assert any(p.code == "component-check-conflict" and p.task_id == "01a-scaffold" for p in rev2.errors)

    # Adding 'core' to 01a-scaffold's components resolves the conflict
    nodes[1].components = ["infra", "core"]
    assert validate_spec_plan(nodes, spec, comps).ok
    assert plan_review(nodes, components=comps).ok


def test_net_landed_paths_clears_reverted_files_and_ignores_sibling_commits():
    from glyph.agent.engine import _net_landed_paths

    recs = [
        SimpleNamespace(pre="abc123", paths=["package.json", "src/audio/.gitkeep", "src/ui/.gitkeep"]),
        SimpleNamespace(pre="def456", paths=["package.json", "src/main.ts"]),
    ]
    # After retry reverted the .gitkeep files (and a sibling committed src/sibling.ts):
    net_diff = {"package.json", "src/main.ts", "src/sibling.ts"}
    assert _net_landed_paths(recs, net_diff) == ["package.json", "src/main.ts"]
    # When net_diff is unavailable, falls back to union of rec.paths
    assert _net_landed_paths(recs, None) == [
        "package.json", "src/audio/.gitkeep", "src/ui/.gitkeep", "src/main.ts",
    ]


def test_project_spec_runs_without_phase_stops_by_default_and_phase_report_supports_spec():
    from glyph.agent.phase_stops import phase_report

    spec = ProjectSpec(
        goal="Game",
        items=[SpecItem(id="S1", area="Core", text="Playable loop", kind="feature")],
    )
    assert spec.phase_stops is False
    nodes = [
        TaskNode(id="01-core", title="Core", status="done", children=["01a-loop"]),
        TaskNode(id="01a-loop", title="Build loop", status="done", parent="01-core", covers=["S1"]),
        TaskNode(id="02-polish", title="Polish", status="todo", children=["02a-sfx"]),
        TaskNode(id="02a-sfx", title="Add SFX", status="todo", parent="02-polish"),
    ]
    report = phase_report(nodes, "01-core", "02-polish", spec)
    assert "Phase finished: Core" in report
    assert "S1 Playable loop" in report
