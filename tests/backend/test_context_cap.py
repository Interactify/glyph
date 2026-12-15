"""Each run keeps its window; how many run at once is the server's `parallel`.

Glyph kept an optional per-server `kv_pool` and gave each of N concurrent runs `kv_pool // N`. The
model server owns its KV cache now and decides how to fit the sequences it runs, so Glyph caps
nothing: N runs launched at once each get the model's window, and N is never above `parallel`.
"""
import asyncio
import copy

import pytest

from glyph import model_servers as ms
from glyph.agent import research
from glyph.agent.llm import AssistantTurn
from glyph.agent.loop import run_agent
from glyph.agent.research import deep_research
from glyph.knowledge.store import KnowledgeStore
from glyph.model_servers import ModelServer, concurrent_budget
from tests.backend.test_parallel_delegates import (
    _Probe, _RoutingLLM, _SeqLLM, _delegate, _engine_run, _registry)

WINDOW = 850_000


def _server(parallel=4):
    return ModelServer("test-cap", "Sparks", "http://test-cap.invalid", "", parallel)


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    from glyph import server
    monkeypatch.setattr(ms, "_limiters", {})
    saved = copy.deepcopy(server.LLM_SETTINGS)
    yield
    server.LLM_SETTINGS.clear()
    server.LLM_SETTINGS.update(saved)


# ── the budget ───────────────────────────────────────────────────────────────────────────────

def test_four_concurrent_runs_each_keep_the_window():
    assert concurrent_budget(_server(), 4, WINDOW) == (4, WINDOW)


def test_a_single_run_keeps_the_whole_window():
    assert concurrent_budget(_server(), 1, WINDOW) == (1, WINDOW)


def test_the_width_never_exceeds_the_servers_parallel_slots():
    assert concurrent_budget(_server(parallel=4), 6, WINDOW) == (4, WINDOW)
    assert concurrent_budget(_server(parallel=1), 4, WINDOW) == (1, WINDOW)


def test_a_client_with_no_known_server_runs_alone_with_its_window():
    assert concurrent_budget(None, 4, WINDOW) == (1, WINDOW)
    assert concurrent_budget(object(), 4, WINDOW) == (1, WINDOW)


def test_the_width_is_read_from_the_live_settings():
    """A client built before the person raised `parallel` obeys the new number."""
    from glyph import server
    snap = _server(parallel=1)
    server.LLM_SETTINGS["model_servers"] = [
        {"id": snap.id, "name": snap.name, "base_url": snap.base_url, "parallel": 4}]
    server.LLM_SETTINGS["base_url"] = snap.base_url
    ms.set_settings_source(lambda: server.LLM_SETTINGS)
    assert concurrent_budget(snap, 4, WINDOW) == (4, WINDOW)


# ── deep research: a round's width and each researcher's window ──────────────────────────────

class _ResearchLLM:
    def __init__(self, contents, server):
        self.contents = list(contents)
        self.server = server
        self.model = "m"

    async def complete(self, messages, tools, **kw):
        c = self.contents.pop(0) if self.contents else ""
        return AssistantTurn(content=c, tool_calls=[])


class _Reg:
    def get(self, name):
        return None


async def _research(monkeypatch, tmp_path, subqs, server):
    seen, state = [], {"now": 0, "peak": 0}

    async def fake_run_agent(task, llm, reg, emit, **kw):
        seen.append(kw["context_limit"])
        state["now"] += 1
        state["peak"] = max(state["peak"], state["now"])
        await asyncio.sleep(0.03)
        state["now"] -= 1
        emit(type("E", (), {"type": "assistant_message_complete", "content": "found"})())
        return []

    monkeypatch.setattr(research, "run_agent", fake_run_agent)
    llm = _ResearchLLM(["\n".join(subqs), "## Summary\nok", ""], server)
    await deep_research("topic", "grundig", llm=llm, registry_factory=_Reg,
                        store=KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
                        emit=lambda e: None, context_limit=WINDOW)
    return seen, state["peak"]


async def test_four_researchers_at_once_each_keep_the_window(monkeypatch, tmp_path):
    seen, peak = await _research(monkeypatch, tmp_path, ["a", "b", "c", "d"], _server())
    assert peak == 4 and seen == [WINDOW] * 4


