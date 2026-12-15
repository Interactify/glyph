"""Injections outside the loop carry their names too.

The loop's nudges were named in phase 2's first step, but the engine says things to the model as
well — between runs, as the NEXT run's task: the scope, planning and user-test nudges, the plan
review's problems, and the failed verdict a plan leaf is retried with. Each is a catalogued
behaviour now (hook `before_run`), said through `tagged_task()`: the model reads it tagged with its
name, and the run records that it spoke.
"""
import json

import pytest_asyncio

from glyph.agent.behaviours import (
    COMPONENTS_NUDGE, COVERAGE_NUDGE, ENGINE_LANGUAGE_NUDGE, PLAN_NUDGE, SCOPE_NUDGE,
)
from glyph.agent.engine import Engine
from glyph.agent.llm import AssistantTurn, ToolCall
from glyph.knowledge.store import KnowledgeStore
from glyph.persistence.db import Database
from glyph.tools.base import ToolRegistry

_OK = AssistantTurn(content="ok", tool_calls=[])


class _Recording:
    """Scripted turns, then "ok" for ever; keeps every prompt it was sent."""

    def __init__(self, turns=()):
        self.turns, self.calls, self.seen = list(turns), 0, []

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        self.seen.append([dict(m) for m in messages])
        turn = self.turns[self.calls] if self.calls < len(self.turns) else _OK
        self.calls += 1
        return turn


@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    try:
        yield d
    finally:
        await d.close()


def _engine(db, tmp_path, llm, tools):
    def registry_factory(store=None, disabled=None):
        return ToolRegistry([t for t in tools() if t.name not in (disabled or set())])
    return Engine(db=db, llm_factory=lambda model=None: llm, registry_factory=registry_factory,
                  store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
                  broadcast=lambda d: None, reflect_enabled=lambda: False,
                  verify_enabled=lambda: False)


async def _run(engine, text, **kw):
    engine.start()
    await engine.enqueue("s1", "p1", text, **kw)
    await engine.resume()
    await engine.queue_idle()


def _told(llm, name) -> list[str]:
    """Every distinct user turn the model was shown that speaks as behaviour `name`."""
    found = []
    for prompt in llm.seen:
        for m in prompt:
            c = m.get("content")
            if m.get("role") == "user" and isinstance(c, str) and f"[Glyph · {name}]\n" in c \
                    and c not in found:
                found.append(c)
    return found


async def _spoke(db, name) -> list[dict]:
    rows = [json.loads(r["content"]) for r in await db.get_messages("s1") if r["role"] == "behaviour"]
    return [r for r in rows if r["name"] == name]


def _scope_calls(n=None):
    from glyph.knowledge.scope import SCOPE_DIMENSIONS
    dims = SCOPE_DIMENSIONS if n is None else SCOPE_DIMENSIONS[:n]
    return [ToolCall(f"c{i}", "scope_set", json.dumps({"dimension": k, "value": "x"}))
            for i, (k, _) in enumerate(dims)]


def _scope_tools():
    from glyph.builtin.tools import ScopeSetTool, TaskWriteTool
    return [ScopeSetTool(), TaskWriteTool()]


async def _session(db, kind="normal"):
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S", kind=kind)


# ── the tail nudges ──────────────────────────────────────────────────────────────────────────────

async def test_an_unfinished_scope_is_sent_back_tagged(db, tmp_path):
    await _session(db)
    llm = _Recording([AssistantTurn(content="", tool_calls=_scope_calls(1)),
                      AssistantTurn(content="Scoped a little.", tool_calls=[])])
    await _run(_engine(db, tmp_path, llm, _scope_tools), "byg et site")
    told = _told(llm, "scope_incomplete")
    assert told and all(t.endswith("[Glyph · scope_incomplete]\n" + SCOPE_NUDGE) for t in told)
    spoke = await _spoke(db, "scope_incomplete")
    assert spoke and spoke[0]["tokens"] == len("[Glyph · scope_incomplete]\n" + SCOPE_NUDGE) // 4


async def test_an_engine_project_without_its_language_choice_is_sent_back_tagged(db, tmp_path,
                                                                                 monkeypatch):
    monkeypatch.setattr(Engine, "_safe_detect_engine", lambda self, *a, **k: "unreal")
    await _session(db)
    llm = _Recording([AssistantTurn(content="", tool_calls=_scope_calls()),
                      AssistantTurn(content="Scoped.", tool_calls=[])])
    await _run(_engine(db, tmp_path, llm, _scope_tools), "byg et spil")
    told = _told(llm, "engine_language")
    assert told and told[0].endswith("[Glyph · engine_language]\n" + ENGINE_LANGUAGE_NUDGE)
    assert await _spoke(db, "engine_language")


async def test_a_scoped_run_that_wrote_no_tree_is_sent_back_tagged(db, tmp_path):
    await _session(db)
    llm = _Recording([AssistantTurn(content="", tool_calls=_scope_calls()),
                      AssistantTurn(content="Scoped, no tree.", tool_calls=[])])
    await _run(_engine(db, tmp_path, llm, _scope_tools), "byg et site")
    told = _told(llm, "plan_missing")
    assert told and told[0].endswith("[Glyph · plan_missing]\n" + PLAN_NUDGE)
    assert await _spoke(db, "plan_missing")


