"""Planning driven by talking, no buttons: plan_project starts it, plan_run runs it (through the
same gate the HTTP endpoint uses), set_phase_stops paces it. Each call carries the person's own
words and is wired ONLY on the main chat registry — a sub-agent, a review run, or an explore run
must never be able to start or run a plan on its own initiative."""
import pytest

import glyph.agent.engine as engine_mod


def test_persona_points_at_the_planning_tools():
    """Every run shares the persona and only the main chat has the planning tools, so the persona
    names none of them; each is described where it is exposed. The persona keeps the tool-free
    trigger: planning a whole project happens when the person asks."""
    from glyph.agent.persona import SYSTEM_PERSONA
    from glyph.builtin.plan_chat_tools import PlanProjectTool, SetPhaseStopsTool
    assert "plan_project" not in SYSTEM_PERSONA
    assert "planning a whole project happens when the person asks" in SYSTEM_PERSONA.lower()
    assert PlanProjectTool.description.startswith("When the person asks for a plan")
    assert "plan_run" in PlanProjectTool.description and "plan_run" in SetPhaseStopsTool.description
from glyph.agent.engine import Engine
from glyph.builtin.plan_chat_tools import (PlanProjectTool, PlanProjectArgs, PlanRunTool, PlanRunArgs,
                                           SetPhaseStopsTool, SetPhaseStopsArgs,
                                           PlanFromHereTool, PlanFromHereArgs)
from glyph.knowledge.requirements import LedgerStore
from glyph.knowledge.store import KnowledgeStore
from glyph.persistence.db import Database
from glyph.tools.base import ToolRegistry

import pytest_asyncio


class _FakeLLM:
    """Stands in for OllamaClient: only the guarded methods the engine calls before run_task."""
    model = "m"

    def use_profile(self, name):
        pass

    def set_effort(self, value):
        pass

    def effective_effort(self):
        return ""


def _wire(t, tmp_path):
    t.db, t.session_id, t.fallback_dir = None, "s1", str(tmp_path)
    return t


def _wire_plan_run(tmp_path):
    t = _wire(PlanRunTool(), tmp_path)

    async def messages():
        return ["kør planen"]
    t.messages_provider = messages
    return t


async def test_plan_project_calls_the_engine_and_records_the_words(tmp_path):
    seen = []
    t = _wire(PlanProjectTool(), tmp_path)

    async def start(mode):
        seen.append(mode)
        return {"ok": True}
    t.start_planning = start
    res = await t.run(PlanProjectArgs(mode="rest", quote="planlæg resten af projektet"))
    assert res["ok"] and seen == ["rest"]


async def test_plan_project_refuses_without_the_persons_words(tmp_path):
    t = _wire(PlanProjectTool(), tmp_path)
    t.start_planning = None
    res = await t.run(PlanProjectArgs(mode="new", quote=""))
    assert res["ok"] is False


async def test_plan_run_goes_through_the_gate(tmp_path):
    t = _wire_plan_run(tmp_path)

    async def run(text):
        return {"ok": False, "blocked": True, "review": {"problems": [{"message": "R1 has no task"}]}}
    t.run_plan = run
    res = await t.run(PlanRunArgs(quote="kør"))
    assert res["ok"] is False and "R1 has no task" in res["error"]


async def test_plan_run_refuses_without_the_persons_words(tmp_path):
    t = _wire_plan_run(tmp_path)

    async def run(text):
        raise AssertionError("must not reach the gate without the person's words")
    t.run_plan = run
    res = await t.run(PlanRunArgs(quote=""))
    assert res["ok"] is False


async def test_plan_run_refuses_a_quote_the_person_did_not_say(tmp_path):
    t = _wire_plan_run(tmp_path)

    async def messages():
        return ["please continue the plan"]
    t.messages_provider = messages
    called = []

    async def run(text):
        called.append(text)
        return {"ok": True}
    t.run_plan = run

    res = await t.run(PlanRunArgs(quote="kør"))
    assert res["ok"] is False
    assert "quote the person's words" in res["error"]
    assert called == [], "an invented quote must not reach the plan gate"


