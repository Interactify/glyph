"""A conversation's chosen model, through the engine: who runs on it, who stays on Settings, and
what the transcript says when it changes or is missing. Fakes only — no model server is contacted."""
from __future__ import annotations

import ast
import asyncio
import time
from pathlib import Path

import pytest

from glyph import config
from glyph import model_servers as ms
import glyph.agent.engine as engine_mod
from glyph.agent.engine import Engine
from glyph.agent.llm import AssistantTurn, ToolCall
from glyph.knowledge.store import KnowledgeStore
from glyph.model_servers import ChatModel, ServerModels
from glyph.tools.base import ToolRegistry

_REAL_LIST = ms.list_chat_models
CHOSEN = "primary::qwen"
#: One server (the primary, from base_url), so resolving an unqualified id never asks anyone.
SETTINGS = {"model": "settings-main", "base_url": "http://fake-primary/v1",
            "utility_model": "settings-util", "verification_model": "judge"}


class ScriptedLLM:
    def __init__(self, turns, default="done"):
        self.turns = list(turns)
        self.default = default
        self.calls = 0

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        self.calls += 1
        if self.turns:
            return self.turns.pop(0)
        return AssistantTurn(content=self.default, tool_calls=[])


@pytest.fixture(autouse=True)
def _listing(monkeypatch):
    """The primary lists `qwen`, `A` and `B`; a test narrows it to make one missing."""
    listed = {"ids": ["qwen", "A", "B"], "context": None}

    async def fake(servers, *, timeout=3.0, **kw):
        return [ServerModels("primary", "chip", True,
                             [ChatModel(i, f"primary::{i}", "ready", listed["context"], None)
                              for i in listed["ids"]])]
    monkeypatch.setattr(ms, "list_chat_models", fake)
    monkeypatch.setattr(config, "EXECUTION_MODEL", "")
    return listed


def _engine(db, tmp_path, llm, built, *, registry=(), settings=None, **kw):
    def factory(model=None, explicit=False):
        built.append((model, explicit))
        return llm

    def registry_factory(store=None, disabled=None):
        return ToolRegistry([t for t in registry if t.name not in (disabled or set())])

    return Engine(db=db, llm_factory=factory, registry_factory=registry_factory,
                  store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
                  model_resolver=lambda s: ("settings-main", "settings-util"),
                  broadcast=lambda d: None, reflect_enabled=lambda: False,
                  llm_settings=dict(settings or SETTINGS), **kw)


async def _run(engine, text="job", **kw):
    engine.start()
    await engine.enqueue("s1", "p1", text, **kw)
    await engine.resume()
    await engine.queue_idle()


async def _notes(db):
    return [m["content"] for m in await db.get_messages("s1") if m["role"] == "note"]


async def test_a_chosen_model_runs_the_agent_subagents_and_plan_leaves(db, tmp_path):
    from glyph.builtin.tools import DelegateTool
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode, resolve_blueprint_base

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    await db.set_session_model("s1", CHOSEN)

    # A conversation turn that delegates once.
    built: list = []
    llm = ScriptedLLM([AssistantTurn(content="", tool_calls=[ToolCall("c1", "delegate", '{"task": "sub"}')]),
                       AssistantTurn(content="sub done", tool_calls=[]),
                       AssistantTurn(content="finished", tool_calls=[])])
    await _run(_engine(db, tmp_path, llm, built, registry=[DelegateTool()]))
    work = [b for b in built if b[0] != "settings-util"]
    assert len(work) >= 2, built                       # the agent, and its sub-agent
    assert all(b == (CHOSEN, True) for b in work), built
    assert ("settings-util", False) in built           # utility stays on Settings

    # A one-leaf plan, verified.
    bp = BlueprintStore(resolve_blueprint_base("", str(tmp_path / "p")))
    bp.write_node("s1", TaskNode(id="root", title="root", children=["leaf1"]))
    bp.write_node("s1", TaskNode(id="leaf1", title="Do something", parent="root", acceptance="done"))
    built2: list = []
    await _run(_engine(db, tmp_path, ScriptedLLM([], default="VERDICT: PASS\ndone"), built2,
                       registry=[DelegateTool()], verify_enabled=lambda: True),
               "Execute.", run_mode="execute_plan")
    assert ("judge", False) in built2, built2          # the verifier stays on Settings
    work = [b for b in built2 if b[0] not in ("settings-util", "judge")]
    assert work and all(b == (CHOSEN, True) for b in work), built2


