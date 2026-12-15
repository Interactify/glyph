"""`keep_journey`: a person who drove the browser and asks to keep those steps gets a journey
written to the REPOSITORY'S OWN `.glyph/journeys/` — the single directory
`journeys.model.load_journeys` reads, so a kept journey can actually be run.

Two layers, two kinds of test:
* `save_kept_journey` writing a journey, in isolation;
* the engine end to end, through the PRODUCTION wiring (`Engine._run` builds `accept_journey`; the
  test calls the registered tool and never substitutes its own body) — the tool drafts the journey
  from the session's own recorded browser steps at call time (no stored offer state to lean on),
  and lands exactly one file where `load_journeys` finds it. Uses the same fake `run_task` harness
  other engine tests use: `run_task` is replaced so a run ends exactly how the test says, without a
  real LLM."""
import json

import pytest_asyncio

import glyph.agent.engine as engine_mod
from glyph.agent.engine import Engine
from glyph.builtin.plan_chat_tools import KeepJourneyArgs, KeepJourneyTool
from glyph.journeys.kept import kept_journey_path, save_kept_journey
from glyph.journeys.model import Journey, Step, load_journeys
from glyph.knowledge.store import KnowledgeStore
from glyph.persistence.db import Database
from glyph.tools.base import ToolRegistry


# --- save_kept_journey: where `load_journeys` reads --------------------------

def test_saving_writes_one_file_where_load_journeys_reads_it(tmp_path):
    journey = Journey(name="kept-abc123", steps=[Step(action="goto", target="/")])
    path = save_kept_journey(str(tmp_path), journey)
    assert path == tmp_path / ".glyph" / "journeys" / "kept-abc123.yaml"
    assert path.is_file()
    loaded, problems = load_journeys(str(tmp_path))
    assert problems == []
    assert [j.name for j in loaded] == ["kept-abc123"]


def test_a_bad_name_is_refused_rather_than_rewritten(tmp_path):
    import pytest
    with pytest.raises(ValueError):
        kept_journey_path(str(tmp_path), "../escape")


def test_a_journey_with_no_repository_to_land_in_is_refused(tmp_path):
    import pytest
    with pytest.raises(ValueError):
        kept_journey_path("", "kept-abc123")


# --- the engine end to end ---------------------------------------------------

@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    try:
        yield d
    finally:
        await d.close()


def _browser_registry():
    return ToolRegistry([KeepJourneyTool()])


async def test_accepting_writes_the_journey_where_load_journeys_reads_it(db, tmp_path, monkeypatch):
    """The whole point of asking: `Run journeys` reads `<repo>/.glyph/journeys/`, so that is
    where the kept journey has to land. Goes through the PRODUCTION wiring — the tool's
    `accept_journey` is the one `Engine._run` built, not a copy of its body."""
    working_dir = tmp_path / "the_persons_checkout"
    working_dir.mkdir()

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    await db.set_session_working_dir("s1", str(working_dir))
    # The session's own browser steps, already durable (a run's browser tool calls are persisted
    # to `tool_events` as they happen — see engine.py's `_persist`, `add_tool_event`). `keep_journey`
    # drafts from these directly at call time — there is no stored offer draft to read.
    await db.add_tool_event(
        "ev1", "s1", "browser",
        json.dumps({"action": "navigate", "url": "http://localhost:3000/checkout"}),
        json.dumps({"ok": True, "url": "http://localhost:3000/checkout", "elements": []}),
        True)

    accepted = {}

    async def _accept(task, llm, registry, store, emit, **kw):
        tool = registry.get("keep_journey")
        res = await tool.run(KeepJourneyArgs(quote="keep those steps as a journey"))
        accepted.update(res)
        emit(engine_mod.ev.AssistantMessageComplete(content="Kept as a journey."))
        return [{"role": "assistant", "content": "Kept as a journey."}]

    monkeypatch.setattr(engine_mod, "run_task", _accept)
    e = Engine(db=db, llm_factory=lambda m=None: object(),
              registry_factory=lambda store=None, disabled=None: _browser_registry(),
              store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p_p1")),
              broadcast=lambda b: None)
    e.start()
    await e.enqueue("s1", "p1", "keep those steps as a journey")
    await e.resume(); await e.queue_idle()

    assert accepted.get("ok") is True, accepted
    written = sorted((working_dir / ".glyph" / "journeys").glob("*.yaml"))
    assert len(written) == 1, written
    # The answer names the file it actually wrote, and the reader finds it there.
    assert accepted.get("path") == str(written[0])
    loaded, problems = load_journeys(str(working_dir))
    assert problems == []
    assert len(loaded) == 1 and loaded[0].steps


async def test_a_projects_root_dir_wins_over_the_sessions_working_dir(db, tmp_path, monkeypatch):
    """`load_journeys` is handed `_improve_root`'s answer — project root_dir first. The journey has
    to be written against the SAME resolution or the reader looks in the wrong repository."""
    root_dir = tmp_path / "the_project_root"
    working_dir = tmp_path / "somewhere_else"
    root_dir.mkdir(); working_dir.mkdir()

    await db.create_project("p1", "P", root_dir=str(root_dir))
    await db.create_session("s1", "p1", "S")
    await db.set_session_working_dir("s1", str(working_dir))
    await db.add_tool_event(
        "ev1", "s1", "browser",
        json.dumps({"action": "navigate", "url": "http://localhost:3000/checkout"}),
        json.dumps({"ok": True, "url": "http://localhost:3000/checkout", "elements": []}),
        True)

    accepted = {}

    async def _accept(task, llm, registry, store, emit, **kw):
        accepted.update(await registry.get("keep_journey").run(KeepJourneyArgs(quote="yes")))
        emit(engine_mod.ev.AssistantMessageComplete(content="ok"))
        return [{"role": "assistant", "content": "ok"}]

    monkeypatch.setattr(engine_mod, "run_task", _accept)
    e = Engine(db=db, llm_factory=lambda m=None: object(),
              registry_factory=lambda store=None, disabled=None: _browser_registry(),
              store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p_p1")),
              broadcast=lambda b: None)
    e.start()
    await e.enqueue("s1", "p1", "keep it")
    await e.resume(); await e.queue_idle()

    assert accepted.get("ok") is True, accepted
    assert len(load_journeys(str(root_dir))[0]) == 1
    assert list(working_dir.rglob("*")) == []


async def test_accepting_with_no_recorded_browser_steps_writes_nothing(db, tmp_path, monkeypatch):
    """Through the production wiring too: a session with no drivable browser step is refused, and
    the refusal leaves the repository exactly as it was."""
    working_dir = tmp_path / "the_persons_checkout"
    working_dir.mkdir()
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    await db.set_session_working_dir("s1", str(working_dir))

    answered = {}

    async def _accept(task, llm, registry, store, emit, **kw):
        answered.update(await registry.get("keep_journey").run(KeepJourneyArgs(quote="yes")))
        emit(engine_mod.ev.AssistantMessageComplete(content="nothing to keep"))
        return [{"role": "assistant", "content": "nothing to keep"}]

    monkeypatch.setattr(engine_mod, "run_task", _accept)
    e = Engine(db=db, llm_factory=lambda m=None: object(),
              registry_factory=lambda store=None, disabled=None: _browser_registry(),
              store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p_p1")),
              broadcast=lambda b: None)
    e.start()
    await e.enqueue("s1", "p1", "keep it")
    await e.resume(); await e.queue_idle()

    assert answered.get("ok") is False, answered
    assert list(working_dir.rglob("*")) == []
