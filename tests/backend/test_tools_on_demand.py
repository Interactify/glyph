"""Tools on demand: a small core, evidence, and `find_tool` — the rest on request.

Measured before this: a plain run exposed 46 tool schemas, ~10,670 tokens, before the person's
first word. A run now starts with a core of a handful of tools; what the run's own evidence says it
needs (a project-build phase, a Godot project, a delegated research playbook, a truncated result) is
exposed before the turn that needs it, and anything else is one `find_tool` call away.
"""
from __future__ import annotations

import json

import pytest_asyncio
from pydantic import BaseModel

from glyph.agent.engine import SUB_AGENT_CORE, TOP_LEVEL_CORE, Engine, expose_core
from glyph.agent.llm import AssistantTurn, ToolCall
from glyph.agent.loop import run_agent
from glyph.builtin.tools import ClarifyTool, DelegateTool, FilesTool, FindToolTool
from glyph.knowledge.store import KnowledgeStore
from glyph.persistence.db import Database
from glyph.tools.base import Tool, ToolRegistry
from glyph.tools.shell import ShellTool


class _Args(BaseModel):
    text: str = ""


class _Stub(Tool):
    """A named tool that answers with a big or small payload — enough to stand in for an
    integration without launching one."""

    args_model = _Args

    def __init__(self, name: str, description: str = "", payload: str = "ok"):
        self.name = name
        self.description = description or name
        self.payload = payload
        self.calls = 0

    async def run(self, args):
        self.calls += 1
        return {"ok": True, "out": self.payload}


class _Recording:
    """Records the tool names offered on each call and returns scripted turns."""

    def __init__(self, turns):
        self.turns = list(turns)
        self.tools_seen: list[set[str]] = []
        self.tool_lists: list[list[dict]] = []
        self.messages_seen: list[list[dict]] = []

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        self.tools_seen.append({t["function"]["name"] for t in (tools or [])})
        self.tool_lists.append(list(tools or []))
        self.messages_seen.append([dict(m) for m in messages])
        return self.turns.pop(0) if self.turns else AssistantTurn(content="done", tool_calls=[])


class _ByRun(_Recording):
    """The orchestrator and its sub-agent each from their own script, told apart by who asks (the
    sub-agent's first user message is its task): a delegate returns at once (background, 9/10), so
    their calls interleave and order no longer says which is which."""

    def __init__(self, main_turns, sub_task, sub_turns=()):
        super().__init__(main_turns)
        self.sub_task, self.sub_turns = sub_task, list(sub_turns)
        self.main_tools: list[set[str]] = []
        self.main_messages: list[list[dict]] = []
        self.sub_tools: list[set[str]] = []

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        names = {t["function"]["name"] for t in (tools or [])}
        first = str(next((m.get("content", "") for m in messages if m.get("role") == "user"), "")).strip()
        if first == self.sub_task:
            self.sub_tools.append(names)
            return self.sub_turns.pop(0) if self.sub_turns else AssistantTurn(content="done", tool_calls=[])
        self.main_tools.append(names)
        self.main_messages.append([dict(m) for m in messages])
        return self.turns.pop(0) if self.turns else AssistantTurn(content="done", tool_calls=[])


def _exposed(reg) -> set[str]:
    return {s["function"]["name"] for s in reg.schemas()}


def _call(cid, name, args):
    return AssistantTurn(content="", tool_calls=[ToolCall(id=cid, name=name, arguments=json.dumps(args))])


# ---- the registry --------------------------------------------------------------------------------

def test_a_registry_without_a_core_exposes_everything_as_before():
    reg = ToolRegistry([_Stub("files"), _Stub("github")])
    assert _exposed(reg) == {"files", "github"}
    assert reg.hidden() == []


def test_a_core_hides_the_rest_but_get_still_returns_it():
    reg = ToolRegistry([_Stub("files"), _Stub("github"), _Stub("browser")], core={"files", "absent"})
    assert _exposed(reg) == {"files"}                     # an absent core name is not an error
    assert {t.name for t in reg.hidden()} == {"github", "browser"}
    assert reg.get("github") is not None                  # hidden, still dispatchable
    rev = reg.revision
    assert reg.activate_tools(["github", "files", "nope"]) == ["github"]   # only newly exposed
    assert reg.revision == rev + 1
    assert reg.activate_tools(["github"]) == [] and reg.revision == rev + 1  # no change, no bump


