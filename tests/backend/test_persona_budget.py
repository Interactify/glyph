"""The persona on a budget: a core that applies to every run, and guidance that travels with its tool.

Measured 2026-09-24: SYSTEM_PERSONA was ≈2,550 tokens, and 974 of them were a prose list of tools —
most of which a top-level run can no longer even see (tools are on demand: `find_tool`). Guidance
about a tool now lives in that tool's description, so it arrives exactly when the tool is exposed
and costs nothing when it is not (docs/harness.md, laws 1 and 8; "Anything that 'helps' by adding to
every prompt").
"""
import re
from pathlib import Path

from glyph.agent.persona import SYSTEM_PERSONA

ENGINE = Path(__file__).resolve().parents[2] / "backend" / "glyph" / "agent" / "engine.py"



def test_the_persona_costs_at_most_700_tokens():
    assert len(SYSTEM_PERSONA) // 4 <= 700, len(SYSTEM_PERSONA) // 4


def test_the_persona_has_no_tool_list():
    assert "You have these tools" not in SYSTEM_PERSONA
    assert "\n- shell:" not in SYSTEM_PERSONA and "\n- preview:" not in SYSTEM_PERSONA


def _named_tools(text: str, universe: set[str]) -> set[str]:
    """The tools `text` names: any tool name in backticks, and any name that cannot be an ordinary
    word (it contains an underscore) wherever it appears."""
    ticked = set(re.findall(r"`([a-z_]+)`", text)) & universe
    bare = {n for n in universe if "_" in n and re.search(rf"\b{n}\b", text)}
    return ticked | bare


def test_the_persona_names_no_tool_outside_any_runs_core():
    """Every run shares the persona — the main chat, a delegated sub-agent, a plan leaf, a research
    sub-question, the verifier — and a tool it names that a run cannot see is a call that run makes
    and fails on (a plan leaf told to call plan_project instead of doing its task). So for each core
    the persona names nothing outside it but `find_tool`, the one way to everything else."""
    from glyph.agent.engine import SUB_AGENT_CORE, TOP_LEVEL_CORE, VERIFIER_CORE
    from glyph.server import build_registry
    universe = set(build_registry().names()) | {"find_tool"}
    assert {"plan_project", "clarify", "delegate", "remember", "search"} <= universe
    named = _named_tools(SYSTEM_PERSONA, universe)
    for core in (TOP_LEVEL_CORE, SUB_AGENT_CORE, VERIFIER_CORE):
        outside = named - set(core) - {"find_tool"}
        assert not outside, (sorted(core), outside)
    assert "`find_tool`" in SYSTEM_PERSONA        # the one way to reach everything else
    assert "your tool list shows what you have" in SYSTEM_PERSONA.lower()


def test_the_persona_keeps_the_rules_every_run_needs():
    low = SYSTEM_PERSONA.lower()
    assert "calling a tool" in low or "call a tool" in low           # doing = a tool call
    assert "no tool call ends the task" in low                        # a text reply ends the task
    assert "no tool" in low and "returned" in low                     # never claim what no tool returned
    assert "diagnosis" in low and "finding is the job" in low          # fix vs report-only
    assert "ask until you could explain it back" in low               # scoping is the slow place
    assert "planning a whole project happens when the person asks" in low
    assert "search the web before guessing any url" in low           # browser-only runs too
    assert "remember something" in low and "always/never" in low     # when to save a rule
    assert "cannot be undone" in low or "irreversible" in low
    assert "language" in low


def test_it_never_asks_what_the_request_already_answered():
    """Measured 2026-09-24 (GLM, phase-0 code): told "do not change code … propose a task list but do
    not start on it", a run wrote the tree and then asked with `clarify` "shall I start task 01
    now?" — and blocked 27 minutes on a question the request had already answered."""
    low = SYSTEM_PERSONA.lower()
    assert "already answered" in low
    assert "said not to start" in low


