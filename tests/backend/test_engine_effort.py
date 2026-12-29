import pytest
import pytest_asyncio

import glyph.agent.engine as engine_mod
from glyph.agent.engine import Engine, _effective_effort, _set_effort
from glyph.agent.effort import resolve_effort
from glyph.knowledge.store import KnowledgeStore
from glyph.persistence.db import Database
from glyph.tools.base import ToolRegistry


class _Client:
    def __init__(self):
        self.effort = None

    def set_effort(self, value):
        self.effort = value

    def effective_effort(self):
        """Stands in for OllamaClient: the engine hands it task/project, it owns the whole chain."""
        return self.effort or ""


class _OldFake:
    """A test double from before this feature — must not blow up."""


def test_set_effort_reaches_a_client_that_supports_it():
    c = _Client()
    _set_effort(c, "high")
    assert c.effort == "high"


def test_set_effort_is_a_no_op_on_a_fake_without_the_method():
    _set_effort(_OldFake(), "high")  # must not raise


def test_task_beats_project_and_empty_falls_through():
    assert resolve_effort("high", "low") == "high"
    assert resolve_effort("", "low") == "low"
    assert resolve_effort("", "") is None


def test_effective_effort_reads_the_clients_full_chain():
    c = _Client()
    _set_effort(c, "off")
    assert _effective_effort(c) == "off"


def test_effective_effort_is_empty_on_a_fake_without_the_method():
    assert _effective_effort(_OldFake()) == ""


# ---- the "do not think" intent has to reach run_agent ----------------------------------------
# Nothing sends `think` any more — not the frontend (api.ts dropped it from the POST body), not
# ./glyph chat, not the TUI, not Electron — so TaskCreate.think always defaults to True. Choosing
# `off` in the composer sets reasoning_effort ONLY. If the engine forwards item.think verbatim,
# loop.py's `if not think and not supports_effort` can never fire, and on a server that rejects
# reasoning_effort (or silently ignores it) `off` becomes a no-op.

class _EffortClient:
    """A client whose resolved effort is fixed, mimicking OllamaClient's four-layer answer."""

    def __init__(self, resolved=""):
        self._resolved = resolved
        self.model = "m"

    def set_effort(self, value):
        if value:                       # task/project wins; otherwise keep the role/global answer
            self._resolved = value

    def effective_effort(self):
        return self._resolved

    def use_profile(self, name):
        pass

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        raise AssertionError("run_task is monkeypatched; the model should never be called")


@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    try:
        yield d
    finally:
        await d.close()


async def _run_capturing_think(db, tmp_path, monkeypatch, *, client, task_effort="",
                               project_effort="", think=True):
    """Drive one real queue item through Engine._run, recording the `think` that reaches run_task
    (which is the value forwarded straight to run_agent)."""
    seen: dict = {}

    async def fake_run_task(task, llm, registry, store, emit, **kw):
        seen["think"] = kw.get("think")
        return []

    monkeypatch.setattr(engine_mod, "run_task", fake_run_task)

    await db.create_project("p1", "P")
    if project_effort:
        await db.set_project_reasoning_effort("p1", project_effort)
    await db.create_session("s1", "p1", "one")

    engine = Engine(
        db=db,
        llm_factory=lambda model=None: client,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / f"p_{pid}")),
        broadcast=lambda b: None,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "a task", think=think, reasoning_effort=task_effort)
    await engine.resume()
    await engine.queue_idle()
    return seen


async def test_effort_off_on_the_task_turns_thinking_off_for_the_run(db, tmp_path, monkeypatch):
    """The bug: picking `off` in the composer left think=True, so the /no_think fallback was dead."""
    seen = await _run_capturing_think(db, tmp_path, monkeypatch,
                                      client=_EffortClient(), task_effort="off")
    assert seen["think"] is False


async def test_effort_off_on_the_project_turns_thinking_off_for_the_run(db, tmp_path, monkeypatch):
    seen = await _run_capturing_think(db, tmp_path, monkeypatch,
                                      client=_EffortClient(), project_effort="off")
    assert seen["think"] is False


async def test_effort_off_from_a_lower_layer_also_turns_thinking_off(db, tmp_path, monkeypatch):
    """Role or global `off` counts too — that is why the engine asks the CLIENT rather than
    re-deriving only the two layers it happens to know."""
    seen = await _run_capturing_think(db, tmp_path, monkeypatch,
                                      client=_EffortClient(resolved="off"))
    assert seen["think"] is False


