import json
from unittest.mock import AsyncMock, patch
from glyph.agent.engine import Engine
from glyph.agent.llm import AssistantTurn, ToolCall
from glyph.tools.base import ToolRegistry
from glyph.tools.shell import ShellTool
from glyph.knowledge.store import KnowledgeStore
from glyph.persistence.db import Database
from glyph.builtin.tools import DelegateTool
import pytest_asyncio


@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    try:
        yield d
    finally:
        await d.close()


class _DelegatingLLM:
    """Main turn delegates one subtask; the sub-agent turn just finishes. Captures the
    sub-agent's system prompt so we can assert the brief reached it."""
    def __init__(self):
        self.calls = 0
        self.sub_system = None
    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        self.calls += 1
        if self.calls == 1:
            return AssistantTurn(content="", tool_calls=[ToolCall("c1", "delegate",
                                 json.dumps({"task": "byg forsiden", "playbook": "implement"}))])
        # any later call is the sub-agent (or follow-ups): record its system prompt once
        if self.sub_system is None:
            self.sub_system = next((m["content"] for m in messages if m["role"] == "system"), "")
        return AssistantTurn(content="done", tool_calls=[])


async def test_delegated_subagent_system_prompt_contains_the_brief(db, tmp_path):
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    await db.set_session_brief("s1", "Mina Barbershop, Øverødvej 9A, Holte.")
    llm = _DelegatingLLM()
    eng = Engine(
        db=db, llm_factory=lambda model=None: llm,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([ShellTool(), DelegateTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda e: None,
    )
    eng.start()
    await eng.enqueue("s1", "p1", "byg websitet")
    await eng.resume()
    await eng.queue_idle()
    assert llm.sub_system is not None
    assert "Mina Barbershop" in llm.sub_system     # the brief reached the delegated builder
    assert "PROJECT BRIEF" in llm.sub_system


async def test_delegated_runner_calls_run_agent_with_history_none(db, tmp_path):
    """runner() (delegate tool path) must invoke run_agent with history=None.

    A delegated sub-agent should start with a fresh context — only its subtask +
    project context — not the entire parent conversation. This mirrors the executor
    (runner_with_id) which already passes history=None.

    Approach: seed the DB with a prior conversation turn so that _build_history()
    returns non-empty history for the session. Then verify the sub-agent's LLM calls
    do NOT see that parent turn — proving history=None was used (not history=history).
    """
    import uuid as _uuid
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    # Seed a prior user turn so _build_history returns non-empty history.
    # The sentinel text is what we later assert is absent from sub-agent messages.
    SENTINEL = "PRIOR_PARENT_TURN_SENTINEL_XYZ"
    await db.add_message(_uuid.uuid4().hex, "s1", "user", SENTINEL)
    await db.add_message(_uuid.uuid4().hex, "s1", "assistant", "some prior assistant reply")

    # Track all messages seen on each LLM complete() call.
    all_complete_messages: list[list[dict]] = []

    class _DelegatingOnce:
        def __init__(self): self.calls = 0
        async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
            self.calls += 1
            all_complete_messages.append(list(messages))
            if self.calls == 1:
                # Main agent: delegates one subtask
                return AssistantTurn(content="", tool_calls=[
                    ToolCall("c1", "delegate", json.dumps({"task": "subtask A"}))])
            return AssistantTurn(content="done", tool_calls=[])

    llm = _DelegatingOnce()

    eng = Engine(
        db=db, llm_factory=lambda model=None: llm,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([ShellTool(), DelegateTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda e: None,
    )
    eng.start()
    await eng.enqueue("s1", "p1", "main task")
    await eng.resume()
    await eng.queue_idle()

    # call 1 = main agent first turn; the sub-agent's first turn comes later.
    assert len(all_complete_messages) >= 2, (
        f"expected ≥2 LLM calls (main + sub-agent), got {len(all_complete_messages)}"
    )

    # Sanity: the main agent DOES see the prior turn (confirms _build_history returned it).
    main_agent_messages = all_complete_messages[0]
    all_main_contents = " ".join(
        str(m.get("content", "")) for m in main_agent_messages
    )
    assert SENTINEL in all_main_contents, (
        "Precondition failed: main agent did not receive the seeded prior turn; "
        "test cannot distinguish history=None from history=[] "
    )

    # The sub-agent must NOT see the prior parent turn (history=None means fresh context). Its call
    # is the one whose task is "subtask A" — not call 2: the delegate returns at once (background,
    # 9/10), so the main agent's next turn can be asked first.
    def _first_user(msgs):
        return str(next((m.get("content", "") for m in msgs if m.get("role") == "user"), "")).strip()
    subs = [msgs for msgs in all_complete_messages[1:] if _first_user(msgs) == "subtask A"]
    assert subs, "the sub-agent was never asked"
    sub_agent_messages = subs[0]
    all_sub_contents = " ".join(str(m.get("content", "")) for m in sub_agent_messages)
    assert SENTINEL not in all_sub_contents, (
        "Sub-agent received the parent conversation's prior turn — runner() passed "
        "history=history instead of history=None. The sub-agent must get fresh context."
    )


class _TwoDelegations:
    """Main turn delegates twice in a row; the second sub-agent's system prompt is captured.

    This is the shape a review takes: map, map, map, then "collect the findings". The collecting
    sub-agent used to be handed the sentence "collect the findings" and nothing else."""

    def __init__(self):
        self.calls = 0
        self.sub_systems: list[str] = []
        self.delegated = 0

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        self.calls += 1
        system = next((m["content"] for m in messages if m["role"] == "system"), "")
        if "YOUR FINAL MESSAGE IS THE RESULT" in system:
            self.sub_systems.append(system)
            return AssistantTurn(content="Laravel is ^8.0 in composer.json.", tool_calls=[])
        if self.delegated < 2:
            self.delegated += 1
            return AssistantTurn(content="", tool_calls=[ToolCall(
                f"c{self.delegated}", "delegate",
                json.dumps({"task": f"step {self.delegated}"}))])
        return AssistantTurn(content="all done", tool_calls=[])


async def test_a_later_subtask_is_given_what_the_earlier_ones_found(db, tmp_path):
    """The failure this prevents: five sub-tasks read four repositories, and the sixth — "collect
    the findings in one report" — was dispatched with no findings attached. It wrote the report
    from nothing, filing one repo's dependencies under another's heading."""
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    llm = _TwoDelegations()
    eng = Engine(
        db=db, llm_factory=lambda model=None: llm,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([ShellTool(), DelegateTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda e: None,
    )
    eng.start()
    await eng.enqueue("s1", "p1", "review the admin")
    await eng.resume()
    await eng.queue_idle()

    assert len(llm.sub_systems) >= 2
    first, second = llm.sub_systems[0], llm.sub_systems[1]
    assert "earlier sub-tasks" not in first          # nothing had run yet — no empty heading
    assert "Laravel is ^8.0 in composer.json." in second
    assert "step 1" in second                        # and which sub-task said it