def test_the_shell_carries_sudo_background_and_ssh():
    from glyph.tools.shell import ShellTool
    d = ShellTool.description
    assert "sudo" in d and "`&`" in d                                 # a trailing & is tracked now
    assert "never" in d.lower() and "can't" in d                      # never say you can't sudo
    assert "background=true" in d
    low = d.lower()
    assert "ssh" in low and "absolute" in low and "cd " in low and "server" in low


def test_the_delegate_carries_the_orchestrator_directive():
    import json
    from glyph.builtin.tools import DelegateTool
    d = DelegateTool.description
    assert "playbook" in d
    assert "yourself" in d                                            # small tasks stay inline
    assert "compile" in d.lower()
    schema = json.dumps(DelegateTool().json_schema())                  # the playbooks, named once
    assert all(p in schema for p in ("implement", "research", "review", "design"))


def test_the_scope_phase_asks_one_question_at_a_time_and_never_invents():
    from glyph.agent.plan_phases import LEDGER_SCOPE_INSTRUCTION, SCOPE_INSTRUCTION
    assert "ONE question at a time" in SCOPE_INSTRUCTION
    assert "did not give you" in SCOPE_INSTRUCTION and "scope_set" in SCOPE_INSTRUCTION
    assert "seven scope answers" in SCOPE_INSTRUCTION                 # why the rule exists
    assert "multi" in SCOPE_INSTRUCTION
    assert "explain the project back" in SCOPE_INSTRUCTION
    assert "did not give you" in LEDGER_SCOPE_INSTRUCTION
    assert "explain the whole project back" in LEDGER_SCOPE_INSTRUCTION


def test_moved_tool_guidance_lives_in_the_tool():
    from glyph.builtin.plan_chat_tools import PlanProjectTool, SetPhaseStopsTool
    from glyph.builtin.tools import ClarifyTool, TaskWriteTool
    from glyph.tools.browser import BrowserTool
    from glyph.tools.preview import PreviewTool
    from glyph.tools.search import SearchTool
    assert "never guess" in SearchTool.description.lower()
    assert "before you click or type" in BrowserTool.description
    assert "a person" in BrowserTool.description
    assert "before you say it works" in PreviewTool.description
    assert "green test" in PreviewTool.description
    assert "PAUSES" in ClarifyTool.description and "escalate" in ClarifyTool.description
    assert "ONE way to plan" in PlanProjectTool.description
    assert "plan_run" in PlanProjectTool.description
    assert "plan_run" in SetPhaseStopsTool.description
    assert "zero-padded" in TaskWriteTool.description and "agree" in TaskWriteTool.description


def test_the_engine_composes_no_remote_ssh_or_orchestrator_contributor():
    src = ENGINE.read_text()
    assert 'add("remote_ssh"' not in src and "REMOTE_SSH_NOTE" not in src
    assert 'add("orchestrator"' not in src and "_ORCHESTRATOR_DIRECTIVE" not in src
    assert 'manifest.add("deep_research"' in src


def test_each_sentence_is_billed_once_per_turn():
    """A top-level turn carries the persona AND the core tools' descriptions: a sentence in both is
    paid twice. Tool-specific → the tool; every run → the persona."""
    from glyph.builtin.plan_chat_tools import PlanProjectTool
    from glyph.builtin.tools import ClarifyTool
    assert "ENDS the task" in SYSTEM_PERSONA and "ENDS the task" not in ClarifyTool.description
    assert "larger than one change" not in PlanProjectTool.description
    assert "larger than one change" not in SYSTEM_PERSONA


def test_plan_project_is_triggered_by_the_person_asking_not_by_the_size_of_the_work():
    """"Fix these three bugs" is work to do, not a planning interview — and plan_project's `quote`
    must be words the person said, which a run nobody asked to plan would have to invent."""
    from glyph.builtin import builtin_tools
    from glyph.builtin.plan_chat_tools import PlanProjectTool
    assert PlanProjectTool.description.startswith("When the person asks for a plan")
    meta = next(m for m, _ in builtin_tools() if m.name == "plan_project")
    assert meta.description.startswith("When the person asks for a plan")