def test_a_tool_registered_after_the_core_is_exposed():
    # A tool added for one run (diagnose's save_orientation) is added because that run needs it.
    reg = ToolRegistry([_Stub("files"), _Stub("github")], core={"files"})
    reg.register(_Stub("save_orientation"))
    assert _exposed(reg) == {"files", "save_orientation"}


# ---- (a) the top-level core ----------------------------------------------------------------------

def test_a_the_real_registry_with_the_top_level_core_exposes_exactly_four(monkeypatch):
    from glyph import server
    monkeypatch.setattr(server, "mcp_manager", None)
    reg = expose_core(server.build_registry(None), TOP_LEVEL_CORE)
    assert _exposed(reg) == {"files", "shell", "find_tool", "clarify"}
    assert len(reg.schemas()) == 4
    # …and nothing was dropped: every other tool is one find_tool away, by name in its description
    desc = reg.get("find_tool").description
    for name in ("browser", "search", "github", "python", "recall", "task_write"):
        assert name in desc


def test_find_tools_description_names_hidden_tools_only_and_shrinks():
    reg = expose_core(ToolRegistry([_Stub("files"), _Stub("browser", "Control a real web browser"),
                                    _Stub("github")]), {"files", "find_tool"})
    ft = reg.get("find_tool")
    assert "browser" in ft.description and "github" in ft.description
    assert "Control a real web browser" not in ft.description     # names, never schemas
    reg.activate_tools(["browser"])
    assert "browser" not in ft.description.split("request:")[-1]


# ---- (b) find_tool -------------------------------------------------------------------------------

async def test_b_find_tool_exposes_browser_for_opening_a_web_page(monkeypatch):
    from glyph import server
    monkeypatch.setattr(server, "mcp_manager", None)
    reg = expose_core(server.build_registry(None), TOP_LEVEL_CORE)
    ft = reg.get("find_tool")
    out = await ft.run(ft.args_model(query="open a web page"))
    assert out["ok"] is True
    loaded = [x["name"] for x in out["loaded"]]
    assert "browser" in loaded and len(loaded) <= 4
    assert "github" not in loaded                 # an incidental word is not a match
    assert all(set(x) == {"name", "description"} for x in out["loaded"])
    assert "browser" in _exposed(reg)


async def test_find_tool_prefers_a_name_hit_over_incidental_description_words(monkeypatch):
    from glyph import server
    monkeypatch.setattr(server, "mcp_manager", None)
    reg = expose_core(server.build_registry(None), TOP_LEVEL_CORE)
    ft = reg.get("find_tool")
    out = await ft.run(ft.args_model(query="find code in the project"))
    loaded = [x["name"] for x in out["loaded"]]
    assert "code_search" in loaded
    assert "browser" not in loaded and "propose_improvements" not in loaded


async def test_find_tool_with_no_match_lists_what_is_available():
    reg = expose_core(ToolRegistry([_Stub("files"), _Stub("github", "Work with GitHub issues")]),
                      {"files", "find_tool"})
    ft = reg.get("find_tool")
    out = await ft.run(ft.args_model(query="zzzz qqqq"))
    assert out["ok"] is False and out["available"] == [
        {"name": "github", "description": "Work with GitHub issues"}]
    assert _exposed(reg) == {"files", "find_tool"}


def test_a_plan_says_what_it_is_in_its_first_sentence():
    """A miss lists each tool by its first sentence (2026-10-14: with names only, "opret alle
    opgaverne" after a review picked task_write — a plan Glyph executes — over the work list)."""
    from glyph.builtin.tools import TaskWriteTool, _first_sentence
    plan = _first_sentence(TaskWriteTool().description)
    assert "carry out" in plan
    # The work list (propose_improvements) went with the Improve tab: never point at a tool a run
    # cannot reach (2026-11-28).
    assert "propose_improvements" not in TaskWriteTool().description


async def test_find_tool_cannot_reach_a_disabled_tool(monkeypatch):
    # Disabled tools are not in the registry at all, so there is nothing for find_tool to expose.
    from glyph import server
    monkeypatch.setattr(server, "mcp_manager", None)
    reg = expose_core(server.build_registry(None, {"browser"}), TOP_LEVEL_CORE)
    ft = reg.get("find_tool")
    out = await ft.run(ft.args_model(query="open a web page"))
    assert "browser" not in [x["name"] for x in out.get("loaded", [])]
    assert "browser" not in _exposed(reg) and reg.get("browser") is None
    assert "browser" not in ft.description