async def test_a_user_test_that_only_looked_is_sent_back_tagged(db, tmp_path, monkeypatch):
    import glyph.improve.usertest as usertest
    monkeypatch.setattr(usertest, "needs_coverage_nudge", lambda cov: True)
    await _session(db, kind="usertest")
    llm = _Recording()
    await _run(_engine(db, tmp_path, llm, lambda: []), "test the site")
    told = _told(llm, "usertest_coverage")
    assert told and told[0].endswith("[Glyph · usertest_coverage]\n" + COVERAGE_NUDGE)
    assert await _spoke(db, "usertest_coverage")
    notes = [r["content"] for r in await db.get_messages("s1") if r["role"] == "note"]
    assert any("sending the test back" in (n or "") for n in notes)      # its notice is kept


# ── the project-build phases ─────────────────────────────────────────────────────────────────────

async def _scoped_build(db, tmp_path):
    from glyph.knowledge.blueprint import BlueprintStore
    from glyph.knowledge.scope import SCOPE_DIMENSIONS
    work = tmp_path / "code"
    work.mkdir()
    await _session(db)
    await db.set_session_working_dir("s1", str(work))
    scope_bp = BlueprintStore(str(tmp_path / "p"))
    for key, _ in SCOPE_DIMENSIONS:
        scope_bp.set_scope("s1", key, "x")
    return work


async def test_a_build_that_wrote_no_components_is_sent_back_tagged(db, tmp_path):
    await _scoped_build(db, tmp_path)
    llm = _Recording()
    await _run(_engine(db, tmp_path, llm, lambda: []), "Continue the project build.",
               force_skill="project-build")
    told = _told(llm, "components_missing")
    assert told and told[0].endswith("[Glyph · components_missing]\n" + COMPONENTS_NUDGE)
    assert await _spoke(db, "components_missing")


async def test_a_tree_the_plan_review_rejected_is_sent_back_tagged(db, tmp_path):
    from glyph.builtin.tools import TaskWriteTool
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode, resolve_blueprint_base
    from glyph.knowledge.components import Component, ComponentStore
    work = await _scoped_build(db, tmp_path)
    ComponentStore(str(work)).save([Component(id="api", name="Api", paths=["src/api"])])
    bp = BlueprintStore(resolve_blueprint_base(str(work), str(tmp_path / "p"), "s1"))
    bp.write_node("s1", TaskNode(id="01-architecture", title="Write the doc",
                                 acceptance="docs/architecture.md exists"))
    llm = _Recording()
    await _run(_engine(db, tmp_path, llm, lambda: [TaskWriteTool()]), "Continue the project build.",
               force_skill="project-build")
    told = _told(llm, "plan_review_rejected")
    assert told and "[Glyph · plan_review_rejected]\nThe plan was REJECTED by the plan review" in told[0]
    assert await _spoke(db, "plan_review_rejected")


# ── a plan leaf retried with its verdict ─────────────────────────────────────────────────────────

async def test_a_plan_leaf_is_retried_with_its_failed_verdict_tagged(db, tmp_path):
    from glyph.builtin.tools import DelegateTool
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode, resolve_blueprint_base
    await _session(db)
    s = BlueprintStore(resolve_blueprint_base("", str(tmp_path / "p")))
    s.write_node("s1", TaskNode(id="root", title="root", children=["a"]))
    s.write_node("s1", TaskNode(id="a", title="A", parent="root",
                                checks=[{"type": "file_exists", "path": "x.txt", "name": "x"}]))
    llm = _Recording()
    await _run(_engine(db, tmp_path, llm, lambda: [DelegateTool()]), "run", run_mode="execute_plan")
    told = _told(llm, "leaf_retry_feedback")
    assert told, "a leaf whose check failed must be retried with the verdict, tagged"
    assert "[Glyph · leaf_retry_feedback]\nPREVIOUS ATTEMPT FAILED — fix this:\n" in told[0]
    assert told[0].startswith("A\n") or "\nA\n" in told[0]              # the leaf's own task is kept
    assert await _spoke(db, "leaf_retry_feedback")


async def test_a_revised_plan_leaf_hears_the_coordinators_instruction_tagged(db, tmp_path):
    # A task the coordinator revised before it ever ran: the instruction is said as what it is —
    # never as a failed attempt that did not happen — and only to the attempt that reads it.
    from glyph.builtin.tools import DelegateTool
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode, resolve_blueprint_base
    await _session(db)
    s = BlueprintStore(resolve_blueprint_base("", str(tmp_path / "p")))
    s.write_node("s1", TaskNode(id="root", title="root", children=["a"]))
    s.write_node("s1", TaskNode(id="a", title="A", parent="root", retry_note="Put it in lib/."))
    llm = _Recording()
    await _run(_engine(db, tmp_path, llm, lambda: [DelegateTool()]), "run", run_mode="execute_plan")
    told = _told(llm, "coordinator_revision")
    assert len(told) == 1
    assert ("[Glyph · coordinator_revision]\nGlyph's coordinator revised this task.\n"
            "For this attempt: Put it in lib/.") in told[0]
    assert "PREVIOUS ATTEMPT FAILED" not in told[0]
    assert told[0].startswith("A\n") or "\nA\n" in told[0]
    assert await _spoke(db, "coordinator_revision")
    assert s.get_node("s1", "a").retry_note == ""