async def test_plan_mode_tells_the_run_to_fetch_the_read_only_tools_it_names(tmp_path):
    """Read off the prompt a plan-mode run is actually given, not the engine's source."""
    from glyph.agent.engine import Engine
    from glyph.agent.llm import AssistantTurn
    from glyph.knowledge.store import KnowledgeStore
    from glyph.persistence.db import Database
    from glyph.tools.base import ToolRegistry

    class _Cap:
        def __init__(self):
            self.systems = []

        async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
            self.systems.append(next((m["content"] for m in messages if m["role"] == "system"), ""))
            return AssistantTurn(content="done", tool_calls=[])

    db = await Database.connect(str(tmp_path / "t.db"))
    try:
        await db.create_project("p1", "P")
        await db.create_session("s1", "p1", "S")
        await db.set_plan_mode("s1", True)
        llm = _Cap()
        eng = Engine(db=db, llm_factory=lambda model=None: llm,
                     registry_factory=lambda store=None, disabled=None: ToolRegistry([]),
                     store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
                     broadcast=lambda d: None, reflect_enabled=lambda: False, verify_enabled=lambda: False)
        eng.start()
        await eng.enqueue("s1", "p1", "plan the refactor")
        await eng.resume()
        await eng.queue_idle()
    finally:
        await db.close()
    system = llm.systems[0]
    assert "PLAN MODE is active" in system
    plan_mode = system[system.index("PLAN MODE is active"):]
    assert "`find_tool`" in plan_mode.split("\n\n", 1)[0]


class _Recorder:
    """Answers a deep-research run in script order and records every message list it was given."""

    def __init__(self, turns):
        self.turns, self.seen = list(turns), []

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        from glyph.agent.llm import AssistantTurn
        self.seen.append(messages)
        return self.turns.pop(0) if self.turns else AssistantTurn("", [])


async def test_the_deep_research_note_reaches_the_research_run(tmp_path):
    """The persona's "Deep research mode" line reached every run of every kind. It is the
    deep-research run's own contributor now, carried to the decomposer and each researcher by the
    run's context block."""
    from glyph.agent.engine import DEEP_RESEARCH_NOTE, Engine
    from glyph.agent.llm import AssistantTurn
    from glyph.knowledge.store import KnowledgeStore
    from glyph.persistence.db import Database
    from glyph.tools.base import ToolRegistry
    from glyph.tools.checklist import ChecklistTool

    assert DEEP_RESEARCH_NOTE not in SYSTEM_PERSONA and "Deep research" not in SYSTEM_PERSONA
    db = await Database.connect(str(tmp_path / "t.db"))
    try:
        await db.create_project("p1", "P")
        await db.create_session("s1", "p1", "S")
        llm = _Recorder([
            AssistantTurn("only-one-question", []),                   # _decompose
            AssistantTurn("finding (http://a)", []),                  # the researcher
            AssistantTurn("## Resumé\nx\n## Kilder\n- http://a", []), # _synthesize
            AssistantTurn("", []),                                    # _gaps -> none
        ])
        eng = Engine(db=db, llm_factory=lambda model=None: llm,
                     registry_factory=lambda store=None, disabled=None: ToolRegistry([ChecklistTool()]),
                     store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
                     broadcast=lambda d: None, reflect_enabled=lambda: False)
        eng.start()
        await eng.enqueue("s1", "p1", "research a topic", deep_research=True, depth="hurtig")
        await eng.resume()
        await eng.queue_idle()
    finally:
        await db.close()
    texts = [" ".join(str(m.get("content")) for m in msgs) for msgs in llm.seen]
    assert DEEP_RESEARCH_NOTE in texts[0]            # the decomposer
    assert DEEP_RESEARCH_NOTE in texts[1]            # the researcher's task