# ---- (c) a hidden tool called by name ------------------------------------------------------------

async def test_c_a_hidden_tool_called_by_name_is_dispatched_and_exposed_from_then_on():
    gh = _Stub("github")
    reg = expose_core(ToolRegistry([FilesTool(), gh]), {"files", "find_tool"})
    llm = _Recording([_call("c1", "github", {"text": "x"}), AssistantTurn(content="done", tool_calls=[])])
    await run_agent("x", llm, reg, lambda e: None, verify_before_done=False)
    assert gh.calls == 1                        # dispatched although it was not offered
    assert "github" not in llm.tools_seen[0]
    assert "github" in llm.tools_seen[1]        # and offered from the next turn on


# ---- (d) strict grammar sees what find_tool exposed ----------------------------------------------

async def test_d_a_tool_found_by_find_tool_is_in_the_next_turns_grammar():
    from glyph.agent.constrained import build_toolcall_schema

    def grammar_tools(tools):
        return {b["properties"]["tool"]["const"] for b in build_toolcall_schema(tools)["oneOf"]
                if "tool" in b.get("properties", {})}

    reg = expose_core(ToolRegistry([FilesTool(), _Stub("browser", "Control a real web browser: open a url, read the page")]),
                      {"files", "find_tool"})
    llm = _Recording([_call("c1", "find_tool", {"query": "open a web page"}),
                      AssistantTurn(content="done", tool_calls=[])])
    await run_agent("x", llm, reg, lambda e: None, verify_before_done=False)
    assert "browser" not in grammar_tools(llm.tool_lists[0])
    assert "browser" in grammar_tools(llm.tool_lists[1])


# ---- (e) a delegated research sub-agent starts with its playbook's tools --------------------------

@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    try:
        yield d
    finally:
        await d.close()


async def test_e_a_research_sub_agent_starts_with_search_and_browser(db, tmp_path):
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))
    llm = _ByRun([_call("c1", "delegate", {"task": "find the opening hours", "playbook": "research"})],
                 sub_task="find the opening hours")

    def factory(store=None, disabled=None):
        return ToolRegistry([FilesTool(), ShellTool(), DelegateTool(), ClarifyTool(),
                             _Stub("search", "Search the web"), _Stub("browser", "A web browser"),
                             _Stub("python")])

    eng = Engine(db=db, llm_factory=lambda model=None: llm, registry_factory=factory,
                 store_factory=lambda pid: store, broadcast=lambda e: None,
                 reflect_enabled=lambda: False, verify_enabled=lambda: False)
    eng.start()
    await eng.enqueue("s1", "p1", "what are the hours")
    await eng.resume()
    await eng.queue_idle()

    main, sub = llm.main_tools[0], llm.sub_tools[0]
    assert {"search", "browser", "python"}.isdisjoint(main)
    assert {"search", "browser"} <= sub
    assert "python" not in sub and "delegate" not in sub
    # research is a read-only playbook: its sub-agent has the core minus the shell, which can write
    # (engine.READ_ONLY_SUB_AGENT_TOOLS) — and so may run beside other read-only ones
    assert sub >= set(SUB_AGENT_CORE) - {"shell"}
    assert "shell" not in sub


# ---- (f) a truncation exposes recall -------------------------------------------------------------

async def test_f_the_first_truncated_result_exposes_recall_and_says_how_to_use_it():
    from glyph.builtin.tools import RecallTool
    big = _Stub("dump", payload="x" * 20_000)
    reg = expose_core(ToolRegistry([FilesTool(), big, RecallTool()]), {"files", "dump", "find_tool"})
    llm = _Recording([_call("c1", "dump", {"text": "a"}), _call("c2", "dump", {"text": "b"}),
                      AssistantTurn(content="done", tool_calls=[])])
    await run_agent("x", llm, reg, lambda e: None, verify_before_done=False, context_limit=8192)
    from glyph.agent.loop import RECALL_NOTE
    assert "recall" not in llm.tools_seen[0]
    assert "recall" in llm.tools_seen[1]
    # the hint arrives as a note at that moment — the system prompt is not re-rendered
    assert RECALL_NOTE not in llm.messages_seen[0][0]["content"]
    assert RECALL_NOTE not in llm.messages_seen[1][0]["content"]
    said = "[Glyph · recall_note]\n" + RECALL_NOTE    # a behaviour says its name (behaviours.py)
    assert [m["content"] for m in llm.messages_seen[1]].count(said) == 1
    # and only once for the whole run, however many results are cut
    assert [m["content"] for m in llm.messages_seen[2]].count(said) == 1


