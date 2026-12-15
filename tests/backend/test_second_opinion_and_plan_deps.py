"""Tests for fast, non-timing-out second opinion (tree outline with after/checks, greenfield hint,
step cap wrap-up, blueprint citation resolution) and deterministic interface-vs-after checks in
plan_review."""
from __future__ import annotations

import json
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from glyph.agent import second_opinion as so
from glyph.agent.engine import Engine
from glyph.agent.llm import AssistantTurn, ToolCall
from glyph.knowledge.blueprint import BlueprintStore, TaskNode
from glyph.knowledge.plan_review import check_interface_dependencies, plan_review
from glyph.knowledge.store import KnowledgeStore
from glyph.tools.base import ToolRegistry


def _node(nid: str, title: str = "", *, after=(), interfaces: str = "", checks=(),
          body: str = "", acceptance: str = "done", children=(), parent=None):
    return SimpleNamespace(
        id=nid, title=title or nid, after=list(after), interfaces=interfaces,
        checks=list(checks), body=body, acceptance=acceptance,
        children=list(children), parent=parent, status="todo",
        components=[], covers=[], reference="", makes_reference=0,
    )


def test_render_tree_includes_after_and_checks_without_truncating_large_plan():
    nodes = [
        _node("00-scaffold", "Scaffold", after=[],
              checks=[{"type": "file_exists", "path": "package.json"},
                      {"type": "command", "cmd": "npm run build"}],
              interfaces="Produces: skeleton. Consumed by every later task."),
        _node("06-blocks", "Blocks", after=["00-scaffold"],
              interfaces="Produces: EntityBase. Consumed by 07 (bump contract)."),
        _node("07-enemies", "Enemies", after=["00-scaffold"],
              checks=[{"type": "command", "cmd": "npx vitest run src/sim/enemies"}],
              interfaces="Produces: enemies. Consumed by 08."),
    ]
    out = so.render_tree(nodes)
    assert "after: (none)" in out
    assert "after: 00-scaffold" in out
    assert "checks: file_exists(package.json), command(npm run build)" in out
    assert "checks: command(npx vitest run src/sim/enemies)" in out
    assert not out.endswith("(cut)")


def test_check_interface_dependencies_catches_missing_edges_and_reduces_transitive():
    nodes = [
        _node("00-scaffold", after=[]),
        _node("01-docs", after=["00-scaffold"], interfaces="Produces: docs. Consumed by tasks 02–05."),
        _node("02-engine", after=["00-scaffold"]),
        _node("03-input", after=["00-scaffold"]),
        _node("04-physics", after=["02-engine"]),
        _node("05-mario", after=["02-engine", "03-input", "04-physics"],
              interfaces="Consumes: 02-engine, 03, 04."),
        _node("06-blocks", after=["04-physics"],
              interfaces="Produces: EntityBase. Consumed by 07 (bump contract), 08 (items)."),
        _node("07-enemies", after=["05-mario"]),  # missing 06-blocks!
        _node("08-powerups", after=["06-blocks", "07-enemies"],
              interfaces="Consumed by 09 (wiring), 10/11 (audio/render)."),
        _node("09-levels", after=["07-enemies"]),  # missing 08-powerups!
        _node("10-audio", after=["09-levels"]),
        _node("11-render", after=["09-levels"]),
    ]
    probs = check_interface_dependencies(nodes)
    pairs = {(p.task_id, p.message) for p in probs}
    assert all(p.code == "missing-interface-dependency" and p.severity == "error" for p in probs)

    # 01-docs missing on 02-engine and 03-input, NOT redundantly on 04-physics / 05-mario (which wait on 02/03)
    docs_consumers = {p.task_id for p in probs if "'01-docs'" in p.message}
    assert docs_consumers == {"02-engine", "03-input"}

    # 06-blocks missing on 07-enemies (08-powerups already has 06-blocks)
    blocks_consumers = {p.task_id for p in probs if "'06-blocks'" in p.message}
    assert blocks_consumers == {"07-enemies"}

    # 08-powerups missing on 09-levels (10/11 transitively wait on 09-levels, so reduced to 09-levels)
    pow_consumers = {p.task_id for p in probs if "'08-powerups'" in p.message}
    assert pow_consumers == {"09-levels"}


def test_check_interface_dependencies_accepts_satisfied_and_prose_interfaces():
    nodes = [
        _node("01-core", after=[], interfaces="Produces: core API (16 px tiles, 60 Hz). Consumed by 02 (runtime)."),
        _node("02-runtime", after=["01-core"], interfaces="Consumes: 01-core. Consumed by 03."),
        _node("03-ship", after=["02-runtime"], interfaces="Consumes: everything."),
    ]
    rev = plan_review(nodes)
    assert rev.ok is True
    assert not [p for p in rev.problems if p.code == "missing-interface-dependency"]


