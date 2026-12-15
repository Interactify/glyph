"""A plan nobody approved should not start itself.

When a run writes a task tree mid-conversation, the engine used to enqueue execution immediately —
"🧭 Plan written — running it now." That is the one place a multi-day build begins without anyone
saying go. The user's rule, in their words: scoping is a conversation, and once they have approved
it, it decides for itself.

So this is about ONE transition and nothing else. Pressing "Run plan" already works well and runs to
completion; a gate there would contradict the same rule it is meant to serve. The tests below pin
both halves: ask when nobody approved, and never get in the way once someone did."""
import pytest

from glyph.agent.engine import plan_start_needs_asking


def test_a_tree_written_mid_conversation_has_to_be_offered_first():
    assert plan_start_needs_asking(run_mode="normal", approved=False) is True


def test_pressing_run_plan_is_an_approval_and_is_never_interrupted():
    """The behaviour the user explicitly praised: it just keeps going until it is done."""
    assert plan_start_needs_asking(run_mode="execute_plan", approved=False) is False


def test_saying_yes_once_holds_for_the_session():
    """A plan that grows mid-run must not stop to ask again — "you have approved, now get on with
    it" is the same rule that lets the lead decide for itself."""
    assert plan_start_needs_asking(run_mode="normal", approved=True) is False


def test_the_project_build_flow_is_untouched():
    """`project-build` is the guided Plan-tab path: the human walked through scope, components and
    the tree, and pressing the phase button IS the approval."""
    assert plan_start_needs_asking(run_mode="normal", approved=False,
                                   force_skill="project-build") is False


async def test_the_engine_remembers_a_yes():
    """The approval has to outlive the turn it was given in, or a plan that grows mid-run asks
    again — and that is the nagging the user does not want."""
    from glyph.agent.engine import Engine

    eng = Engine.__new__(Engine)
    eng._plan_approved = set()

    assert eng.plan_is_approved("s1") is False
    eng.approve_plan_start("s1")
    assert eng.plan_is_approved("s1") is True
    assert eng.plan_is_approved("s2") is False, "and it belongs to that session only"


async def test_a_new_request_is_a_new_conversation():
    """The user's own qualification: the yes holds for THAT plan, but if they come back to extend or
    change something, it may ask again until it is sure of the task. A new request from them is
    exactly that boundary — so the approval is spent when they ask for something new, not when the
    plan they already approved carries on."""
    from glyph.agent.engine import Engine

    eng = Engine.__new__(Engine)
    eng._plan_approved = {"s1"}

    eng.forget_plan_approval("s1")
    assert eng.plan_is_approved("s1") is False


async def test_asking_for_something_new_spends_the_approval(db, tmp_path):
    """End to end through the real enqueue, because this is the seam the nuance lives in."""
    from glyph.agent.engine import Engine
    from glyph.knowledge.store import KnowledgeStore
    from glyph.tools.base import ToolRegistry
    from glyph.agent.llm import AssistantTurn
    from glyph.server import LLM_SETTINGS

    class _Quiet:
        model = "m"
        async def complete(self, *a, **kw):
            return AssistantTurn(content="ok", tool_calls=[], usage={})
        def use_profile(self, name): pass

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    eng = Engine(db=db, llm_factory=lambda model=None: _Quiet(),
                 registry_factory=lambda store=None, disabled=None: ToolRegistry([]),
                 store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
                 broadcast=lambda e: None, llm_settings=LLM_SETTINGS)
    eng.approve_plan_start("s1")

    await eng.enqueue("s1", "p1", "Also add a reporting page.")
    assert eng.plan_is_approved("s1") is False

    # but the plan's OWN execution must not spend it
    eng.approve_plan_start("s1")
    await eng.enqueue("s1", "p1", "Execute the plan.", run_mode="execute_plan")
    assert eng.plan_is_approved("s1") is True


def test_a_gate_that_cannot_reach_anybody_is_not_a_gate():
    """The defect this nearly shipped with. The promotion exists so a large task does not stop after
    only planning; a gate that silently refuses when `clarify` is absent — an unattended shift, a
    registry without it, an asker that raised — turns the fix into the stall it replaced.

    Same rule as UNATTENDED_ANSWERS in approval.py: with nobody there, waiting for the user means
    stopping the shift until somebody happens to look."""
    import inspect
    import re
    from glyph.agent import engine as eng_mod
    from glyph.agent.engine import wants_to_start

    # The rule itself, asserted on behaviour rather than on the lines that happen to implement it:
    # "nobody could be asked" is the ONE answer that means go.
    assert wants_to_start(None) is True, "no way to ask must mean start, not stop"
    assert wants_to_start("") is False, "and an empty answer from a person is not a yes"

    # The wiring, deliberately narrow: both no-asker and a raised ask have to REACH that rule.
    src = re.sub(r"\s+", " ", inspect.getsource(eng_mod))
    i = src.index("I have written a plan")
    window = src[max(0, i - 700):i + 700]
    assert "_answer: str | None = None" in window, "no asker must leave the answer unset, not empty"
    assert re.search(r"except Exception: _answer = None", window), \
        "a broken ask must fall back to the same rule, not to a refusal"
    assert "wants_to_start(_answer)" in window, "and the decision must go through it"