async def test_a_run_that_never_truncates_never_exposes_recall():
    from glyph.builtin.tools import RecallTool
    reg = expose_core(ToolRegistry([FilesTool(), _Stub("dump"), RecallTool()]), {"files", "dump", "find_tool"})
    llm = _Recording([_call("c1", "dump", {"text": "a"}), AssistantTurn(content="done", tool_calls=[])])
    await run_agent("x", llm, reg, lambda e: None, verify_before_done=False, context_limit=8192)
    assert all("recall" not in s for s in llm.tools_seen)


def test_find_tool_is_the_kernel_tool_every_core_names():
    assert "find_tool" in TOP_LEVEL_CORE and "find_tool" in SUB_AGENT_CORE
    assert FindToolTool.name == "find_tool"


# ---- evidence the engine reads before the first turn ---------------------------------------------

async def _run_main(db, tmp_path, store, *, work=None, kind="normal", plan_mode=False, text="hello"):
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S", kind=kind)
    if work is not None:
        await db.set_session_working_dir("s1", str(work))
    if plan_mode:
        await db.set_plan_mode("s1", True)
    llm = _Recording([])
    seen: list[dict] = []

    def factory(store=None, disabled=None):
        from glyph.builtin import builtin_tools
        from glyph.tools.remember import RememberTool
        tools = [f() for _m, f in builtin_tools()] + [ShellTool(), RememberTool(),
                                                      _Stub("search", "Search the web"),
                                                      _Stub("mcp_search"), _Stub("mcp_call")]
        return ToolRegistry([t for t in tools if t.name not in (disabled or set())])

    eng = Engine(db=db, llm_factory=lambda model=None: llm, registry_factory=factory,
                 store_factory=lambda pid: store, broadcast=seen.append,
                 reflect_enabled=lambda: False, verify_enabled=lambda: False)
    eng.start()
    await eng.enqueue("s1", "p1", text)
    await eng.resume()
    await eng.queue_idle()
    bill = next(d for d in seen if d.get("type") == "context_usage")["bill"]
    return llm.tools_seen[0], [r["name"] for r in bill]


async def test_a_plain_run_is_shown_the_core_and_no_hints_for_what_it_lacks(db, tmp_path):
    # A default install: Glyph's own ~33 built-in skills are in the store, and they alone are not
    # evidence — `skills` stays one find_tool away.
    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))
    assert store.list_skills() and all(s.tier == "builtin" for s in store.list_skills())
    shown, bill = await _run_main(db, tmp_path, store)
    assert shown == set(TOP_LEVEL_CORE)
    assert "skills_hint" not in bill and "recall_hint" not in bill
    assert sorted(r for r in bill if r.startswith("tools:")) == sorted(f"tools:{n}" for n in TOP_LEVEL_CORE)


async def test_a_project_skill_shows_skills_and_its_hint(db, tmp_path):
    from glyph.knowledge.models import Skill
    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))
    store.save_skill(Skill(name="Deploy", description="d", body="rsync", tier="project"))
    shown, bill = await _run_main(db, tmp_path, store)
    assert shown == set(TOP_LEVEL_CORE) | {"skills"}
    assert "skills_hint" in bill


async def test_a_detected_engine_shows_the_mcp_gateway(db, tmp_path):
    # The engine hints send the model to mcp_search/mcp_call — Godot and non-Godot alike.
    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))
    shown, _ = await _run_main(db, tmp_path, store, text="add a jump to my godot game")
    assert {"mcp_search", "mcp_call"} <= shown


async def test_a_non_godot_engine_shows_the_mcp_gateway_too(db, tmp_path):
    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))
    shown, _ = await _run_main(db, tmp_path, store, text="add a jump to my unreal engine level")
    assert {"mcp_search", "mcp_call"} <= shown