@pytest.mark.parametrize("said,quote,ok", [
    ("Kør planen\n nu, tak", "kør planen nu", True),         # case and line breaks are not the words
    ("Ja!", "ja", True),                                      # a whole answer, however short
    ("Jamen vent lidt", "ja", False),                         # a fragment of another word is not one
    ("Kør planen", "ø", False),
])
async def test_plan_run_matches_the_words_not_their_spelling(tmp_path, said, quote, ok):
    t = _wire_plan_run(tmp_path)

    async def messages():
        return [said]

    async def run(text):
        return {"ok": True}
    t.messages_provider, t.run_plan = messages, run
    assert (await t.run(PlanRunArgs(quote=quote)))["ok"] is ok


async def test_plan_run_surfaces_a_non_blocked_error(tmp_path):
    """`request_plan_run` can fail for reasons other than a review block (e.g. "no such session").
    That message must reach the model, not get flattened into a bare {"ok": False}."""
    t = _wire_plan_run(tmp_path)

    async def run(text):
        return {"ok": False, "error": "no such session"}
    t.run_plan = run
    res = await t.run(PlanRunArgs(quote="kør"))
    assert res["ok"] is False and res["error"] == "no such session"


async def test_set_phase_stops_writes_the_ledger(tmp_path):
    LedgerStore(str(tmp_path)).save("s1", LedgerStore(str(tmp_path)).load("s1"))
    res = await _wire(SetPhaseStopsTool(), tmp_path).run(SetPhaseStopsArgs(on=False, quote="kør resten uden stop"))
    assert res["ok"] and LedgerStore(str(tmp_path)).load("s1").phase_stops is False


async def test_set_phase_stops_refuses_without_a_ledger(tmp_path):
    res = await _wire(SetPhaseStopsTool(), tmp_path).run(SetPhaseStopsArgs(on=False, quote="kør resten uden stop"))
    assert res["ok"] is False


async def test_set_phase_stops_refuses_without_the_persons_words(tmp_path):
    LedgerStore(str(tmp_path)).save("s1", LedgerStore(str(tmp_path)).load("s1"))
    res = await _wire(SetPhaseStopsTool(), tmp_path).run(SetPhaseStopsArgs(on=False, quote=""))
    assert res["ok"] is False


async def test_unwired_tools_are_not_available(tmp_path):
    for tool, args in ((PlanProjectTool(), PlanProjectArgs(mode="new", quote="x")),
                       (PlanRunTool(), PlanRunArgs(quote="x"))):
        assert (await tool.run(args))["ok"] is False


# ---- engine-level wiring: the tool must actually reach the queue ------------------------------

@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    try:
        yield d
    finally:
        await d.close()


async def test_plan_run_wiring_checks_quotes_against_user_messages(db, tmp_path, monkeypatch):
    results = []

    async def fake_run_task(task, llm, registry, store, emit, **kw):
        if not results:
            tool = registry.get("plan_run")
            results.append(await tool.run(PlanRunArgs(quote="kør")))
            results.append(await tool.run(PlanRunArgs(quote="please continue")))
        return []

    monkeypatch.setattr(engine_mod, "run_task", fake_run_task)
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "one")

    def registry_factory(store=None, disabled=None, project_id=None):
        return ToolRegistry([PlanRunTool()])

    engine = Engine(
        db=db,
        llm_factory=lambda model=None: _FakeLLM(),
        registry_factory=registry_factory,
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / f"p_{pid}")),
        broadcast=lambda b: None,
    )
    requested = []

    async def request_plan_run(session_id, text):
        requested.append((session_id, text))
        return {"ok": True}
    engine.request_plan_run = request_plan_run
    engine.start()

    await engine.enqueue("s1", "p1", "please continue the plan")
    await engine.resume()
    await engine.queue_idle()
    await engine.stop()

    assert results[0]["ok"] is False
    assert results[1]["ok"] is True
    assert requested == [("s1", "please continue")]