async def test_a_thinking_level_leaves_thinking_on(db, tmp_path, monkeypatch):
    seen = await _run_capturing_think(db, tmp_path, monkeypatch,
                                      client=_EffortClient(), task_effort="high")
    assert seen["think"] is True


async def test_no_effort_anywhere_leaves_thinking_on(db, tmp_path, monkeypatch):
    """The untouched-install guarantee."""
    seen = await _run_capturing_think(db, tmp_path, monkeypatch, client=_EffortClient())
    assert seen["think"] is True


async def test_the_legacy_think_flag_still_turns_thinking_off(db, tmp_path, monkeypatch):
    """think=False remains honoured for any caller that still sends it."""
    seen = await _run_capturing_think(db, tmp_path, monkeypatch,
                                      client=_EffortClient(), think=False)
    assert seen["think"] is False


# ---- every client built during the run gets the same effort ----------------------------------

async def test_prompt_routing_reapplies_the_runs_effort(db, tmp_path, monkeypatch):
    """Prompt-based model routing builds a brand-new client mid-run. It used to start blank, so a
    project set to `high` was silently dropped the moment routing was enabled."""
    built: list[_Client] = []

    def factory(model=None):
        c = _Client()
        built.append(c)
        return c

    async def fake_run_task(task, llm, registry, store, emit, **kw):
        return []

    monkeypatch.setattr(engine_mod, "run_task", fake_run_task)

    await db.create_project("p1", "P")
    await db.set_project_reasoning_effort("p1", "high")
    await db.create_session("s1", "p1", "one")

    async def router(text, emit):
        return "some-other-model"

    engine = Engine(
        db=db,
        llm_factory=factory,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / f"p_{pid}")),
        broadcast=lambda b: None,
        prompt_router=router,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "a task")
    await engine.resume()
    await engine.queue_idle()

    routed = built[-1]
    assert routed.effort == "high", "the routed client must inherit the project's effort"


async def test_the_verifier_client_inherits_the_runs_effort(db, tmp_path):
    """The verifier builds its own client. A project set to `high` applied to doing the work but
    not to judging it."""
    built: list[_Client] = []

    def factory(model=None):
        c = _Client()
        built.append(c)
        return c

    engine = Engine(
        db=db,
        llm_factory=factory,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / f"p_{pid}")),
        broadcast=lambda b: None,
    )
    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))
    verifier = engine._make_verifier("p1", "s1", store, "m", set(), 8192, 5,
                                     lambda e: None, effort="high")
    try:
        await verifier([], task="t", acceptance="a")
    except Exception:
        pass                      # the run itself is irrelevant; we only care what got built
    assert built and built[-1].effort == "high"


async def test_decomposition_inherits_the_runs_effort(db, tmp_path):
    """The decomposition sub-agent builds its own client too."""
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode

    built: list[_Client] = []

    def factory(model=None):
        c = _Client()
        built.append(c)
        return c

    engine = Engine(
        db=db,
        llm_factory=factory,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / f"p_{pid}")),
        broadcast=lambda b: None,
    )
    bp = BlueprintStore(str(tmp_path / "p"))
    node = TaskNode(id="t1", title="a big task", body="do a lot")
    await engine._architect_decompose(bp, "slug", node, effort="high")
    assert built and built[-1].effort == "high"


async def test_a_chat_run_reads_its_ending_on_a_separate_client_with_thinking_off(db, tmp_path, monkeypatch):
    """The ending classifier (ending.py) reaches every chat run, and asks on its OWN client: setting
    effort `off` on the run's client would switch the run's thinking off too."""
    import json
    from glyph.agent.llm import AssistantTurn
    built: list = []

    class _Answering(_Client):
        async def complete(self, messages, tools, response_schema=None, **_):
            self.asked = messages[-1]["content"]
            return AssistantTurn(content=json.dumps({"claims_work": False}), tool_calls=[])

    def factory(model=None):
        c = _Answering()
        built.append(c)
        return c

    seen = {}

    async def fake_run_task(task, llm, registry, store, emit, **kw):
        seen["run_llm"] = llm
        seen["answer"] = await kw["classify_ending"]("Jeg nåede ikke færdig.")
        return []

    monkeypatch.setattr(engine_mod, "run_task", fake_run_task)
    await db.create_project("p1", "P")
    await db.set_project_reasoning_effort("p1", "high")
    await db.create_session("s1", "p1", "one")
    engine = Engine(
        db=db, llm_factory=factory,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / f"p_{pid}")),
        broadcast=lambda b: None,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "a task")
    await engine.resume()
    await engine.queue_idle()

    assert seen["answer"] == {"claims_work": False}
    asked = [c for c in built if getattr(c, "asked", None)]
    assert len(asked) == 1 and asked[0] is not seen["run_llm"]
    assert asked[0].effort == "off"
    assert seen["run_llm"].effort == "high"          # the run itself keeps the project's effort