async def test_second_opinion_greenfield_hint_and_blueprint_citations_confirmed(db):
    """On a greenfield repo with a blueprint tree, second opinion gets the greenfield hint and
    its blueprint file:line citations (e.g. `02-core.md:1`) are verified as confirmed."""
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        work = root / "empty-game"
        work.mkdir()
        await db.create_project("p1", "Game", root_dir=str(work))
        await db.create_session("s1", "p1", "Plan")
        await db.set_session_working_dir("s1", str(work))
        store = KnowledgeStore(str(root / "g"), str(root / "p"))
        bp = BlueprintStore(str(work / ".glyph"))
        bp.write_node("s1", TaskNode(id="01-setup", title="Setup", body="init"))
        bp.write_node("s1", TaskNode(id="02-core", title="Core", body="core", after=["01-setup"]))

        seen_prompts: list[str] = []

        class _Reviewer:
            model = "glm"

            async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
                seen_prompts.append(messages[0]["content"])
                return AssistantTurn(
                    "1. Setup precedes Core — confirmed (`02-core.md:1`).\nVERDICT: holds",
                    [],
                )

        events = []
        eng = Engine(
            db=db,
            llm_factory=lambda model=None: _Reviewer(),
            registry_factory=lambda store=None, disabled=None: ToolRegistry([]),
            store_factory=lambda pid: store,
            model_resolver=lambda s: ("glm", "glm"),
            broadcast=lambda d: None,
            reflect_enabled=lambda: False,
            llm_settings={"model": "glm", "base_url": "http://x/v1"},
        )
        nodes = bp.list_nodes("s1")
        tree = eng._second_opinion_tree("s1", store, nodes)
        item = SimpleNamespace(session_id="s1", project_id="p1", text="Build a game")
        await eng._second_opinion(
            item=item, store=store, answer="Plan ready.", tree=tree, checked=[],
            roots=[("empty-game", str(work))], run_llm=_Reviewer(), main_model="glm",
            disabled_tools=frozenset(), limit=64000, sub_cap=0,
            emit=events.append, work_dir=str(work),
        )
        assert seen_prompts and "empty/greenfield" in seen_prompts[0]
        done_ev = next(e for e in events if getattr(e, "type", "") == "delegation_complete")
        assert done_ev.review["verdict"] == "holds"
        assert done_ev.review["warning"] == ""


async def test_second_opinion_step_cap_wraps_up_cleanly(db, monkeypatch):
    """When llm_max_steps=0 (unlimited) and a reviewer keeps calling tools, SECOND_OPINION_MAX_STEPS
    stops it and triggers a clean tool-free wrap-up turn instead of running for 10 minutes."""
    from glyph.builtin.tools import FilesTool

    monkeypatch.setattr(so, "SECOND_OPINION_MAX_STEPS", 3)
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        work = root / "proj"
        work.mkdir()
        (work / "a.py").write_text("x = 1\ny = 2\n")
        await db.create_project("p1", "P", root_dir=str(work))
        await db.create_session("s1", "p1", "S")
        store = KnowledgeStore(str(root / "g"), str(root / "p"))

        calls = 0

        class _GreedyReviewer:
            model = "glm"

            async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
                nonlocal calls
                calls += 1
                if not tools:
                    return AssistantTurn(
                        "Claim 1 checked (`a.py:1`).\nCHECKED: 1 of 5\nVERDICT: holds",
                        [],
                    )
                return AssistantTurn("", [ToolCall(f"c{calls}", "files",
                                                   json.dumps({"action": "read", "path": "a.py"}))])

        events = []
        eng = Engine(
            db=db,
            llm_factory=lambda model=None: _GreedyReviewer(),
            registry_factory=lambda store=None, disabled=None: ToolRegistry([FilesTool()]),
            store_factory=lambda pid: store,
            model_resolver=lambda s: ("glm", "glm"),
            broadcast=lambda d: None,
            reflect_enabled=lambda: False,
            llm_settings={"model": "glm", "base_url": "http://x/v1"},
        )
        item = SimpleNamespace(session_id="s1", project_id="p1", text="Check a.py")
        await eng._second_opinion(
            item=item, store=store, answer="a.py:1 sets x.", tree="", checked=[],
            roots=[("proj", str(work))], run_llm=_GreedyReviewer(), main_model="glm",
            disabled_tools=frozenset(), limit=64000, sub_cap=0,
            emit=events.append, work_dir=str(work),
        )
        # 3 tool steps + 1 tool-free wrap-up turn = 4 calls total
        assert calls == 4
        done_ev = next(e for e in events if getattr(e, "type", "") == "delegation_complete")
        assert done_ev.ok is True
        assert "1 of the 5 claims" in done_ev.review["warning"]
