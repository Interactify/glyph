"""What the plan-task skill tells the model to report has to match what the engine does.

The engine ASKS before starting a freshly written tree — `plan_start_needs_asking` exists precisely
so a multi-day build never begins with nobody having said go — and the skill still instructed the
model to report "the engine will now work through each task one at a time". That sentence is read
by the person at the exact moment they are deciding whether to start.
"""
from pathlib import Path

from glyph.agent.engine import plan_start_needs_asking

SKILL = Path("backend/glyph/builtin/skills/plan-task/SKILL.md").read_text()


def test_a_tree_written_mid_conversation_is_offered_not_started():
    assert plan_start_needs_asking(run_mode="", approved=False, force_skill="plan-task") is True


def test_an_approved_plan_starts_without_asking_again():
    assert plan_start_needs_asking(run_mode="", approved=True, force_skill="plan-task") is False
    assert plan_start_needs_asking(run_mode="execute_plan", approved=False) is False


def test_the_skill_does_not_promise_it_has_already_started():
    assert "the engine will now work through each task" not in SKILL
    assert "runs the plan automatically" not in SKILL


def test_the_skill_says_it_will_ask():
    low = SKILL.lower()
    assert "ask" in low and "shall i start on it" in low