async def test_no_engine_no_mcp_gateway(db, tmp_path):
    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))
    shown, _ = await _run_main(db, tmp_path, store, text="write a haiku")
    assert not ({"mcp_search", "mcp_call"} & shown)


async def test_an_explore_run_can_search_and_run_python(db, tmp_path):
    work = tmp_path / "w"
    work.mkdir()
    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))
    shown, _ = await _run_main(db, tmp_path, store, work=work, kind="explore")
    assert {"search", "python", "code_search"} <= shown


async def test_plan_mode_gets_the_task_tools_and_its_investigation_tools_only(db, tmp_path):
    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))
    shown, _ = await _run_main(db, tmp_path, store, plan_mode=True)
    assert {"plan", "clarify", "code_search", "search"} <= shown
    # legacy multi-phase planning tools are hidden in Living Plan mode
    assert not ({"task_write", "ask_area", "req_add", "scope_set", "ledger_status", "brief"} & shown)


async def test_a_session_with_a_working_dir_is_shown_code_search(db, tmp_path):
    work = tmp_path / "w"
    work.mkdir()
    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))
    shown, _ = await _run_main(db, tmp_path, store, work=work)
    assert shown == set(TOP_LEVEL_CORE) | {"code_search"}


async def test_a_session_with_a_task_tree_is_shown_the_planning_tools(db, tmp_path):
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode, resolve_blueprint_base
    work = tmp_path / "w"
    work.mkdir()
    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))
    BlueprintStore(resolve_blueprint_base(str(work), str(store.project_dir), "s1")).write_node(
        "s1", TaskNode(id="01", title="first"))
    shown, _ = await _run_main(db, tmp_path, store, work=work)
    assert {"task_write", "task_status", "brief", "ask_area", "req_add"} <= shown   # the full set
    assert "browser" not in shown and "python" not in shown


async def test_the_real_core_is_the_same_for_a_large_model(monkeypatch):
    # One mechanism for every tier: the large tier does not switch the core off.
    from glyph import server
    monkeypatch.setattr(server, "mcp_manager", None)
    reg = expose_core(server.build_registry(None), TOP_LEVEL_CORE)
    assert _exposed(reg) == set(TOP_LEVEL_CORE)


async def test_the_verifier_is_shown_the_verifier_core_and_its_evidence():
    from glyph.agent.engine import VERIFIER_CORE
    llm = _Recording([AssistantTurn(content="GODKENDT\nall green", tool_calls=[])])
    eng = Engine.__new__(Engine)
    eng.broadcast = lambda data: None
    eng.registry_factory = lambda store, disabled: ToolRegistry(
        [FilesTool(), ShellTool(), _Stub("preview"), _Stub("code_search"), _Stub("browser"),
         _Stub("python"), _Stub("godot")])
    eng.llm_factory = lambda model: llm
    eng._stop_sessions = set()
    eng._llm_settings = {}
    verifier = eng._make_verifier(project_id="p1", session_id="s1", store=None, main_model="m0",
                                  disabled_tools=set(), limit=8192, sub_cap=6, emit=lambda e: None,
                                  evidence=lambda reg: ["godot"])
    await verifier([{"role": "user", "content": "build it"}])
    assert llm.tools_seen[0] == set(VERIFIER_CORE) | {"godot"}


async def test_a_capped_delegation_result_shows_delegation_read(db, tmp_path):
    from glyph import config as cfg
    from glyph.builtin.tools import DelegationReadTool
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))
    llm = _ByRun([_call("c1", "delegate", {"task": "summarise the logs"}),
                  AssistantTurn(content="done", tool_calls=[])],
                 sub_task="summarise the logs",
                 sub_turns=[AssistantTurn(content="x" * (cfg.DELEGATION_RESULT_CAP + 500), tool_calls=[])])

    def factory(store=None, disabled=None):
        return ToolRegistry([FilesTool(), ShellTool(), DelegateTool(), DelegationReadTool()])

    eng = Engine(db=db, llm_factory=lambda model=None: llm, registry_factory=factory,
                 store_factory=lambda pid: store, broadcast=lambda e: None,
                 reflect_enabled=lambda: False, verify_enabled=lambda: False)
    eng.start()
    await eng.enqueue("s1", "p1", "what do the logs say")
    await eng.resume()
    await eng.queue_idle()
    assert "delegation_read" not in llm.main_tools[0]
    # the orchestrator's turn that hears the cut report is offered the way to read the rest
    after = [tools for tools, msgs in zip(llm.main_tools, llm.main_messages)
             if any(str(m.get("content", "")).startswith("[Glyph · subagent_report]") for m in msgs)]
    assert after and "delegation_read" in after[0]