async def test_plan_project_wiring_queues_a_project_build_run(db, tmp_path, monkeypatch):
    """Drive one real queue item through Engine._run with a fake run_task that pulls plan_project
    straight from the wired registry and calls it, the way the model would through a tool call.
    Proves the wiring end to end: the callback set on the tool must actually reach `self.enqueue`
    with force_skill="project-build" for THIS session."""
    seen: dict = {}

    async def fake_run_task(task, llm, registry, store, emit, **kw):
        # Only the FIRST run (the person's own message) calls plan_project — the run it then
        # enqueues (force_skill="project-build") is the plan actually being built, not another
        # call to start planning again, or this would loop forever.
        if "result" not in seen:
            tool = registry.get("plan_project")
            seen["result"] = await tool.run(PlanProjectArgs(mode="new", quote="lav en komplet plan"))
        return []

    monkeypatch.setattr(engine_mod, "run_task", fake_run_task)

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "one")

    def registry_factory(store=None, disabled=None, project_id=None):
        disabled = disabled or set()
        tools = [PlanProjectTool(), PlanRunTool(), SetPhaseStopsTool()]
        return ToolRegistry([t for t in tools if t.name not in disabled])

    engine = Engine(
        db=db,
        llm_factory=lambda model=None: _FakeLLM(),
        registry_factory=registry_factory,
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / f"p_{pid}")),
        broadcast=lambda b: None,
    )
    engine.start()

    # Spy on enqueue (still calling through) so we can see exactly what plan_project's wired
    # callback queued, even after the worker has drained and finished it.
    orig_enqueue = engine.enqueue
    enqueue_calls: list[dict] = []

    async def spy_enqueue(session_id, project_id, text, **kw):
        enqueue_calls.append({"session_id": session_id, "project_id": project_id,
                              "force_skill": kw.get("force_skill")})
        return await orig_enqueue(session_id, project_id, text, **kw)
    engine.enqueue = spy_enqueue

    await engine.enqueue("s1", "p1", "a task")
    await engine.resume()
    await engine.queue_idle()

    assert seen.get("result", {}).get("ok") is True, seen.get("result")
    assert any(c["session_id"] == "s1" and c["force_skill"] == "project-build" for c in enqueue_calls), (
        f"plan_project must enqueue a project-build run for this session; saw {enqueue_calls}")


async def test_plan_project_new_is_refused_on_a_started_tree_and_rest_preserves_state(db, tmp_path, monkeypatch):
    """Fix round 1, Finding 1: `_plan_sessions` only covers a plan while `execute_plan` is
    actively running — NOT a plan paused at a phase stop. Without a second guard, a stray
    `plan_project(mode="new")` on a session whose tree already has work done would wipe an
    approved, extracted ledger out from under a live, partly-executed task tree.

    This drives two real queue items through the same session: the first asks for mode="new" on
    a tree with a DONE node and must be refused (naming "rest"), leaving the ledger untouched; the
    second asks for mode="rest" and must succeed while keeping the existing requirements,
    decisions and approved_nodes — only mode/confirmed/extracted may move."""
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode
    from glyph.knowledge.requirements import Decision, Ledger, Requirement

    calls: list[dict] = []

    async def fake_run_task(task, llm, registry, store, emit, **kw):
        tool = registry.get("plan_project")
        if len(calls) == 0:
            calls.append(await tool.run(PlanProjectArgs(mode="new", quote="lav en komplet plan")))
        elif len(calls) == 1:
            calls.append(await tool.run(
                PlanProjectArgs(mode="rest", quote="planlæg resten af projektet")))
        # A third round (the project-build run mode="rest" itself enqueues) must not call
        # plan_project again, or this would recurse forever.
        return []

    monkeypatch.setattr(engine_mod, "run_task", fake_run_task)

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "one")

    def registry_factory(store=None, disabled=None, project_id=None):
        disabled = disabled or set()
        tools = [PlanProjectTool(), PlanRunTool(), SetPhaseStopsTool()]
        return ToolRegistry([t for t in tools if t.name not in disabled])

    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p_p1"))

    # A task tree that has already started — one DONE node.
    bp = BlueprintStore(str(store.project_dir))
    bp.write_node("s1", TaskNode(id="t1", title="root", status="done"))

    # Pre-existing, approved ledger state that a "rest" reset must NOT throw away.
    ls = LedgerStore(str(store.project_dir))
    led = Ledger()
    led.requirements = [Requirement(id="R1", area="general", text="sounds", quote="q")]
    led.decisions = [Decision(area="general", question="q?", options=["a"], recommended="a",
                              answer="a", took_recommendation=True, by="user")]
    led.approved_nodes = ["t1"]
    led.confirmed = True
    led.extracted = True
    ls.save("s1", led)

    engine = Engine(
        db=db,
        llm_factory=lambda model=None: _FakeLLM(),
        registry_factory=registry_factory,
        store_factory=lambda pid: store,
        broadcast=lambda b: None,
    )
    engine.start()

    # Intercept the INTERNAL enqueue `_start_planning` makes for the continuation
    # (force_skill="project-build") without calling through: letting that continuation actually
    # run would immediately re-run ledger extraction (_prepare_ledger, part of the ordinary
    # project-build pipeline) and flip `extracted` back to True — a real and correct later step,
    # but not what this test is isolating. Every other enqueue (the two top-level messages that
    # drive round 1 and round 2) still calls through normally.
    orig_enqueue = engine.enqueue
    enqueue_calls: list[dict] = []

    async def spy_enqueue(session_id, project_id, text, **kw):
        enqueue_calls.append({"force_skill": kw.get("force_skill")})
        if kw.get("force_skill") == "project-build":
            return True
        return await orig_enqueue(session_id, project_id, text, **kw)
    engine.enqueue = spy_enqueue

    # -- round 1: mode="new" on a started tree is refused, and changes nothing -----------------
    await engine.enqueue("s1", "p1", "a task")
    await engine.resume()
    await engine.queue_idle()

    assert calls[0]["ok"] is False
    assert "rest" in calls[0]["error"], calls[0]

    led_after_refusal = ls.load("s1")
    assert [r.id for r in led_after_refusal.requirements] == ["R1"]
    assert led_after_refusal.approved_nodes == ["t1"]
    assert led_after_refusal.confirmed is True     # untouched by the refused call
    assert led_after_refusal.extracted is True
    assert not any(c["force_skill"] == "project-build" for c in enqueue_calls), (
        "the refused call must not queue a project-build continuation")

    # -- round 2: mode="rest" on the same session succeeds and preserves state -----------------
    await engine.enqueue("s1", "p1", "another task")
    await engine.resume()
    await engine.queue_idle()

    assert calls[1]["ok"] is True, calls[1]
    assert any(c["force_skill"] == "project-build" for c in enqueue_calls)

    led_after_rest = ls.load("s1")
    assert [r.id for r in led_after_rest.requirements] == ["R1"]
    assert led_after_rest.requirements[0].text == "sounds"
    assert len(led_after_rest.decisions) == 1
    assert led_after_rest.decisions[0].question == "q?"
    assert led_after_rest.approved_nodes == ["t1"]
    assert led_after_rest.mode == "rest"
    assert led_after_rest.confirmed is False       # the interview re-opens
    assert led_after_rest.extracted is False       # extraction will re-run (now idempotent)