async def test_worker_reasoning_effort_overrides_orchestrator_effort(tmp_path, db, monkeypatch):
    """A high-reasoning orchestrator can dispatch low-reasoning delegated workers via
    global `worker_reasoning_effort` or per-session `sessions.worker_reasoning_effort`."""
    from glyph.agent import engine as engine_mod
    from glyph.agent.engine import Engine
    from glyph.builtin.tools import DelegateTool
    from glyph.knowledge.store import KnowledgeStore
    from glyph.tools.base import ToolRegistry

    class _FakeLLM(_Client):
        def __init__(self, model=None):
            super().__init__()
            self.model = model or "main"

        async def chat(self, *a, **kw):
            return AssistantTurn(content="ok", tool_calls=[])

    def factory(model=None):
        return _FakeLLM(model)

    observed = {}

    async def fake_run_task(task, llm, registry, store, emit, **kw):
        observed["main_effort"] = llm.effort
        dtool = registry.get("delegate")
        await dtool.runner("do subtask", "implement")
        return []

    async def fake_run_agent(task, llm, registry, emit, **kw):
        observed["worker_effort"] = llm.effort
        return []

    monkeypatch.setattr(engine_mod, "run_task", fake_run_task)
    from glyph.agent import loop as loop_mod
    monkeypatch.setattr(loop_mod, "run_agent", fake_run_agent)

    await db.create_project("p1", "P")
    await db.set_project_reasoning_effort("p1", "high")
    await db.create_session("s1", "p1", "one")
    await db.set_session_worker_reasoning_effort("s1", "low")

    engine = Engine(
        db=db, llm_factory=factory,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([DelegateTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / f"p_{pid}")),
        broadcast=lambda b: None,
        llm_settings={"execution_model": "worker-qwen", "worker_reasoning_effort": "medium"},
    )
    engine.start()
    await engine.enqueue("s1", "p1", "orchestrate")
    await engine.resume()
    await engine.queue_idle()

    assert observed["main_effort"] == "high"
    assert observed["worker_effort"] == "low"        # session override beats global 'medium' & parent 'high'

    # Clearing session override falls back to global worker_reasoning_effort ('medium')
    observed.clear()
    await db.set_session_worker_reasoning_effort("s1", "")
    await engine.enqueue("s1", "p1", "orchestrate 2")
    await engine.queue_idle()

    assert observed["main_effort"] == "high"
    assert observed["worker_effort"] == "medium"


async def test_role_reasoning_effort_resolves_all_five_roles(tmp_path, db):
    """Per-role effort resolves independently for decomposition, verification, execution,
    utility (defaults to off), and escalation (never inherits execution's low)."""
    from glyph.agent.effort import normalize_role_efforts
    from glyph.agent.engine import Engine
    from glyph.knowledge.store import KnowledgeStore
    from glyph.tools.base import ToolRegistry

    assert normalize_role_efforts({
        "execution": "LOW",
        "escalation": "high",
        "verification": "medium",
        "decomposition": "off",
        "utility": "low",
        "bogus": "high",
    }) == {
        "decomposition": "off",
        "verification": "medium",
        "execution": "low",
        "utility": "low",
        "escalation": "high",
    }

    eng = Engine(
        db=db, llm_factory=lambda m=None: _Client(),
        registry_factory=lambda store=None, disabled=None: ToolRegistry([]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / f"p_{pid}")),
        broadcast=lambda b: None,
        llm_settings={"role_reasoning_effort": {
            "execution": "low",
            "escalation": "high",
            "verification": "medium",
            "decomposition": "high",
        }},
    )
    assert eng._role_effort("execution", "medium") == "low"
    assert eng._role_effort("execution", "medium", session_override="off") == "off"
    assert eng._role_effort("escalation", "medium") == "high"
    assert eng._role_effort("verification", "low") == "medium"
    assert eng._role_effort("decomposition", "low") == "high"
    assert eng._role_effort("utility", "off") == "off"

    # When utility is explicitly configured, it overrides its default "off"
    eng._llm_settings["role_reasoning_effort"]["utility"] = "low"
    assert eng._role_effort("utility", "off") == "low"