async def test_a_named_tool_outranks_a_description_that_shares_every_word():
    reg = expose_core(ToolRegistry([
        FilesTool(), _Stub("github", "Work with repositories"),
        _Stub("tracker", "Track github issues, github pull requests and github releases")]),
        {"files", "find_tool"})
    ft = reg.get("find_tool")
    out = await ft.run(ft.args_model(query="github issues"))
    assert [x["name"] for x in out["loaded"]] == ["github"]


# ---- sub-agents can ask; the verifier cannot; nobody but the orchestrator interviews ---------------

def _plan_leaf_registry(monkeypatch):
    """A plan leaf's registry, built the way `runner_with_id` builds it."""
    from glyph import server
    from glyph.agent.engine import PLAN_LEAF_DISABLED
    monkeypatch.setattr(server, "mcp_manager", None)
    return expose_core(server.build_registry(None, set(PLAN_LEAF_DISABLED)), SUB_AGENT_CORE)


def test_a_plan_leaf_is_shown_clarify(monkeypatch):
    reg = _plan_leaf_registry(monkeypatch)
    assert "clarify" in _exposed(reg)


async def test_asking_the_person_in_a_plan_leaf_never_finds_the_interview(monkeypatch):
    reg = _plan_leaf_registry(monkeypatch)
    for name in ("ask_area", "req_add", "req_drop", "req_update", "area_settle", "scope_confirm",
                 "scope_skip_rest", "ledger_status"):
        assert reg.get(name) is None, name          # a leaf never runs the person's interview
    ft = reg.get("find_tool")
    out = await ft.run(ft.args_model(query="ask the person"))
    assert "ask_area" not in [x["name"] for x in out.get("loaded", [])]


async def test_ask_is_a_generic_name_word():
    """A name that contains 'ask' does not outrank a tool whose description is the job."""
    reg = expose_core(ToolRegistry([
        FilesTool(), _Stub("ask_area", "Interview the person about one area of the project"),
        _Stub("helper", "Put a question to the person and wait for the answer")]),
        {"files", "find_tool"})
    ft = reg.get("find_tool")
    out = await ft.run(ft.args_model(query="ask the person a question"))
    assert [x["name"] for x in out["loaded"]][0] == "helper"


async def test_the_verifier_can_neither_see_nor_fetch_clarify(monkeypatch):
    from glyph import server
    from glyph.agent.engine import VERIFIER_CORE
    monkeypatch.setattr(server, "mcp_manager", None)
    assert "clarify" not in VERIFIER_CORE
    llm = _Recording([AssistantTurn(content="GODKENDT\nall green", tool_calls=[])])
    built: list = []

    def factory(store, disabled):
        reg = server.build_registry(store, disabled)
        built.append(reg)
        return reg

    eng = Engine.__new__(Engine)
    eng.broadcast = lambda data: None
    eng.registry_factory = factory
    eng.db = None
    eng.embedder = None
    eng.llm_factory = lambda model: llm
    eng._stop_sessions = set()
    eng._llm_settings = {}
    verifier = eng._make_verifier(project_id="p1", session_id="s1", store=None, main_model="m0",
                                  disabled_tools=set(), limit=8192, sub_cap=6, emit=lambda e: None)
    await verifier([{"role": "user", "content": "build it"}])
    assert "clarify" not in llm.tools_seen[0]
    assert built and built[0].get("clarify") is None      # not hidden: absent, so find_tool cannot reach it
    assert "clarify" not in built[0].get("find_tool").description


# ---- remember is the memory plugin's -------------------------------------------------------------