async def test_the_prompt_router_is_skipped_when_a_model_is_chosen(db, tmp_path):
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    asked: list = []

    async def router(task, emit):
        asked.append(task)
        return "routed-model"

    built: list = []
    await _run(_engine(db, tmp_path, ScriptedLLM([]), built, prompt_router=router), "first")
    assert asked == ["first"] and ("routed-model", False) in built   # following Settings: routed

    await db.set_session_model("s1", CHOSEN)
    built.clear()
    await _run(_engine(db, tmp_path, ScriptedLLM([]), built, prompt_router=router), "second")
    assert asked == ["first"]                                          # an explicit choice wins
    assert "routed-model" not in [b[0] for b in built]


async def test_the_fallback_note_is_posted_once_per_run(db, tmp_path, _listing):
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    await db.set_session_model("s1", CHOSEN)
    _listing["ids"] = ["settings-main"]
    built: list = []
    await _run(_engine(db, tmp_path, ScriptedLLM([]), built))
    expected = "qwen is not available on Primary — this message ran on settings-main (Settings)."
    assert (await _notes(db)).count(expected) == 1
    assert (CHOSEN, True) not in built and ("settings-main", False) in built
    assert (await db.get_session("s1"))["model"] == CHOSEN          # the choice is kept


async def test_a_model_change_writes_a_transcript_note(db, tmp_path):
    """The last model a session ran on is kept by the engine in memory per session (see the report)."""
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    await db.set_session_model("s1", "primary::A")
    engine = _engine(db, tmp_path, ScriptedLLM([AssistantTurn("first answer", []),
                                                AssistantTurn("second answer", [])]), [])
    await _run(engine, "one")
    assert await _notes(db) == []                       # nothing to compare the first run with
    await db.set_session_model("s1", "primary::B")
    await engine.enqueue("s1", "p1", "two")
    await engine.queue_idle()
    rows = await db.get_messages("s1")
    notes = [i for i, m in enumerate(rows) if m["role"] == "note"]
    assert [rows[i]["content"] for i in notes] == ["Model → B"]
    second = next(i for i, m in enumerate(rows) if m["content"] == "second answer")
    first = next(i for i, m in enumerate(rows) if m["content"] == "first answer")
    assert first < notes[0] < second

    await engine.enqueue("s1", "p1", "three")            # unchanged: no further note
    await engine.queue_idle()
    assert await _notes(db) == ["Model → B"]


#: Role settings, which only agent/run_models.py may read. Each allow-list entry needs a reason.
ROLE_NAMES = {"execution_model", "decomposition_model", "escalation_model", "verification_model",
              "utility_model", "EXECUTION_MODEL"}
ALLOWED: dict[tuple[str, int], str] = {}


def _docstrings(tree) -> set[int]:
    ids = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            body = getattr(node, "body", [])
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                ids.add(id(body[0].value))
    return ids


def test_no_role_setting_is_read_outside_run_models():
    glyph = Path(__file__).resolve().parents[2] / "backend" / "glyph"
    found = []
    paths = sorted(p for sub in ("agent", "plugins", "tools") for p in (glyph / sub).rglob("*.py"))
    assert paths
    for path in paths:
        name = str(path.relative_to(glyph))
        if name == "agent/run_models.py":
            continue
        tree = ast.parse(path.read_text())
        docs = _docstrings(tree)
        for node in ast.walk(tree):
            hit = None
            if isinstance(node, ast.Attribute) and node.attr in ROLE_NAMES:
                hit = node.attr
            elif (isinstance(node, ast.Constant) and isinstance(node.value, str)
                  and node.value in ROLE_NAMES and id(node) not in docs):
                hit = node.value
            if hit and (name, node.lineno) not in ALLOWED:
                found.append(f"{name}:{node.lineno} reads {hit}")
    assert not found, "read the run's RunModels instead:\n" + "\n".join(found)


def test_build_llm_honours_an_explicit_choice_in_single_model_mode(monkeypatch):
    from glyph import server
    monkeypatch.setitem(server.LLM_SETTINGS, "single_model", True)
    monkeypatch.setitem(server.LLM_SETTINGS, "model", "glm")
    monkeypatch.setitem(server.LLM_SETTINGS, "model_servers", [])
    assert server.build_llm("qwen").model == "glm"                      # following Settings: collapsed
    assert server.build_llm(CHOSEN, explicit=True).model == "qwen"      # the conversation's choice


def _two_servers(**over):
    s = {"model": "glm", "base_url": "http://router/v1", "utility_model": "glm",
         "model_servers": [{"id": "router", "name": "chip", "base_url": "http://router/v1"},
                           {"id": "mac", "name": "Mac", "base_url": "http://mac/v1"}]}
    s.update(over)
    return s


