import pytest_asyncio
from glyph.agent.engine import Engine
from glyph.agent.llm import AssistantTurn
from glyph.tools.base import ToolRegistry
from glyph.tools.shell import ShellTool
from glyph.knowledge.store import KnowledgeStore
from glyph.persistence.db import Database


@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    try:
        yield d
    finally:
        await d.close()


class _CaptureLLM:
    def __init__(self): self.system = None
    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        if self.system is None:
            self.system = next((m["content"] for m in messages if m["role"] == "system"), "")
        return AssistantTurn(content="done", tool_calls=[])


async def test_scheduler_created_session_run_carries_the_project_role(db, tmp_path):
    # A fresh session (as the scheduler creates) still runs with the project role in context.
    await db.create_project("p1", "P", role="Projekt: fintech-mobilapp.")
    await db.create_session("s1", "p1", "⏰ cron")
    llm = _CaptureLLM()
    eng = Engine(
        db=db, llm_factory=lambda model=None: llm,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([ShellTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda e: None,
    )
    eng.start()
    await eng.enqueue("s1", "p1", "kør den planlagte opgave")
    await eng.resume()
    await eng.queue_idle()
    assert llm.system is not None and "fintech-mobilapp" in llm.system
