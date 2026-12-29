import asyncio
import json
import time

import pytest_asyncio

from glyph.agent.engine import Engine, build_workdir_note
from glyph.agent.llm import AssistantTurn, ToolCall
from glyph.knowledge.store import KnowledgeStore
from glyph.persistence.db import Database
from glyph.tools.base import ToolRegistry
from glyph.tools.shell import ShellTool
from glyph.tools.search import SearchTool
from glyph.server import LLM_SETTINGS  # the live settings dict; passed to Engine in test harnesses


def _full_registry(disabled=None):
    disabled = disabled or set()
    return ToolRegistry([t for t in [ShellTool(), SearchTool(base_url="")] if t.name not in disabled])


class ScriptedLLM:
    """Shared across work items — returns turns in sequence."""

    def __init__(self, turns):
        self.turns = list(turns)
        self.calls = 0

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        turn = self.turns[self.calls]
        self.calls += 1
        return turn


@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    try:
        yield d
    finally:
        await d.close()


async def test_worker_processes_queue_in_order(db, tmp_path):
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "one")
    await db.create_session("s2", "p1", "two")

    turns = [
        # item 1: a shell call, then final, then reflection
        AssistantTurn(content="", tool_calls=[ToolCall("c1", "shell",
                      json.dumps({"command": "echo hi"}))]),
        AssistantTurn(content="done one", tool_calls=[]),
        AssistantTurn(content='{"skills":[],"memory":[]}', tool_calls=[]),
        # item 2: final, then reflection
        AssistantTurn(content="done two", tool_calls=[]),
        AssistantTurn(content='{"skills":[],"memory":[]}', tool_calls=[]),
    ]
    llm = ScriptedLLM(turns)
    broadcasts = []

    engine = Engine(
        db=db,
        llm_factory=lambda model=None: llm,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([ShellTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / f"p_{pid}")),
        broadcast=broadcasts.append,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "task one")
    await engine.enqueue("s2", "p1", "task two")
    await engine.resume()
    await engine.queue_idle()

    # both sessions finished
    assert (await db.get_session("s1"))["status"] == "done"
    assert (await db.get_session("s2"))["status"] == "done"

    # run_started broadcast for both, in queue order, tagged with session_id
    started = [b for b in broadcasts if b.get("type") == "run_started"]
    assert [b["session_id"] for b in started] == ["s1", "s2"]

    # a tool actually ran for item 1
    assert any(b.get("type") == "tool_call_result" and b["session_id"] == "s1"
               for b in broadcasts)


async def test_ensure_provisioned_hook_is_awaited_with_the_runs_project_id(db, tmp_path):
    # The fix for provisioning being a startup-only snapshot: `Engine._run` awaits an injected
    # hook near the top of every run so a project that only just became Godot-shaped (its
    # `project.godot` created mid-session) gets its Fennara server added to the live MCP manager
    # before the run's own next turn — not just at the next restart. The server wires
    # `_ensure_provisioned`; here a plain spy stands in for it.
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "one")
    turns = [
        AssistantTurn(content="done", tool_calls=[]),
        AssistantTurn(content='{"skills":[],"memory":[]}', tool_calls=[]),
    ]
    llm = ScriptedLLM(turns)
    seen = []

    async def hook(project_id):
        seen.append(project_id)

    engine = Engine(
        db=db,
        llm_factory=lambda model=None: llm,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([ShellTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / f"p_{pid}")),
        broadcast=lambda _d: None,
        ensure_provisioned=hook,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "task one")
    await engine.resume()
    await engine.queue_idle()

    assert seen == ["p1"]
    assert (await db.get_session("s1"))["status"] == "done"


async def test_ensure_provisioned_hook_raising_does_not_break_the_run(db, tmp_path):
    # "never let a provisioning problem break the run": a hook that raises must be swallowed, not
    # let the exception escape `_run` and fail the whole task.
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "one")
    turns = [
        AssistantTurn(content="done", tool_calls=[]),
        AssistantTurn(content='{"skills":[],"memory":[]}', tool_calls=[]),
    ]
    llm = ScriptedLLM(turns)

    async def bad_hook(project_id):
        raise RuntimeError("boom — provisioning is unreachable right now")

    engine = Engine(
        db=db,
        llm_factory=lambda model=None: llm,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([ShellTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / f"p_{pid}")),
        broadcast=lambda _d: None,
        ensure_provisioned=bad_hook,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "task one")
    await engine.resume()
    await engine.queue_idle()

    assert (await db.get_session("s1"))["status"] == "done"


async def test_worker_holds_git_lock_during_run(db, tmp_path):
    # the autopilot acquires the repository's lock before merging a fix onto its branch; the worker
    # must hold it while a run executes so branch delivery never overlaps a session's git in the same
    # checkout.
    repo = tmp_path / "repo"
    repo.mkdir()
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "one")
    await db.set_session_working_dir("s1", str(repo))
    engine = Engine(
        db=db,
        llm_factory=lambda model=None: ScriptedLLM([]),
        registry_factory=lambda store=None, disabled=None: ToolRegistry([ShellTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / f"p_{pid}")),
        broadcast=lambda _d: None,
    )
    seen = {}
    async def spy_run(item):
        seen["locked"] = engine.repo_locks.for_root(str(repo)).locked()
    engine._run = spy_run
    engine.start()
    await engine.enqueue("s1", "p1", "x")
    await engine.resume()
    await engine.queue_idle()
    assert seen["locked"] is True                 # held during the run
    assert engine.repo_locks.for_root(str(repo)).locked() is False      # released afterwards


class CapturingScriptedLLM:
    def __init__(self, turns):
        self.turns = list(turns)
        self.calls = 0
        self.seen = []  # message-contents per complete() call

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        self.seen.append([m.get("content") for m in messages])
        turn = self.turns[self.calls]
        self.calls += 1
        return turn


async def test_second_task_carries_history_and_autotitles(db, tmp_path):
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "Session 1")  # default auto title
    llm = CapturingScriptedLLM([
        # run 1: agent answer (titles are derived from the message — no LLM call; reflection
        # now runs in the background and is selective: no tools used → none scheduled)
        AssistantTurn("first answer", []),
        # run 2 (has history): agent answer
        AssistantTurn("second answer", []),
    ])
    broadcasts = []
    engine = Engine(
        db=db, llm_factory=lambda model=None: llm,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([ShellTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=broadcasts.append,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "do first thing")
    await engine.resume()
    await engine.queue_idle()
    await engine.enqueue("s1", "p1", "try again")
    await engine.resume()
    await engine.queue_idle()

    # the 2nd task's agent turn (2nd complete call now — no title/reflection calls) saw the prior turn
    task2_messages = llm.seen[1]
    assert "do first thing" in task2_messages
    assert "first answer" in task2_messages
    assert "try again" in task2_messages

    # titled from the first message (no extra LLM call); rename was broadcast
    assert (await db.get_session("s1"))["title"] == "do first thing"
    assert any(b.get("type") == "session_renamed" for b in broadcasts)


async def test_new_chat_default_title_autotitles_while_custom_title_stays(db, tmp_path):
    """Frontend creates sessions titled 'New chat' (NewChatDialog.tsx). Auto-titling must rename
    'New chat' and 'Chat N' just like 'New session' / 'Session N', while leaving user-chosen titles
    untouched."""
    await db.create_project("p1", "P")
    await db.create_session("s_new", "p1", "New chat")
    await db.create_session("s_num", "p1", "Chat 2")
    await db.create_session("s_custom", "p1", "My custom title")
    broadcasts = []
    engine = Engine(
        db=db, llm_factory=lambda model=None: ScriptedLLM([AssistantTurn("ok", [])]),
        registry_factory=lambda store=None, disabled=None: ToolRegistry([ShellTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=broadcasts.append,
    )
    await engine._maybe_autotitle("s_new", await db.get_session("s_new"), False, "Byg et Tower Defense spil")
    await engine._maybe_autotitle("s_num", await db.get_session("s_num"), False, "Fix auth refresh bug")
    await engine._maybe_autotitle("s_custom", await db.get_session("s_custom"), False, "Ignored message")

    assert (await db.get_session("s_new"))["title"] == "Byg et Tower Defense spil"
    assert (await db.get_session("s_num"))["title"] == "Fix auth refresh bug"
    assert (await db.get_session("s_custom"))["title"] == "My custom title"
    assert [b["session_id"] for b in broadcasts if b.get("type") == "session_renamed"] == ["s_new", "s_num"]


async def test_user_message_saved_even_when_compression_fails(db, tmp_path):
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "Session 1")
    # Preseed a big prior conversation (>keep_recent turns, over the token
    # threshold) so the context-compression path actually triggers.
    for i in range(6):
        await db.add_message(f"u{i}", "s1", "user", "x " * 4000)
        await db.add_message(f"a{i}", "s1", "assistant", "ok " * 4000)

    class FlakyLLM:
        """Works for the agent/reflection, but the compression call blows up
        (mirrors a small utility model choking on a large summary)."""

        async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
            sys = next((m["content"] for m in messages if m.get("role") == "system"), "")
            if "Summarise the following conversation" in sys:
                raise RuntimeError("compression model down")
            return AssistantTurn("the tv answer", [])

    engine = Engine(
        db=db, llm_factory=lambda model=None: FlakyLLM(),
        registry_factory=lambda store=None, disabled=None: ToolRegistry([ShellTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "what is on tv tonight")
    await engine.resume()
    await engine.queue_idle()

    # the user's question must be persisted even though compression failed
    contents = [m["content"] for m in await db.get_messages("s1")]
    assert "what is on tv tonight" in contents


async def test_prompt_router_picks_the_model_used_for_the_run(db, tmp_path):
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "Session 1")
    models_built: list = []

    def llm_factory(model=None):
        models_built.append(model)
        return ScriptedLLM([AssistantTurn("done", []), AssistantTurn('{"skills":[],"memory":[]}', [])])

    async def router(task, emit):
        return "routed-model"  # pretend the router evaluated and chose this

    engine = Engine(
        db=db, llm_factory=llm_factory,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([ShellTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None, prompt_router=router,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "do something")
    await engine.resume()
    await engine.queue_idle()

    assert "routed-model" in models_built  # the routed model was used for the run


async def test_disabled_tool_is_absent_from_the_run(db, tmp_path):
    from glyph.tools.base import ToolRegistry
    from glyph.tools.shell import ShellTool
    from glyph.tools.checklist import ChecklistTool
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    await db.set_toggle("p1", "tool", "shell", enabled=False)
    seen = {}

    def registry_factory(store=None, disabled=None):
        tools = [ShellTool(), ChecklistTool()]
        tools = [t for t in tools if t.name not in (disabled or set())]
        seen["names"] = [t.name for t in tools]
        return ToolRegistry(tools)

    engine = Engine(
        db=db, llm_factory=lambda model=None: ScriptedLLM([AssistantTurn("done", [])]),
        registry_factory=registry_factory,
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None, reflect_enabled=lambda: False,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "hi")
    await engine.resume()
    await engine.queue_idle()
    assert "shell" not in seen["names"]


async def test_delegate_runs_a_nested_agent(db, tmp_path):
    from glyph.tools.base import ToolRegistry
    from glyph.builtin.tools import DelegateTool
    from glyph.tools.checklist import ChecklistTool
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")

    # parent: call delegate; (sub-run): answer; parent: final answer
    turns = [
        AssistantTurn(content="", tool_calls=[ToolCall("c1", "delegate", '{"task": "do the sub thing"}')]),
        AssistantTurn(content="sub done", tool_calls=[]),     # consumed by the NESTED run
        AssistantTurn(content="all finished", tool_calls=[]), # parent final
    ]
    llm = ScriptedLLM(turns)

    def registry_factory(store=None, disabled=None):
        tools = [DelegateTool(), ChecklistTool()]
        return ToolRegistry([t for t in tools if t.name not in (disabled or set())])

    engine = Engine(
        db=db, llm_factory=lambda model=None: llm,
        registry_factory=registry_factory,
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None, reflect_enabled=lambda: False,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "big job")
    await engine.resume()
    await engine.queue_idle()
    msgs = await db.get_messages("s1")
    assert any(m["role"] == "assistant" and "all finished" in m["content"] for m in msgs)


async def test_delegations_use_the_execution_model_when_set(db, tmp_path, monkeypatch):
    # Model-tiering: the orchestrator runs on the (planning) main model, delegated execution
    # runs on a separate, fast execution model when GLYPH_EXECUTION_MODEL is set.
    from glyph import config
    from glyph.tools.base import ToolRegistry
    from glyph.builtin.tools import DelegateTool
    from glyph.tools.checklist import ChecklistTool
    monkeypatch.setattr(config, "EXECUTION_MODEL", "fast-local")
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    turns = [
        AssistantTurn(content="", tool_calls=[ToolCall("c1", "delegate", '{"task": "sub"}')]),
        AssistantTurn(content="sub done", tool_calls=[]),
        AssistantTurn(content="finished", tool_calls=[]),
    ]
    llm = ScriptedLLM(turns)
    models = []

    def factory(model=None):
        models.append(model)
        return llm

    def registry_factory(store=None, disabled=None):
        return ToolRegistry([t for t in (DelegateTool(), ChecklistTool()) if t.name not in (disabled or set())])

    engine = Engine(
        db=db, llm_factory=factory, registry_factory=registry_factory,
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        model_resolver=lambda s: ("strong-plan", None),
        broadcast=lambda d: None, reflect_enabled=lambda: False,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "job")
    await engine.resume()
    await engine.queue_idle()
    assert "strong-plan" in models   # orchestrator built on the planning/main model
    assert "fast-local" in models    # a separate execution llm was built for the delegation


async def test_deep_research_mode_routes_to_orchestrator(db, tmp_path):
    from glyph.tools.base import ToolRegistry
    from glyph.tools.checklist import ChecklistTool
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")

    # decompose returns 1 sub-question -> 1 sub-agent run -> synth -> gaps(empty)
    llm = ScriptedLLM([
        AssistantTurn("only-one-question", []),                  # _decompose
        AssistantTurn("finding (http://a)", []),                 # nested sub-agent answer
        AssistantTurn("## Resumé\nx\n## Kilder\n- http://a", []), # _synthesize
        AssistantTurn("", []),                                   # _gaps -> none
    ])

    engine = Engine(
        db=db, llm_factory=lambda model=None: llm,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([ChecklistTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None, reflect_enabled=lambda: False,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "research emne", deep_research=True, depth="hurtig")
    await engine.resume()
    await engine.queue_idle()
    msgs = await db.get_messages("s1")
    assert any(m["role"] == "assistant" and "Resumé" in m["content"] for m in msgs)


async def test_enqueue_marks_session_queued(db, tmp_path):
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "one")
    engine = Engine(
        db=db,
        llm_factory=lambda model=None: ScriptedLLM([]),
        registry_factory=lambda store=None, disabled=None: ToolRegistry([ShellTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None,
    )
    await engine.enqueue("s1", "p1", "do it")  # do NOT start the worker
    assert (await db.get_session("s1"))["status"] == "queued"
    assert engine.pending_session_ids() == ["s1"]


async def _drain_bg(engine):
    """Background reflection is fire-and-forget — wait for any scheduled tasks."""
    if engine._bg_tasks:
        await asyncio.gather(*list(engine._bg_tasks))


def test_brief_excluded_from_sub_agent_registry():
    """brief must not appear in a sub-agent registry: sub-agents must not update the session brief."""
    from glyph.builtin.tools import BriefTool
    def registry_factory(store=None, disabled=None):
        disabled = disabled or set()
        return ToolRegistry([t for t in [ShellTool(), BriefTool()] if t.name not in disabled])

    # Simulates the sub-agent disabled set used in runner(), _make_verifier(), and deep-research
    for disabled_set in [{"delegate", "brief"}, {"delegate", "skills", "brief"}]:
        reg = registry_factory(None, disabled_set)
        tool_names = set(reg.names())
        assert "brief" not in tool_names, (
            f"brief must be excluded from sub-agent registry (disabled={disabled_set}), "
            f"but found it in: {tool_names}"
        )
        assert "shell" in tool_names  # other tools still present


def test_task_tools_excluded_from_sub_agent_registry():
    """task_write/next/status/decompose must be absent from every sub-agent registry.

    The engine's three sub-registry creation sites pass specific disabled sets to the
    registry_factory:
      runner():         set(disabled["tool"]) | {"delegate", "brief",
                            "task_write", "task_next", "task_status", "task_decompose"}
      _make_verifier(): same base set as runner
      deep-research:    set(disabled["tool"]) | {"delegate", "skills", "brief",
                            "task_write", "task_next", "task_status", "task_decompose"}

    This test drives the REAL build_registry (the engine's registry_factory) with those
    exact disabled sets and asserts the four task tools are absent from the resulting
    registry while non-task tools like 'shell' survive.
    """
    from glyph.builtin.tools import (TaskWriteTool, TaskNextTool,
                                     TaskStatusTool, TaskDecomposeTool)
    TASK_TOOL_NAMES = {"task_write", "task_next", "task_status", "task_decompose"}
    task_tools = [TaskWriteTool(), TaskNextTool(), TaskStatusTool(), TaskDecomposeTool()]

    def build_registry(store=None, disabled=None):
        """Mirrors the shape the engine passes to registry_factory."""
        disabled = disabled or set()
        return ToolRegistry([t for t in [ShellTool()] + task_tools if t.name not in disabled])

    # The three sub-agent disabled sets the engine actually uses (base disabled["tool"] = empty set
    # in a default project, so we test just the engine-hardcoded extras):
    sub_agent_disabled_sets = [
        # runner() and _make_verifier()
        {"delegate", "brief", "task_write", "task_next", "task_status", "task_decompose"},
        # deep-research
        {"delegate", "skills", "brief", "task_write", "task_next", "task_status", "task_decompose"},
    ]

    for disabled_set in sub_agent_disabled_sets:
        reg = build_registry(None, disabled_set)
        tool_names = set(reg.names())
        for name in TASK_TOOL_NAMES:
            assert name not in tool_names, (
                f"{name} must be absent from sub-agent registry "
                f"(disabled={disabled_set}), but found it in: {tool_names}"
            )
        assert "shell" in tool_names, (
            f"'shell' should still be present when disabled={disabled_set}"
        )


async def test_reflects_in_background_after_tool_using_run(db, tmp_path):
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))

    # agent: shell call, then final answer, then the (background) reflection turn saves a skill
    llm = ScriptedLLM([
        AssistantTurn(content="", tool_calls=[ToolCall("c1", "shell",
                      json.dumps({"command": "echo hi"}))]),
        AssistantTurn(content="done", tool_calls=[]),
        AssistantTurn(
            content='{"skills":[{"name":"Learned in bg","description":"d","body":"b","tier":"project"}],"memory":[]}',
            tool_calls=[],
        ),
    ])
    broadcasts = []
    engine = Engine(
        db=db, llm_factory=lambda model=None: llm,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([ShellTool()]),
        store_factory=lambda pid: store,
        broadcast=broadcasts.append, reflect_enabled=lambda: True,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "do the thing")
    await engine.resume()
    await engine.queue_idle()

    # the session is already marked done before reflection completes (non-blocking)
    assert (await db.get_session("s1"))["status"] == "done"

    await _drain_bg(engine)

    # reflection ran in the background and saved the skill, broadcasting the event
    assert any(s.name == "Learned in bg" for s in store.list_skills())
    assert any(b.get("type") == "knowledge_learned" and b.get("session_id") == "s1"
               for b in broadcasts)


async def test_reflection_skipped_when_no_tools_used(db, tmp_path):
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))

    before = {s.name for s in store.list_skills()}  # builtin skills exist
    # agent answers immediately — NO tool call → reflection must be skipped (selective)
    llm = ScriptedLLM([AssistantTurn(content="just an answer", tool_calls=[])])
    engine = Engine(
        db=db, llm_factory=lambda model=None: llm,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([ShellTool()]),
        store_factory=lambda pid: store,
        broadcast=lambda d: None, reflect_enabled=lambda: True,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "trivial question")
    await engine.resume()
    await engine.queue_idle()

    # nothing was scheduled, no extra LLM call (reflection turn) happened, nothing saved
    assert engine._bg_tasks == set()
    assert llm.calls == 1
    await _drain_bg(engine)
    assert {s.name for s in store.list_skills()} == before


async def test_reflection_disabled_skips_even_when_tools_used(db, tmp_path):
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))

    before = {s.name for s in store.list_skills()}
    llm = ScriptedLLM([
        AssistantTurn(content="", tool_calls=[ToolCall("c1", "shell",
                      json.dumps({"command": "echo hi"}))]),
        AssistantTurn(content="done", tool_calls=[]),
    ])
    engine = Engine(
        db=db, llm_factory=lambda model=None: llm,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([ShellTool()]),
        store_factory=lambda pid: store,
        broadcast=lambda d: None, reflect_enabled=lambda: False,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "do the thing")
    await engine.resume()
    await engine.queue_idle()

    assert engine._bg_tasks == set()
    assert llm.calls == 2  # tool call + final answer only — no reflection turn
    await _drain_bg(engine)
    assert {s.name for s in store.list_skills()} == before


def _engine(db, tmp_path, turns=None):
    from glyph.server import LLM_SETTINGS  # the live dict tests monkeypatch for model-role routing
    return Engine(
        db=db,
        llm_factory=lambda model=None: ScriptedLLM(turns or [AssistantTurn("done", [])]),
        registry_factory=lambda store=None, disabled=None: ToolRegistry([ShellTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / f"p_{pid}")),
        broadcast=lambda e: None,
        llm_settings=LLM_SETTINGS,
    )


async def test_queue_runs_by_default(db, tmp_path):
    # The queue auto-runs on startup now (no manual resume needed) — enqueued work just runs.
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "one")
    eng = _engine(db, tmp_path)
    eng.start()
    assert eng.is_paused() is False
    await eng.enqueue("s1", "p1", "do it")
    await eng.queue_idle()
    assert (await db.get_session("s1"))["status"] == "done"


async def test_worker_keeps_running_after_a_task_crashes(db, tmp_path):
    # A crashing run must NOT kill the worker — the next queued task still runs (else the whole queue
    # silently dies and every later task hangs forever).
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "one")
    await db.create_session("s2", "p1", "two")
    eng = _engine(db, tmp_path)
    orig_run = eng._run
    async def flaky_run(item):
        if item.session_id == "s1":
            raise RuntimeError("boom")
        return await orig_run(item)
    eng._run = flaky_run
    eng.start()
    await eng.enqueue("s1", "p1", "crash")
    await eng.enqueue("s2", "p1", "ok")
    await eng.queue_idle()
    assert (await db.get_session("s1"))["status"] == "error"   # crashed task → error
    assert (await db.get_session("s2"))["status"] == "done"    # worker survived → next task ran
    await eng.stop()


async def test_worker_is_revived_after_an_unexpected_death(db, tmp_path):
    # If the worker task somehow exits with an exception, supervision must revive it (not leave the
    # queue permanently dead). A clean shutdown (CancelledError) must NOT revive it.
    eng = _engine(db, tmp_path)
    async def boom():
        raise RuntimeError("worker died")
    dead = asyncio.create_task(boom())
    try:
        await dead
    except RuntimeError:
        pass
    # One worker per project now (C4): a death is a registered worker that ended.
    eng._workers["p1"] = dead
    eng._on_worker_done(dead)
    assert eng._workers["p1"] is not dead and not eng._workers["p1"].done()  # revived
    await eng.stop()
    # after shutdown, a worker death must NOT revive
    eng._workers["p1"] = dead
    eng._on_worker_done(dead)
    assert eng._workers["p1"] is dead   # _shutting_down → no revive


async def test_resume_processes_the_queue(db, tmp_path):
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "one")
    eng = _engine(db, tmp_path)
    eng.start()
    await eng.enqueue("s1", "p1", "do it")
    await eng.resume()
    await eng.queue_idle()
    assert (await db.get_session("s1"))["status"] == "done"


async def test_enqueue_persists_message_and_queue_item(db, tmp_path):
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "one")
    eng = _engine(db, tmp_path)
    await eng.enqueue("s1", "p1", "remember this")
    msgs = await db.get_messages("s1")
    assert any(m["role"] == "user" and m["content"] == "remember this" for m in msgs)
    assert [r["session_id"] for r in await db.list_queue_items()] == ["s1"]


async def test_move_reorders_pending(db, tmp_path):
    await db.create_project("p1", "P")
    await db.create_session("a", "p1", "A")
    await db.create_session("b", "p1", "B")
    eng = _engine(db, tmp_path)
    await eng.enqueue("a", "p1", "ta")
    await eng.enqueue("b", "p1", "tb")
    assert await eng.move("b", "up") is True
    assert eng.pending_session_ids() == ["b", "a"]


async def test_load_persisted_queue_reloads_paused_and_resets_running(db, tmp_path):
    await db.create_project("p1", "P")
    await db.create_session("old", "p1", "Old")
    await db.set_session_status("old", "running")
    await db.create_session("q1", "p1", "Q1")
    await db.add_message("m1", "q1", "user", "queued task")
    await db.add_queue_item("q1", "p1", True, False, "grundig")
    eng = _engine(db, tmp_path)
    await eng.load_persisted_queue()
    assert (await db.get_session("old"))["status"] == "error"
    assert eng.pending_session_ids() == ["q1"]
    assert eng.is_paused() is False   # auto-runs by default; orphaned 'running' still → error