def _hanging_reader(hung: set):
    async def read(server, timeout, transport):
        if server.id in hung:
            try:
                async with asyncio.timeout(timeout):
                    await asyncio.sleep(60)
            except TimeoutError:
                return ServerModels(server.id, server.name, False, [])
        return ServerModels(server.id, server.name, True,
                            [ChatModel("qwen", f"{server.id}::qwen", "ready", None, None)])
    return read


def _bare_engine(settings):
    e = Engine.__new__(Engine)
    e._llm_settings = settings
    e.model_resolver = lambda s: ("glm", "glm")
    return e


async def test_a_hung_server_the_choice_does_not_live_on_does_not_fail_the_check(monkeypatch):
    ms.reset_chat_listing()
    monkeypatch.setattr(ms, "list_chat_models", _REAL_LIST)
    monkeypatch.setattr(ms, "_read_chat_server", _hanging_reader({"mac"}))
    t = time.monotonic()
    rm = await _bare_engine(_two_servers())._resolve_run_models({"model": "router::qwen"})
    assert time.monotonic() - t < 3.5
    assert rm.chosen and rm.main == "router::qwen" and rm.fallback_note == ""
    ms.reset_chat_listing()


async def test_the_chosen_server_hung_falls_back_naming_that_server(monkeypatch):
    ms.reset_chat_listing()
    monkeypatch.setattr(engine_mod, "CHOSEN_MODEL_CHECK_S", 0.2)
    monkeypatch.setattr(engine_mod, "CHOSEN_MODEL_CHECK_OUTER_S", 0.5)
    monkeypatch.setattr(ms, "list_chat_models", _REAL_LIST)
    monkeypatch.setattr(ms, "_read_chat_server", _hanging_reader({"mac"}))
    rm = await _bare_engine(_two_servers())._resolve_run_models({"model": "mac::qwen"})
    assert not rm.chosen and rm.main == "glm"
    assert rm.fallback_note == "could not reach Mac — this message ran on glm (Settings)."
    ms.reset_chat_listing()


async def test_the_fallback_note_names_the_model_the_run_really_used(db, tmp_path, _listing):
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    await db.set_session_model("s1", CHOSEN)
    _listing["ids"] = []

    async def router(task, emit):
        return "routed-model"
    await _run(_engine(db, tmp_path, ScriptedLLM([]), [], prompt_router=router))
    assert await _notes(db) == [
        "qwen is not available on Primary — this message ran on routed-model (Settings)."]


def test_the_second_opinion_compares_models_by_plain_id():
    from glyph.agent.run_models import RunModels
    built = []

    class Client:
        def __init__(self, model):
            self.model = model
    e = Engine.__new__(Engine)
    e.llm_factory = lambda m=None: built.append(m) or Client(m)
    rm = RunModels("router::glm", "", "", "", "glm", "", True)
    e._second_opinion_client("router::glm", "router::glm", rm)
    assert built == ["router::glm"]            # the same model: no separate "judge" is asked for
    e._second_opinion_client("router::glm", "router::glm", RunModels("x", "", "", "", "judge", "", True))
    assert built[-1] == "judge"


async def test_the_resolved_run_carries_the_chosen_models_window(_listing):
    _listing["context"] = 850_000
    rm = await _bare_engine(SETTINGS)._resolve_run_models({"model": CHOSEN})
    assert rm.chosen and rm.window == 850_000
    _listing["context"] = None
    assert (await _bare_engine(SETTINGS)._resolve_run_models({"model": CHOSEN})).window == 0


def _record_tier(monkeypatch) -> tuple[list, list]:
    """Per top-level run: the tier it was given (`large_model` as passed to run_task), and whether
    its registry hid anything beyond the core."""
    tiers: list = []
    hidden: list = []
    real = engine_mod.run_task

    async def rec(task, llm, registry, *a, **kw):
        tiers.append(kw.get("large_model"))
        hidden.append(bool(registry.hidden()))
        return await real(task, llm, registry, *a, **kw)
    monkeypatch.setattr(engine_mod, "run_task", rec)
    return tiers, hidden