def test_remember_is_the_memory_plugins_and_says_when_to_use_it():
    from glyph.plugins import PLUGINS, RunFacts
    from glyph.tools.remember import RememberTool
    assert "remember" not in TOP_LEVEL_CORE and "remember" not in SUB_AGENT_CORE
    memory = next(p for p in PLUGINS if p.name == "memory")
    assert memory.tools(None, RunFacts(asks_rule=True)) == ["remember"]
    low = RememberTool().description.lower()
    assert "remember something" in low and "always/never" in low


# ---- the three that left the core are one find_tool away ------------------------------------------

def test_the_three_that_left_are_one_find_tool_away(monkeypatch):
    from glyph import server
    from glyph.builtin.tools import _rank_tools
    monkeypatch.setattr(server, "mcp_manager", None)
    reg = expose_core(server.build_registry(None), TOP_LEVEL_CORE)
    desc = reg.get("find_tool").description
    for name in ("delegate", "plan_project", "remember"):
        assert name in desc
    hidden = reg.hidden()

    def ranked(query):
        return [t.name for t in _rank_tools(query, hidden)]
    for q in ("plan the project", "make a plan for the project", "plan the rest of the project"):
        assert ranked(q)[0] == "plan_project", (q, ranked(q)[:4])
    assert "plan" in ranked("plan my game")[:4]
    for q in ("remember a rule", "save a rule"):
        assert ranked(q)[0] == "remember", (q, ranked(q)[:4])
    for q in ("hand a subtask to a sub-agent", "run a sub-agent"):
        assert ranked(q)[0] == "delegate", (q, ranked(q)[:4])


# ---- find_tool: a query naming every part of a tool's name ---------------------------------------

async def test_a_query_naming_every_part_of_a_name_beats_one_exact_part(monkeypatch):
    from glyph import server
    monkeypatch.setattr(server, "mcp_manager", None)
    reg = expose_core(server.build_registry(None), TOP_LEVEL_CORE)
    ft = reg.get("find_tool")
    out = await ft.run(ft.args_model(query="search code"))
    loaded = [x["name"] for x in out["loaded"]]
    assert loaded[0] == "code_search" and "search" not in loaded
    out = await ft.run(ft.args_model(query="write task"))        # any order
    assert [x["name"] for x in out["loaded"]][0] == "task_write"


async def test_a_single_exact_name_still_wins_without_a_fuller_match(monkeypatch):
    from glyph import server
    monkeypatch.setattr(server, "mcp_manager", None)
    reg = expose_core(server.build_registry(None), TOP_LEVEL_CORE)
    ft = reg.get("find_tool")
    out = await ft.run(ft.args_model(query="search the web"))
    assert [x["name"] for x in out["loaded"]][0] == "search"


def test_find_tool_names_mcp_servers_by_count_and_built_ins_by_name():
    from glyph.mcp.adapter import McpToolAdapter
    adapters = [McpToolAdapter(None, "fennara", f"tool_{i}", "d", {}) for i in range(12)]
    reg = expose_core(ToolRegistry([FilesTool(), _Stub("github"), *adapters]), {"files", "find_tool"})
    desc = reg.get("find_tool").description
    assert "github" in desc and "fennara: 12 tools" in desc
    assert "fennara__tool_3" not in desc
    reg.activate_tools(["fennara__tool_0"])
    assert "fennara: 11 tools" in reg.get("find_tool").description


def test_plan_project_points_at_plan_from_here():
    from glyph.builtin.plan_chat_tools import PlanProjectTool
    assert "`plan_from_here`" in PlanProjectTool().description


async def test_a_found_tool_that_points_elsewhere_brings_that_tool_too():
    """2026-10-14: "create tasks / todo list" loaded task_write, whose first sentence says to-dos
    for later go to propose_improvements — which stayed hidden, so the model used task_write."""
    reg = expose_core(ToolRegistry([
        _Stub("files"),
        _Stub("task_write", "Plan work you carry out yourself: a task tree, not to-dos for later "
                            "(those go to propose_improvements). Tasks have checks."),
        _Stub("propose_improvements", "File findings for later on the work list."),
        _Stub("browser", "Control a browser.")]), {"files", "find_tool"})
    ft = reg.get("find_tool")
    out = await ft.run(ft.args_model(query="create tasks todo list"))
    loaded = [x["name"] for x in out["loaded"]]
    assert loaded[0] == "task_write" and "propose_improvements" in loaded
    assert "browser" not in loaded
    assert {"task_write", "propose_improvements"} <= _exposed(reg)
