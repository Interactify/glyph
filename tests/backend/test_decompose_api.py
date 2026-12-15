"""Test: engine.decompose_node splits a node into children + broadcasts blueprint_updated."""
import json
import pytest
import pytest_asyncio

from glyph.agent.engine import Engine
from glyph.agent.llm import AssistantTurn
from glyph.knowledge.blueprint import BlueprintStore, TaskNode, resolve_blueprint_base
from glyph.knowledge.store import KnowledgeStore
from glyph.persistence.db import Database
from glyph.tools.base import ToolRegistry


class ScriptedLLM:
    """Returns turns in sequence."""

    def __init__(self, turns):
        self.turns = list(turns)
        self.calls = 0

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        turn = self.turns[self.calls % len(self.turns)]
        self.calls += 1
        return turn


@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    try:
        yield d
    finally:
        await d.close()


async def test_decompose_node_writes_children(db, tmp_path):
    """decompose_node splits a leaf into >=2 children; blueprint_updated is broadcast."""
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    # update session to record project_id (already set) and no working_dir
    # (working_dir=None → resolve_blueprint_base uses project dir)

    # Seed a leaf node in the blueprint store
    base = resolve_blueprint_base("", str(tmp_path / "p"))
    bp = BlueprintStore(base)
    bp.write_node("s1", TaskNode(id="root", title="Big task", body="Do something", acceptance="Done"))

    # Planning LLM returns a JSON array with 2 subtasks
    subtasks_json = json.dumps([
        {"id": "step-1", "title": "Sub A", "body": "Do A", "acceptance": "A done"},
        {"id": "step-2", "title": "Sub B", "body": "Do B", "acceptance": "B done"},
    ])
    llm = ScriptedLLM([AssistantTurn(content=subtasks_json, tool_calls=[])])

    broadcasts = []
    engine = Engine(
        db=db,
        llm_factory=lambda model=None: llm,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=broadcasts.append,
    )

    result = await engine.decompose_node("s1", "root")

    assert result["ok"] is True
    children_after = result["children"]
    assert children_after >= 2

    # Verify the nodes were actually written
    nodes = bp.list_nodes("s1")
    node_ids = {n.id for n in nodes}
    assert "step-1" in node_ids
    assert "step-2" in node_ids

    # Verify blueprint_updated was broadcast
    assert any(b.get("type") == "blueprint_updated" for b in broadcasts)


async def test_decompose_node_bad_id_returns_error(db, tmp_path):
    """decompose_node with a non-existent node id returns ok=False gracefully."""
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")

    llm = ScriptedLLM([AssistantTurn(content="[]", tool_calls=[])])
    broadcasts = []
    engine = Engine(
        db=db,
        llm_factory=lambda model=None: llm,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=broadcasts.append,
    )

    result = await engine.decompose_node("s1", "nonexistent-node")

    assert result["ok"] is False
    assert "error" in result
    # No blueprint_updated broadcast for a missing node
    assert not any(b.get("type") == "blueprint_updated" for b in broadcasts)