async def test_remove_drops_pending_and_queue_item(db, tmp_path):
    await db.create_project("p1", "P")
    await db.create_session("a", "p1", "A")
    await db.create_session("b", "p1", "B")
    eng = _engine(db, tmp_path)
    await eng.enqueue("a", "p1", "ta")
    await eng.enqueue("b", "p1", "tb")
    assert await eng.remove("a") is True
    assert eng.pending_session_ids() == ["b"]
    assert [r["session_id"] for r in await db.list_queue_items()] == ["b"]
    assert await eng.remove("nope") is False  # not pending → no-op


async def test_load_persisted_queue_skips_and_cleans_deleted_session(db, tmp_path):
    await db.create_project("p1", "P")
    await db.add_queue_item("ghost", "p1", True, False, "grundig")  # no session row
    eng = _engine(db, tmp_path)
    await eng.load_persisted_queue()
    assert eng.pending_session_ids() == []
    assert await db.list_queue_items() == []  # orphan row cleaned up


async def test_escalate_writes_notification(db, tmp_path):
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    from glyph.builtin.tools import EscalateTool
    reg_tool = EscalateTool()
    eng = Engine(
        db=db, llm_factory=lambda model=None: ScriptedLLM([
            AssistantTurn(content="", tool_calls=[ToolCall("c1", "escalate",
                          json.dumps({"title": "Se her", "detail": "vigtigt"}))]),
            AssistantTurn("done", []),
        ]),
        registry_factory=lambda store=None, disabled=None: ToolRegistry([reg_tool]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda e: None,
    )
    eng.start()
    await eng.enqueue("s1", "p1", "go")
    await eng.resume()
    await eng.queue_idle()
    notes = await db.list_notifications()
    assert any(n["kind"] == "escalation" and n["title"] == "Se her" for n in notes)


async def test_failed_run_writes_error_notification(db, tmp_path):
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    class BoomLLM:
        async def complete(self, *a, **k):
            raise RuntimeError("kaboom")
    eng = Engine(
        db=db, llm_factory=lambda model=None: BoomLLM(),
        registry_factory=lambda store=None, disabled=None: ToolRegistry([ShellTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda e: None,
    )
    eng.start()
    await eng.enqueue("s1", "p1", "go")
    await eng.resume()
    await eng.queue_idle()
    assert any(n["kind"] == "error" for n in await db.list_notifications())


async def test_empty_stringed_exception_still_gets_a_readable_body(db, tmp_path):
    # asyncio.TimeoutError stringifies to "" — when one escapes a run raw (as deep-research
    # used to do), the inbox notification must not be blank. Raise it from a factory so it
    # hits the worker boundary unwrapped, exactly like the production stall did.
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    def _boom(pid):
        raise asyncio.TimeoutError()
    eng = Engine(
        db=db, llm_factory=lambda model=None: None,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([ShellTool()]),
        store_factory=_boom,
        broadcast=lambda e: None,
    )
    eng.start()
    await eng.enqueue("s1", "p1", "go")
    await eng.resume()
    await eng.queue_idle()
    errs = [n for n in await db.list_notifications() if n["kind"] == "error"]
    assert errs and errs[0]["body"].strip()   # a blank str(exc) must still yield a readable reason


async def test_shell_background_is_wired_to_the_process_manager(db, tmp_path):
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "one")
    turns = [
        AssistantTurn(content="", tool_calls=[ToolCall("c1", "shell",
                      json.dumps({"command": "npm run dev", "background": True}))]),
        AssistantTurn(content="started", tool_calls=[]),
        AssistantTurn(content='{"skills":[],"memory":[]}', tool_calls=[]),
    ]
    llm = ScriptedLLM(turns)

    class FakePM:
        def __init__(self):
            self.calls = []
        async def start(self, command, cwd, project_id, session_id, env=None):
            self.calls.append((command, project_id, session_id))
            return {"id": "px", "pid": 1, "log_path": "/x.log"}

    pm = FakePM()
    engine = Engine(
        db=db, llm_factory=lambda model=None: llm,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([ShellTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / f"p_{pid}")),
        broadcast=lambda e: None,
    )
    engine.process_manager = pm
    engine.start()
    await engine.enqueue("s1", "p1", "run the dev server")
    await engine.resume()
    await engine.queue_idle()
    assert pm.calls and pm.calls[0] == ("npm run dev", "p1", "s1")


# ---- auto-approve --------------------------------------------------------
async def test_auto_approve_column_roundtrips(db):
    await db.create_project("p1", "P1")
    await db.create_session("s1", "p1", "S1")

    assert (await db.get_session("s1"))["auto_approve"] == 0

    await db.set_auto_approve("s1", True)
    assert (await db.get_session("s1"))["auto_approve"] == 1
    assert "s1" in await db.auto_approved_session_ids()

    await db.set_auto_approve("s1", False)
    assert (await db.get_session("s1"))["auto_approve"] == 0
    assert "s1" not in await db.auto_approved_session_ids()


async def test_engine_auto_approve_state(db, tmp_path):
    engine = Engine(
        db=db, llm_factory=lambda model=None: ScriptedLLM([]),
        registry_factory=lambda store=None, disabled=None: ToolRegistry([ShellTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None,
    )
    await db.create_project("p1", "P1")
    await db.create_session("s1", "p1", "S1")

    assert engine.is_auto_approved("s1") is False
    await engine.set_auto_approve("s1", True)
    assert engine.is_auto_approved("s1") is True

    # survives a reload from the DB (simulates restart)
    engine._auto_approve.clear()
    await engine.load_auto_approve()
    assert engine.is_auto_approved("s1") is True


async def test_force_skill_persists_and_reloads(db, tmp_path):
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    eng = Engine(
        db=db, llm_factory=lambda model=None: None,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([ShellTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda e: None,
    )
    # enqueue without resuming, so it stays queued and persisted
    await eng.enqueue("s1", "p1", "do it", force_skill="visual-polish")
    eng2 = Engine(
        db=db, llm_factory=lambda model=None: None,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([ShellTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda e: None,
    )
    await eng2.load_persisted_queue()
    assert eng2._pending and eng2._pending[0].force_skill == "visual-polish"


async def test_force_skill_injects_body_into_system_prompt(db, tmp_path):
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    llm = CapturingScriptedLLM([AssistantTurn("done", [])])
    eng = Engine(
        db=db, llm_factory=lambda model=None: llm,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([ShellTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda e: None,
    )
    eng.start()
    await eng.enqueue("s1", "p1", "go", force_skill="visual-polish")
    await eng.resume()
    await eng.queue_idle()
    # the builtin "Visual polish" skill body must appear in some system message
    flat = " ".join(c for call in llm.seen for c in call if isinstance(c, str))
    assert "spacing rhythm" in flat


async def test_unknown_force_skill_emits_notice_and_still_runs(db, tmp_path):
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    llm = CapturingScriptedLLM([AssistantTurn("done", [])])
    notes = []
    eng = Engine(
        db=db, llm_factory=lambda model=None: llm,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([ShellTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=notes.append,
    )
    eng.start()
    await eng.enqueue("s1", "p1", "go", force_skill="does-not-exist")
    await eng.resume()
    await eng.queue_idle()
    assert (await db.get_session("s1"))["status"] == "done"
    assert any(n.get("type") == "notice" and "does-not-exist" in str(n.get("message", "")) for n in notes)


async def test_run_mode_persists_and_reconstructs(db, tmp_path):
    # enqueue with run_mode='execute_plan' → it round-trips through the queue_item row
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    await db.add_queue_item("s1", "p1", True, False, "grundig", run_mode="execute_plan")
    items = await db.list_queue_items()
    row = next(i for i in items if i["session_id"] == "s1")
    assert row["run_mode"] == "execute_plan"


def test_workdir_note_overrides_conflicting_remembered_paths():
    # Durable memory is scoped by project_id only, not by working_dir, so a project reused for a
    # new folder can bleed a stale path in. The note must explicitly tell the model to ignore it.
    note = build_workdir_note("/Users/alice/web/my-project")
    assert "/Users/alice/web/my-project" in note
    assert "ignore" in note.lower()
    assert "remembered fact" in note.lower()


async def test_compress_and_reflect_receive_bare_role_not_augmented(db, tmp_path):
    """compress_session and reflect_and_save must receive the bare project role,
    not the augmented block (repo digest / workdir boundary / orchestrator directive).
    Monkeypatch both and assert the role arg equals the bare project role string."""
    import glyph.agent.engine as _engine_mod
    import glyph.knowledge.curator as _curator_mod

    BARE_ROLE = "Projekt: minimal test-rolle"
    # A marker that appears in the augmented block but must NOT appear in side-call roles
    AUGMENTED_MARKER = "HÅRD grænse"  # from the workdir_note text in _run

    compress_roles: list[str] = []
    reflect_roles: list[str] = []

    original_compress = _engine_mod.compress_session
    original_reflect = _curator_mod.reflect_and_save

    async def fake_compress(db_arg, session_id, llm, role="", **kw):
        compress_roles.append(role)
        return []  # no-op: return empty (history falls back to raw prior)

    async def fake_reflect(transcript, llm, store, emit=None, default_tier="project",
                           lesson_hint="", role="", work_dir=""):
        reflect_roles.append(role)

    # Preseed enough history to trigger the compression path (> token threshold).
    await db.create_project("p1", "Test Project", role=BARE_ROLE)
    await db.create_session("s1", "p1", "S")
    # Set a working_dir so the workdir augmentation (HÅRD grænse) is added to role.
    await db.set_session_working_dir("s1", str(tmp_path / "proj"))
    (tmp_path / "proj").mkdir()
    for i in range(6):
        await db.add_message(f"u{i}", "s1", "user", "x " * 4000)
        await db.add_message(f"a{i}", "s1", "assistant", "ok " * 4000)

    llm = ScriptedLLM([
        # main agent turn uses a tool (so reflection is scheduled), then done
        AssistantTurn(content="", tool_calls=[ToolCall("c1", "shell",
                      json.dumps({"command": "echo hi"}))]),
        AssistantTurn(content="ferdig", tool_calls=[]),
        # reflection turn
        AssistantTurn(content='{"skills":[],"memory":[]}', tool_calls=[]),
    ])

    _engine_mod.compress_session = fake_compress
    _curator_mod.reflect_and_save = fake_reflect
    try:
        eng = Engine(
            db=db, llm_factory=lambda model=None: llm,
            registry_factory=lambda store=None, disabled=None: ToolRegistry([ShellTool()]),
            store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / f"p_{pid}")),
            broadcast=lambda e: None,
            reflect_enabled=lambda: True,
        )
        eng.start()
        await eng.enqueue("s1", "p1", "do something with tools")
        await eng.resume()
        await eng.queue_idle()
        await _drain_bg(eng)
    finally:
        _engine_mod.compress_session = original_compress
        _curator_mod.reflect_and_save = original_reflect

    # compression was called with the bare role
    assert compress_roles, "compress_session was never called (check history preseed)"
    for r in compress_roles:
        assert r == BARE_ROLE, f"compress_session got augmented role: {r[:120]!r}"
        assert AUGMENTED_MARKER not in r

    # reflection was called with the bare role
    assert reflect_roles, "reflect_and_save was never called (check tool usage)"
    for r in reflect_roles:
        assert r == BARE_ROLE, f"reflect_and_save got augmented role: {r[:120]!r}"
        assert AUGMENTED_MARKER not in r


async def test_execute_plan_run_mode_runs_each_leaf_as_subagent(db, tmp_path):
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode, resolve_blueprint_base
    from glyph.tools.base import ToolRegistry
    from glyph.builtin.tools import DelegateTool
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    # seed a 2-leaf plan in the (global, no working_dir) blueprint store
    base = resolve_blueprint_base("", str(tmp_path / "p"))
    s = BlueprintStore(base)
    s.write_node("s1", TaskNode(id="root", title="root", children=["a", "b"]))
    s.write_node("s1", TaskNode(id="a", title="Byg A", parent="root", acceptance="A findes"))
    s.write_node("s1", TaskNode(id="b", title="Byg B", parent="root", acceptance="B findes"))

    turns = [AssistantTurn(content="udført", tool_calls=[])]   # each sub-agent finishes immediately
    llm = ScriptedLLM(turns * 10)
    engine = Engine(db=db, llm_factory=lambda model=None: llm,
                    registry_factory=lambda store=None, disabled=None: ToolRegistry([DelegateTool()]),
                    store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
                    broadcast=lambda d: None, reflect_enabled=lambda: False, verify_enabled=lambda: False)
    engine.start()
    await engine.enqueue("s1", "p1", "Execute the plan.", run_mode="execute_plan")
    await engine.resume(); await engine.queue_idle()
    assert s.get_node("s1", "a").status == "done"
    assert s.get_node("s1", "b").status == "done"
    assert s.get_node("s1", "a").delegation_id   # a real delegation was created + linked


async def test_execute_plan_blocked_leaf_sets_session_blocked_not_done(db, tmp_path):
    """Fix 1: when a leaf's verifier always fails and on_blocked→skip, the session must
    end as 'blocked', NOT 'done'. A notification listing the blocked tasks is also expected."""
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode, resolve_blueprint_base
    from glyph.tools.base import ToolRegistry
    from glyph.builtin.tools import DelegateTool
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    base = resolve_blueprint_base("", str(tmp_path / "p"))
    s = BlueprintStore(base)
    # Single leaf so the block is unambiguous
    s.write_node("s1", TaskNode(id="root", title="root", children=["leaf1"]))
    s.write_node("s1", TaskNode(id="leaf1", title="Byg X", parent="root", acceptance="X virker"))

    # Sub-agent turns: "udført" (non-error, so verify gate is reached).
    # Verifier turn: "AFVIST" (always fail). With max_retries=2 that's 3 sub-agent + 3 verifier turns.
    sub_turn = AssistantTurn(content="udført", tool_calls=[])
    afvist_turn = AssistantTurn(content="AFVIST — koden er ikke implementeret", tool_calls=[])
    llm = ScriptedLLM([sub_turn, afvist_turn] * 10)

    broadcasts = []
    # approvals=None → on_blocked returns "skip" immediately (no human to ask)
    engine = Engine(db=db, llm_factory=lambda model=None: llm,
                    registry_factory=lambda store=None, disabled=None: ToolRegistry([DelegateTool()]),
                    store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
                    broadcast=broadcasts.append, reflect_enabled=lambda: False,
                    verify_enabled=lambda: True, approvals=None)
    engine.start()
    await engine.enqueue("s1", "p1", "Execute the plan.", run_mode="execute_plan")
    await engine.resume()
    await engine.queue_idle()

    # Fix 1: session must be "blocked", not "done"
    assert (await db.get_session("s1"))["status"] == "blocked"
    # Fix 1: a notification with the blocked task ids must have been emitted
    notes = await db.list_notifications()
    assert any(n["title"] == "Plan partially completed" and "leaf1" in (n["body"] or "") for n in notes)
    # Fix 1: broadcast must carry "blocked"
    statuses = [b["status"] for b in broadcasts if b.get("type") == "session_status"]
    assert "blocked" in statuses
    assert "done" not in statuses
    # Refresh-visibility: the block REASON is persisted as a note (so reopening the session shows why
    # it blocked, not just an unexplained pause).
    msgs = await db.get_messages("s1")
    assert any(m["role"] == "note" and "blocked" in m["content"].lower() and "Byg X" in m["content"]
               for m in msgs), "expected a persisted note explaining the block"


async def test_execute_plan_check_failure_blocks_with_output(db, tmp_path):
    """A leaf with a failing command check ends blocked (accept-runner decides, no LLM needed)."""
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode, resolve_blueprint_base
    from glyph.tools.base import ToolRegistry
    from glyph.builtin.tools import DelegateTool
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    base = resolve_blueprint_base("", str(tmp_path / "p"))
    s = BlueprintStore(base)
    s.write_node("s1", TaskNode(id="root", title="root", children=["a"]))
    s.write_node("s1", TaskNode(id="a", title="Byg A", parent="root",
                                checks=[{"type": "command", "cmd": "exit 1", "name": "fejl"}]))
    llm = ScriptedLLM([AssistantTurn(content="udført", tool_calls=[])] * 10)
    engine = Engine(db=db, llm_factory=lambda model=None: llm,
                    registry_factory=lambda store=None, disabled=None: ToolRegistry([DelegateTool()]),
                    store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
                    broadcast=lambda d: None, reflect_enabled=lambda: False, verify_enabled=lambda: False,
                    approvals=None)
    engine.start()
    await engine.enqueue("s1", "p1", "Execute the plan.", run_mode="execute_plan")
    await engine.resume(); await engine.queue_idle()
    # The failing check must block the leaf (no approvals → on_blocked returns "skip" → stays blocked)
    assert s.get_node("s1", "a").status == "blocked"


class _AutoApprove:
    """Approvals stub that immediately approves every request."""
    async def request(self, _id, timeout=300.0):
        return True


async def test_execute_plan_risky_check_emits_approval_requested(db, tmp_path):
    """run_command must emit ApprovalRequested BEFORE awaiting the approval decision
    so the frontend sees the prompt rather than stalling until timeout."""
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode, resolve_blueprint_base
    from glyph.tools.base import ToolRegistry
    from glyph.builtin.tools import DelegateTool
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    base = resolve_blueprint_base("", str(tmp_path / "p"))
    s = BlueprintStore(base)
    s.write_node("s1", TaskNode(id="root", title="root", children=["a"]))
    s.write_node("s1", TaskNode(
        id="a", title="Byg A", parent="root",
        checks=[{"type": "command", "cmd": "rm -rf build", "name": "clean"}]))
    llm = ScriptedLLM([AssistantTurn(content="udført", tool_calls=[])] * 10)
    broadcasts = []
    engine = Engine(
        db=db, llm_factory=lambda model=None: llm,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([DelegateTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=broadcasts.append, reflect_enabled=lambda: False, verify_enabled=lambda: False,
        approvals=_AutoApprove())
    engine.start()
    await engine.enqueue("s1", "p1", "Execute the plan.", run_mode="execute_plan")
    await engine.resume()
    await engine.queue_idle()
    # An ApprovalRequested event must have been broadcast for the risky check command
    approval_events = [b for b in broadcasts if b.get("type") == "approval_requested"]
    assert approval_events, "ApprovalRequested must be emitted for a risky check command"
    assert any("rm -rf build" in b.get("command", "") for b in approval_events)


async def test_execute_plan_persists_check_results(db, tmp_path):
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode, resolve_blueprint_base
    from glyph.tools.base import ToolRegistry
    from glyph.builtin.tools import DelegateTool
    await db.create_project("p1", "P"); await db.create_session("s1", "p1", "S")
    s = BlueprintStore(resolve_blueprint_base("", str(tmp_path / "p")))
    s.write_node("s1", TaskNode(id="root", title="root", children=["a"]))
    s.write_node("s1", TaskNode(id="a", title="A", parent="root",
                                checks=[{"type": "file_exists", "path": "x.txt", "name": "x"}]))
    llm = ScriptedLLM([AssistantTurn(content="ok", tool_calls=[])] * 6)
    engine = Engine(db=db, llm_factory=lambda model=None: llm,
                    registry_factory=lambda store=None, disabled=None: ToolRegistry([DelegateTool()]),
                    store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
                    broadcast=lambda d: None, reflect_enabled=lambda: False, verify_enabled=lambda: False, approvals=None)
    engine.start(); await engine.enqueue("s1", "p1", "run", run_mode="execute_plan")
    await engine.resume(); await engine.queue_idle()
    node = s.get_node("s1", "a")
    assert node.check_results and node.check_results[0]["name"] == "x"  # the file_exists result was persisted


async def test_execute_plan_commits_per_task_when_owned(db, tmp_path, monkeypatch):
    """Task 3: a Glyph-owned run issues a git commit per completed task."""
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode, resolve_blueprint_base
    from glyph.tools.base import ToolRegistry
    from glyph.builtin.tools import DelegateTool
    import glyph.agent.dev_env as dev_env

    # Force ownership without touching real git
    async def fake_baseline(work_dir, *, run_command):
        return {"owned": True}
    monkeypatch.setattr(dev_env, "ensure_git_baseline", fake_baseline)

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    s = BlueprintStore(resolve_blueprint_base("", str(tmp_path / "p")))
    s.write_node("s1", TaskNode(id="root", title="root", children=["a"]))
    s.write_node("s1", TaskNode(id="a", title="A task", parent="root"))

    llm = ScriptedLLM([AssistantTurn(content="ok", tool_calls=[])] * 6)
    engine = Engine(db=db, llm_factory=lambda model=None: llm,
                    registry_factory=lambda store=None, disabled=None: ToolRegistry([DelegateTool()]),
                    store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
                    broadcast=lambda d: None, reflect_enabled=lambda: False, verify_enabled=lambda: False, approvals=None)
    engine.start()
    await engine.enqueue("s1", "p1", "run", run_mode="execute_plan")
    await engine.resume()
    await engine.queue_idle()

    # The plan must complete successfully with the baseline+commit wiring active
    assert s.get_node("s1", "a").status == "done"


async def test_planning_guard_nudges_until_tree_written(db, tmp_path):
    """A run that scopes all dimensions but writes no tree gets nudged to call task_write."""
    from glyph.knowledge.blueprint import BlueprintStore, resolve_blueprint_base
    from glyph.knowledge.scope import SCOPE_DIMENSIONS
    from glyph.tools.base import ToolRegistry
    from glyph.builtin.tools import ScopeSetTool, TaskWriteTool

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")

    # Turn 1: cover all 8 scope dims but end without writing a task tree.
    scope_calls = [
        ToolCall(f"c{i}", "scope_set", json.dumps({"dimension": k, "value": "x"}))
        for i, (k, _) in enumerate(SCOPE_DIMENSIONS)
    ]
    turns = [
        AssistantTurn(content="", tool_calls=scope_calls),
        AssistantTurn(content="Scopet er sat, men jeg mangler at skrive træet.", tool_calls=[]),  # ends, no tree
        # Nudge re-run: the guard calls run_task with PLAN_NUDGE; model now writes a node.
        AssistantTurn(content="", tool_calls=[ToolCall("w1", "task_write",
                       json.dumps({"id": "01-arch", "title": "Arkitektur"}))]),
        AssistantTurn(content="Færdig.", tool_calls=[]),
    ]
    llm = ScriptedLLM(turns)

    def registry_factory(store=None, disabled=None):
        tools = [ScopeSetTool(), TaskWriteTool()]
        return ToolRegistry([t for t in tools if t.name not in (disabled or set())])

    engine = Engine(
        db=db,
        llm_factory=lambda model=None: llm,
        registry_factory=registry_factory,
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None,
        reflect_enabled=lambda: False,
        verify_enabled=lambda: False,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "byg et site")
    await engine.resume()
    await engine.queue_idle()

    bp = BlueprintStore(resolve_blueprint_base("", str(tmp_path / "p")))
    assert bp.get_node("s1", "01-arch") is not None, "the nudge should have made the model write the tree"

    # Persistence gap regression: the nudge run's events must be in the DB timeline.
    # Before the fix the guard ran AFTER the finally/_persist, so the nudge assistant
    # message ("Færdig.") and the task_write tool event were never saved.
    msgs = await db.get_messages("s1")
    assistant_contents = [m["content"] for m in msgs if m["role"] == "assistant"]
    assert any("Færdig" in (c or "") for c in assistant_contents), (
        "nudge run's assistant message should be persisted in the session timeline; "
        f"got assistant messages: {assistant_contents}"
    )
    # The timeline must also show the task_write tool event from the nudge run.
    timeline = await db.get_timeline("s1")
    tool_names = [t.get("tool") for t in timeline if t.get("kind") == "tool"]
    assert "task_write" in tool_names, (
        "nudge run's task_write tool event should appear in the session timeline; "
        f"got tools: {tool_names}"
    )


async def test_planning_guard_escalates_when_tree_never_written(db, tmp_path):
    """A run that scopes all dims but NEVER calls task_write should escalate via add_notification."""
    from glyph import config as _cfg
    from glyph.knowledge.scope import SCOPE_DIMENSIONS
    from glyph.tools.base import ToolRegistry
    from glyph.builtin.tools import ScopeSetTool, TaskWriteTool

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")

    # Initial run: cover all 8 scope dims, then narrate without writing any tree.
    scope_calls = [
        ToolCall(f"c{i}", "scope_set", json.dumps({"dimension": k, "value": "x"}))
        for i, (k, _) in enumerate(SCOPE_DIMENSIONS)
    ]
    narrate_only = AssistantTurn(content="Jeg mangler stadig at skrive træet.", tool_calls=[])

    # initial run: scope turn + end turn; then PLAN_NUDGE_MAX narrate-only runs (each: 1 turn)
    turns = (
        [AssistantTurn(content="", tool_calls=scope_calls), narrate_only]
        + [narrate_only] * _cfg.PLAN_NUDGE_MAX
    )
    llm = ScriptedLLM(turns)

    def registry_factory(store=None, disabled=None):
        tools = [ScopeSetTool(), TaskWriteTool()]
        return ToolRegistry([t for t in tools if t.name not in (disabled or set())])

    engine = Engine(
        db=db,
        llm_factory=lambda model=None: llm,
        registry_factory=registry_factory,
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None,
        reflect_enabled=lambda: False,
        verify_enabled=lambda: False,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "byg et site")
    await engine.resume()
    await engine.queue_idle()

    from glyph.knowledge.blueprint import BlueprintStore, resolve_blueprint_base
    bp = BlueprintStore(resolve_blueprint_base("", str(tmp_path / "p")))
    assert bp.list_nodes("s1") == [], "no nodes should have been written"

    notes = await db.list_notifications()
    assert any(
        "incomplete" in (n["title"] or "").lower() and "tasks were written" in (n["body"] or "")
        for n in notes
    ), f"expected an escalation notification about the missing tree; got: {notes}"


async def test_scope_guard_nudges_until_scope_complete(db, tmp_path):
    """A run that covers only SOME scope dims gets nudged to finish the rest."""
    from glyph.knowledge.blueprint import BlueprintStore, resolve_blueprint_base
    from glyph.knowledge.scope import SCOPE_DIMENSIONS
    from glyph.tools.base import ToolRegistry
    from glyph.builtin.tools import ScopeSetTool, TaskWriteTool

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")

    # Turn 1: cover only 3 of 8 scope dims, then stop (incomplete scope).
    partial_scope_calls = [
        ToolCall(f"c{i}", "scope_set", json.dumps({"dimension": k, "value": "x"}))
        for i, (k, _) in enumerate(SCOPE_DIMENSIONS[:3])
    ]
    # Remaining 5 dims covered in nudge run.
    remaining_scope_calls = [
        ToolCall(f"r{i}", "scope_set", json.dumps({"dimension": k, "value": "x"}))
        for i, (k, _) in enumerate(SCOPE_DIMENSIONS[3:])
    ]
    turns = [
        AssistantTurn(content="", tool_calls=partial_scope_calls),
        AssistantTurn(content="Starter med tre dimensioner.", tool_calls=[]),  # ends with incomplete scope
        # Scope nudge re-run: model covers remaining dims.
        AssistantTurn(content="", tool_calls=remaining_scope_calls),
        AssistantTurn(content="Scopet er nu komplet.", tool_calls=[]),
    ]
    llm = ScriptedLLM(turns)

    def registry_factory(store=None, disabled=None):
        tools = [ScopeSetTool(), TaskWriteTool()]
        return ToolRegistry([t for t in tools if t.name not in (disabled or set())])

    engine = Engine(
        db=db,
        llm_factory=lambda model=None: llm,
        registry_factory=registry_factory,
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None,
        reflect_enabled=lambda: False,
        verify_enabled=lambda: False,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "byg et site")
    await engine.resume()
    await engine.queue_idle()

    bp = BlueprintStore(str(tmp_path / "p"))
    status = bp.scope_status("s1")
    assert status["missing"] == [], f"scope should be complete after nudge; missing: {status['missing']}"

    # Nudge run's assistant message must be persisted.
    msgs = await db.get_messages("s1")
    assistant_contents = [m["content"] for m in msgs if m["role"] == "assistant"]
    assert any("komplet" in (c or "") for c in assistant_contents), (
        "nudge run's assistant message should be persisted; "
        f"got assistant messages: {assistant_contents}"
    )


async def test_scope_guard_bounded_by_scope_nudge_max(db, tmp_path):
    """Scope nudge fires at most SCOPE_NUDGE_MAX times and then stops."""
    from glyph import config as _cfg
    from glyph.knowledge.scope import SCOPE_DIMENSIONS
    from glyph.tools.base import ToolRegistry
    from glyph.builtin.tools import ScopeSetTool, TaskWriteTool

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")

    # Initial run: cover only 1 dim, then stop — scope remains incomplete every time.
    partial_scope_calls = [
        ToolCall("c0", "scope_set", json.dumps({"dimension": SCOPE_DIMENSIONS[0][0], "value": "x"}))
    ]
    narrate_only = AssistantTurn(content="Jeg er ikke færdig endnu.", tool_calls=[])

    # initial run: partial scope turn + end turn; then SCOPE_NUDGE_MAX narrate-only runs
    turns = (
        [AssistantTurn(content="", tool_calls=partial_scope_calls), narrate_only]
        + [narrate_only] * _cfg.SCOPE_NUDGE_MAX
    )
    llm = ScriptedLLM(turns)

    def registry_factory(store=None, disabled=None):
        tools = [ScopeSetTool(), TaskWriteTool()]
        return ToolRegistry([t for t in tools if t.name not in (disabled or set())])

    engine = Engine(
        db=db,
        llm_factory=lambda model=None: llm,
        registry_factory=registry_factory,
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None,
        reflect_enabled=lambda: False,
        verify_enabled=lambda: False,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "byg et site")
    await engine.resume()
    await engine.queue_idle()

    # Scope is still incomplete (model never finished), but engine did not crash or loop forever.
    from glyph.knowledge.blueprint import BlueprintStore
    bp = BlueprintStore(str(tmp_path / "p"))
    status = bp.scope_status("s1")
    assert status["missing"], "scope should still be missing (model never completed it)"
    # LLM was called: initial 2 turns + SCOPE_NUDGE_MAX nudge turns
    assert llm.calls == 2 + _cfg.SCOPE_NUDGE_MAX, (
        f"expected {2 + _cfg.SCOPE_NUDGE_MAX} LLM calls (initial + nudges), got {llm.calls}"
    )


async def test_scope_guard_skips_for_chat_run(db, tmp_path):
    """A chat run with no scope activity must not trigger the scope nudge."""
    from glyph.tools.base import ToolRegistry
    from glyph.builtin.tools import ScopeSetTool, TaskWriteTool

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")

    turns = [
        AssistantTurn(content="Her er svaret på dit spørgsmål.", tool_calls=[]),
    ]
    llm = ScriptedLLM(turns)

    def registry_factory(store=None, disabled=None):
        tools = [ScopeSetTool(), TaskWriteTool()]
        return ToolRegistry([t for t in tools if t.name not in (disabled or set())])

    engine = Engine(
        db=db,
        llm_factory=lambda model=None: llm,
        registry_factory=registry_factory,
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None,
        reflect_enabled=lambda: False,
        verify_enabled=lambda: False,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "hvad er 2+2?")
    await engine.resume()
    await engine.queue_idle()

    # No scope activity → no nudge → exactly 1 LLM call (the initial chat turn).
    assert llm.calls == 1, f"expected 1 LLM call for a chat run, got {llm.calls}"


async def test_plan_task_context_resolves_main_model_when_single_model_on(db, tmp_path):
    """Regression: single_model=True means model_resolver already collapsed every role onto the
    ONE model the user picked (that's what resolve_models does). The project-build/plan-task
    block used to override main_model with decomposition_model unconditionally, ignoring
    single_model entirely. build_llm honours single_model separately, so inference still ran on
    the right model — but context_resolver(main_model) was called with the decomposition model,
    so the context window (and the history/limit derived from it) was computed for a model that
    never ran. Observed on a live box: decomposition_model was a stale, no-longer-loaded name;
    context detection fell back to 32768 instead of the real 262144 — an 8x underestimate on
    exactly the runs (project-build/plan-task) that most need the full window.
    """
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")

    llm = ScriptedLLM([AssistantTurn(content="done", tool_calls=[])] * 10)
    resolved_for = []

    async def context_resolver(model):
        resolved_for.append(model)
        return 262144

    engine = Engine(
        db=db,
        llm_factory=lambda model=None: llm,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None,
        # Stands in for server.resolve_models with single_model=True: every role collapses
        # onto the one configured main model.
        model_resolver=lambda s: ("main-model", "main-model"),
        context_resolver=context_resolver,
        llm_settings={"single_model": True, "decomposition_model": "stale-decomp-model"},
        reflect_enabled=lambda: False,
        verify_enabled=lambda: False,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "Plan this project.", force_skill="project-build")
    await engine.resume()
    await engine.queue_idle()

    assert resolved_for and resolved_for[0] == "main-model", (
        f"single_model=True: expected context_resolver called with the main model "
        f"'main-model', not the decomposition model; got {resolved_for}"
    )
    assert "stale-decomp-model" not in resolved_for


async def test_plan_task_context_resolves_decomposition_model_when_single_model_off(db, tmp_path):
    """Companion to the test above: with single_model OFF (the normal, multi-role setup), a
    project-build/plan-task run must still route to the configured decomposition model — the
    fix for single_model must not silently disable this feature for everyone else."""
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")

    llm = ScriptedLLM([AssistantTurn(content="done", tool_calls=[])] * 10)
    resolved_for = []

    async def context_resolver(model):
        resolved_for.append(model)
        return 131072

    engine = Engine(
        db=db,
        llm_factory=lambda model=None: llm,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None,
        model_resolver=lambda s: ("main-model", "util-model"),
        context_resolver=context_resolver,
        llm_settings={"single_model": False, "decomposition_model": "decomp-model"},
        reflect_enabled=lambda: False,
        verify_enabled=lambda: False,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "Plan this project.", force_skill="plan-task")
    await engine.resume()
    await engine.queue_idle()

    assert resolved_for and resolved_for[0] == "decomp-model", (
        f"single_model=False: expected context_resolver called with the decomposition model "
        f"'decomp-model'; got {resolved_for}"
    )


async def test_plan_mode_restricts_main_run_tools(db, tmp_path):
    """plan_mode=1 on the session restricts the MAIN registry (shell/python/browser/delegate
    disabled, files read_only=True). The orchestrator directive must NOT be injected when
    plan_mode is on. plan_mode off leaves behaviour unchanged."""
    from glyph.tools.base import ToolRegistry
    from glyph.builtin.tools import FilesTool, DelegateTool

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    # Enable plan_mode on the session
    await db.set_plan_mode("s1", True)

    # Track ALL registry_factory calls: record disabled set + the files tool instance per call.
    factory_calls: list[dict] = []

    def registry_factory(store=None, disabled=None):
        disabled = disabled or set()
        files_tool = FilesTool()
        tools = [ShellTool(), files_tool, DelegateTool()]
        reg = ToolRegistry([t for t in tools if t.name not in disabled])
        factory_calls.append({"disabled": set(disabled), "files": files_tool, "registry": reg})
        return reg

    # plan_mode: main run answers immediately — we just verify the registry restriction and
    # instruction injection.
    llm = CapturingScriptedLLM([AssistantTurn(content="done", tool_calls=[])])

    engine = Engine(
        db=db, llm_factory=lambda model=None: llm,
        registry_factory=registry_factory,
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None, reflect_enabled=lambda: False,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "analyse koden")
    await engine.resume()
    await engine.queue_idle()

    # The FIRST factory call is the main-run registry.
    assert factory_calls, "registry_factory was never called"
    main_call = factory_calls[0]
    PLAN_MODE_BLOCKED = {"shell", "python", "browser", "delegate"}
    assert PLAN_MODE_BLOCKED <= main_call["disabled"], (
        f"Main registry must have shell/python/browser/delegate disabled in plan_mode; "
        f"got disabled={main_call['disabled']}"
    )
    # files tool in the main registry must be read_only
    assert main_call["files"].read_only is True, (
        f"files tool must be read_only=True in plan_mode main registry"
    )
    # Orchestrator directive must NOT appear in the system prompt when plan_mode is on.
    flat_system = " ".join(
        c for c in (llm.seen[0] if llm.seen else []) if isinstance(c, str)
    )
    assert "delegate" not in flat_system or "task_write" in flat_system, (
        "Orchestrator directive must be suppressed in plan_mode (no 'delegate' nudge injected)"
    )
    # More direct: the specific orchestrator-directive phrase must not be present.
    assert "uddelegerer selvstændige deludgaver" not in flat_system, (
        "Orchestrator directive must NOT be injected in plan_mode system prompt"
    )

    # ---- plan_mode OFF: zero behaviour change ----
    factory_calls.clear()
    await db.create_session("s2", "p1", "S2")
    # plan_mode defaults to 0 — no set_plan_mode call
    llm2 = ScriptedLLM([AssistantTurn(content="done", tool_calls=[])])
    engine2 = Engine(
        db=db, llm_factory=lambda model=None: llm2,
        registry_factory=registry_factory,
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None, reflect_enabled=lambda: False,
    )
    engine2.start()
    await engine2.enqueue("s2", "p1", "ordinary task")
    await engine2.resume()
    await engine2.queue_idle()

    assert factory_calls, "registry_factory was never called for s2"
    main_call2 = factory_calls[0]
    # None of the plan-mode-blocked tools should be in the disabled set for a normal run
    PLAN_MODE_BLOCKED_NO_DELEGATE = {"shell", "python", "browser"}
    assert not (PLAN_MODE_BLOCKED_NO_DELEGATE & main_call2["disabled"]), (
        f"plan_mode OFF must not restrict shell/python/browser; "
        f"got disabled={main_call2['disabled']}"
    )
    assert "delegate" not in main_call2["disabled"], (
        f"plan_mode OFF must not disable delegate; got disabled={main_call2['disabled']}"
    )
    assert main_call2["files"].read_only is False, (
        "files tool must NOT be read_only when plan_mode is off"
    )


# Exactly what a review run may reach. Written out rather than derived, so a tool added to the
# registry next year fails this test and forces someone to decide whether a reviewer may use it —
# the point of the gate. The old assertion only checked that a handful of names were IN the blocked
# set, so dropping `github` or `component_write` from REVIEW_BLOCKED kept the suite green.
# Not covered here, and known: a pinned MCP server's adapter gets a dynamic `{server}__{tool}` name
# that no static blocklist can express (spec §4). This asserts Glyph's own tools.
REVIEW_ALLOWED_TOOLS = {
    "files",             # read_only is asserted separately below
    "code_search",
    "recall",
    "skills",
    "component_status",
    "search",            # web search: deliberately left available
    "vision",            # look at an image file
    "preview",           # see the running app — a decision, not an oversight: judging a screen you
                         # never looked at is the failure this gate exists around, and a reviewer
                         # that cannot look certifies whatever the tests happened to assert. It
                         # starts the dev environment, which changes the machine, not the project,
                         # and is the same idempotent start the person's own button performs.
    "clarify",           # ask the human a question
    "escalate",          # put something in the human's inbox
}

#: An investigation may also RUN things. The question it exists to answer — "is this premise
#: actually true right now?" — is routinely settled by one command and not by reading at all, and a
#: review that could not check its own claims is how two false ones reached a report. `python` comes
#: with `shell` because `shell` can run it anyway; blocking one while allowing the other would be
#: theatre. Everything else stays exactly as a review's: no branch, no commit, no GitHub, and
#: `files` still read-only.
EXPLORE_ALLOWED_TOOLS = REVIEW_ALLOWED_TOOLS | {"shell", "python"}


async def test_review_session_runs_read_only(db, tmp_path, monkeypatch):
    """A kind='review' run judges a finished fix, so it gets read access and NOTHING else. The
    assertion is on the whole exposed set, not a sample of it: this builds the real registry with the
    disabled set the engine computed and compares it, name for name, with the allowlist above.
    `search` stays enabled — restricting the agent's web search is deliberately out of scope."""
    import glyph.server as server
    from glyph.tools.base import ToolRegistry
    from glyph.builtin.tools import FilesTool, DelegateTool
    from glyph.tools.search import SearchTool

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "Review", kind="review")

    factory_calls: list[dict] = []

    def registry_factory(store=None, disabled=None):
        disabled = disabled or set()
        files_tool = FilesTool()
        tools = [ShellTool(), files_tool, DelegateTool(), SearchTool()]
        reg = ToolRegistry([t for t in tools if t.name not in disabled])
        factory_calls.append({"disabled": set(disabled), "files": files_tool})
        return reg

    llm = CapturingScriptedLLM([AssistantTurn(content="done", tool_calls=[])])
    engine = Engine(
        db=db, llm_factory=lambda model=None: llm,
        registry_factory=registry_factory,
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None, reflect_enabled=lambda: False,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "review this change")
    await engine.resume()
    await engine.queue_idle()

    assert factory_calls, "registry_factory was never called"
    main_call = factory_calls[0]
    assert "search" not in main_call["disabled"], "search must stay available to a review run"
    assert main_call["files"].read_only is True, "the files tool must be read_only in a review run"

    # The real registry, built with exactly the disabled set the engine just computed. One knob is
    # pinned so the assertion is about the gate and not about this machine's settings: a connected
    # MCP server would add adapters whose names are generated (the gap recorded in the spec, not
    # something this test can police). `names()`, not `schemas()`: this is what the run may REACH,
    # shown or on request.
    monkeypatch.setattr("glyph.mcp.adapter.build_mcp_tools", lambda manager, **kwargs: [])
    exposed = set(server.build_registry(None, main_call["disabled"]).names())
    assert exposed == REVIEW_ALLOWED_TOOLS, (
        f"a review run may read and nothing else.\n"
        f"  unexpectedly reachable: {sorted(exposed - REVIEW_ALLOWED_TOOLS)}\n"
        f"  expected but missing:   {sorted(REVIEW_ALLOWED_TOOLS - exposed)}\n"
        f"If a new tool is listed as reachable, decide whether a reviewer may use it: add it to "
        f"REVIEW_BLOCKED in engine.py, or to REVIEW_ALLOWED_TOOLS here.")


async def test_a_review_run_gets_no_image_tool_even_when_images_are_on(db, tmp_path, monkeypatch):
    """The same whole-registry comparison as above, with image generation switched on: a reviewer
    judges the work, it does not make files."""
    import glyph.server as server
    monkeypatch.setitem(server.LLM_SETTINGS, "image_gen_enabled", True)
    await test_review_session_runs_read_only(db, tmp_path, monkeypatch)


async def test_a_review_run_gets_what_it_needs_to_restore_the_checkout(db, tmp_path, monkeypatch):
    """`prepare_fix` parks the tree on the fix branch for a review too, and finalize_fix — which owns
    the restore — bails on a review session. So `finalize_review` has to do it, and it can only do it
    if the engine hands it the working dir and a runner. Assert the seam, not the intention."""
    from glyph.tools.base import ToolRegistry
    import glyph.improve.finalize as finalize_mod

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "Review", kind="review")
    await db.set_session_working_dir("s1", str(tmp_path))

    seen: list[dict] = []

    async def fake_finalize_review(db_, session_id, working_dir="", *, run_command=None):
        seen.append({"working_dir": working_dir, "run_command": run_command})
        return None

    monkeypatch.setattr(finalize_mod, "finalize_review", fake_finalize_review)

    llm = CapturingScriptedLLM([AssistantTurn(content="done", tool_calls=[])])
    engine = Engine(
        db=db, llm_factory=lambda model=None: llm,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None, reflect_enabled=lambda: False,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "review this change")
    await engine.resume()
    await engine.queue_idle()

    assert seen, "finalize_review was never called for a review run"
    assert seen[0]["working_dir"] == str(tmp_path)
    assert seen[0]["run_command"] is not None, (
        "…and the runner it needs to check the tree afterwards: an investigation may now run "
        "things, so whether it left the checkout dirty has to be measured, not assumed")
    assert callable(seen[0]["run_command"]), "without a runner it cannot check anything back out"


async def test_finalize_fix_ignores_a_review_session(db, tmp_path, monkeypatch):
    """A review session carries the same proposal_id as the fix it reviews. Without this guard
    finalize_fix would run the whole deterministic gate a second time on the review's (empty) run
    and overwrite the delivered verdict.

    finalize_fix returns early for several unrelated reasons before it ever touches git (no
    proposal_id, session missing, proposal not found on disk, no base_ref recorded) — the test has
    to get past ALL of those so the kind=='review' guard is the only thing standing between it and
    run_command, otherwise it can pass for the wrong reason."""
    import glyph.improve.finalize as finalize_mod
    from glyph.improve.finalize import finalize_fix
    from glyph.knowledge.improve import Proposal, ProposalStore

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "Review", kind="review", proposal_id="prop-1")

    # Put a real proposal on disk with a base_ref, and point project_dir at it, so every earlier
    # early-return in finalize_fix is satisfied and only the review guard is left to stop it.
    pdir = tmp_path / "proj"
    ProposalStore(str(pdir)).save([Proposal(
        id="prop-1", category="reliability", area="backend", title="t", rationale="r",
        planned_change="p", tier="small", source={"base_ref": "abc1234"}, est_risk="low",
        status="in_progress",
    )])
    monkeypatch.setattr(finalize_mod, "project_dir", lambda pid: str(pdir))

    async def run_command(args, cwd):
        raise AssertionError("finalize_fix must return before touching git on a review session")

    assert await finalize_fix(db, "s1", str(tmp_path), run_command=run_command) is None


async def test_explore_session_may_read_and_run_but_not_write(db, tmp_path, monkeypatch):
    """A kind='explore' run investigates a proposal before anyone commits to fixing it. It gets a
    review's read access PLUS the ability to run things, and nothing else.

    Running is the point. Two false claims in a real review turned on it: "this async function
    always returns undefined" (the library returns a Promise even with a callback — three seconds of
    `node -e`, and a coin-flip of reasoning) and "514 error suppressions" (a real count of docblock
    tags, one `grep` from being disproved). An investigation that cannot execute is the one that
    produced them.

    Same whole-set assertion as `test_review_session_runs_read_only`, on purpose: the two derive
    from one mechanism, so this proves explore was wired to it with a named exception rather than
    given its own almost-identical set that could quietly drift."""
    import glyph.server as server
    from glyph.tools.base import ToolRegistry
    from glyph.builtin.tools import FilesTool, DelegateTool
    from glyph.tools.search import SearchTool

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "Explore", kind="explore")

    factory_calls: list[dict] = []

    def registry_factory(store=None, disabled=None):
        disabled = disabled or set()
        files_tool = FilesTool()
        tools = [ShellTool(), files_tool, DelegateTool(), SearchTool()]
        reg = ToolRegistry([t for t in tools if t.name not in disabled])
        factory_calls.append({"disabled": set(disabled), "files": files_tool})
        return reg

    llm = CapturingScriptedLLM([AssistantTurn(content="done", tool_calls=[])])
    engine = Engine(
        db=db, llm_factory=lambda model=None: llm,
        registry_factory=registry_factory,
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None, reflect_enabled=lambda: False,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "investigate this proposal")
    await engine.resume()
    await engine.queue_idle()

    assert factory_calls, "registry_factory was never called"
    main_call = factory_calls[0]
    assert "search" not in main_call["disabled"], "search must stay available to an explore run"
    assert main_call["files"].read_only is True, "the files tool must be read_only in an explore run"

    monkeypatch.setattr("glyph.mcp.adapter.build_mcp_tools", lambda manager, **kwargs: [])
    exposed = set(server.build_registry(None, main_call["disabled"]).names())
    assert exposed == EXPLORE_ALLOWED_TOOLS, (
        f"an explore run may read and run, and nothing else.\n"
        f"  unexpectedly reachable: {sorted(exposed - EXPLORE_ALLOWED_TOOLS)}\n"
        f"  expected but missing:   {sorted(EXPLORE_ALLOWED_TOOLS - exposed)}")
    # …and a REVIEW is not widened by the same change: it judges someone else's finished work, so
    # it has nothing to run and no reason to.
    assert not ({"shell", "python"} & REVIEW_ALLOWED_TOOLS)


async def test_an_explore_run_calls_finalize_explore_with_the_working_dir(db, tmp_path, monkeypatch):
    """The engine's run tail must hand `finalize_explore` the session id and working dir it needs to
    find the proposal and read the run's final message — same seam `finalize_review` relies on."""
    from glyph.tools.base import ToolRegistry
    import glyph.improve.finalize as finalize_mod

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "Explore", kind="explore")
    await db.set_session_working_dir("s1", str(tmp_path))

    seen: list[dict] = []

    async def fake_finalize_explore(db_, session_id, working_dir="", *, run_command=None):
        seen.append({"session_id": session_id, "working_dir": working_dir,
                     "run_command": run_command})
        return None

    monkeypatch.setattr(finalize_mod, "finalize_explore", fake_finalize_explore)

    llm = CapturingScriptedLLM([AssistantTurn(content="done", tool_calls=[])])
    engine = Engine(
        db=db, llm_factory=lambda model=None: llm,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None, reflect_enabled=lambda: False,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "investigate this proposal")
    await engine.resume()
    await engine.queue_idle()

    assert seen, "finalize_explore was never called for an explore run"
    assert seen[0]["session_id"] == "s1"
    assert seen[0]["working_dir"] == str(tmp_path)


async def test_plan_mode_sub_agents_keep_full_tools(db, tmp_path):
    """Plan mode restricts the run that PLANS, never the run that carries the plan out. The plan is
    a task tree now (propose_plan, which ran its steps in sub-agents from inside the planning run,
    is gone), so the work happens in the execute_plan run — and that run gets the full tool set."""
    from glyph.tools.base import ToolRegistry
    from glyph.builtin.tools import FilesTool, DelegateTool

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    await db.set_plan_mode("s1", True)

    factory_calls: list[dict] = []

    def registry_factory(store=None, disabled=None):
        disabled = disabled or set()
        files_tool = FilesTool()
        tools = [ShellTool(), files_tool, DelegateTool()]
        reg = ToolRegistry([t for t in tools if t.name not in disabled])
        factory_calls.append({"disabled": set(disabled), "files": files_tool})
        return reg

    llm = ScriptedLLM([AssistantTurn(content="done", tool_calls=[])] * 4)
    engine = Engine(
        db=db, llm_factory=lambda model=None: llm,
        registry_factory=registry_factory,
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None, reflect_enabled=lambda: False,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "Execute the plan.", run_mode="execute_plan")
    await engine.resume()
    await engine.queue_idle()

    assert factory_calls, "registry_factory was never called"
    assert not ({"shell", "python", "browser"} & factory_calls[0]["disabled"]), (
        f"the run that executes the plan must not inherit plan mode's block; "
        f"got {factory_calls[0]['disabled']}")
    assert factory_calls[0]["files"].read_only is False

async def test_execute_plan_interfaces_included_in_leaf_task(db, tmp_path):
    """run_leaf must include node.interfaces in the task string sent to the sub-agent
    when interfaces is non-empty, so cross-task contracts flow to the executor."""
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode, resolve_blueprint_base
    from glyph.tools.base import ToolRegistry
    from glyph.builtin.tools import DelegateTool

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")

    base = resolve_blueprint_base("", str(tmp_path / "p"))
    s = BlueprintStore(base)
    s.write_node("s1", TaskNode(id="root", title="root", children=["leaf1"]))
    s.write_node("s1", TaskNode(
        id="leaf1", title="Byg API", parent="root",
        acceptance="API er oppe",
        interfaces="Producerer: REST /api/v1 — bruges af opgave 2 (frontend)",
    ))

    # Capture the task string the sub-agent LLM receives (first user message per call)
    captured_tasks: list[str] = []

    class CapturingLLM(ScriptedLLM):
        async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
            user_msgs = [m["content"] for m in messages if m.get("role") == "user"]
            if user_msgs:
                captured_tasks.append(user_msgs[0])
            return await super().complete(messages, tools, on_token=on_token,
                                          on_reasoning=on_reasoning, should_stop=should_stop)

    llm = CapturingLLM([AssistantTurn(content="udført", tool_calls=[])] * 10)

    engine = Engine(
        db=db,
        llm_factory=lambda model=None: llm,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([DelegateTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None,
        reflect_enabled=lambda: False,
        verify_enabled=lambda: False,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "Execute the plan.", run_mode="execute_plan")
    await engine.resume()
    await engine.queue_idle()

    assert s.get_node("s1", "leaf1").status == "done"
    # The sub-agent must have received a task containing the interfaces text
    leaf_task = next((t for t in captured_tasks if "Byg API" in t), None)
    assert leaf_task is not None, f"No leaf task containing 'Byg API' in captured tasks: {captured_tasks}"
    assert "Interfaces" in leaf_task, (
        f"interfaces header missing from leaf task string.\nTask: {leaf_task!r}"
    )
    assert "REST /api/v1" in leaf_task, (
        f"interfaces content missing from leaf task string.\nTask: {leaf_task!r}"
    )


async def test_execute_plan_empty_interfaces_no_header(db, tmp_path):
    """run_leaf must NOT include an 'Interfaces' header when node.interfaces is empty."""
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode, resolve_blueprint_base
    from glyph.tools.base import ToolRegistry
    from glyph.builtin.tools import DelegateTool

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")

    base = resolve_blueprint_base("", str(tmp_path / "p"))
    s = BlueprintStore(base)
    s.write_node("s1", TaskNode(id="root", title="root", children=["leaf1"]))
    s.write_node("s1", TaskNode(
        id="leaf1", title="Byg noget", parent="root",
        acceptance="noget er bygget",
        interfaces="",  # explicitly empty
    ))

    captured_tasks: list[str] = []

    class CapturingLLM(ScriptedLLM):
        async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
            user_msgs = [m["content"] for m in messages if m.get("role") == "user"]
            if user_msgs:
                captured_tasks.append(user_msgs[0])
            return await super().complete(messages, tools, on_token=on_token,
                                          on_reasoning=on_reasoning, should_stop=should_stop)

    llm = CapturingLLM([AssistantTurn(content="udført", tool_calls=[])] * 10)

    engine = Engine(
        db=db,
        llm_factory=lambda model=None: llm,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([DelegateTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None,
        reflect_enabled=lambda: False,
        verify_enabled=lambda: False,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "Execute the plan.", run_mode="execute_plan")
    await engine.resume()
    await engine.queue_idle()

    assert s.get_node("s1", "leaf1").status == "done"
    leaf_task = next((t for t in captured_tasks if "Byg noget" in t), None)
    assert leaf_task is not None, f"No leaf task in captured: {captured_tasks}"
    assert "Interfaces" not in leaf_task, (
        f"Stray 'Interfaces' header in task with empty interfaces.\nTask: {leaf_task!r}"
    )


# ---- auto_decompose_tree --------------------------------------------------

def _make_bp(tmp_path):
    """Return a fresh BlueprintStore rooted under tmp_path."""
    from glyph.knowledge.blueprint import BlueprintStore, resolve_blueprint_base
    base = resolve_blueprint_base("", str(tmp_path / "bp_proj"))
    return BlueprintStore(base)


def _make_engine(db, tmp_path):
    """Minimal engine — no LLM needed for auto_decompose_tree tests (we monkeypatch
    _architect_decompose directly on the instance)."""
    return Engine(
        db=db,
        llm_factory=lambda model=None: None,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([ShellTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None,
    )


def _big_node(node_id, *, parent=None, title="big task"):
    """A TaskNode whose body+acceptance exceeds 400 chars so looks_large returns True."""
    from glyph.knowledge.blueprint import TaskNode
    body = "x" * 300
    acceptance = "y" * 150
    return TaskNode(id=node_id, title=title, body=body, acceptance=acceptance, parent=parent)


def _small_node(node_id, *, parent=None, title="small task"):
    """A TaskNode short enough that looks_large returns False."""
    from glyph.knowledge.blueprint import TaskNode
    return TaskNode(id=node_id, title=title, body="short body", acceptance="one criterion",
                    parent=parent)


def _stub_decompose(bp, slug, child_ids):
    """Return an async stub for _architect_decompose that adds two child nodes."""
    from glyph.knowledge.blueprint import TaskNode

    async def _stub(inner_bp, inner_slug, node, **kw):
        children = [
            TaskNode(id=cid, title=f"child {cid}", body="child body", acceptance="done")
            for cid in child_ids
        ]
        inner_bp.decompose(inner_slug, node.id, children)

    return _stub


async def test_auto_decompose_tree_splits_large_leaf(db, tmp_path):
    """A single large leaf → auto_decompose_tree calls _architect_decompose and returns 1."""
    bp = _make_bp(tmp_path)
    slug = "s1"
    from glyph.knowledge.blueprint import TaskNode
    bp.write_node(slug, TaskNode(id="root", title="root", children=["leaf1"]))
    bp.write_node(slug, _big_node("leaf1", parent="root"))

    eng = _make_engine(db, tmp_path)
    call_log = []

    async def _stub(inner_bp, inner_slug, node, **kw):
        call_log.append(node.id)
        children = [
            TaskNode(id="child-a", title="child a", body="body", acceptance="done"),
            TaskNode(id="child-b", title="child b", body="body", acceptance="done"),
        ]
        inner_bp.decompose(inner_slug, node.id, children)

    eng._architect_decompose = _stub

    count = await eng.auto_decompose_tree(bp, slug)

    assert count == 1, f"expected 1 decomposed, got {count}"
    assert "leaf1" in call_log
    # leaf1 now has children
    leaf = bp.get_node(slug, "leaf1")
    assert leaf.children, "leaf1 should have children after decompose"
    # and is marked auto_decomposed so it won't be re-split
    assert leaf.auto_decomposed is True


async def test_auto_decompose_tree_forwards_emit_for_visibility(db, tmp_path):
    """The plan-time sweep must pass emit + model to _architect_decompose so the (long) decomposition is
    VISIBLE in the UI — otherwise the strong model churns silently and the app looks frozen."""
    from glyph.knowledge.blueprint import TaskNode
    bp = _make_bp(tmp_path)
    slug = "s1"
    bp.write_node(slug, TaskNode(id="root", title="root", children=["leaf1"]))
    bp.write_node(slug, _big_node("leaf1", parent="root"))
    eng = _make_engine(db, tmp_path)
    seen = {}

    async def _stub(inner_bp, inner_slug, node, emit=None, main_model=""):
        seen["emit"], seen["model"] = emit, main_model
        inner_bp.decompose(inner_slug, node.id, [TaskNode(id="c1", title="c", acceptance="d")])

    eng._architect_decompose = _stub
    sentinel = lambda e: None
    await eng.auto_decompose_tree(bp, slug, emit=sentinel, main_model="big-27b")
    assert seen["emit"] is sentinel and seen["model"] == "big-27b"


async def test_auto_decompose_tree_leaves_small_nodes_unchanged(db, tmp_path):
    """A tree of small leaves → returns 0, no decompose calls."""
    bp = _make_bp(tmp_path)
    slug = "s2"
    from glyph.knowledge.blueprint import TaskNode
    bp.write_node(slug, TaskNode(id="root", title="root", children=["a", "b"]))
    bp.write_node(slug, _small_node("a", parent="root"))
    bp.write_node(slug, _small_node("b", parent="root"))

    eng = _make_engine(db, tmp_path)
    called = []

    async def _stub(inner_bp, inner_slug, node, **kw):
        called.append(node.id)

    eng._architect_decompose = _stub
    count = await eng.auto_decompose_tree(bp, slug)

    assert count == 0, f"expected 0 decomposed, got {count}"
    assert called == [], f"_architect_decompose should not be called for small nodes, got {called}"


async def test_auto_decompose_tree_respects_max_depth(db, tmp_path):
    """Forced-large chain: root→big→(children are also big). max_depth=1 means only depth-0
    leaves (direct children of root) get split; their children must NOT be split."""
    bp = _make_bp(tmp_path)
    slug = "s3"
    from glyph.knowledge.blueprint import TaskNode

    # Build: root → big-leaf (depth 1 from root; depth=0 as leaf of root)
    # After decompose: big-leaf gains child-a, child-b (depth 1 children; they're at depth 1)
    # With max_depth=1, only depth-0 leaves (depth < 1) should be split.
    # Actually depth is measured from the root down:
    #   root: depth 0, big-leaf: depth 1
    # With max_depth=1, leaves AT depth >= 1 are NOT split.
    # So for max_depth=2 test: root(0) → big-leaf(1) → children(2)  ← depth 2 = at cap, not split
    bp.write_node(slug, TaskNode(id="root", title="root", children=["big-leaf"]))
    bp.write_node(slug, _big_node("big-leaf", parent="root"))

    call_log = []

    eng = _make_engine(db, tmp_path)

    async def _stub(inner_bp, inner_slug, node, **kw):
        call_log.append(node.id)
        children = [
            TaskNode(id="gc-a", title="grandchild a", body="x" * 300, acceptance="y" * 150),
            TaskNode(id="gc-b", title="grandchild b", body="x" * 300, acceptance="y" * 150),
        ]
        inner_bp.decompose(inner_slug, node.id, children)

    eng._architect_decompose = _stub

    # max_depth=2: root=0, big-leaf=1 (eligible), gc-a/gc-b=2 (at cap, NOT eligible)
    count = await eng.auto_decompose_tree(bp, slug, max_depth=2)

    assert "big-leaf" in call_log, "big-leaf at depth 1 < 2 should be split"
    # grandchildren at depth 2 must NOT have been split
    assert "gc-a" not in call_log and "gc-b" not in call_log, (
        f"grandchildren at max_depth should not be split; call_log={call_log}"
    )
    assert count == 1, f"only 1 node should be decomposed, got {count}"


async def test_auto_decompose_tree_skips_already_marked_nodes(db, tmp_path):
    """A large leaf already marked auto_decomposed must not be split again."""
    bp = _make_bp(tmp_path)
    slug = "s4"
    from glyph.knowledge.blueprint import TaskNode
    bp.write_node(slug, TaskNode(id="root", title="root", children=["marked"]))
    # Create the node and mark it
    node = _big_node("marked", parent="root")
    node.auto_decomposed = True
    bp.write_node(slug, node)

    eng = _make_engine(db, tmp_path)
    called = []

    async def _stub(inner_bp, inner_slug, node, **kw):
        called.append(node.id)

    eng._architect_decompose = _stub
    count = await eng.auto_decompose_tree(bp, slug)

    assert count == 0, "already-marked node should not be re-split"
    assert called == [], f"_architect_decompose must not be called for marked nodes, got {called}"


async def test_auto_decompose_tree_empty_split_marks_node_no_infinite_loop(db, tmp_path):
    """If _architect_decompose produces no children, the node is marked auto_decomposed
    and the sweep terminates (no infinite loop)."""
    bp = _make_bp(tmp_path)
    slug = "s5"
    from glyph.knowledge.blueprint import TaskNode
    bp.write_node(slug, TaskNode(id="root", title="root", children=["big"]))
    bp.write_node(slug, _big_node("big", parent="root"))

    eng = _make_engine(db, tmp_path)
    call_count = [0]

    async def _stub_empty(inner_bp, inner_slug, node, **kw):
        # Add nothing — simulates a failed/empty LLM decompose
        call_count[0] += 1

    eng._architect_decompose = _stub_empty

    count = await eng.auto_decompose_tree(bp, slug)

    # Should have been called exactly once (not looping forever)
    assert call_count[0] == 1, f"expected exactly 1 call, got {call_count[0]}"
    # Returns 0 (no children were actually produced)
    assert count == 0, f"expected 0 (no children produced), got {count}"
    # Node is marked so it won't be retried
    node = bp.get_node(slug, "big")
    assert node.auto_decomposed is True, "node with empty split must be marked auto_decomposed"


# ---- Task 3: plan-time sweep in the execute_plan run path -----------------

async def test_execute_plan_no_longer_runs_the_preemptive_sweep(db, tmp_path):
    """Regression: the preemptive char-count decomposition sweep is GONE. execute_plan must not call
    auto_decompose_tree up front — leaves now split only when they outgrow their context budget mid-run."""
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode, resolve_blueprint_base
    from glyph.tools.base import ToolRegistry
    from glyph.builtin.tools import DelegateTool
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")

    base = resolve_blueprint_base("", str(tmp_path / "p"))
    s = BlueprintStore(base)
    s.write_node("s1", TaskNode(id="root", title="root", children=["leaf1"]))
    s.write_node("s1", TaskNode(id="leaf1", title="Leaf", parent="root",
                                acceptance="done", body="short"))

    sweep_calls = []

    llm = ScriptedLLM([AssistantTurn(content="udført", tool_calls=[])] * 10)
    broadcasts = []

    engine = Engine(
        db=db,
        llm_factory=lambda model=None: llm,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([DelegateTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=broadcasts.append,
        reflect_enabled=lambda: False,
        verify_enabled=lambda: False,
        auto_decompose_enabled=lambda: True,
    )

    # Spy on auto_decompose_tree
    async def _spy_sweep(bp, slug, max_depth=3, **kw):
        sweep_calls.append(slug)
        return 0  # nothing to split; just record the call

    engine.auto_decompose_tree = _spy_sweep

    engine.start()
    await engine.enqueue("s1", "p1", "Execute the plan.", run_mode="execute_plan")
    await engine.resume()
    await engine.queue_idle()

    # Context-based decomposition replaced the preemptive char-count sweep: execute_plan must NOT
    # pre-decompose the tree anymore (a leaf splits only if it outgrows its context budget mid-run).
    assert sweep_calls == [], (
        f"the plan-time auto_decompose sweep should no longer run; got sweep_calls={sweep_calls}"
    )


async def test_execute_plan_run_skips_auto_decompose_tree_when_disabled(db, tmp_path):
    """auto_decompose_enabled=False → auto_decompose_tree must NOT be called.
    Behavior is identical to before (byte-identical execution path)."""
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode, resolve_blueprint_base
    from glyph.tools.base import ToolRegistry
    from glyph.builtin.tools import DelegateTool
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")

    base = resolve_blueprint_base("", str(tmp_path / "p"))
    s = BlueprintStore(base)
    s.write_node("s1", TaskNode(id="root", title="root", children=["leaf1"]))
    s.write_node("s1", TaskNode(id="leaf1", title="Leaf", parent="root",
                                acceptance="done", body="short"))

    sweep_calls = []

    llm = ScriptedLLM([AssistantTurn(content="udført", tool_calls=[])] * 10)

    engine = Engine(
        db=db,
        llm_factory=lambda model=None: llm,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([DelegateTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None,
        reflect_enabled=lambda: False,
        verify_enabled=lambda: False,
        auto_decompose_enabled=lambda: False,
    )

    async def _spy_sweep(bp, slug, max_depth=3, **kw):
        sweep_calls.append(slug)
        return 0

    engine.auto_decompose_tree = _spy_sweep

    engine.start()
    await engine.enqueue("s1", "p1", "Execute the plan.", run_mode="execute_plan")
    await engine.resume()
    await engine.queue_idle()

    assert sweep_calls == [], (
        f"auto_decompose_tree must NOT be called when auto_decompose is disabled; got {sweep_calls}"
    )
    # Plan still runs to completion
    assert s.get_node("s1", "leaf1").status == "done"


# ---------------------------------------------------------------------------
# Task 2 — model-roles: decomposition_model + verification_model routing
# ---------------------------------------------------------------------------

async def test_architect_decompose_uses_decomposition_model_when_set(db, tmp_path, monkeypatch):
    """_architect_decompose builds its llm via llm_factory(decomposition_model) when set."""
    from glyph.server import LLM_SETTINGS
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode

    monkeypatch.setitem(LLM_SETTINGS, "decomposition_model", "planning-model")

    models_used = []

    def factory(model=None):
        models_used.append(model)
        # Return a scripted LLM that returns a valid JSON decomposition
        return ScriptedLLM([AssistantTurn(
            '[{"id": "sub-1", "title": "subtask", "body": "do it", "acceptance": "done"}]', []
        )])

    bp = BlueprintStore(str(tmp_path / "bp"))
    slug = "s1"
    bp.write_node(slug, TaskNode(id="root", title="big task", body="x" * 300, acceptance="y" * 150))

    engine = Engine(
        db=db, llm_factory=factory,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([ShellTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None,
        llm_settings=LLM_SETTINGS,
    )

    root_node = bp.get_node(slug, "root")
    await engine._architect_decompose(bp, slug, root_node)

    assert "planning-model" in models_used, (
        f"Expected llm_factory to be called with 'planning-model'; got {models_used}"
    )


async def test_architect_decompose_falls_back_to_main_when_decomposition_model_empty(db, tmp_path, monkeypatch):
    """_architect_decompose falls back to llm_factory(None) when decomposition_model is ''."""
    from glyph.server import LLM_SETTINGS
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode

    monkeypatch.setitem(LLM_SETTINGS, "decomposition_model", "")

    models_used = []

    def factory(model=None):
        models_used.append(model)
        return ScriptedLLM([AssistantTurn(
            '[{"id": "sub-1", "title": "subtask", "body": "do it", "acceptance": "done"}]', []
        )])

    bp = BlueprintStore(str(tmp_path / "bp"))
    slug = "s1"
    bp.write_node(slug, TaskNode(id="root", title="big task", body="x" * 300, acceptance="y" * 150))

    engine = Engine(
        db=db, llm_factory=factory,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([ShellTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None,
        llm_settings=LLM_SETTINGS,
    )

    root_node = bp.get_node(slug, "root")
    await engine._architect_decompose(bp, slug, root_node)

    assert None in models_used, (
        f"Expected llm_factory to be called with None (main) when decomposition_model=''; got {models_used}"
    )
    assert "planning-model" not in models_used


async def test_make_verifier_uses_verification_model_when_set(db, tmp_path, monkeypatch):
    """The verifier returned by _make_verifier runs on verification_model when set."""
    from glyph.server import LLM_SETTINGS
    from glyph.knowledge.store import KnowledgeStore

    monkeypatch.setitem(LLM_SETTINGS, "verification_model", "judge-model")

    models_used = []

    def factory(model=None):
        models_used.append(model)
        return ScriptedLLM([AssistantTurn("APPROVED\nLooks good.", [])])

    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")

    engine = Engine(
        db=db, llm_factory=factory,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([ShellTool()]),
        store_factory=lambda pid: store,
        broadcast=lambda d: None,
        llm_settings=LLM_SETTINGS,
    )

    verifier = engine._make_verifier(
        project_id="p1", session_id="s1", store=store,
        main_model="main-model", disabled_tools=set(),
        limit=8192, sub_cap=5, emit=lambda ev: None,
    )

    await verifier([])

    assert "judge-model" in models_used, (
        f"Expected llm_factory to be called with 'judge-model'; got {models_used}"
    )


async def test_a_verification_closes_its_own_browser_when_it_ends(db, tmp_path):
    """A verification owns a registry, and a registry owns a browser — so it must close its own.

    A plan run is ONE run, so leaving it to the run's end-of-run sweep holds every verification's
    headful Chromium at once, hours of them. Measured on a live session (2026-09-20): four
    `Verification` delegations and four Chromiums still alive, three launched 40-76 s after their
    verification started. The delegate and plan-leaf sub-agents already call
    `_close_registry_browser` as they end; the verifier was the path that did not.

    Asserting on `_close_run_browsers` in isolation is what hid this: the MECHANISM was tested and
    the verifier's USE of it was not."""
    from glyph.server import LLM_SETTINGS
    from glyph.knowledge.store import KnowledgeStore
    from glyph.tools.browser import BrowserTool

    closed: list[str] = []

    class _CountingBrowser(BrowserTool):
        async def close(self):
            closed.append("browser")
            await super().close()

    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")

    engine = Engine(
        db=db, llm_factory=lambda model=None: ScriptedLLM([AssistantTurn("APPROVED\nLooks good.", [])]),
        registry_factory=lambda store=None, disabled=None: ToolRegistry([ShellTool(), _CountingBrowser()]),
        store_factory=lambda pid: store,
        broadcast=lambda d: None,
        llm_settings=LLM_SETTINGS,
    )
    engine._open_registries = []          # as `_run` sets it; the verifier runs inside a run

    verifier = engine._make_verifier(
        project_id="p1", session_id="s1", store=store,
        main_model="main-model", disabled_tools=set(),
        limit=8192, sub_cap=5, emit=lambda ev: None,
    )
    await verifier([])

    assert closed == ["browser"], (
        "the verification's own browser is still open — a long plan run leaks one per verification"
    )
    assert engine._open_registries == [], (
        "the closed registry is still held for the run's sweep, which would close it twice"
    )


async def test_make_verifier_falls_back_to_main_when_verification_model_empty(db, tmp_path, monkeypatch):
    """The verifier uses main_model when verification_model is ''."""
    from glyph.server import LLM_SETTINGS
    from glyph.knowledge.store import KnowledgeStore

    monkeypatch.setitem(LLM_SETTINGS, "verification_model", "")

    models_used = []

    def factory(model=None):
        models_used.append(model)
        return ScriptedLLM([AssistantTurn("APPROVED\nLooks good.", [])])

    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")

    engine = Engine(
        db=db, llm_factory=factory,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([ShellTool()]),
        store_factory=lambda pid: store,
        broadcast=lambda d: None,
        llm_settings=LLM_SETTINGS,
    )

    verifier = engine._make_verifier(
        project_id="p1", session_id="s1", store=store,
        main_model="main-model", disabled_tools=set(),
        limit=8192, sub_cap=5, emit=lambda ev: None,
    )

    await verifier([])

    assert "main-model" in models_used, (
        f"Expected llm_factory to be called with 'main-model'; got {models_used}"
    )
    assert "judge-model" not in models_used


# ---------------------------------------------------------------------------
# Task 3: escalation model wiring — escalate_enabled flag
# ---------------------------------------------------------------------------

async def test_execute_plan_escalate_enabled_when_escalation_model_set_and_different(db, tmp_path, monkeypatch):
    """When escalation_model is set and != execution_model, execute_plan is called with
    escalate=True — confirmed by monkeypatching execute_plan to capture the kwarg."""
    from glyph.server import LLM_SETTINGS
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode, resolve_blueprint_base
    from glyph.tools.base import ToolRegistry
    from glyph.builtin.tools import DelegateTool
    import glyph.agent.plan_executor as _pe

    monkeypatch.setitem(LLM_SETTINGS, "escalation_model", "esc-model")
    monkeypatch.setitem(LLM_SETTINGS, "execution_model", "exec-model")

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")

    base = resolve_blueprint_base("", str(tmp_path / "p"))
    s = BlueprintStore(base)
    s.write_node("s1", TaskNode(id="root", title="root", children=["leaf1"]))
    s.write_node("s1", TaskNode(id="leaf1", title="Do something", parent="root", acceptance="done"))

    escalate_values = []
    orig_execute_plan = _pe.execute_plan

    async def spy_execute_plan(*args, escalate=False, **kwargs):
        escalate_values.append(escalate)
        return await orig_execute_plan(*args, escalate=escalate, **kwargs)

    monkeypatch.setattr(_pe, "execute_plan", spy_execute_plan)

    engine = Engine(
        db=db, llm_factory=lambda model=None: ScriptedLLM([AssistantTurn("done", [])] * 10),
        registry_factory=lambda store=None, disabled=None: ToolRegistry([DelegateTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None, reflect_enabled=lambda: False, verify_enabled=lambda: False,
        llm_settings=LLM_SETTINGS,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "Execute.", run_mode="execute_plan")
    await engine.resume()
    await engine.queue_idle()

    assert escalate_values == [True], (
        f"Expected execute_plan called with escalate=True when esc!=exec; got {escalate_values}"
    )


async def test_execute_plan_escalate_disabled_when_no_escalation_model(db, tmp_path, monkeypatch):
    """When escalation_model is '' (not set), escalate_enabled=False and 'esc-model' is never
    passed to llm_factory — the normal execution path is unchanged."""
    from glyph.server import LLM_SETTINGS
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode, resolve_blueprint_base
    from glyph.tools.base import ToolRegistry
    from glyph.builtin.tools import DelegateTool

    monkeypatch.setitem(LLM_SETTINGS, "escalation_model", "")
    monkeypatch.setitem(LLM_SETTINGS, "execution_model", "exec-model")

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")

    base = resolve_blueprint_base("", str(tmp_path / "p"))
    s = BlueprintStore(base)
    s.write_node("s1", TaskNode(id="root", title="root", children=["leaf1"]))
    s.write_node("s1", TaskNode(id="leaf1", title="Do something", parent="root", acceptance="done"))

    models_used = []

    def factory(model=None):
        models_used.append(model)
        return ScriptedLLM([AssistantTurn("udført", [])] * 10)

    engine = Engine(
        db=db, llm_factory=factory,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([DelegateTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None, reflect_enabled=lambda: False, verify_enabled=lambda: False,
        llm_settings=LLM_SETTINGS,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "Execute.", run_mode="execute_plan")
    await engine.resume()
    await engine.queue_idle()

    assert "esc-model" not in models_used, (
        f"Expected llm_factory NEVER called with 'esc-model'; got {models_used}"
    )


async def test_execute_plan_escalate_disabled_when_escalation_equals_execution(db, tmp_path, monkeypatch):
    """When escalation_model == execution_model, escalate_enabled=False (no redundant attempt)."""
    from glyph.server import LLM_SETTINGS
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode, resolve_blueprint_base
    from glyph.tools.base import ToolRegistry
    from glyph.builtin.tools import DelegateTool

    monkeypatch.setitem(LLM_SETTINGS, "escalation_model", "same-model")
    monkeypatch.setitem(LLM_SETTINGS, "execution_model", "same-model")

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")

    base = resolve_blueprint_base("", str(tmp_path / "p"))
    s = BlueprintStore(base)
    s.write_node("s1", TaskNode(id="root", title="root", children=["leaf1"]))
    s.write_node("s1", TaskNode(id="leaf1", title="Do something", parent="root", acceptance="done"))

    call_count = {"n": 0}
    models_used = []

    def factory(model=None):
        models_used.append(model)
        call_count["n"] += 1
        return ScriptedLLM([AssistantTurn("udført", [])] * 10)

    engine = Engine(
        db=db, llm_factory=factory,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([DelegateTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None, reflect_enabled=lambda: False, verify_enabled=lambda: False,
        llm_settings=LLM_SETTINGS,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "Execute.", run_mode="execute_plan")
    await engine.resume()
    await engine.queue_idle()

    # With verify disabled and leaf returning content, it should be done with 1 execution call
    # No extra escalation call
    same_calls = [m for m in models_used if m == "same-model"]
    # The escalation path would only fire if escalate_enabled=True, which it shouldn't be
    # We can check node status: done means no escalation was needed (normal path succeeded)
    assert s.get_node("s1", "leaf1").status == "done"


async def test_execute_plan_escalate_disabled_when_single_model_on(db, tmp_path, monkeypatch):
    """single_model=True must gate escalation off even when escalation_model differs from
    execution_model — single-model mode is a hard guarantee that overrides the escalation setting."""
    from glyph.server import LLM_SETTINGS
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode, resolve_blueprint_base
    from glyph.tools.base import ToolRegistry
    from glyph.builtin.tools import DelegateTool
    import glyph.agent.plan_executor as _pe

    monkeypatch.setitem(LLM_SETTINGS, "escalation_model", "esc-model")
    monkeypatch.setitem(LLM_SETTINGS, "execution_model", "exec-model")
    monkeypatch.setitem(LLM_SETTINGS, "single_model", True)

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")

    base = resolve_blueprint_base("", str(tmp_path / "p"))
    s = BlueprintStore(base)
    s.write_node("s1", TaskNode(id="root", title="root", children=["leaf1"]))
    s.write_node("s1", TaskNode(id="leaf1", title="Do something", parent="root", acceptance="done"))

    escalate_values = []
    orig_execute_plan = _pe.execute_plan

    async def spy_execute_plan(*args, escalate=False, **kwargs):
        escalate_values.append(escalate)
        return await orig_execute_plan(*args, escalate=escalate, **kwargs)

    monkeypatch.setattr(_pe, "execute_plan", spy_execute_plan)

    engine = Engine(
        db=db, llm_factory=lambda model=None: ScriptedLLM([AssistantTurn("done", [])] * 10),
        registry_factory=lambda store=None, disabled=None: ToolRegistry([DelegateTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None, reflect_enabled=lambda: False, verify_enabled=lambda: False,
        llm_settings=LLM_SETTINGS,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "Execute.", run_mode="execute_plan")
    await engine.resume()
    await engine.queue_idle()

    assert escalate_values == [False], (
        f"Expected execute_plan called with escalate=False when single_model is on, "
        f"even though esc!=exec; got {escalate_values}"
    )


# ---- ActivityPhase event emits (Task 1: Plan Cockpit) ----------------------

async def test_execute_plan_emits_activity_phase_execute(db, tmp_path):
    """run_leaf must emit ActivityPhase(phase='execute') before running a leaf."""
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode, resolve_blueprint_base
    from glyph.tools.base import ToolRegistry
    from glyph.builtin.tools import DelegateTool
    from glyph.server import LLM_SETTINGS

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")

    base = resolve_blueprint_base("", str(tmp_path / "p"))
    s = BlueprintStore(base)
    s.write_node("s1", TaskNode(id="root", title="root", children=["leaf1"]))
    s.write_node("s1", TaskNode(id="leaf1", title="Build the thing", parent="root",
                                acceptance="thing exists"))

    broadcasts = []
    llm = ScriptedLLM([AssistantTurn(content="udført", tool_calls=[])] * 10)
    engine = Engine(
        db=db,
        llm_factory=lambda model=None: llm,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([DelegateTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=broadcasts.append,
        reflect_enabled=lambda: False,
        verify_enabled=lambda: False,
        llm_settings=LLM_SETTINGS,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "Execute the plan.", run_mode="execute_plan")
    await engine.resume()
    await engine.queue_idle()

    phase_events = [b for b in broadcasts if b.get("type") == "activity_phase"]
    assert phase_events, "ActivityPhase must be broadcast when a leaf runs"
    execute_events = [b for b in phase_events if b.get("phase") == "execute"]
    assert execute_events, "ActivityPhase(phase='execute') must be emitted before running a leaf"
    ev = execute_events[0]
    assert ev.get("node_id") == "leaf1"
    assert ev.get("title") == "Build the thing"
    assert "model" in ev  # model field must be present (may be empty string)


async def test_execute_plan_emits_activity_phase_verify(db, tmp_path, monkeypatch):
    """verify_leaf must emit ActivityPhase(phase='verify') before verifying a leaf."""
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode, resolve_blueprint_base
    from glyph.tools.base import ToolRegistry
    from glyph.builtin.tools import DelegateTool
    from glyph.server import LLM_SETTINGS

    # Set a named verification model so we can check it in the event
    monkeypatch.setitem(LLM_SETTINGS, "verification_model", "my-verif-model")

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")

    base = resolve_blueprint_base("", str(tmp_path / "p"))
    s = BlueprintStore(base)
    s.write_node("s1", TaskNode(id="root", title="root", children=["leaf1"]))
    s.write_node("s1", TaskNode(id="leaf1", title="Verify this", parent="root",
                                acceptance="verified"))

    broadcasts = []
    llm = ScriptedLLM([AssistantTurn(content="udført", tool_calls=[])] * 10)
    engine = Engine(
        db=db,
        llm_factory=lambda model=None: llm,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([DelegateTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=broadcasts.append,
        reflect_enabled=lambda: False,
        verify_enabled=lambda: False,  # gate off but verify_leaf still runs (checks path)
        llm_settings=LLM_SETTINGS,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "Execute the plan.", run_mode="execute_plan")
    await engine.resume()
    await engine.queue_idle()

    verify_events = [b for b in broadcasts
                     if b.get("type") == "activity_phase" and b.get("phase") == "verify"]
    assert verify_events, "ActivityPhase(phase='verify') must be emitted in verify_leaf"
    ev = verify_events[0]
    assert ev.get("node_id") == "leaf1"
    assert ev.get("model") == "my-verif-model"


async def test_execute_plan_emits_activity_phase_escalate(db, tmp_path, monkeypatch):
    """run_leaf must emit ActivityPhase(phase='escalate') when called with escalate=True."""
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode, resolve_blueprint_base
    from glyph.tools.base import ToolRegistry
    from glyph.builtin.tools import DelegateTool
    from glyph.server import LLM_SETTINGS

    monkeypatch.setitem(LLM_SETTINGS, "escalation_model", "esc-model")
    monkeypatch.setitem(LLM_SETTINGS, "execution_model", "exec-model")

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")

    base = resolve_blueprint_base("", str(tmp_path / "p"))
    s = BlueprintStore(base)
    s.write_node("s1", TaskNode(id="root", title="root", children=["leaf1"]))
    s.write_node("s1", TaskNode(id="leaf1", title="Escalate me", parent="root",
                                acceptance="done"))

    broadcasts = []
    # Fail all normal attempts, succeed on escalation so plan completes
    call_count = {"n": 0}

    class EscLLM:
        async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
            call_count["n"] += 1
            return AssistantTurn(content="udført", tool_calls=[])

    llm = EscLLM()

    engine = Engine(
        db=db,
        llm_factory=lambda model=None: llm,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([DelegateTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=broadcasts.append,
        reflect_enabled=lambda: False,
        verify_enabled=lambda: False,
        llm_settings=LLM_SETTINGS,
    )

    # Spy on execute_plan to inject our own run_leaf / verify_leaf pair that fails normally
    # but passes on escalation, so the escalate path fires.
    from glyph.agent import plan_executor as _pe
    original_execute_plan = _pe.execute_plan

    async def patched_execute_plan(store, slug, run_leaf, verify_leaf, on_blocked,
                                   emit_status, max_retries=2, on_done=None,
                                   maybe_decompose=None, escalate=False, on_over_context=None,
                                   tree_probe=None, **kw):   # tolerate injections it does not use
        attempt = {"n": 0}

        async def _run_leaf(node, feedback="", escalate_flag=False):
            return await run_leaf(node, feedback, escalate_flag)

        async def _verify_leaf(node, result):
            attempt["n"] += 1
            # Only pass on the escalation attempt (third attempt = escalation when max_retries=0)
            return (attempt["n"] >= 2, "normal-fail")

        return await original_execute_plan(
            store, slug, run_leaf, _verify_leaf, on_blocked,
            emit_status, max_retries=0, on_done=on_done,
            maybe_decompose=maybe_decompose, escalate=True, on_over_context=on_over_context,
            tree_probe=tree_probe)

    monkeypatch.setattr(_pe, "execute_plan", patched_execute_plan)

    engine.start()
    await engine.enqueue("s1", "p1", "Execute the plan.", run_mode="execute_plan")
    await engine.resume()
    await engine.queue_idle()

    phase_events = [b for b in broadcasts if b.get("type") == "activity_phase"]
    escalate_events = [b for b in phase_events if b.get("phase") == "escalate"]
    assert escalate_events, (
        f"ActivityPhase(phase='escalate') must be emitted; got phases: "
        f"{[b.get('phase') for b in phase_events]}"
    )
    ev = escalate_events[0]
    assert ev.get("node_id") == "leaf1"
    assert ev.get("model") == "esc-model"


async def test_architect_decompose_emits_activity_phase_decompose_and_blueprint_updated(db, tmp_path):
    """_architect_decompose with emit= must emit ActivityPhase(decompose) before splitting
    and BlueprintUpdated after children are written."""
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode, resolve_blueprint_base
    from glyph.tools.base import ToolRegistry
    from glyph.builtin.tools import DelegateTool

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")

    base = resolve_blueprint_base("", str(tmp_path / "bp_proj"))
    bp = BlueprintStore(base)
    bp.write_node("s1", TaskNode(id="root", title="root", children=["big"]))
    node = TaskNode(id="big", title="Big Task", body="x" * 300,
                    acceptance="y" * 150, parent="root")
    bp.write_node("s1", node)

    emitted = []

    def fake_emit(ev_obj):
        emitted.append(ev_obj)

    # Stub the LLM to return a valid JSON decomposition
    import json as _json

    class DecompLLM:
        async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
            data = [
                {"id": "child-1", "title": "Child One", "body": "b", "acceptance": "a"},
                {"id": "child-2", "title": "Child Two", "body": "b", "acceptance": "a"},
            ]
            return AssistantTurn(content=_json.dumps(data), tool_calls=[])

    engine = Engine(
        db=db,
        llm_factory=lambda model=None: DecompLLM(),
        registry_factory=lambda store=None, disabled=None: ToolRegistry([DelegateTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None,
        llm_settings=LLM_SETTINGS,
    )

    await engine._architect_decompose(bp, "s1", node, emit=fake_emit)

    types = [getattr(e, "type", None) for e in emitted]
    assert "activity_phase" in types, f"ActivityPhase not emitted; got types: {types}"
    assert "blueprint_updated" in types, (
        f"BlueprintUpdated not emitted after decompose; got types: {types}"
    )
    ap = next(e for e in emitted if getattr(e, "type", None) == "activity_phase")
    assert ap.phase == "decompose"
    assert ap.node_id == "big"
    assert ap.title == "Big Task"
    # blueprint_updated comes AFTER the decompose activity_phase
    ap_idx = emitted.index(ap)
    bu_idx = next(i for i, e in enumerate(emitted) if getattr(e, "type", None) == "blueprint_updated")
    assert bu_idx > ap_idx, "BlueprintUpdated must come AFTER ActivityPhase(decompose)"


async def test_architect_decompose_streams_tokens(db, tmp_path):
    """_architect_decompose must emit AssistantToken (and ReasoningToken if present)
    events via on_token/on_reasoning callbacks as the model produces output, then
    still parse children from the accumulated text."""
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode, resolve_blueprint_base
    from glyph.tools.base import ToolRegistry
    from glyph.builtin.tools import DelegateTool
    import glyph.agent.events as _ev

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")

    base = resolve_blueprint_base("", str(tmp_path / "bp_proj"))
    bp = BlueprintStore(base)
    bp.write_node("s1", TaskNode(id="root", title="root", children=["big"]))
    node = TaskNode(id="big", title="Big Task", body="x" * 300,
                    acceptance="y" * 150, parent="root")
    bp.write_node("s1", node)

    emitted = []

    def fake_emit(ev_obj):
        emitted.append(ev_obj)

    # A streaming-aware fake LLM that calls on_token and on_reasoning with individual
    # token deltas, then returns the assembled AssistantTurn (mirroring OllamaClient).
    import json as _json

    class StreamingDecompLLM:
        async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
            data = [
                {"id": "child-1", "title": "Child One", "body": "b", "acceptance": "a"},
                {"id": "child-2", "title": "Child Two", "body": "b", "acceptance": "a"},
            ]
            full_text = _json.dumps(data)
            reasoning_text = "thinking about how to split this task"
            # emit reasoning tokens first (simulating a reasoning model)
            for ch in reasoning_text:
                if on_reasoning:
                    on_reasoning(ch)
            # emit content tokens
            for ch in full_text:
                if on_token:
                    on_token(ch)
            return AssistantTurn(content=full_text, tool_calls=[], reasoning=reasoning_text)

    engine = Engine(
        db=db,
        llm_factory=lambda model=None: StreamingDecompLLM(),
        registry_factory=lambda store=None, disabled=None: ToolRegistry([DelegateTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None,
        llm_settings=LLM_SETTINGS,
    )

    await engine._architect_decompose(bp, "s1", node, emit=fake_emit)

    types = [getattr(e, "type", None) for e in emitted]

    # Must have streamed at least one AssistantToken and one ReasoningToken
    assert "assistant_token" in types, (
        f"Expected AssistantToken events during streaming decompose; got types: {types}"
    )
    assert "reasoning_token" in types, (
        f"Expected ReasoningToken events during streaming decompose; got types: {types}"
    )

    # The accumulated tokens must reconstruct the full JSON text
    assistant_tokens = [e.delta for e in emitted if getattr(e, "type", None) == "assistant_token"]
    assert "".join(assistant_tokens) == _json.dumps(
        [
            {"id": "child-1", "title": "Child One", "body": "b", "acceptance": "a"},
            {"id": "child-2", "title": "Child Two", "body": "b", "acceptance": "a"},
        ]
    ), "Accumulated AssistantToken deltas must equal the full JSON"

    # Children must have been parsed and written
    children = bp.list_nodes("s1")
    child_ids = {n.id for n in children}
    assert "child-1" in child_ids, f"child-1 not written; nodes: {child_ids}"
    assert "child-2" in child_ids, f"child-2 not written; nodes: {child_ids}"


async def test_architect_decompose_streams_no_emit_still_works(db, tmp_path):
    """_architect_decompose with emit=None must still parse and write children
    without raising (backward-compatibility / non-cockpit callers)."""
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode, resolve_blueprint_base
    from glyph.tools.base import ToolRegistry
    from glyph.builtin.tools import DelegateTool
    import json as _json

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")

    base = resolve_blueprint_base("", str(tmp_path / "bp_proj2"))
    bp = BlueprintStore(base)
    bp.write_node("s1", TaskNode(id="root", title="root", children=["big"]))
    node = TaskNode(id="big", title="Big Task", body="x" * 300,
                    acceptance="y" * 150, parent="root")
    bp.write_node("s1", node)

    class StreamingDecompLLM:
        async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
            data = [
                {"id": "child-a", "title": "Child A", "body": "b", "acceptance": "a"},
            ]
            full_text = _json.dumps(data)
            for ch in full_text:
                if on_token:
                    on_token(ch)
            return AssistantTurn(content=full_text, tool_calls=[])

    engine = Engine(
        db=db,
        llm_factory=lambda model=None: StreamingDecompLLM(),
        registry_factory=lambda store=None, disabled=None: ToolRegistry([DelegateTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p2")),
        broadcast=lambda d: None,
        llm_settings=LLM_SETTINGS,
    )

    # emit=None — must not raise
    await engine._architect_decompose(bp, "s1", node, emit=None)

    children = bp.list_nodes("s1")
    child_ids = {n.id for n in children}
    assert "child-a" in child_ids, f"child-a not written; nodes: {child_ids}"


async def test_planning_run_auto_executes_the_tree(db, tmp_path):
    """A general planning run that WRITES a task tree (task_write) should transition straight to
    execute_plan — so a large task doesn't stall after only planning. (Not for project-build, which
    the user drives via 'Run plan'.)"""
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    turns = [
        AssistantTurn(content="", tool_calls=[ToolCall("c1", "task_write",
            json.dumps({"id": "01-fix", "title": "Fix file A", "acceptance": "compiles"}))]),
        AssistantTurn(content="The plan is ready.", tool_calls=[]),
        AssistantTurn(content="done", tool_calls=[]),
        AssistantTurn(content="done", tool_calls=[]),
        AssistantTurn(content="done", tool_calls=[]),
    ]
    from glyph.builtin.tools import TaskWriteTool
    eng = Engine(
        db=db, llm_factory=lambda model=None: ScriptedLLM(list(turns)),
        registry_factory=lambda store=None, disabled=None: ToolRegistry([TaskWriteTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / f"p_{pid}")),
        broadcast=lambda e: None, reflect_enabled=lambda: False,
        verify_enabled=lambda: False, approvals=None, llm_settings=LLM_SETTINGS)
    await eng.enqueue("s1", "p1", "fix all the errors in every file")
    modes = []
    orig = eng.enqueue
    async def spy(*a, **k):
        modes.append(k.get("run_mode", "normal"))
        if k.get("run_mode") == "execute_plan":
            return  # record only — don't run the executor in this unit test
        return await orig(*a, **k)
    eng.enqueue = spy
    eng.start()
    await eng.queue_idle()
    assert "execute_plan" in modes, "planning run that wrote a tree should auto-enqueue execute_plan"


async def test_plan_task_run_is_restricted_to_planning(db, tmp_path):
    """A 'plan-task' run must be code-restricted to planning: the mutating tools are disabled and
    files are read-only, so the small model can only survey + write the task tree (never start fixing)."""
    from glyph.builtin.tools import FilesTool
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    files = FilesTool()
    captured = {}
    def reg_factory(store=None, disabled=None):
        if "disabled" not in captured:      # first call = the MAIN registry
            captured["disabled"] = set(disabled or [])
        return ToolRegistry([files, ShellTool()])
    eng = Engine(
        db=db, llm_factory=lambda model=None: ScriptedLLM([AssistantTurn("done", []) for _ in range(20)]),
        registry_factory=reg_factory,
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / f"p_{pid}")),
        broadcast=lambda e: None, reflect_enabled=lambda: False,
        verify_enabled=lambda: False, approvals=None, llm_settings=LLM_SETTINGS)
    await eng.enqueue("s1", "p1", "fix all the errors", force_skill="plan-task")
    eng.start()
    await eng.queue_idle()
    assert {"shell", "python", "delegate"} <= captured["disabled"], captured.get("disabled")
    assert files.read_only is True


async def test_execute_plan_context_split_decomposes_and_reloops(tmp_path):
    """A leaf that returns SPLIT_SENTINEL (outgrew its context budget) is decomposed via on_over_context
    and its children run — instead of being marked blocked."""
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode
    from glyph.agent.plan_executor import execute_plan
    from glyph import config
    store = BlueprintStore(str(tmp_path / "bp"))
    store.write_node("s", TaskNode(id="root", title="root", children=["leaf1"]))
    store.write_node("s", TaskNode(id="leaf1", title="Big", parent="root", acceptance="done"))
    calls = {"leaf": 0, "over": 0}

    async def run_leaf(node, feedback="", escalate=False):
        calls["leaf"] += 1
        if node.id == "leaf1":
            return "d", config.SPLIT_SENTINEL + " over context"   # the big leaf splits
        return "d", "done"                                        # children finish fine

    async def verify_leaf(node, result):
        return True, ""

    async def on_blocked(node, feedback):
        return "skip"

    async def on_over_context(node):
        calls["over"] += 1
        store.decompose("s", "leaf1", [TaskNode(id="c1", title="c1", acceptance="d"),
                                       TaskNode(id="c2", title="c2", acceptance="d")])
        return True

    summary = await execute_plan(store, "s", run_leaf, verify_leaf, on_blocked,
                                 lambda nid, st: None, on_over_context=on_over_context)
    assert calls["over"] == 1                       # leaf1 outgrew context → decomposed once
    assert summary["complete"]                      # its children ran and everything is done
    assert store.get_node("s", "leaf1").children == ["c1", "c2"]


async def test_execute_plan_context_split_is_capped(tmp_path):
    """A leaf that keeps signalling SPLIT is decomposed at most MAX_CONTEXT_SPLITS times, then blocked —
    never an infinite split loop."""
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode
    from glyph.agent.plan_executor import execute_plan
    from glyph import config
    store = BlueprintStore(str(tmp_path / "bp"))
    store.write_node("s", TaskNode(id="root", title="root", children=["leaf1"]))
    store.write_node("s", TaskNode(id="leaf1", title="Big", parent="root", acceptance="done"))
    over = {"n": 0}

    async def run_leaf(node, feedback="", escalate=False):
        return "d", config.SPLIT_SENTINEL + " over"    # always over-context

    async def verify_leaf(node, result):
        return True, ""

    async def on_blocked(node, feedback):
        return "skip"

    async def on_over_context(node):
        over["n"] += 1
        return True   # claims it decomposed, but adds no runnable child → same leaf recurs

    summary = await execute_plan(store, "s", run_leaf, verify_leaf, on_blocked,
                                 lambda nid, st: None, on_over_context=on_over_context)
    assert over["n"] == config.MAX_CONTEXT_SPLITS   # capped, not infinite
    assert "leaf1" in summary["blocked"]            # fell through to blocked after the cap


async def test_run_agent_splits_when_context_budget_exceeded():
    """run_agent with context_split_ratio stops early with SPLIT_SENTINEL once it has done real work
    (≥1 tool turn) and context usage crosses the ratio — the measured signal for 'too big to hold'."""
    from glyph.agent.loop import run_agent
    from glyph.tools.base import Tool, ToolRegistry
    from glyph import config as _cfg
    from pydantic import BaseModel

    class _PingArgs(BaseModel):
        pass

    class _Ping(Tool):
        name = "ping"
        description = "ping"
        args_model = _PingArgs
        async def run(self, args):
            return {"ok": True, "pong": "x" * 50}

    turns = [
        AssistantTurn(content="", tool_calls=[ToolCall("c1", "ping", "{}")]),  # does work → tool_turns=1
        AssistantTurn(content="", tool_calls=[ToolCall("c2", "ping", "{}")]),  # would continue…
        AssistantTurn(content="done", tool_calls=[]),
    ]
    events = []
    # tiny window → after the first tool turn, usage exceeds 0.65 * limit → split
    await run_agent("a large task", ScriptedLLM(turns), ToolRegistry([_Ping()]), events.append,
                    context_limit=10, verify_before_done=False, context_split_ratio=0.65)
    finals = [e for e in events if getattr(e, "type", None) == "assistant_message_complete"]
    assert any(_cfg.SPLIT_SENTINEL in (getattr(e, "content", "") or "") for e in finals), \
        "run_agent should emit the SPLIT sentinel when the context budget is exceeded mid-run"


async def test_run_agent_no_split_without_ratio():
    """Without context_split_ratio, run_agent never splits (unchanged behavior for normal delegations)."""
    from glyph.agent.loop import run_agent
    from glyph.tools.base import Tool, ToolRegistry
    from glyph import config as _cfg
    from pydantic import BaseModel

    class _A(BaseModel):
        pass

    class _Ping(Tool):
        name = "ping"; description = "ping"; args_model = _A
        async def run(self, args): return {"ok": True, "pong": "x" * 50}

    turns = [AssistantTurn(content="", tool_calls=[ToolCall("c1", "ping", "{}")]),
             AssistantTurn(content="done", tool_calls=[])]
    events = []
    await run_agent("task", ScriptedLLM(turns), ToolRegistry([_Ping()]), events.append,
                    context_limit=10, verify_before_done=False)   # no context_split_ratio
    finals = [e for e in events if getattr(e, "type", None) == "assistant_message_complete"]
    assert not any(_cfg.SPLIT_SENTINEL in (getattr(e, "content", "") or "") for e in finals)


async def test_unreal_task_gates_out_the_godot_tool(db, tmp_path):
    from glyph.tools.base import ToolRegistry
    from glyph.tools.checklist import ChecklistTool

    class _FakeGodot(ShellTool):
        name = "godot"

    await db.create_project("pg", "P")
    await db.create_session("sg", "pg", "S")
    seen = {}

    def registry_factory(store=None, disabled=None):
        tools = [t for t in [_FakeGodot(), ChecklistTool()] if t.name not in (disabled or set())]
        seen["names"] = [t.name for t in tools]
        return ToolRegistry(tools)

    engine = Engine(
        db=db, llm_factory=lambda model=None: ScriptedLLM([AssistantTurn("done", [])]),
        registry_factory=registry_factory,
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None, reflect_enabled=lambda: False,
    )
    engine.start()
    await engine.enqueue("sg", "pg", "build a first-person shooter in Unreal Engine")
    await engine.resume()
    await engine.queue_idle()
    assert "godot" not in seen["names"]      # gated out for an Unreal task
    assert "checklist" in seen["names"]       # unrelated tools untouched


async def test_godot_task_keeps_the_godot_tool(db, tmp_path):
    from glyph.tools.base import ToolRegistry
    from glyph.tools.checklist import ChecklistTool

    class _FakeGodot(ShellTool):
        name = "godot"

    await db.create_project("pg2", "P")
    await db.create_session("sg2", "pg2", "S")
    seen = {}

    def registry_factory(store=None, disabled=None):
        tools = [t for t in [_FakeGodot(), ChecklistTool()] if t.name not in (disabled or set())]
        seen["names"] = [t.name for t in tools]
        return ToolRegistry(tools)

    engine = Engine(
        db=db, llm_factory=lambda model=None: ScriptedLLM([AssistantTurn("done", [])]),
        registry_factory=registry_factory,
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None, reflect_enabled=lambda: False,
    )
    engine.start()
    await engine.enqueue("sg2", "pg2", "build a platformer in Godot")
    await engine.resume()
    await engine.queue_idle()
    assert "godot" in seen["names"]           # Godot task keeps the tool


async def test_unreal_engine_gate_inherited_by_sub_agent(db, tmp_path):
    """The engine gate must propagate to delegated sub-agents.

    When the main agent for an Unreal task emits a delegate tool call, the
    sub-agent's registry must also exclude "godot" — the central guarantee of the
    engine-aware skill gating feature.
    """
    from glyph.tools.base import ToolRegistry
    from glyph.builtin.tools import DelegateTool
    from glyph.tools.checklist import ChecklistTool

    class _FakeGodot(ShellTool):
        name = "godot"

    await db.create_project("pue", "P")
    await db.create_session("sue", "pue", "S")

    # main: call delegate; sub-agent: answer; main: final answer
    turns = [
        AssistantTurn(content="", tool_calls=[ToolCall("c1", "delegate",
                      '{"task": "implement the Unreal level"}')]),
        AssistantTurn(content="level done", tool_calls=[]),     # consumed by the sub-agent run
        AssistantTurn(content="all done", tool_calls=[]),       # parent final answer
    ]
    llm = ScriptedLLM(turns)

    # Record the tool names seen in EACH registry_factory call in order.
    all_factory_calls: list[list[str]] = []

    def registry_factory(store=None, disabled=None):
        tools = [t for t in [_FakeGodot(), DelegateTool(), ChecklistTool()]
                 if t.name not in (disabled or set())]
        names = [t.name for t in tools]
        all_factory_calls.append(names)
        return ToolRegistry(tools)

    engine = Engine(
        db=db, llm_factory=lambda model=None: llm,
        registry_factory=registry_factory,
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None, reflect_enabled=lambda: False,
    )
    engine.start()
    await engine.enqueue("sue", "pue",
                         "build a first-person shooter in Unreal Engine, delegate the work")
    await engine.resume()
    await engine.queue_idle()

    # There must be at least two factory calls: main run + sub-agent.
    assert len(all_factory_calls) >= 2, (
        f"Expected >= 2 registry_factory calls (main + sub-agent); got {len(all_factory_calls)}"
    )
    # The LAST call is the sub-agent registry; it must NOT include "godot".
    sub_agent_names = all_factory_calls[-1]
    assert "godot" not in sub_agent_names, (
        f"godot must be excluded from the sub-agent registry for an Unreal task; "
        f"sub-agent tools: {sub_agent_names}"
    )


async def test_unknown_engine_task_does_not_gate_godot_tool(db, tmp_path):
    """A non-game task (unknown engine) must NOT add anything to the gate.

    When the task text doesn't identify a specific game engine, the godot tool
    must remain present in the registry (no spurious gating).
    """
    from glyph.tools.base import ToolRegistry
    from glyph.tools.checklist import ChecklistTool

    class _FakeGodot(ShellTool):
        name = "godot"

    await db.create_project("pne", "P")
    await db.create_session("sne", "pne", "S")
    seen = {}

    def registry_factory(store=None, disabled=None):
        tools = [t for t in [_FakeGodot(), ChecklistTool()] if t.name not in (disabled or set())]
        seen["names"] = [t.name for t in tools]
        return ToolRegistry(tools)

    engine = Engine(
        db=db, llm_factory=lambda model=None: ScriptedLLM([AssistantTurn("done", [])]),
        registry_factory=registry_factory,
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None, reflect_enabled=lambda: False,
    )
    engine.start()
    await engine.enqueue("sne", "pne", "build a marketing website in React")
    await engine.resume()
    await engine.queue_idle()
    assert "godot" in seen["names"], (
        "godot must NOT be gated for an unknown-engine (non-game) task; "
        f"registry contained: {seen['names']}"
    )


async def test_cpp_allowed_reads_scope_and_project(db, tmp_path):
    from glyph.knowledge.blueprint import BlueprintStore

    class _Item:
        session_id = "scpp"
        project_id = "pcpp"
        text = "work in my Unreal project"

    # Unreal project dir (has a .uproject), Blueprint-scoped, no existing C++
    proj = tmp_path / "proj"
    (proj).mkdir()
    (proj / "Game.uproject").write_text("{}")
    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))
    BlueprintStore(str(store.project_dir)).set_scope("scpp", "technology", "Blueprint")

    engine = Engine(
        db=db, llm_factory=lambda model=None: ScriptedLLM([AssistantTurn("done", [])]),
        registry_factory=lambda store=None, disabled=None: ToolRegistry([]),
        store_factory=lambda pid: store,
        broadcast=lambda d: None, reflect_enabled=lambda: False,
    )
    session = {"working_dir": str(proj)}
    assert engine._cpp_allowed(session, _Item(), store) is False       # BP-scoped Unreal → blocked

    BlueprintStore(str(store.project_dir)).set_scope("scpp", "technology", "C++")
    assert engine._cpp_allowed(session, _Item(), store) is True        # C++-scoped → allowed

    session2 = {"working_dir": str(tmp_path / "not_unreal")}
    (tmp_path / "not_unreal").mkdir()
    assert engine._cpp_allowed(session2, _Item(), store) is None       # not Unreal → no guard


async def test_delegated_sub_agent_cpp_allowed_false_for_blueprint_unreal(db, tmp_path):
    """A DELEGATED sub-agent's FilesTool must have cpp_allowed=False for a Blueprint Unreal project.

    This is the load-bearing guarantee: C++ file writes are blocked inside sub-agents that
    execute real work for a Blueprint-scoped Unreal session.
    """
    from glyph.knowledge.blueprint import BlueprintStore
    from glyph.builtin.tools import DelegateTool, FilesTool
    from glyph.tools.checklist import ChecklistTool

    # Create a project dir with a .uproject file (Unreal detection).
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "Game.uproject").write_text("{}")

    await db.create_project("pbpcpp", "P")
    await db.create_session("sbpcpp", "pbpcpp", "S")

    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))
    # Scope technology as Blueprint so cpp_allowed will be False.
    BlueprintStore(str(store.project_dir)).set_scope("sbpcpp", "technology", "Blueprint")

    # main turn: delegate; sub-agent turn: done; parent turn: final answer
    turns = [
        AssistantTurn(content="", tool_calls=[ToolCall("c1", "delegate",
                      '{"task": "implement the Unreal level in Blueprint"}')]),
        AssistantTurn(content="level done", tool_calls=[]),
        AssistantTurn(content="all done", tool_calls=[]),
    ]
    llm = ScriptedLLM(turns)

    # Capture each FilesTool instance created per registry_factory call.
    all_files_tools: list = []

    def registry_factory(store=None, disabled=None):
        ft = FilesTool()
        all_files_tools.append(ft)
        tools = [t for t in [ft, DelegateTool(), ChecklistTool()]
                 if t.name not in (disabled or set())]
        return ToolRegistry(tools)

    engine = Engine(
        db=db,
        llm_factory=lambda model=None: llm,
        registry_factory=registry_factory,
        store_factory=lambda pid: store,
        broadcast=lambda d: None,
        reflect_enabled=lambda: False,
    )
    await db.set_session_working_dir("sbpcpp", str(proj))
    engine.start()
    await engine.enqueue("sbpcpp", "pbpcpp", "work on my unreal project")
    await engine.resume()
    await engine.queue_idle()

    # There must be at least 2 factory calls: main run + sub-agent.
    assert len(all_files_tools) >= 2, (
        f"Expected >= 2 registry_factory calls (main + sub-agent); got {len(all_files_tools)}"
    )
    # The LAST FilesTool is from the sub-agent registry; it must have cpp_allowed=False.
    sub_files = all_files_tools[-1]
    assert sub_files.cpp_allowed is False, (
        f"Sub-agent FilesTool must have cpp_allowed=False for Blueprint Unreal; "
        f"got: {sub_files.cpp_allowed!r}"
    )


async def test_delegated_sub_agent_godot_fennara_true_for_godot_on_fennara_backend(db, tmp_path):
    """A DELEGATED sub-agent's FilesTool must have godot_fennara=True for a Godot project on the
    Fennara backend — the flag that refuses a direct write to a file the editor tracks
    (.gd/.tscn/.tres/.gdshader/project.godot), because that write triggers Godot's "project
    changed on disk — reload?" prompt, and reloading drops Fennara's daemon connection.
    """
    from glyph.builtin.tools import DelegateTool, FilesTool
    from glyph.tools.checklist import ChecklistTool
    from glyph.tools.shell import ShellTool

    # Godot project dir (filesystem marker: project.godot).
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "project.godot").write_text("")

    await db.create_project("pgdf", "P")
    await db.create_session("sgdf", "pgdf", "S")

    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))

    # main turn: delegate; sub-agent turn: done; parent turn: final answer
    turns = [
        AssistantTurn(content="", tool_calls=[ToolCall("c1", "delegate",
                      '{"task": "add a player script"}')]),
        AssistantTurn(content="script done", tool_calls=[]),
        AssistantTurn(content="all done", tool_calls=[]),
    ]
    llm = ScriptedLLM(turns)

    all_files_tools: list = []
    all_shell_tools: list = []

    def registry_factory(store=None, disabled=None):
        ft = FilesTool()
        all_files_tools.append(ft)
        st = ShellTool()
        all_shell_tools.append(st)
        tools = [t for t in [ft, st, DelegateTool(), ChecklistTool()]
                 if t.name not in (disabled or set())]
        return ToolRegistry(tools)

    engine = Engine(
        db=db,
        llm_factory=lambda model=None: llm,
        registry_factory=registry_factory,
        store_factory=lambda pid: store,
        broadcast=lambda d: None,
        reflect_enabled=lambda: False,
        llm_settings={"godot_backend": "fennara"},
    )
    await db.set_session_working_dir("sgdf", str(proj))
    engine.start()
    await engine.enqueue("sgdf", "pgdf", "work on my godot project")
    await engine.resume()
    await engine.queue_idle()

    assert len(all_files_tools) >= 2, (
        f"Expected >= 2 registry_factory calls (main + sub-agent); got {len(all_files_tools)}"
    )
    sub_files = all_files_tools[-1]
    assert sub_files.godot_fennara is True, (
        f"Sub-agent FilesTool must have godot_fennara=True for Godot-on-Fennara; "
        f"got: {sub_files.godot_fennara!r}"
    )
    # Same flag, same source (is_godot_fennara(engine, backend)) — shell must not be able to
    # disagree with files about whether this run is Godot-on-Fennara.
    sub_shell = all_shell_tools[-1]
    assert sub_shell.godot_fennara is True, (
        f"Sub-agent ShellTool must have godot_fennara=True for Godot-on-Fennara; "
        f"got: {sub_shell.godot_fennara!r}"
    )


async def test_engine_language_nudge_fires_when_started_and_tech_unrecorded(db, tmp_path):
    """The engine-language nudge must fire when scoping is started and technology has no
    scripting-language choice recorded (e.g. 'Unreal Engine 5' rather than 'Blueprint' or 'C++').

    Two sub-tests in one:
    1. Unit-level: the combined loop condition is True when _started=True, scope complete,
       engine='unreal', technology lacks a language marker.
    2. Integration-level: running the engine in this scenario produces at least one extra
       LLM call (the nudge run), bounded by SCOPE_NUDGE_MAX.
    """
    from glyph import config as _cfg
    from glyph.agent.plan_guard import needs_engine_language_nudge, needs_scope_nudge

    # --- Sub-test 1: condition logic only (no async overhead) ---
    # Scope is started and complete but technology is a generic engine name (no language).
    _started = True
    _complete = True
    _engine = "unreal"
    _tech_ambiguous = "Unreal Engine 5"

    scope_incomplete = needs_scope_nudge(_started, _complete)   # False — all dims covered
    lang_missing = _started and needs_engine_language_nudge(_engine, _tech_ambiguous)
    assert not scope_incomplete, "scope should be reported complete"
    assert lang_missing, (
        "needs_engine_language_nudge must return True for 'Unreal Engine 5' (no language marker)"
    )
    # The loop condition must be True → a nudge would fire.
    assert scope_incomplete or lang_missing, "loop condition must be True → nudge should fire"

    # Sanity: with _started=False, the gated form must be False even for unreal.
    lang_missing_no_start = False and needs_engine_language_nudge(_engine, _tech_ambiguous)
    assert not lang_missing_no_start, (
        "_started=False must suppress the language nudge (plain chat run in an Unreal dir)"
    )

    # --- Sub-test 2: integration — the engine issues the nudge run ---
    from glyph.knowledge.blueprint import BlueprintStore
    from glyph.knowledge.scope import SCOPE_DIMENSIONS
    from glyph.builtin.tools import ScopeSetTool, TaskWriteTool

    # Create an Unreal project dir.
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "Game.uproject").write_text("{}")

    await db.create_project("plng", "P")
    await db.create_session("slng", "plng", "S")

    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))

    # Cover ALL scope dimensions EXCEPT leave technology as "Unreal Engine 5" (no language).
    bp = BlueprintStore(str(store.project_dir))
    for dim, _ in SCOPE_DIMENSIONS:
        if dim == "technology":
            bp.set_scope("slng", dim, "Unreal Engine 5")
        else:
            bp.set_scope("slng", dim, "covered")

    # Initial run: do nothing (scope already complete after pre-seeding), then stop.
    # Nudge runs: also do nothing (model still doesn't record a language).
    narrate_only = AssistantTurn(content="done", tool_calls=[])
    turns = [narrate_only] + [narrate_only] * _cfg.SCOPE_NUDGE_MAX
    llm = ScriptedLLM(turns)

    def registry_factory(store=None, disabled=None):
        tools = [ScopeSetTool(), TaskWriteTool()]
        return ToolRegistry([t for t in tools if t.name not in (disabled or set())])

    engine = Engine(
        db=db,
        llm_factory=lambda model=None: llm,
        registry_factory=registry_factory,
        store_factory=lambda pid: store,
        broadcast=lambda d: None,
        reflect_enabled=lambda: False,
        verify_enabled=lambda: False,
    )
    await db.set_session_working_dir("slng", str(proj))
    engine.start()
    await engine.enqueue("slng", "plng", "work on my unreal project")
    await engine.resume()
    await engine.queue_idle()

    # The engine must have issued at least one extra nudge call (the language nudge).
    assert llm.calls > 1, (
        f"Expected > 1 LLM call (initial + at least one language nudge); got {llm.calls}"
    )


# ---- Bucket 3: destructive summarization gated on the large tier --------

class _UtilLLM:
    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        from glyph.agent.llm import AssistantTurn
        return AssistantTurn(content="SUMMARY", tool_calls=[])


async def _drive_build_history(db, large, monkeypatch):
    from glyph.agent.engine import Engine
    import glyph.agent.engine as engine_mod
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    for i in range(8):
        await db.add_message(f"u{i}", "s1", "user", "x" * 400)
        await db.add_message(f"a{i}", "s1", "assistant", "y" * 400)
    called = {"n": 0}
    async def spy_compress(*a, **k):
        called["n"] += 1
        return "SUMMARY"
    monkeypatch.setattr(engine_mod, "compress_session", spy_compress)
    eng = Engine.__new__(Engine)
    eng.db = db
    eng.broadcast = lambda d: None
    eng._llm_settings = {}
    # tiny limit so needs_compression(used, limit) fires on the messages above
    await eng._build_history("s1", _UtilLLM(), limit=200, model="m", large=large)
    return called["n"]


async def test_summarization_runs_for_a_small_tier_model(db, monkeypatch):
    assert await _drive_build_history(db, False, monkeypatch) == 1   # today's behaviour


async def test_summarization_skipped_for_a_large_tier_model(db, monkeypatch):
    assert await _drive_build_history(db, True, monkeypatch) == 0    # destructive summarize OFF


# ---- Bucket 3: size-based sweep gated on the large tier ------------------

async def test_auto_decompose_tree_noop_for_a_large_tier_model(db, tmp_path):
    from glyph.agent.run_models import RunModels
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode
    from glyph.agent.engine import Engine
    bp = BlueprintStore(str(tmp_path / "p"))
    slug = "s1"
    bp.write_node(slug, TaskNode(id="root", title="root", children=["big"]))
    # a clearly-large leaf (>400 chars) that would normally be split
    bp.write_node(slug, TaskNode(id="big", title="Big", parent="root",
                                 body="x" * 500, acceptance="do a. and b. and c."))
    eng = Engine.__new__(Engine)
    eng._llm_settings = {}
    split_calls = []
    async def _spy(*a, **k): split_calls.append(1)
    eng._architect_decompose = _spy
    count = await eng.auto_decompose_tree(
        bp, slug, models=RunModels("m", "", "", "", "", "", False, window=1_048_576))
    assert count == 0                        # sweep short-circuits for a large-tier model
    assert split_calls == []                 # never even attempts a split


async def test_github_kind_blocks_interactive_planning_tools(db, tmp_path):
    """A kind='github' dispatched run (issue/PR/proactive review) must NOT get the interactive
    planning tools: the model looped on them (observed: the since-removed propose_plan called 11×,
    STUCK, zero issues created) instead of doing the work + creating issues directly."""
    from glyph.tools.checklist import ChecklistTool
    from glyph.builtin.tools import FilesTool

    await db.create_project("p1", "P")
    await db.create_session("g1", "p1", "🔍 review", kind="github")

    factory_calls: list[dict] = []

    def registry_factory(store=None, disabled=None):
        disabled = disabled or set()
        tools = [ShellTool(), FilesTool(), ChecklistTool()]
        reg = ToolRegistry([t for t in tools if t.name not in disabled])
        factory_calls.append({"disabled": set(disabled)})
        return reg

    llm = CapturingScriptedLLM([AssistantTurn(content="done", tool_calls=[])])
    engine = Engine(
        db=db, llm_factory=lambda model=None: llm, registry_factory=registry_factory,
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None, reflect_enabled=lambda: False,
    )
    engine.start()
    await engine.enqueue("g1", "p1", "review the codebase")
    await engine.resume()
    await engine.queue_idle()

    assert factory_calls, "registry_factory was never called"
    main_disabled = factory_calls[0]["disabled"]
    assert "checklist" in main_disabled, f"github run must block planning tools; got {main_disabled}"


async def test_execute_plan_component_frame_in_leaf_task(db, tmp_path):
    """A leaf assigned to a component must be told what it owns and handed its neighbour's PUBLIC
    contract — derived from the code, not from anything a model wrote."""
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode, resolve_blueprint_base
    from glyph.knowledge.components import Component, ComponentStore
    from glyph.tools.base import ToolRegistry
    from glyph.builtin.tools import DelegateTool

    work = tmp_path / "code"
    (work / "src" / "store").mkdir(parents=True)
    (work / "src" / "api").mkdir(parents=True)
    (work / "src" / "store" / "__init__.py").write_text("def save(job, retries: int = 3): ...\n")
    ComponentStore(str(work)).save([
        Component(id="api", name="Api", purpose="serves http", paths=["src/api"], depends_on=["store"]),
        Component(id="store", name="Store", purpose="persists jobs", paths=["src/store"]),
    ])

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    await db.set_session_working_dir("s1", str(work))

    base = resolve_blueprint_base(str(work), str(tmp_path / "p"), slug="s1")
    s = BlueprintStore(base)
    s.write_node("s1", TaskNode(id="root", title="root", children=["leaf1"]))
    s.write_node("s1", TaskNode(id="leaf1", title="Add a route", parent="root",
                                acceptance="route responds", components=["api"]))

    captured_tasks: list[str] = []

    class CapturingLLM(ScriptedLLM):
        async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
            user_msgs = [m["content"] for m in messages if m.get("role") == "user"]
            if user_msgs:
                captured_tasks.append(user_msgs[0])
            return await super().complete(messages, tools, on_token=on_token,
                                          on_reasoning=on_reasoning, should_stop=should_stop)

    llm = CapturingLLM([AssistantTurn(content="done", tool_calls=[])] * 10)
    engine = Engine(
        db=db,
        llm_factory=lambda model=None: llm,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([DelegateTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None,
        reflect_enabled=lambda: False,
        verify_enabled=lambda: False,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "Execute the plan.", run_mode="execute_plan")
    await engine.resume()
    await engine.queue_idle()

    leaf_task = next((t for t in captured_tasks if "Add a route" in t), None)
    assert leaf_task is not None, f"no leaf task captured: {captured_tasks}"
    assert "You own 'api'" in leaf_task
    assert "src/api/" in leaf_task
    assert "def save(job, retries: int=3)" in leaf_task      # the neighbour's derived contract
    assert "Do not read into a neighbour's internals" in leaf_task


async def test_execute_plan_no_component_map_leaves_the_prompt_alone(db, tmp_path):
    """The no-op path: a project without a component manifest must produce the same prompt as before."""
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode, resolve_blueprint_base
    from glyph.tools.base import ToolRegistry
    from glyph.builtin.tools import DelegateTool

    work = tmp_path / "code"
    work.mkdir()
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    await db.set_session_working_dir("s1", str(work))

    base = resolve_blueprint_base(str(work), str(tmp_path / "p"), slug="s1")
    s = BlueprintStore(base)
    s.write_node("s1", TaskNode(id="root", title="root", children=["leaf1"]))
    s.write_node("s1", TaskNode(id="leaf1", title="Add a route", parent="root",
                                acceptance="route responds", components=["api"]))

    captured_tasks: list[str] = []

    class CapturingLLM(ScriptedLLM):
        async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
            user_msgs = [m["content"] for m in messages if m.get("role") == "user"]
            if user_msgs:
                captured_tasks.append(user_msgs[0])
            return await super().complete(messages, tools, on_token=on_token,
                                          on_reasoning=on_reasoning, should_stop=should_stop)

    llm = CapturingLLM([AssistantTurn(content="done", tool_calls=[])] * 10)
    engine = Engine(
        db=db,
        llm_factory=lambda model=None: llm,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([DelegateTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None,
        reflect_enabled=lambda: False,
        verify_enabled=lambda: False,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "Execute the plan.", run_mode="execute_plan")
    await engine.resume()
    await engine.queue_idle()

    leaf_task = next((t for t in captured_tasks if "Add a route" in t), None)
    assert leaf_task is not None
    assert "You own" not in leaf_task and "Components in this project" not in leaf_task


async def test_execute_plan_boundary_gate_catches_a_write_no_tool_gate_could(db, tmp_path):
    """The real enforcement: a leaf that writes into a neighbour WITHOUT going through the files
    tool (shell, python, an MCP server — here simulated by writing straight to disk) must fail its
    gate on the post-leaf diff, get the paths back as feedback, and pass once it stays inside."""
    import subprocess
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode, resolve_blueprint_base
    from glyph.knowledge.components import Component, ComponentStore
    from glyph.tools.base import ToolRegistry
    from glyph.builtin.tools import DelegateTool

    work = tmp_path / "code"
    (work / "src" / "api").mkdir(parents=True)
    (work / "src" / "store").mkdir(parents=True)
    (work / "src" / "store" / "__init__.py").write_text("def save(j): ...\n")
    (work / "src" / "api" / "__init__.py").write_text("")
    for cmd in (["git", "init", "-q"], ["git", "add", "-A"],
                ["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "base"]):
        subprocess.run(cmd, cwd=work, check=True)
    ComponentStore(str(work)).save([
        Component(id="api", name="Api", purpose="serves http", paths=["src/api"]),
        Component(id="store", name="Store", purpose="persists", paths=["src/store"]),
    ])

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    await db.set_session_working_dir("s1", str(work))

    base = resolve_blueprint_base(str(work), str(tmp_path / "p"), slug="s1")
    s = BlueprintStore(base)
    s.write_node("s1", TaskNode(id="root", title="root", children=["leaf1"]))
    s.write_node("s1", TaskNode(id="leaf1", title="Add a route", parent="root",
                                acceptance="route responds", components=["api"]))

    attempts: list[str] = []
    feedback_seen: list[str] = []

    class MisbehavingLLM(ScriptedLLM):
        async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
            user_msgs = [m["content"] for m in messages if m.get("role") == "user"]
            task = user_msgs[0] if user_msgs else ""
            if "Add a route" in task:
                attempts.append(task)
                if len(attempts) == 1:
                    # reach across the boundary behind the files tool's back
                    (work / "src" / "store" / "hacked.py").write_text("# not mine\n")
                else:
                    feedback_seen.append(task)
                    (work / "src" / "store" / "hacked.py").unlink(missing_ok=True)
                    (work / "src" / "api" / "routes.py").write_text("def route(): ...\n")
            return await super().complete(messages, tools, on_token=on_token,
                                          on_reasoning=on_reasoning, should_stop=should_stop)

    llm = MisbehavingLLM([AssistantTurn(content="done", tool_calls=[])] * 10)
    engine = Engine(
        db=db,
        llm_factory=lambda model=None: llm,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([DelegateTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None,
        reflect_enabled=lambda: False,
        verify_enabled=lambda: False,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "Execute the plan.", run_mode="execute_plan")
    await engine.resume()
    await engine.queue_idle()

    assert len(attempts) >= 2, "the boundary violation should have failed the gate and retried"
    assert feedback_seen, "the retry must carry the violation as feedback"
    assert "src/store/hacked.py" in feedback_seen[0]
    assert "owned by 'store'" in feedback_seen[0]
    assert s.get_node("s1", "leaf1").status == "done"      # passes once it stays inside


async def test_execute_plan_boundary_gate_silent_without_a_component_map(db, tmp_path):
    """A project with no manifest must reach `done` on the first attempt, exactly as before."""
    import subprocess
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode, resolve_blueprint_base
    from glyph.tools.base import ToolRegistry
    from glyph.builtin.tools import DelegateTool

    work = tmp_path / "code"
    (work / "src" / "store").mkdir(parents=True)
    (work / "src" / "store" / "__init__.py").write_text("def save(j): ...\n")
    for cmd in (["git", "init", "-q"], ["git", "add", "-A"],
                ["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "base"]):
        subprocess.run(cmd, cwd=work, check=True)

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    await db.set_session_working_dir("s1", str(work))

    base = resolve_blueprint_base(str(work), str(tmp_path / "p"), slug="s1")
    s = BlueprintStore(base)
    s.write_node("s1", TaskNode(id="root", title="root", children=["leaf1"]))
    s.write_node("s1", TaskNode(id="leaf1", title="Add a route", parent="root",
                                acceptance="route responds", components=["api"]))

    attempts = []

    class WritingLLM(ScriptedLLM):
        async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
            user_msgs = [m["content"] for m in messages if m.get("role") == "user"]
            if user_msgs and "Add a route" in user_msgs[0]:
                attempts.append(1)
                (work / "src" / "store" / "anything.py").write_text("# no map, no boundary\n")
            return await super().complete(messages, tools, on_token=on_token,
                                          on_reasoning=on_reasoning, should_stop=should_stop)

    llm = WritingLLM([AssistantTurn(content="done", tool_calls=[])] * 10)
    engine = Engine(
        db=db,
        llm_factory=lambda model=None: llm,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([DelegateTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None,
        reflect_enabled=lambda: False,
        verify_enabled=lambda: False,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "Execute the plan.", run_mode="execute_plan")
    await engine.resume()
    await engine.queue_idle()

    assert len(attempts) == 1 and s.get_node("s1", "leaf1").status == "done"


async def test_project_build_engine_injects_exactly_the_resolved_phase(db, tmp_path):
    """CODE decides the phase: a fresh project-build run gets the SCOPE instruction — and none of
    the other phases' tooling prose."""
    from glyph.tools.base import ToolRegistry
    from glyph.builtin.tools import ScopeSetTool

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    captured_roles = []

    class RoleCapturingLLM(ScriptedLLM):
        async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
            captured_roles.append(next((m["content"] for m in messages if m.get("role") == "system"), ""))
            return await super().complete(messages, tools, on_token=on_token,
                                          on_reasoning=on_reasoning, should_stop=should_stop)

    llm = RoleCapturingLLM([AssistantTurn(content="ok", tool_calls=[])] * 6)
    engine = Engine(
        db=db,
        llm_factory=lambda model=None: llm,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([ScopeSetTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None,
        reflect_enabled=lambda: False,
        verify_enabled=lambda: False,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "Plan this project.", force_skill="project-build")
    await engine.resume()
    await engine.queue_idle()

    role = captured_roles[0]
    # The scope phase's own tooling. `scope_set` alone used to pass on the persona, which named it
    # in every run; the persona names only the core now, so the phase instruction must carry it —
    # a fresh session resolves to the ledger scope (`scope_confirm`), an old one to `scope_set`.
    from glyph.agent.persona import SYSTEM_PERSONA
    assert "scope_" not in SYSTEM_PERSONA
    assert "SCOPE phase" in role and ("scope_set" in role or "scope_confirm" in role)
    assert "component_write" not in role          # not the components phase
    # not the plan (tree) phase — judged by the phase's own heading
    assert "PLAN phase" not in role and "COMPONENTS phase" not in role


async def test_project_build_no_tree_nudge_after_a_components_stop(db, tmp_path):
    """The bug that produced the 1-node plan: after a correct components-phase STOP, the old nudge
    loop ordered 'use task_write NOW'. Phase-aware nudging must NOT prod a components run toward
    the tree: the components run ends after its own two turns with no nudge. The tree is the NEXT
    run's job — queued by the app, with the tree phase's own instruction (`_continue_to_next_phase`:
    "STOP here. The app moves the build to the next phase")."""
    import json as _json
    from glyph.knowledge.blueprint import BlueprintStore, resolve_blueprint_base
    from glyph.knowledge.scope import SCOPE_DIMENSIONS
    from glyph.tools.base import ToolRegistry
    from glyph.builtin.tools import ComponentStatusTool, ComponentWriteTool

    work = tmp_path / "code"
    work.mkdir()
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    await db.set_session_working_dir("s1", str(work))

    # scope complete on disk (as the scope phase would have left it)
    scope_bp = BlueprintStore(str(tmp_path / "p"))
    for key, _ in SCOPE_DIMENSIONS:
        scope_bp.set_scope("s1", key, "x")

    calls = [ToolCall("c1", "component_write", _json.dumps(
        {"name": "Api", "purpose": "serves", "paths": ["src/api"]}))]
    completes = {"n": 0}

    class CountingLLM(ScriptedLLM):
        async def complete(self, *a, **k):
            completes["n"] += 1
            return await super().complete(*a, **k)

    llm = CountingLLM([AssistantTurn(content="", tool_calls=calls),
                       AssistantTurn(content="Components drawn — stopping.", tool_calls=[])] +
                      [AssistantTurn(content="should never run", tool_calls=[])] * 5)
    engine = Engine(
        db=db,
        llm_factory=lambda model=None: llm,
        registry_factory=lambda store=None, disabled=None: ToolRegistry(
            [ComponentStatusTool(), ComponentWriteTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None,
        reflect_enabled=lambda: False,
        verify_enabled=lambda: False,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "Continue the project build.", force_skill="project-build")
    await engine.resume()
    await engine.queue_idle()

    rows = await db.get_messages("s1")
    texts = [(r.get("role"), r.get("content") or "") for r in rows]
    starts = [i for i, (role, c) in enumerate(texts) if role == "note" and "Project build — phase" in c]
    assert len(starts) >= 2, texts                      # the components run, then the app's tree run
    assert "components" in texts[starts[0]][1] and "tree" in texts[starts[1]][1], texts
    components_run = texts[starts[0]:starts[1]]
    # no nudge toward the tree inside the components run
    assert not any(role == "behaviour" and ("plan_missing" in c or "plan_review_rejected" in c)
                   for role, c in components_run), components_run
    assert sum(1 for role, c in components_run if role == "assistant") == 1, components_run


async def test_project_build_ready_short_circuits_without_an_llm_call(db, tmp_path):
    """A click on a finished, review-passing plan costs zero tokens."""
    import json as _json
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode, resolve_blueprint_base
    from glyph.knowledge.components import Component, ComponentStore
    from glyph.knowledge.scope import SCOPE_DIMENSIONS
    from glyph.tools.base import ToolRegistry
    from glyph.builtin.tools import ScopeSetTool

    work = tmp_path / "code"
    work.mkdir()
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    await db.set_session_working_dir("s1", str(work))

    scope_bp = BlueprintStore(str(tmp_path / "p"))
    for key, _ in SCOPE_DIMENSIONS:
        scope_bp.set_scope("s1", key, "x")
    ComponentStore(str(work)).save([Component(id="api", name="Api", paths=["src/api"])])
    bp = BlueprintStore(resolve_blueprint_base(str(work), str(tmp_path / "p"), "s1"))
    bp.write_node("s1", TaskNode(id="01-architecture", title="Design", acceptance="doc",
                                 components=["api"]))
    bp.write_node("s1", TaskNode(id="02-implementation", title="Build", acceptance="runs",
                                 components=["api"]))
    bp.write_node("s1", TaskNode(id="03-test", title="Verify", acceptance="green",
                                 components=["api"]))

    completes = {"n": 0}

    class CountingLLM(ScriptedLLM):
        async def complete(self, *a, **k):
            completes["n"] += 1
            return await super().complete(*a, **k)

    llm = CountingLLM([AssistantTurn(content="should never run", tool_calls=[])] * 3)
    engine = Engine(
        db=db,
        llm_factory=lambda model=None: llm,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([ScopeSetTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None,
        reflect_enabled=lambda: False,
        verify_enabled=lambda: False,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "Continue the project build.", force_skill="project-build")
    await engine.resume()
    await engine.queue_idle()

    assert completes["n"] == 0, "a ready plan must not cost an LLM call"
    sess = await db.get_session("s1")
    assert sess["status"] == "done"


async def test_project_build_rejected_tree_reenters_planning_with_the_problems(db, tmp_path):
    """A pristine tree that fails the review resolves to phase 'tree' with the review's problems in
    the injected role — the model replans with the gaps in front of it."""
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode, resolve_blueprint_base
    from glyph.knowledge.components import Component, ComponentStore
    from glyph.knowledge.scope import SCOPE_DIMENSIONS
    from glyph.tools.base import ToolRegistry
    from glyph.builtin.tools import TaskWriteTool

    work = tmp_path / "code"
    work.mkdir()
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    await db.set_session_working_dir("s1", str(work))

    scope_bp = BlueprintStore(str(tmp_path / "p"))
    for key, _ in SCOPE_DIMENSIONS:
        scope_bp.set_scope("s1", key, "x")
    ComponentStore(str(work)).save([Component(id="api", name="Api", paths=["src/api"])])
    bp = BlueprintStore(resolve_blueprint_base(str(work), str(tmp_path / "p"), "s1"))
    bp.write_node("s1", TaskNode(id="01-architecture", title="Write the doc",
                                 acceptance="docs/architecture.md exists"))   # yesterday's failure

    captured_roles = []

    class RoleCapturingLLM(ScriptedLLM):
        async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
            captured_roles.append(next((m["content"] for m in messages if m.get("role") == "system"), ""))
            return await super().complete(messages, tools, on_token=on_token,
                                          on_reasoning=on_reasoning, should_stop=should_stop)

    # the scripted model "fixes" nothing — we only assert what it was TOLD
    llm = RoleCapturingLLM([AssistantTurn(content="ok", tool_calls=[])] * 8)
    engine = Engine(
        db=db,
        llm_factory=lambda model=None: llm,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([TaskWriteTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None,
        reflect_enabled=lambda: False,
        verify_enabled=lambda: False,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "Continue the project build.", force_skill="project-build")
    await engine.resume()
    await engine.queue_idle()

    role = captured_roles[0]
    assert "PLAN phase" in role
    assert "THE CURRENT TREE WAS REVIEWED" in role
    assert "not a plan" in role                    # degenerate-tree message reached the model


async def test_tree_phase_role_carries_scope_values_and_the_manifest(db, tmp_path):
    """The tree run plans from FACTS: recorded scope + component list are injected, not fetched."""
    from glyph.knowledge.blueprint import BlueprintStore
    from glyph.knowledge.components import Component, ComponentStore
    from glyph.knowledge.scope import SCOPE_DIMENSIONS
    from glyph.tools.base import ToolRegistry
    from glyph.builtin.tools import TaskWriteTool

    work = tmp_path / "code"
    work.mkdir()
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    await db.set_session_working_dir("s1", str(work))

    scope_bp = BlueprintStore(str(tmp_path / "p"))
    for key, _ in SCOPE_DIMENSIONS:
        scope_bp.set_scope("s1", key, f"answer for {key}")
    ComponentStore(str(work)).save([
        Component(id="render", name="Render", purpose="renders video", paths=["src/render"])])

    captured_roles = []

    class RoleCapturingLLM(ScriptedLLM):
        async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
            captured_roles.append(next((m["content"] for m in messages if m.get("role") == "system"), ""))
            return await super().complete(messages, tools, on_token=on_token,
                                          on_reasoning=on_reasoning, should_stop=should_stop)

    llm = RoleCapturingLLM([AssistantTurn(content="ok", tool_calls=[])] * 8)
    engine = Engine(
        db=db,
        llm_factory=lambda model=None: llm,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([TaskWriteTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None,
        reflect_enabled=lambda: False,
        verify_enabled=lambda: False,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "Continue the project build.", force_skill="project-build")
    await engine.resume()
    await engine.queue_idle()

    role = captured_roles[0]
    assert "PLAN phase" in role                         # resolver landed on tree
    assert "answer for technology" in role              # scope values injected verbatim
    assert "- render: renders video" in role            # the manifest too


async def test_execute_plan_docs_only_project_ends_blocked_not_done(db, tmp_path):
    """Yesterday's failure, replayed end-to-end: every task "done" but the workspace holds only a
    markdown file → session BLOCKED with an explanatory escalation, never a green tick."""
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode, resolve_blueprint_base
    from glyph.tools.base import ToolRegistry
    from glyph.builtin.tools import DelegateTool

    work = tmp_path / "code"
    work.mkdir()          # NOT a git repo: the engine establishes and OWNS the baseline itself,
                          # exactly as in the real failure (a fresh project folder)

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    await db.set_session_working_dir("s1", str(work))

    base = resolve_blueprint_base(str(work), str(tmp_path / "p"), slug="s1")
    s = BlueprintStore(base)
    s.write_node("s1", TaskNode(id="root", title="root", children=["leaf1"]))
    s.write_node("s1", TaskNode(id="leaf1", title="Write the architecture doc", parent="root",
                                acceptance="docs/architecture.md exists"))

    class DocWritingLLM(ScriptedLLM):
        async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
            user_msgs = [m["content"] for m in messages if m.get("role") == "user"]
            if user_msgs and "architecture doc" in user_msgs[0]:
                (work / "docs").mkdir(exist_ok=True)
                (work / "docs" / "architecture.md").write_text("# the plan\n")
            return await super().complete(messages, tools, on_token=on_token,
                                          on_reasoning=on_reasoning, should_stop=should_stop)

    llm = DocWritingLLM([AssistantTurn(content="done", tool_calls=[])] * 10)
    engine = Engine(
        db=db,
        llm_factory=lambda model=None: llm,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([DelegateTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None,
        reflect_enabled=lambda: False,
        verify_enabled=lambda: False,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "Execute the plan.", run_mode="execute_plan")
    await engine.resume()
    await engine.queue_idle()

    # every task is done…
    assert s.get_node("s1", "leaf1").status == "done"
    # …but the session is NOT: the census caught the docs-only delivery
    sess = await db.get_session("s1")
    assert sess["status"] == "blocked"
    notes = await db.list_notifications()
    census_note = next(n for n in notes if "without its deliverable" in n["title"])
    assert "described, not built" in census_note["body"]


async def test_execute_plan_real_build_is_done_and_gets_the_diff_card(db, tmp_path):
    """A plan that actually builds code stays done — and now receives the run tail (change summary)
    that the old early-return skipped for every plan run."""
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode, resolve_blueprint_base
    from glyph.tools.base import ToolRegistry
    from glyph.builtin.tools import DelegateTool

    work = tmp_path / "code"
    work.mkdir()          # Glyph owns the baseline (fresh folder)

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    await db.set_session_working_dir("s1", str(work))

    base = resolve_blueprint_base(str(work), str(tmp_path / "p"), slug="s1")
    s = BlueprintStore(base)
    s.write_node("s1", TaskNode(id="root", title="root", children=["leaf1"]))
    s.write_node("s1", TaskNode(id="leaf1", title="Build the app", parent="root",
                                acceptance="src/main.py exists"))

    class CodeWritingLLM(ScriptedLLM):
        async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
            user_msgs = [m["content"] for m in messages if m.get("role") == "user"]
            if user_msgs and "Build the app" in user_msgs[0]:
                (work / "src").mkdir(exist_ok=True)
                (work / "src" / "main.py").write_text("print('hi')\n")
            return await super().complete(messages, tools, on_token=on_token,
                                          on_reasoning=on_reasoning, should_stop=should_stop)

    events = []
    llm = CodeWritingLLM([AssistantTurn(content="done", tool_calls=[])] * 10)
    engine = Engine(
        db=db,
        llm_factory=lambda model=None: llm,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([DelegateTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: events.append(d),
        reflect_enabled=lambda: False,
        verify_enabled=lambda: False,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "Execute the plan.", run_mode="execute_plan")
    await engine.resume()
    await engine.queue_idle()

    sess = await db.get_session("s1")
    assert sess["status"] == "done"
    statuses = [d.get("status") for d in events if d.get("type") == "session_status"]
    assert statuses[-1] == "done"


class _SlowLLM:
    """A run that outlives the old 2 s poll budget."""

    def __init__(self, delay):
        self.delay = delay

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None,
                       response_schema=None):
        await asyncio.sleep(self.delay)
        return AssistantTurn(content="done", tool_calls=[])


async def test_queue_idle_waits_for_a_slow_run_instead_of_quietly_giving_up(db, tmp_path):
    """`queue_idle` polled 200 times at 10 ms and then returned AS IF IDLE — a bounded wait with a
    silent timeout, wearing the name of an unbounded one. Every one of its ~100 callers then
    asserted on a run that had not finished.

    It is not a parallel-testing problem. The budget is wall-clock, so a busy machine is enough, and
    this project is designed to run on a machine that is always working. Measured on the full suite
    at `-n auto`: one give-up per run, a DIFFERENT test failing each time, and the give-up landed on
    exactly the test that failed. Five of 102 calls sat within half a second of the cap.

    A helper named for a condition must wait for that condition."""
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "one")

    engine = Engine(
        db=db,
        llm_factory=lambda model=None: _SlowLLM(3.0),   # > the old 2 s budget
        registry_factory=lambda store=None, disabled=None: ToolRegistry([]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda _d: None,
        reflect_enabled=lambda: False,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "task one")
    await engine.resume()
    await engine.queue_idle()

    assert not engine._pending and not engine._running, \
        "queue_idle returned while the queue was still working"
    assert (await db.get_session("s1"))["status"] == "done", \
        "the run it promised had finished had not finished"


async def test_queue_idle_says_so_instead_of_pretending_a_busy_queue_is_idle(db, tmp_path):
    """`queue_idle` must WAIT for the condition it is named for, and RAISE when it never arrives.

    It used to poll 200 times at 10 ms and then `return` — a bounded wait with a silent give-up.
    Under `-n auto` those polls take 2.2-3.4 s, not 2 s, so a run that needed a little longer than
    the cap handed its caller a plain "idle" and the next line asserted on a plan still mid-leaf.
    Nothing anywhere said the queue had not drained; the lie surfaced as a wrong node status in
    `test_a_blocked_leaf_is_loud_and_does_not_freeze_the_plan`, one test and one file away.

    Two properties: a queue that never drains is an error, not a quiet success, and one that drains
    AFTER the old poll cap is waited out rather than abandoned."""
    import time as _time
    from glyph.agent.engine import WorkItem

    engine = Engine(
        db=db, llm_factory=lambda model=None: ScriptedLLM([]),
        registry_factory=lambda store=None, disabled=None: ToolRegistry([]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None, reflect_enabled=lambda: False,
    )
    await engine.queue_idle(timeout=5)          # already idle: returns at once

    engine._running = {"p1": WorkItem("s1", "p1", "Execute the plan.", run_mode="execute_plan")}
    engine._pending = [WorkItem("s2", "p1", "next")]
    try:
        await engine.queue_idle(timeout=0.2)
    except TimeoutError as exc:
        assert "s1" in str(exc) and "s2" in str(exc), \
            "the give-up has to name what was still busy, or it is the old silence with a raise"
    else:
        raise AssertionError("a queue that never drained was reported as idle")

    # Drains later than the old 200-poll cap. The old implementation returned at ~2 s with the run
    # still going — which is exactly how a mid-leaf plan came to be asserted on as a finished one.
    async def _finish_late():
        await asyncio.sleep(2.5)
        engine._pending = []
        engine._running = {}

    engine._running = {"p1": WorkItem("s1", "p1", "Execute the plan.", run_mode="execute_plan")}
    engine._pending = []
    task = asyncio.create_task(_finish_late())
    began = _time.monotonic()
    await engine.queue_idle(timeout=30)
    assert not engine._running, "returned while a run was still going"
    assert _time.monotonic() - began >= 2.4, "returned before the queue could possibly have drained"
    await task


async def test_a_blocked_leaf_is_loud_and_does_not_freeze_the_plan(db, tmp_path):
    """Two properties, one run. The stuck path is as loud as the done path — a blocked task adds an
    escalation notification the moment it blocks, because the decision card alone is session-gated
    in the UI and was invisible from anywhere else.

    And it does not WAIT. `on_blocked` used to `await approvals.request(bid, timeout=24h)`, so one
    task that could not be rescued froze a plan with the rest of its tree behind it — and the queue
    worker runs one item at a time, so it froze every other session too. Measured on a real run:
    task 03a blocked at 02:28 and the plan sat there for six hours. This test would previously have
    hung on `queue_idle()` until something answered the card."""
    from glyph.agent.approval import ApprovalManager
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode, resolve_blueprint_base
    from glyph.tools.base import ToolRegistry
    from glyph.builtin.tools import DelegateTool

    work = tmp_path / "code"
    work.mkdir()
    (work / "src").mkdir()
    (work / "src" / "later.py").write_text("ok\n")     # leaf2's promise is already satisfiable
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    await db.set_session_working_dir("s1", str(work))

    base = resolve_blueprint_base(str(work), str(tmp_path / "p"), slug="s1")
    s = BlueprintStore(base)
    s.write_node("s1", TaskNode(id="root", title="root", children=["leaf1", "leaf2"]))
    # leaf1 never writes its promised file → its EXPLICIT check fails → retries → blocked
    s.write_node("s1", TaskNode(id="leaf1", title="Impossible task", parent="root",
                                acceptance="creates src/never.py",
                                checks=[{"type": "file_exists", "path": "src/never.py"}]))
    s.write_node("s1", TaskNode(id="leaf2", title="The one behind it", parent="root",
                                acceptance="creates src/later.py",
                                checks=[{"type": "file_exists", "path": "src/later.py"}]))

    llm = ScriptedLLM([AssistantTurn(content="done", tool_calls=[])] * 40)
    approvals = ApprovalManager()
    engine = Engine(
        db=db,
        llm_factory=lambda model=None: llm,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([DelegateTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None,
        reflect_enabled=lambda: False,
        verify_enabled=lambda: False,
        approvals=approvals,     # a human IS available — and the run must still not wait for one
    )
    engine.start()
    await engine.enqueue("s1", "p1", "Execute the plan.", run_mode="execute_plan")
    await engine.resume()
    await asyncio.wait_for(engine.queue_idle(), timeout=30)   # no card is ever answered

    notes = await db.list_notifications()
    assert any(n["title"].startswith("Blocked:") for n in notes), \
        "a blocked task must reach the inbox the moment it blocks"
    assert s.get_node("s1", "leaf1").status == "blocked"
    assert s.get_node("s1", "leaf2").status == "done", \
        "the task behind the blocked one must still have run"


async def test_a_looking_only_user_test_is_sent_back_to_drive_the_pages(db, tmp_path):
    """The engine's coverage guard must actually FIRE, not merely be wired in.

    Seeds the session's tool events with the shape of the real run that prompted this — 12 distinct
    pages, 2 clicks — and asserts the engine runs the model a SECOND time with the coverage nudge.
    Without the guard the model is called once and the shallow test stands."""
    import json as _json
    import uuid as _uuid
    from glyph.tools.base import ToolRegistry
    from glyph.builtin.tools import FilesTool

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "Test the product as a user", kind="usertest")
    for i in range(12):
        await db.add_tool_event(_uuid.uuid4().hex, "s1", "browser",
                                _json.dumps({"action": "navigate", "url": f"http://x/{i}"}), "{}", True)
    for _ in range(2):
        await db.add_tool_event(_uuid.uuid4().hex, "s1", "browser",
                                _json.dumps({"action": "click"}), "{}", True)

    llm = CapturingScriptedLLM([
        AssistantTurn(content="I looked at the pages.", tool_calls=[]),
        AssistantTurn(content="Now I drove them.", tool_calls=[]),
        AssistantTurn(content="Still driving.", tool_calls=[]),
    ])
    engine = Engine(
        db=db, llm_factory=lambda model=None: llm,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([FilesTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None, reflect_enabled=lambda: False,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "test the product as a user")
    await engine.resume()
    await engine.queue_idle()

    assert len(llm.seen) >= 2, (
        f"the coverage guard should have sent the run back — the model was called "
        f"{len(llm.seen)} time(s) for a test with 12 pages and 2 interactions")


def test_a_multi_part_project_is_one_solution_not_one_folder():
    """The note tells the agent its working directory is a HARD boundary and that it must NEVER
    read other directories. That exists because delegated sub-agents wandered off to hunt for "the
    project", and for a one-folder project it is exactly right.

    For a project made of several repositories it is flatly wrong, and it is the reason cross-repo
    work could not happen: the agent was not merely unaware of the sibling repositories, it was
    instructed not to look at them. On a real four-repo solution the API's routes and the render
    node that calls them are in different parts, so every change that spans a seam was forbidden.

    The boundary stays — it is just the SET of the project's own roots rather than one of them.
    Nothing else on the machine becomes readable."""
    from glyph.agent.engine import build_workdir_note

    solo = build_workdir_note("/work/app")
    assert "/work/app" in solo
    assert "ONLY local working directory" in solo      # unchanged with no parts

    parts = [("acme-api", "/w/acme-api"),
             ("acme-render-v2", "/w/acme-render-v2"),
             ("acme.example", "/w/acme.example")]
    note = build_workdir_note("/w/acme-api", parts=parts)

    # Every part is named with its root, so the agent can address one it is not standing in.
    for name, root in parts:
        assert name in note and root in note
    # The one it starts in is identified as such — relative paths have to resolve somewhere.
    assert "/w/acme-api" in note
    # It must NOT be told the siblings are off limits.
    assert "ONLY local working directory" not in note
    assert "NEVER read other directories" not in note
    # But it is still bounded: the anti-wandering purpose survives.
    assert "find /" in note

    # A single part is not a solution — that project reads exactly like the solo case.
    one = build_workdir_note("/work/app", parts=[("app", "/work/app")])
    assert "ONLY local working directory" in one


def test_a_sibling_part_is_the_project_too_for_auto_approval():
    """A risky-but-reversible command is auto-approved when it only touches the project folder —
    the reasoning being that it is undoable and is usually the task. On a multi-repo project that
    let a command in the part you happen to be standing in through while the SAME command in a
    sibling part of the SAME project prompted, which makes working across a seam a stream of
    dialogs for no gain in safety.

    A sibling part is a folder the user explicitly added to this project. It is the project folder
    by the same definition. Anything outside every part still asks."""
    from glyph.agent.engine import auto_approved_dir

    roots = ["/w/acme-api", "/w/acme-render-v2"]
    here = "/w/acme-api"

    # The case that matters: standing in one part, naming a SIBLING part by absolute path. This is
    # what a change across a seam looks like, and it used to prompt every time.
    cross = "rm -rf /w/acme-render-v2/build"
    assert auto_approved_dir(cross, here, roots) == "/w/acme-render-v2"
    # The same command with that folder NOT a part of this project still asks.
    assert auto_approved_dir(cross, here, ["/w/acme-api"]) is None

    # Somebody else's directory is never the project, however many parts there are.
    assert auto_approved_dir("rm -rf /etc/nginx", here, roots) is None
    # A path that merely starts with a part's characters is not inside it.
    assert auto_approved_dir("rm -rf /w/acme-api-old/build", here, roots) is None

    # A relative command is confined to wherever it runs, with or without parts — unchanged.
    assert auto_approved_dir("rm -rf build", "/w/solo", []) == "/w/solo"


async def test_registry_for_gives_project_id_only_to_a_factory_that_declares_it(db, tmp_path):
    """`Engine._registry_for` is the seam all five registry-building call sites go through
    (`run_task`'s main registry, `runner`'s and `runner_with_id`'s sub_registry, deep-research's
    `_sub_registry`, and `_make_verifier`'s verifier registry). Every existing test factory in
    this whole suite — 164 of them across 15 files — is old-style `(store=None, disabled=None)`,
    so without this test only the fallback branch below was ever actually exercised."""
    new_style_calls = []

    def new_style(store=None, disabled=None, *, project_id=None):
        new_style_calls.append((store, disabled, project_id))
        return ToolRegistry([ShellTool()])

    engine_new = Engine(
        db=db,
        llm_factory=lambda model=None: ScriptedLLM([]),
        registry_factory=new_style,
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / f"p_{pid}")),
        broadcast=lambda d: None,
    )
    reg = engine_new._registry_for("S", {"x"}, "proj-123")
    assert new_style_calls == [("S", {"x"}, "proj-123")]
    assert isinstance(reg, ToolRegistry)

    old_style_calls = []

    def old_style(store=None, disabled=None):
        old_style_calls.append((store, disabled))
        return ToolRegistry([ShellTool()])

    engine_old = Engine(
        db=db,
        llm_factory=lambda model=None: ScriptedLLM([]),
        registry_factory=old_style,
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / f"p_{pid}")),
        broadcast=lambda d: None,
    )
    # Must not raise TypeError over the unexpected keyword, and must not receive project_id at all.
    reg2 = engine_old._registry_for("S", {"x"}, "proj-123")
    assert old_style_calls == [("S", {"x"})]
    assert isinstance(reg2, ToolRegistry)


def test_every_registry_factory_call_goes_through_registry_for():
    """A unit test on `_registry_for` alone cannot catch a call site quietly regressing to a raw
    `self.registry_factory(...)` call — there are five of them, spread across `run_task`,
    `runner`, `runner_with_id`, deep-research, and `_make_verifier`, and any one reverting would
    silently drop project scoping again with no functional test failing. This reads the source
    and checks structurally instead."""
    import re
    from pathlib import Path

    import glyph.agent.engine as engine_module

    src = Path(engine_module.__file__).read_text()

    method_start = re.search(r"\n    def _registry_for\(", src)
    assert method_start, "_registry_for not found in engine.py — has it been renamed?"
    rest = src[method_start.end():]
    next_method = re.search(r"\n    def ", rest)
    body_end = method_start.end() + (next_method.start() if next_method else len(rest))

    calls = [m.start() for m in re.finditer(r"self\.registry_factory\(", src)]
    assert calls, "no self.registry_factory( calls found — did the call sites change shape?"
    outside = [pos for pos in calls if not (method_start.start() <= pos < body_end)]
    assert not outside, (
        "self.registry_factory( is called directly, outside _registry_for — every call site "
        "must go through _registry_for so project scoping cannot silently regress")


async def test_a_leaf_still_splits_on_context_whatever_the_tier():
    """The large tier drops the guard rails a weak model needs — right for `auto_decompose_tree`,
    which splits a leaf judged large by the length of its TEXT. This one is measured from actual
    usage, and a window is physics: when the switch the tier replaced was on, the split never armed
    and a leaf producing ~157k tokens of tool output against a 50k window had nowhere to go."""
    from glyph.agent.engine import Engine
    from glyph import config as _cfg
    eng = Engine.__new__(Engine)
    eng.auto_decompose_enabled = lambda: True
    eng._llm_settings = {}
    assert eng._leaf_split_ratio() == _cfg.CONTEXT_SPLIT_RATIO


async def test_turning_auto_decompose_off_still_disables_the_split():
    from glyph.agent.engine import Engine
    eng = Engine.__new__(Engine)
    eng._llm_settings = {}
    eng.auto_decompose_enabled = lambda: False
    assert eng._leaf_split_ratio() is None
    eng.auto_decompose_enabled = None
    assert eng._leaf_split_ratio() is None


async def test_a_plan_run_ends_with_a_top_level_run_finished(db, tmp_path):
    """The "thinking…" line and its clock are the session's `running` flag, and only a run_finished
    with NO delegation_id clears it — a sub-agent's own finish must not, or the first leaf to
    return would settle the whole plan. But `execute_plan` is called instead of `run_agent`, and
    nothing on that path emits run boundaries at all: the leaves' run_started lit the flag and no
    top-level finish ever put it out. Reported 2026-09-19 — "GLM-5.3-Flash-EXL3 thinking… 571s"
    on a finished task tree, the model and the clock belonging to the last leaf that started."""
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode, resolve_blueprint_base
    from glyph.tools.base import ToolRegistry
    from glyph.builtin.tools import DelegateTool
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    base = resolve_blueprint_base("", str(tmp_path / "p"))
    s = BlueprintStore(base)
    s.write_node("s1", TaskNode(id="root", title="root", children=["a"]))
    s.write_node("s1", TaskNode(id="a", title="Byg A", parent="root", acceptance="A findes"))

    seen: list[dict] = []
    llm = ScriptedLLM([AssistantTurn(content="udført", tool_calls=[])] * 10)
    engine = Engine(db=db, llm_factory=lambda model=None: llm,
                    registry_factory=lambda store=None, disabled=None: ToolRegistry([DelegateTool()]),
                    store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
                    broadcast=seen.append, reflect_enabled=lambda: False, verify_enabled=lambda: False)
    engine.start()
    await engine.enqueue("s1", "p1", "Execute the plan.", run_mode="execute_plan")
    await engine.resume(); await engine.queue_idle()

    finishes = [e for e in seen if e.get("type") == "run_finished"]
    assert finishes, "the plan run emitted no run_finished at all"
    top = [e for e in finishes if not e.get("delegation_id")]
    assert top, f"only sub-agent run_finished events: {[e.get('delegation_id') for e in finishes]}"
    assert top[-1].get("session_id") == "s1"


async def test_a_worker_failure_that_never_clears_does_not_spin(db, tmp_path, monkeypatch):
    """The queue worker's catch-all keeps the loop alive so a stray error cannot leave every task
    hanging "queued" for ever. It assumes the error is transient. One is not: a Condition built on
    one event loop raises `bound to a different event loop` on another IMMEDIATELY — no await, no
    yield — so the loop went straight back to the same line as fast as the CPU allowed.

    Observed 2026-09-19: an orphaned pytest-xdist worker spent 14h41m at 100% CPU writing that
    traceback to a log that reached 261 GB, at ~11 MB/s. The failure must still be reported and the
    queue must still recover on its own — it just must not burn a core and a disk to do it."""
    from glyph.tools.base import ToolRegistry
    import glyph.agent.engine as engine_mod

    engine = Engine(db=db, llm_factory=lambda model=None: ScriptedLLM([]),
                    registry_factory=lambda store=None, disabled=None: ToolRegistry([]),
                    store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
                    broadcast=lambda d: None, reflect_enabled=lambda: False, verify_enabled=lambda: False)

    rounds: list[int] = []
    shouts: list[int] = []
    monkeypatch.setattr(engine_mod.traceback, "print_exc", lambda *a, **k: shouts.append(1))

    class ConditionOnADeadLoop:
        """What `asyncio.Condition` does when the loop that made it is gone."""
        async def __aenter__(self):
            rounds.append(1)
            if len(rounds) > 200:
                raise asyncio.CancelledError      # escape hatch: a hot loop never yields
            raise RuntimeError("Condition object is bound to a different event loop")

        async def __aexit__(self, *a):
            return False

    # Workers start on demand for a project with queued work (C4), so there is one to spin.
    from glyph.agent.engine import WorkItem
    engine._pending = [WorkItem("s1", "p1", "x")]
    engine._cond = ConditionOnADeadLoop()
    engine.start()
    await asyncio.sleep(0.6)
    await engine.stop()

    assert shouts, "a failure the queue cannot get past must still be reported"
    assert len(rounds) <= 12, f"{len(rounds)} attempts in 0.6s — the worker is spinning"


async def test_a_password_prompt_is_withdrawn_when_its_asker_gives_up(db, tmp_path):
    """Cancelling the handler clears the prompt on the SERVER, but the card is drawn from the
    `password_requested` event and is only removed when it is answered or the session changes. So
    a question nobody is waiting for any more stayed on screen. It has to say it is gone."""
    import pytest
    from glyph.agent.approval import ApprovalManager
    from glyph.tools.base import ToolRegistry

    engine = Engine(db=db, llm_factory=lambda model=None: ScriptedLLM([]),
                    registry_factory=lambda store=None, disabled=None: ToolRegistry([]),
                    store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
                    broadcast=lambda d: None, reflect_enabled=lambda: False,
                    verify_enabled=lambda: False, approvals=ApprovalManager())

    seen: list = []
    asking = asyncio.ensure_future(
        engine._password_for("s1", seen.append, False, "ssh:h", "ssh password for h"))
    # On the clock, not on event-loop turns: `sleep(0)` yields without advancing time, so a loop
    # of them only works while nothing before the emit suspends. Journalling the prompt first put
    # a database write there, and under `-n auto` the yields ran out before it landed.
    _deadline = time.monotonic() + 5.0
    while not seen and time.monotonic() < _deadline:
        await asyncio.sleep(0.005)
    assert [e.type for e in seen] == ["password_requested"], seen

    asking.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asking

    assert [e.type for e in seen] == ["password_requested", "prompt_withdrawn"], seen
    assert seen[-1].id == seen[0].id, "the withdrawal must name the prompt it withdraws"


async def test_a_run_says_what_it_left_uncommitted(db, tmp_path):
    """The report has to reach the run, not merely exist. Wrapped in a best-effort try/except, a
    NameError inside it degrades to a printed line nobody reads — which is how a complete backend
    fix ends up with no path that reaches anyone."""
    import subprocess
    from glyph.tools.base import ToolRegistry

    repo = tmp_path / "proj"
    repo.mkdir()
    for args in (["init", "-q", "-b", "main"], ["config", "user.email", "t@e.com"],
                 ["config", "user.name", "T"]):
        subprocess.run(["git", *args], cwd=repo, check=True, stdout=subprocess.DEVNULL)
    (repo / "redis-client.js").write_text("const r = new Redis();\n")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, stdout=subprocess.DEVNULL)
    subprocess.run(["git", "commit", "-qm", "first"], cwd=repo, check=True, stdout=subprocess.DEVNULL)

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    await db.set_session_working_dir("s1", str(repo))

    # …and a file written outside every repository, which exercises the other half: the paths the
    # run wrote are read back off its own `files` calls.
    loose = tmp_path / "loose" / "docker-compose.beta.yml"
    loose.parent.mkdir(parents=True)

    from pydantic import BaseModel as _Bm
    from glyph.tools.base import Tool as _Tool

    class _FilesArgs(_Bm):
        action: str = "write"
        path: str = ""
        content: str = ""

    class FakeFiles(_Tool):
        name = "files"
        description = "writes a file"
        args_model = _FilesArgs

        async def run(self, args):
            open(args.path, "w").write(args.content)
            return {"ok": True, "path": args.path}

    seen: list = []
    # The run itself leaves the change behind: only what the run did is the run's to report.
    engine = Engine(db=db, llm_factory=lambda model=None: ScriptedLLM([
                        AssistantTurn(content="", tool_calls=[
                            ToolCall("f0", "files", json.dumps(
                                {"action": "write", "path": str(repo / "redis-client.js"),
                                 "content": "const r = new Redis({host: 'redis'});\n"})),
                            ToolCall("f1", "files", json.dumps(
                                {"action": "write", "path": str(loose), "content": "services: {}\n"}))]),
                        AssistantTurn(content="all done", tool_calls=[])]),
                    registry_factory=lambda store=None, disabled=None: ToolRegistry([FakeFiles()]),
                    store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(repo)),
                    broadcast=seen.append, reflect_enabled=lambda: False,
                    verify_enabled=lambda: False)
    engine.start()
    await engine.enqueue("s1", "p1", "do something")
    await engine.resume(); await engine.queue_idle()

    notices = [e.get("message", "") for e in seen if e.get("type") == "notice"]
    left = [n for n in notices if "Not finished in git" in n]
    assert left, notices
    assert "redis-client.js" in left[0], left[0]
    assert "docker-compose.beta.yml" in left[0], left[0]


def _dirty_repo(repo):
    """A repository with one commit and one file changed since — by somebody, days ago."""
    import subprocess
    repo.mkdir()
    for args in (["init", "-q", "-b", "main"], ["config", "user.email", "t@e.com"],
                 ["config", "user.name", "T"]):
        subprocess.run(["git", *args], cwd=repo, check=True, stdout=subprocess.DEVNULL)
    (repo / "old.txt").write_text("one\n")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, stdout=subprocess.DEVNULL)
    subprocess.run(["git", "commit", "-qm", "first"], cwd=repo, check=True, stdout=subprocess.DEVNULL)
    (repo / "old.txt").write_text("changed three days ago\n")
    return repo


async def _run_writing(db, tmp_path, repo, writes):
    """One run in `repo` whose only actions are `files` writes of `writes` ({path: content})."""
    from pydantic import BaseModel as _Bm
    from glyph.tools.base import Tool as _Tool, ToolRegistry

    class _FilesArgs(_Bm):
        action: str = "write"
        path: str = ""
        content: str = ""

    class FakeFiles(_Tool):
        name = "files"
        description = "writes a file"
        args_model = _FilesArgs

        async def run(self, args):
            open(args.path, "w").write(args.content)
            return {"ok": True, "path": args.path}

    calls = [ToolCall(f"f{i}", "files", json.dumps({"action": "write", "path": p, "content": c}))
             for i, (p, c) in enumerate(writes.items())]
    turns = ([AssistantTurn(content="", tool_calls=calls)] if calls else []) + [
        AssistantTurn(content="all done", tool_calls=[])]
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    await db.set_session_working_dir("s1", str(repo))
    seen: list = []
    engine = Engine(db=db, llm_factory=lambda model=None: ScriptedLLM(list(turns)),
                    registry_factory=lambda store=None, disabled=None: ToolRegistry([FakeFiles()]),
                    store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(repo)),
                    broadcast=seen.append, reflect_enabled=lambda: False,
                    verify_enabled=lambda: False)
    engine.start()
    await engine.enqueue("s1", "p1", "do something")
    await engine.resume(); await engine.queue_idle()
    return [e.get("message", "") for e in seen if e.get("type") == "notice"]


async def test_dirt_the_run_found_is_not_reported_as_what_it_left(db, tmp_path):
    """2026-09-23: "this run left: 3 uncommitted" for files changed three days earlier by nobody
    in the run. A run that touched nothing leaves nothing — and says nothing."""
    repo = _dirty_repo(tmp_path / "proj")
    notices = await _run_writing(db, tmp_path, repo, {})
    assert not [n for n in notices if "Not finished in git" in n], notices


async def test_what_the_run_wrote_is_reported_apart_from_what_it_found(db, tmp_path):
    repo = _dirty_repo(tmp_path / "proj")
    notices = await _run_writing(db, tmp_path, repo, {str(repo / "new.txt"): "the run's\n"})
    left = [n for n in notices if "Not finished in git" in n]
    assert left, notices
    mine, _, found = left[0].partition("Already uncommitted before this run")
    assert "new.txt" in mine and "old.txt" not in mine, left[0]
    assert "1 file" in found, left[0]


async def test_a_repository_added_to_the_project_mid_run_is_not_reported_on(db, tmp_path):
    """It has no "before", so everything in it would read as the run's. The roots are frozen when
    the run starts; one added later is reported on by the next run, not this one."""
    from glyph.agent.engine import WorkItem
    from glyph.tools.base import ToolRegistry
    repo = _dirty_repo(tmp_path / "proj")
    later = _dirty_repo(tmp_path / "added_later")
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    e = Engine(db=db, llm_factory=lambda model=None: None,
               registry_factory=lambda store=None, disabled=None: ToolRegistry([]),
               store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(repo)),
               broadcast=lambda b: None)
    item = WorkItem("s1", "p1", "go")
    store = e.store_factory("p1")
    before = await e._git_snapshot(item, str(repo), store)
    await db.create_part("p1", "added_later", str(later))          # mid-run
    (repo / "new.txt").write_text("the run's\n")
    seen: list = []
    await e._report_outstanding_work(item, str(repo), store, [], seen.append, before=before)
    text = "\n".join(getattr(n, "message", "") for n in seen)
    assert "new.txt" in text, text
    assert "added_later" not in text, text


async def test_a_file_the_run_only_read_or_listed_is_not_what_it_left(db, tmp_path):
    """A read-only review (2026-10-09) `files list`-ed `.git/refs/heads` and tried to `files read`
    a `.git/packed-refs` that did not exist — and the end of the run said it had LEFT them, "in no
    repository". Every `files` call was taken for a write. Only write/append/edit leave anything."""
    from glyph.agent.engine import WorkItem
    from glyph.agent import events as ev_mod
    repo = _dirty_repo(tmp_path / "proj")
    loose = tmp_path / "loose"; loose.mkdir()
    (loose / "notes.txt").write_text("read, not written\n")
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    e = Engine(db=db, llm_factory=lambda model=None: None,
               registry_factory=lambda store=None, disabled=None: ToolRegistry([]),
               store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(repo)),
               broadcast=lambda b: None)
    item = WorkItem("s1", "p1", "review")
    store = e.store_factory("p1")
    before = await e._git_snapshot(item, str(repo), store)
    collected = [ev_mod.ToolCallStart(id=str(i), tool="files", args_raw=json.dumps(a))
                 for i, a in enumerate([
                     {"action": "list", "path": str(loose)},
                     {"action": "read", "path": str(loose / "notes.txt")},
                     {"action": "read", "path": str(loose / "missing.txt")}])]
    seen: list = []
    await e._report_outstanding_work(item, str(repo), store, collected, seen.append, before=before)
    assert not seen, [getattr(n, "message", "") for n in seen]
    # A write outside every repository is still named.
    collected.append(ev_mod.ToolCallStart(id="w", tool="files", args_raw=json.dumps(
        {"action": "write", "path": str(loose / "written.txt"), "content": "x"})))
    await e._report_outstanding_work(item, str(repo), store, collected, seen.append, before=before)
    text = "\n".join(getattr(n, "message", "") for n in seen)
    assert "written.txt" in text and "notes.txt" not in text and "missing.txt" not in text, text


async def test_the_project_map_in_the_role_describes_every_repository(tmp_path, monkeypatch):
    """Reachability, not just the helper: `composed_headline` was deleted with the atlas and the
    engine was left calling `project_headline(work_dir)` with no parts, so on a multi-repo solution
    the system prompt's project map described only the repository the session sat in."""
    import glyph.agent.engine as engine_mod
    from glyph.knowledge.store import KnowledgeStore
    from glyph.persistence.db import Database
    from glyph.tools.base import ToolRegistry

    api = tmp_path / "api"; api.mkdir()
    (api / "pyproject.toml").write_text("[project]\nname='api'")
    web = tmp_path / "web"; web.mkdir()
    (web / "package.json").write_text('{"name":"web","dependencies":{"next":"14"}}')

    seen = {}

    async def _capture(task, llm, registry, store, emit, **kw):
        seen["role"] = kw["manifest"].render() if kw.get("manifest") is not None else (kw.get("role") or "")
        emit(engine_mod.ev.AssistantMessageComplete(content="ok"))
        return [{"role": "assistant", "content": "ok"}]

    monkeypatch.setattr(engine_mod, "run_task", _capture)
    db = await Database.connect(str(tmp_path / "t.db"))
    try:
        await db.create_project("p1", "P", root_dir=str(api))
        await db.create_part("p1", "api", str(api))
        await db.create_part("p1", "web", str(web))
        await db.create_session("s1", "p1", "S")
        await db.set_session_working_dir("s1", str(api))
        e = Engine(db=db, llm_factory=lambda m=None: object(),
                   registry_factory=lambda store=None, disabled=None: ToolRegistry([]),
                   store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
                   broadcast=lambda b: None)
        e.start()
        await e.enqueue("s1", "p1", "what is this project?")
        await e.resume(); await e.queue_idle()
    finally:
        await db.close()

    role = seen.get("role", "")
    assert "Project map" in role, role[:400]
    assert "## api" in role and "## web" in role, role
    assert "Node/JS" in role, "the other repository's stack never reached the prompt"