# ---- plan_from_here --------------------------------------------------------------------

async def test_plan_from_here_enqueues_the_plan_task_run(tmp_path):
    seen = {}
    t = _wire(PlanFromHereTool(), tmp_path)

    async def start(text, force_skill):
        seen.update(text=text, force_skill=force_skill)
        return {"ok": True}
    t.start_plan_task = start
    res = await t.run(PlanFromHereArgs(quote="planlæg det vi har aftalt"))
    assert res["ok"] is True
    assert seen["force_skill"] == "plan-task"
    assert "break the FIRST milestone into a task tree" in seen["text"]
    # Say where it lands, as the removed button's toast did. A bare `{"ok": true}` leaves the
    # person with nowhere to look for the thing they just asked for.
    assert "Plan tab" in res.get("note", "")


async def test_plan_from_here_does_not_claim_a_plan_when_the_queue_refused(tmp_path):
    t = _wire(PlanFromHereTool(), tmp_path)

    async def start(text, force_skill):
        return {"ok": False, "error": "a plan run is already queued for this session"}
    t.start_plan_task = start
    res = await t.run(PlanFromHereArgs(quote="planlæg det"))
    assert res["ok"] is False and "note" not in res


async def test_plan_from_here_refuses_without_the_persons_words(tmp_path):
    tool = _wire(PlanFromHereTool(), tmp_path)
    assert (await tool.run(PlanFromHereArgs(quote="")))["ok"] is False


async def test_plan_from_here_unwired_is_not_available(tmp_path):
    # Named distinctly from the plan_project/plan_run test above with the same shape — an earlier
    # draft reused `test_unwired_tools_are_not_available` here, which silently shadowed that test
    # in this module's namespace (pytest never collected it; only the last definition of a
    # duplicate name survives at import time).
    assert (await PlanFromHereTool().run(PlanFromHereArgs(quote="x")))["ok"] is False


def test_the_new_tools_are_registered_and_review_blocked():
    from glyph.builtin import builtin_tools
    from glyph.agent.engine import REVIEW_BLOCKED
    names = {m.name for m, _ in builtin_tools()}
    assert "plan_from_here" in names and "plan_from_here" in REVIEW_BLOCKED
    # file_findings filed onto the Improve board, whose screen is gone: no longer a tool.
    assert "file_findings" not in names