async def test_a_chosen_large_model_gets_the_large_plan_phase_from_the_start(
        db, tmp_path, _listing, monkeypatch):
    """The phase instruction is composed before the context window is resolved; the chosen
    model's window comes from the run-start listing, so it is large from the first line."""
    from glyph.agent import plan_phases
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    await db.set_session_model("s1", CHOSEN)
    _listing["context"] = 850_000
    phases: list = []
    real = plan_phases.phase_instruction

    def rec(phase, **kw):
        phases.append(kw.get("large_model"))
        return real(phase, **kw)
    monkeypatch.setattr(plan_phases, "phase_instruction", rec)

    async def phase(self, item, store, *, advance=False):
        return "scope", "", False
    monkeypatch.setattr(Engine, "_project_build_phase", phase)
    await _run(_engine(db, tmp_path, ScriptedLLM([]), [],
                       settings=SETTINGS),
               "build it", force_skill="project-build")
    assert phases == [True]


@pytest.mark.parametrize("window", [32_768, 850_000])
async def test_a_chosen_models_window_decides_its_tier(db, tmp_path, _listing, monkeypatch,
                                                                window):
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    await db.set_session_model("s1", CHOSEN)
    _listing["context"] = window
    tiers, _hidden = _record_tier(monkeypatch)
    await _run(_engine(db, tmp_path, ScriptedLLM([]), []))
    assert tiers == [window >= 200_000]


@pytest.mark.parametrize("window,large", [(1_048_576, True), (38_400, False)])
async def test_the_main_models_window_decides_its_runs_tier(db, tmp_path, _listing, monkeypatch,
                                                            window, large):
    """Following Settings, the main model is judged by its listed window, as a chosen one is."""
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    _listing["ids"].append("settings-main")
    _listing["context"] = window
    tiers, _hidden = _record_tier(monkeypatch)
    await _run(_engine(db, tmp_path, ScriptedLLM([]), []))
    assert tiers and all(bool(x) == large for x in tiers)


async def test_an_unknown_window_is_the_small_tier(db, tmp_path, _listing, monkeypatch):
    """No listing names the main model's window (detection failed, nothing learned): small."""
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    _listing["ids"].append("settings-main")
    _listing["context"] = None
    tiers, _hidden = _record_tier(monkeypatch)
    await _run(_engine(db, tmp_path, ScriptedLLM([]), []))
    assert tiers and not any(tiers)


async def test_escalation_to_the_same_model_on_a_named_server_is_no_escalation(
        db, tmp_path, monkeypatch):
    """`primary::qwen` and `qwen` are one model: escalating from one to the other gains nothing."""
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode, resolve_blueprint_base
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    await db.set_session_model("s1", CHOSEN)
    asked: list = []
    real = ms.honoured_role_async

    async def rec(ref, settings):
        asked.append(ref)
        return await real(ref, settings)
    monkeypatch.setattr(ms, "honoured_role_async", rec)
    bp = BlueprintStore(resolve_blueprint_base("", str(tmp_path / "p")))
    bp.write_node("s1", TaskNode(id="root", title="root", children=["leaf1"]))
    bp.write_node("s1", TaskNode(id="leaf1", title="Do something", parent="root", acceptance="done"))
    await _run(_engine(db, tmp_path, ScriptedLLM([], default="VERDICT: PASS\ndone"), [],
                       settings={**SETTINGS, "escalation_model": "qwen"},
                       verify_enabled=lambda: True),
               "Execute.", run_mode="execute_plan")
    assert "qwen" not in asked


def test_strict_grammar_follows_the_models_tier(monkeypatch):
    from glyph import server
    from glyph.agent import constrained
    seen: list = []
    monkeypatch.setattr(constrained, "should_use_strict",
                        lambda large, model: seen.append(large) or False)
    monkeypatch.setitem(server.LLM_SETTINGS, "model_servers", [])
    ms.reset_chat_listing()
    server.build_llm(CHOSEN, explicit=True, large=False)
    server.build_llm("qwen", large=True)
    server.build_llm("qwen")                         # no tier given and no window known: small
    assert seen == [False, True, False]


def test_the_engine_builds_a_chosen_client_with_its_tier():
    from glyph.agent.run_models import RunModels
    calls: list = []

    def factory(model=None, explicit=False, large=None):
        calls.append((model, explicit, large))
    e = Engine.__new__(Engine)
    e.llm_factory = factory
    e._llm_settings = {}
    e._llm_for(CHOSEN, RunModels(CHOSEN, CHOSEN, CHOSEN, "", "", "", True, window=32_768))
    e._llm_for(CHOSEN, RunModels(CHOSEN, CHOSEN, CHOSEN, "", "", "", True, window=850_000))
    e._llm_for("other", RunModels(CHOSEN, CHOSEN, CHOSEN, "", "", "", True, window=850_000))
    e._llm_for("main", RunModels("main", "", "", "", "", "", False, window=850_000))
    assert calls == [(CHOSEN, True, False), (CHOSEN, True, True), ("other", False, None),
                     ("main", False, True)]
