"""There is one way to plan in Glyph: the task tree.

There were three things a model could reach for when asked to plan — `plan` (a to-do list the
sub-agents use on nearly every task), `propose_plan` (a flat list whose steps ran unchecked in
throwaway sub-agents) and the task tree. The system prompt pointed "larger multi-step tasks" at
`propose_plan`, and the brainstorming skill said "Write the agreed plan with `plan`". The user saw
the small ones used where the task tree — the one that is checked, resumable and worked on for
weeks — was what was meant.
"""
from pathlib import Path

from glyph.agent.persona import SYSTEM_PERSONA

SKILLS = Path(__file__).resolve().parents[2] / "backend" / "glyph" / "builtin" / "skills"
ENGINE = Path(__file__).resolve().parents[2] / "backend" / "glyph" / "agent" / "engine.py"


def test_the_small_plan_tool_is_a_checklist_and_says_it_is_not_a_plan():
    from glyph.tools.checklist import ChecklistTool
    t = ChecklistTool()
    assert t.name == "checklist"
    assert "not a plan" in t.description and "task_write" in t.description


def test_propose_plan_is_gone():
    import importlib.util
    assert importlib.util.find_spec("glyph.tools.plan") is None
    import glyph.agent.events as ev
    assert not hasattr(ev, "PlanProposed") and not hasattr(ev, "PlanStep")


def test_the_system_prompt_plans_with_the_task_tree_only():
    from glyph.builtin.plan_chat_tools import PlanProjectTool
    from glyph.builtin.tools import TaskWriteTool
    assert "propose_plan" not in SYSTEM_PERSONA
    assert "`plan`" not in SYSTEM_PERSONA
    # "One way to plan" travels with the planning tools; the persona names none of them.
    assert "plan_project" not in SYSTEM_PERSONA and "task_write" not in SYSTEM_PERSONA
    assert "ONE way to plan" in PlanProjectTool.description
    assert "ONE way to plan" in TaskWriteTool.description


def test_no_skill_sends_the_model_to_a_small_planner():
    offenders = [p.parent.name for p in SKILLS.glob("*/SKILL.md")
                 if "propose_plan" in p.read_text() or "`plan`" in p.read_text()]
    assert offenders == []


def test_plan_mode_writes_a_task_tree():
    src = ENGINE.read_text()
    i = src.index("PLAN MODE is active")
    note = src[i:i + 700]
    assert "task_write" in note and "propose_plan" not in note


async def test_a_model_that_still_calls_plan_is_told_which_of_the_two_it_meant():
    from glyph.agent.llm import ToolCall
    from glyph.agent.loop import _dispatch
    from glyph.builtin.tools import TaskWriteTool
    from glyph.tools.base import ToolRegistry
    from glyph.tools.checklist import ChecklistTool
    res = await _dispatch(ToolRegistry([ChecklistTool(), TaskWriteTool()]),
                          ToolCall(id="1", name="plan", arguments='{"steps": ["a"]}'))
    assert res["ok"] is False
    assert "`checklist`" in res["error"] and "`task_write`" in res["error"]
