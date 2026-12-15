"""The offer mechanism is gone: no module, no extra message, no instruction injected into the
next run. The tools it used to trigger (`plan_from_here`, `file_findings`, `keep_journey`) are
unaffected — a person can still ask for them directly; see test_journey_offer.py's surviving
`keep_journey` tests for that."""
import pytest
import pytest_asyncio


def test_the_offers_module_is_gone():
    with pytest.raises(ModuleNotFoundError):
        import glyph.agent.offers  # noqa: F401


async def test_a_long_finished_run_adds_no_extra_assistant_message():
    import glyph.agent.engine as engine_mod
    from glyph.agent.engine import Engine
    from glyph.knowledge.store import KnowledgeStore
    from glyph.persistence.db import Database
    from glyph.tools.base import ToolRegistry

    LONG = "Findings: " + "x" * 900

    async def _db(tmp_path):
        return await Database.connect(str(tmp_path / "t.db"))

    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as td:
        tmp_path = Path(td)
        db = await _db(tmp_path)
        try:
            async def fake_run_task(task, llm, registry, store, emit, **kw):
                emit(engine_mod.ev.AssistantMessageComplete(content=LONG))
                return [{"role": "assistant", "content": LONG}]

            import unittest.mock
            with unittest.mock.patch.object(engine_mod, "run_task", fake_run_task):
                e = Engine(db=db, llm_factory=lambda m=None: object(),
                          registry_factory=lambda store=None, disabled=None: ToolRegistry([]),
                          store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"),
                                                                   str(tmp_path / f"p_{pid}")),
                          broadcast=lambda b: None)
                await db.create_project("p1", "P")
                await db.create_session("s1", "p1", "S")
                e.start()
                await e.enqueue("s1", "p1", "review this")
                await e.resume(); await e.queue_idle()

            msgs = await db.get_messages("s1")
            assistant_msgs = [m for m in msgs if m.get("role") == "assistant"]
            assert len(assistant_msgs) == 1, "a run must not post a second, self-generated message"
            assert not any("Shall I" in (m.get("content") or "") for m in msgs)
        finally:
            await db.close()