async def test_a_research_round_is_no_wider_than_the_server(monkeypatch, tmp_path):
    seen, peak = await _research(monkeypatch, tmp_path, ["a", "b", "c", "d"], _server(parallel=2))
    assert peak == 2 and seen == [WINDOW] * 4


# ── concurrent delegates: the turn's width and each sub-agent's window ───────────────────────

async def test_a_turns_concurrent_delegates_run_no_wider_than_the_server():
    probe = _Probe()

    async def runner(task, playbook=None):
        async with probe.running():
            await asyncio.sleep(0.03)
        return task

    calls = [_delegate(f"c{i}", f"t{i}") for i in range(4)]
    llm = _SeqLLM([AssistantTurn(content="", tool_calls=calls)], parallel=3)
    llm.server = _server(parallel=3)
    await run_agent("go", llm, _registry(runner), lambda e: None, verify_before_done=False,
                    context_limit=WINDOW)
    assert probe.peak == 2, "three slots: two sub-agents, one kept for the orchestrator"


def _sub_limits(events):
    return [e["limit"] for e in events if e.get("type") == "context_usage" and e.get("delegation_id")]


def _main_limits(events):
    return [e["limit"] for e in events
            if e.get("type") == "context_usage" and not e.get("delegation_id")]


async def test_four_concurrent_sub_agents_each_keep_the_window():
    calls = [_delegate(f"c{i}", f"look into {n}") for i, n in enumerate("abcd")]
    llm = _RoutingLLM(calls, parallel=4, barrier=4)
    llm.server = _server()
    _, events, _ = await _engine_run(llm, context_limit=WINDOW)
    assert llm.all_in.is_set()                                   # all four ran at once
    assert set(_sub_limits(events)) == {WINDOW}
    assert set(_main_limits(events)) == {WINDOW}


async def test_the_main_run_keeps_its_window_beside_another_run():
    import contextvars
    llm = _RoutingLLM([_delegate("c1", "look into a")], parallel=4)
    llm.server = _server()
    other = contextvars.copy_context().run(ms.SERVER_LOAD.register_run, llm.server)
    token = ms.SERVER_LOAD.register_run()                 # as the project's worker does
    try:
        _, events, _ = await _engine_run(llm, context_limit=WINDOW)
    finally:
        ms.SERVER_LOAD.release(token)
        ms.SERVER_LOAD.release(other)
    assert set(_main_limits(events)) == {WINDOW}


async def test_a_verifier_is_counted_on_its_server_while_it_judges(tmp_path):
    """Carried from C4's review: a verification is a sequence on the server like any branch."""
    from glyph.agent.engine import Engine
    from glyph.persistence.db import Database
    from glyph.tools.base import ToolRegistry
    server = _server()
    seen: list[int] = []

    class _Judge:
        model = "m"

        def __init__(self):
            self.server = server

        async def complete(self, messages, tools, **kw):
            run = ms.SERVER_LOAD._runs.get(ms._current_run.get())
            seen.append(run.branches.get(ms._server_key(server), 0) if run else -1)
            return AssistantTurn(content="APPROVED\nLooks good.", tool_calls=[])

    db = await Database.connect(str(tmp_path / "t.db"))
    try:
        await db.create_project("p1", "P")
        await db.create_session("s1", "p1", "S")
        store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))
        engine = Engine(db=db, llm_factory=lambda model=None: _Judge(),
                        registry_factory=lambda store=None, disabled=None: ToolRegistry([]),
                        store_factory=lambda pid: store, broadcast=lambda d: None, llm_settings={})
        token = ms.SERVER_LOAD.register_run()
        try:
            verifier = engine._make_verifier(project_id="p1", session_id="s1", store=store,
                                             main_model="m", disabled_tools=set(), limit=WINDOW,
                                             sub_cap=5, emit=lambda e: None)
            await verifier([])
            assert seen and set(seen) == {1}, seen
            assert ms.SERVER_LOAD._runs[token].branches == {}
        finally:
            ms.SERVER_LOAD.release(token)
    finally:
        await db.close()
