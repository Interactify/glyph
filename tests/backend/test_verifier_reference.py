"""A quality goal is judged against the reference its plan produced, not against prose. The
verifier's task text is what carries it."""
import pytest_asyncio

import glyph.agent.engine as engine_mod
from glyph.agent.engine import Engine
from glyph.knowledge.store import KnowledgeStore
from glyph.persistence.db import Database
from glyph.tools.base import ToolRegistry


@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    try:
        yield d
    finally:
        await d.close()


async def _verifier(db, tmp_path, monkeypatch, seen):
    async def fake_run_agent(task, llm, registry, emit, **kw):
        seen["task"] = task
        return [{"role": "assistant", "content": "APPROVED\nfine"}]
    import glyph.agent.loop as loop_mod
    monkeypatch.setattr(loop_mod, "run_agent", fake_run_agent)
    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    engine = Engine(db=db, llm_factory=lambda model=None: object(),
                    registry_factory=lambda store=None, disabled=None: ToolRegistry([]),
                    store_factory=lambda pid: store, broadcast=lambda d: None)
    return engine._make_verifier(project_id="p1", session_id="s1", store=store,
                                 main_model="m", disabled_tools=set(), limit=8192,
                                 sub_cap=5, emit=lambda e: None)


async def test_reference_reaches_the_verifier(db, tmp_path, monkeypatch):
    seen = {}
    verifier = await _verifier(db, tmp_path, monkeypatch, seen)
    await verifier([{"role": "assistant", "content": "done"}], task="Terrain",
                   reference="docs/target.png — compare ?shot=tactical: palette, detail")
    assert "REFERENCE (compare against this" in seen["task"]
    assert "docs/target.png" in seen["task"] and "palette, detail" in seen["task"]


async def test_no_reference_no_section(db, tmp_path, monkeypatch):
    seen = {}
    verifier = await _verifier(db, tmp_path, monkeypatch, seen)
    await verifier([{"role": "assistant", "content": "done"}], task="Terrain")
    assert "REFERENCE" not in seen["task"]


async def test_a_milestone_is_judged_against_its_own_reference(tmp_path):
    """`_judge_leaf` forwards `node.reference`; the MILESTONE judge did not, so a container whose
    promise names the reference it is measured against was judged on prose alone."""
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode
    bp = BlueprintStore(str(tmp_path / "bp"))
    bp.write_node("s1", TaskNode(id="02-look", title="Look", children=["02a"],
                                 acceptance="the world looks AAA",
                                 reference="docs/target.png — compare ?shot=tactical: palette"))
    bp.write_node("s1", TaskNode(id="03-x", title="X", children=["03a"], acceptance="works"))
    seen = {}

    async def _verifier_fn(messages, *, task="", acceptance="", node_id="", reference=""):
        seen[node_id] = reference
        return True, "ok"

    engine = Engine.__new__(Engine)
    judge = engine._milestone_verifier(_verifier_fn, bp, "s1")
    await judge("Look", "the world looks AAA", "02-look", "all done")
    await judge("X", "works", "03-x", "all done")
    assert seen["02-look"] == "docs/target.png — compare ?shot=tactical: palette"
    assert seen["03-x"] == ""
