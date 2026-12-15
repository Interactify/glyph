import json
from glyph.agent.engine import Engine, WorkItem
from glyph.agent.llm import AssistantTurn, ToolCall
from glyph.persistence.db import Database
from glyph.tools.base import ToolRegistry
from glyph.builtin.tools import DelegateTool, FilesTool


class _SeqLLM:
    def __init__(self, turns): self.turns = list(turns); self.i = 0
    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        t = self.turns[self.i]; self.i += 1; return t


class _ByRun:
    """The orchestrator and its sub-agent each from their own script, told apart by who asks (a
    sub-agent's first user message is its task): a delegate returns at once (background, 9/10), so
    their calls interleave and order no longer says which is which. A turn may be an exception
    class/instance to raise instead."""

    def __init__(self, main, sub_task, sub):
        self.main, self.sub, self.sub_task = list(main), list(sub), sub_task

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        first = str(next((m.get("content", "") for m in messages if m.get("role") == "user"), "")).strip()
        script = self.sub if first == self.sub_task else self.main
        t = script.pop(0) if len(script) > 1 else script[0]
        if isinstance(t, BaseException) or (isinstance(t, type) and issubclass(t, BaseException)):
            raise t
        return t


class _NullStore:
    def render_context(self, disabled=None): return ""
    def list_skills(self): return []
    def read_memory(self): return {"global": [], "project": []}
    def context_facts(self, disabled=None): return [], 0


async def test_delegate_persists_a_delegation_row():
    d = await Database.connect(":memory:")
    await d.create_project("p1", "P")
    await d.create_session("exec1", "p1", "Exec", kind="execution")
    llm = _ByRun([AssistantTurn(content="", tool_calls=[ToolCall("c1", "delegate",
                               json.dumps({"task": "byg hero"}))]),
                  AssistantTurn(content="Teamet er færdigt.", tool_calls=[])],   # wrap-up
                 "byg hero", [AssistantTurn(content="Hero bygget.", tool_calls=[])])  # sub-agent
    events = []
    eng = Engine.__new__(Engine)
    eng.db = d
    eng.broadcast = lambda data: events.append(data)
    eng.store_factory = lambda pid, eid=None: _NullStore()
    eng.registry_factory = lambda store, disabled: ToolRegistry(
        [t for t in (DelegateTool(), FilesTool()) if t.name not in (disabled or set())])
    eng.llm_factory = lambda model: llm
    eng.model_resolver = lambda session: ("m0", "")
    eng.embedder = None
    eng.process_manager = None
    eng.approvals = None
    eng.approval_required = None
    eng.context_limit = 8192
    eng.context_resolver = None
    eng.prompt_router = None
    eng.step_limit = None
    eng.max_steps = 6
    eng.verify_enabled = None
    eng.reflect_enabled = None

    async def _no_history(*a, **k):
        return []
    eng._build_history = _no_history

    async def _no_persist(*a, **k):
        return None
    eng._persist = _no_persist

    eng._stop_sessions = set()
    eng._global_loaded = True
    eng._global_in = 0
    eng._global_out = 0
    eng._checkpoints = {}
    eng._llm_settings = {}
    item = WorkItem("exec1", "p1", "Forny hjemmesiden", think=False)
    await eng._run(item)

    rows = await d.list_delegations("exec1")
    assert len(rows) == 1
    assert rows[0]["employee_id"] is None and rows[0]["task"] == "byg hero"
    assert rows[0]["status"] == "done" and "Hero" in rows[0]["result"]
    assert any(e.get("type") == "delegation_started" for e in events)
    # The call that started it, on the live event and on the row a reload reads: the conversation
    # shows that `delegate` call and this sub-agent as one line, not two.
    started = next(e for e in events if e.get("type") == "delegation_started")
    assert started["call_id"] == "c1"
    assert rows[0]["call_id"] == "c1"
    tagged = [e for e in events if e.get("delegation_id") == rows[0]["id"]]
    assert tagged, "sub-agent events must carry the delegation_id for drill-in"
    assert any(e.get("type") == "delegation_complete" for e in events)
    # The sub-agent's run_started/run_finished MUST carry the delegation_id so the UI can tell them
    # apart from the top-level run (else they wrongly wipe the Plan Cockpit — the "Waiting for
    # activity/output" bug). The top-level run's run_started has delegation_id None.
    sub_started = [e for e in events if e.get("type") == "run_started" and e.get("delegation_id") == rows[0]["id"]]
    assert sub_started, "a delegated sub-agent's run_started must carry its delegation_id"
    assert any(e.get("type") == "run_started" and e.get("delegation_id") is None for e in events), \
        "the top-level run's run_started must NOT carry a delegation_id"


async def test_project_build_planning_runs_on_the_decomposition_model():
    """Scoping/planning (project-build) is decomposition-grade work → it must run on the configured
    decomposition (big) model, not the orchestrator's main model."""
    import glyph.server as server
    d = await Database.connect(":memory:")
    await d.create_project("p1", "P")
    await d.create_session("s1", "p1", "S", kind="execution")
    llm = _SeqLLM([AssistantTurn(content="Plan ready.", tool_calls=[])])
    seen: list = []
    eng = Engine.__new__(Engine)
    eng.db = d
    eng.broadcast = lambda data: None
    eng.store_factory = lambda pid, eid=None: _NullStore()
    eng.registry_factory = lambda store, disabled: ToolRegistry([DelegateTool(), FilesTool()])
    eng.llm_factory = lambda model: (seen.append(model), llm)[1]
    eng.model_resolver = lambda session: ("main-model", "")
    eng.embedder = None
    eng.process_manager = None
    eng.approvals = None
    eng.approval_required = None
    eng.context_limit = 8192
    eng.context_resolver = None
    eng.prompt_router = None
    eng.step_limit = None
    eng.max_steps = 4
    eng.verify_enabled = None
    eng.reflect_enabled = None

    async def _no_history(*a, **k):
        return []
    eng._build_history = _no_history

    async def _no_persist(*a, **k):
        return None
    eng._persist = _no_persist

    eng._stop_sessions = set()
    eng._global_loaded = True
    eng._global_in = 0
    eng._global_out = 0
    eng._checkpoints = {}
    eng._llm_settings = server.LLM_SETTINGS  # the engine reads the live settings it's given, not an import

    old = server.LLM_SETTINGS.get("decomposition_model")
    server.LLM_SETTINGS["decomposition_model"] = "big-27b"
    try:
        await eng._run(WorkItem("s1", "p1", "Build a site", think=False, force_skill="project-build"))
    finally:
        server.LLM_SETTINGS["decomposition_model"] = old

    assert "big-27b" in seen           # the planning run used the decomposition model
    assert "main-model" not in seen    # ...not the orchestrator's main model


async def test_stuck_delegate_is_a_failed_delegation_with_a_clean_result():
    """A sub-agent that gets stuck (returns the STUCK sentinel) must surface to the orchestrator as a
    FAILED delegation with a CLEAN message — never the raw ⟂STUCK⟂ marker."""
    import glyph.config as _config
    d = await Database.connect(":memory:")
    await d.create_project("p1", "P")
    await d.create_session("exec1", "p1", "Exec", kind="execution")
    # 0: orchestrator delegates · 1-3: sub-agent empty-with-reasoning turns (→ stuck at LOOP_STOP=3) ·
    # 4: orchestrator wraps up. (Empty turns carry reasoning so they climb the counter instead of the
    # single-empty-turn honest exit; LOOP_NUDGE=2 keeps turn 1 on the continue path.)
    llm = _ByRun([AssistantTurn(content="", tool_calls=[ToolCall("c1", "delegate", json.dumps({"task": "byg hero"}))]),
                  AssistantTurn(content="Delopgaven satte sig fast — jeg stopper.", tool_calls=[])],
                 "byg hero",
                 [AssistantTurn(content="", tool_calls=[], reasoning="hmm 1"),
                  AssistantTurn(content="", tool_calls=[], reasoning="hmm 2"),
                  AssistantTurn(content="", tool_calls=[], reasoning="hmm 3")])
    events = []
    eng = Engine.__new__(Engine)
    eng.db = d
    eng.broadcast = lambda data: events.append(data)
    eng.store_factory = lambda pid, eid=None: _NullStore()
    eng.registry_factory = lambda store, disabled: ToolRegistry(
        [t for t in (DelegateTool(), FilesTool()) if t.name not in (disabled or set())])
    eng.llm_factory = lambda model: llm
    eng.model_resolver = lambda session: ("m0", "")
    eng.embedder = None
    eng.process_manager = None
    eng.approvals = None
    eng.approval_required = None
    eng.context_limit = 8192
    eng.context_resolver = None
    eng.prompt_router = None
    eng.step_limit = None
    eng.max_steps = 8
    eng.verify_enabled = None
    eng.reflect_enabled = None

    async def _no_history(*a, **k):
        return []
    eng._build_history = _no_history

    async def _no_persist(*a, **k):
        return None
    eng._persist = _no_persist

    eng._stop_sessions = set()
    eng._global_loaded = True
    eng._global_in = 0
    eng._global_out = 0
    eng._checkpoints = {}
    eng._llm_settings = {}

    old_stop, old_nudge = _config.LOOP_STOP, _config.LOOP_NUDGE
    _config.LOOP_STOP = 3
    _config.LOOP_NUDGE = 2
    try:
        await eng._run(WorkItem("exec1", "p1", "Forny hjemmesiden", think=False))
    finally:
        _config.LOOP_STOP = old_stop
        _config.LOOP_NUDGE = old_nudge

    rows = await d.list_delegations("exec1")
    assert len(rows) == 1
    assert rows[0]["status"] == "error", "a stuck delegation must be recorded as failed"
    assert _config.STUCK_SENTINEL not in rows[0]["result"], "the raw sentinel must never reach the result"
    assert "stuck" in rows[0]["result"].lower()
    dc = [e for e in events if e.get("type") == "delegation_complete"]
    assert dc and dc[-1].get("ok") is False, "delegation_complete must report ok=False"
    assert _config.STUCK_SENTINEL not in (dc[-1].get("result") or "")


async def test_delegated_subagent_shell_inherits_the_session_working_dir(tmp_path):
    # Regression: a delegated sub-agent must run its shell in the SESSION's working dir — not the
    # backend's own cwd (the Glyph repo), which is what let an agent create files inside Glyph.
    import os
    from glyph.tools.shell import ShellTool
    d = await Database.connect(":memory:")
    await d.create_project("p1", "P")
    await d.create_session("exec1", "p1", "Exec")
    work = str(tmp_path / "proj")
    os.makedirs(work, exist_ok=True)
    await d.set_session_working_dir("exec1", work)

    llm = _SeqLLM([
        AssistantTurn(content="", tool_calls=[ToolCall("c1", "delegate",
                      json.dumps({"task": "lav en mappe"}))]),
        AssistantTurn(content="Mappe lavet.", tool_calls=[]),   # sub-agent
        AssistantTurn(content="Færdig.", tool_calls=[]),         # wrap-up
    ])
    shells = []

    def make_registry(store, disabled):
        sh = ShellTool()
        shells.append(sh)
        return ToolRegistry([t for t in (DelegateTool(), sh) if t.name not in (disabled or set())])

    eng = Engine.__new__(Engine)
    eng.db = d
    eng.broadcast = lambda data: None
    eng.store_factory = lambda pid, eid=None: _NullStore()
    eng.registry_factory = make_registry
    eng.llm_factory = lambda model: llm
    eng.model_resolver = lambda session: ("m0", "")
    eng.embedder = None
    eng.process_manager = None
    eng.approvals = None
    eng.approval_required = None
    eng.context_limit = 8192
    eng.context_resolver = None
    eng.prompt_router = None
    eng.step_limit = None
    eng.max_steps = 6
    eng.verify_enabled = None
    eng.reflect_enabled = None
    eng._stop_sessions = set()
    eng._global_loaded = True
    eng._global_in = 0
    eng._global_out = 0
    eng._checkpoints = {}
    eng._sudo_pw = {}
    eng._llm_settings = {}

    async def _no_history(*a, **k):
        return []
    eng._build_history = _no_history

    async def _no_persist(*a, **k):
        return None
    eng._persist = _no_persist

    await eng._run(WorkItem("exec1", "p1", "Lav noget", think=False))

    # main shell + the delegated sub-agent's shell — BOTH must point at the session's working dir
    assert len(shells) >= 2, "expected a main shell and a sub-agent shell"
    assert all(s.cwd == work for s in shells), [s.cwd for s in shells]


class _AutoApprove:
    """Approvals stub that answers every request immediately (for clarify in sub-agents)."""
    def __init__(self, answer="blå"):
        self.answer = answer
    async def request(self, _id, timeout=300.0):
        return self.answer


def _exec_engine(d, llm, events, factory, *, max_steps=6, approvals=None, approval_required=None):
    eng = Engine.__new__(Engine)
    eng.db = d
    eng.broadcast = lambda data: events.append(data)
    eng.store_factory = lambda pid, eid=None: _NullStore()
    eng.registry_factory = factory
    eng.llm_factory = lambda model: llm
    eng.model_resolver = lambda session: ("m0", "")
    eng.embedder = None
    eng.process_manager = None
    eng.approvals = approvals
    eng.approval_required = approval_required
    eng.context_limit = 8192
    eng.context_resolver = None
    eng.prompt_router = None
    eng.step_limit = None
    eng.max_steps = max_steps
    eng.verify_enabled = None
    eng.reflect_enabled = None

    async def _no_history(*a, **k):
        return []
    eng._build_history = _no_history

    async def _no_persist(*a, **k):
        return None
    eng._persist = _no_persist
    eng._stop_sessions = set()
    eng._global_loaded = True
    eng._global_in = 0
    eng._global_out = 0
    eng._checkpoints = {}
    eng._llm_settings = {}
    return eng


async def test_delegated_subagent_can_clarify():
    from glyph.builtin.tools import ClarifyTool
    d = await Database.connect(":memory:")
    await d.create_project("p1", "P")
    await d.create_session("exec1", "p1", "Exec", kind="execution")
    llm = _SeqLLM([
        AssistantTurn(content="", tool_calls=[ToolCall("c1", "delegate",
                      json.dumps({"task": "spørg brugeren"}))]),
        AssistantTurn(content="", tool_calls=[ToolCall("c2", "clarify",     # sub-agent asks
                      json.dumps({"question": "hvilken farve?"}))]),
        AssistantTurn(content="Brugte svaret.", tool_calls=[]),             # sub-agent final
        AssistantTurn(content="Færdig.", tool_calls=[]),                    # main wrap-up
    ])
    events = []
    factory = lambda store, disabled: ToolRegistry(
        [t for t in (DelegateTool(), ClarifyTool(), FilesTool()) if t.name not in (disabled or set())])
    eng = _exec_engine(d, llm, events, factory, approvals=_AutoApprove())
    await eng._run(WorkItem("exec1", "p1", "Opgave", think=False))

    clarify_results = [e for e in events
                       if e.get("type") == "tool_call_result" and e.get("tool") == "clarify"]
    assert clarify_results, "sub-agent should have reached the clarify tool"
    assert clarify_results[0].get("ok") is True       # wired → answered, NOT "not available"


async def test_delegation_reports_failure_on_step_cap():
    from glyph.tools.shell import ShellTool
    d = await Database.connect(":memory:")
    await d.create_project("p1", "P")
    await d.create_session("exec1", "p1", "Exec", kind="execution")
    llm = _SeqLLM([
        AssistantTurn(content="", tool_calls=[ToolCall("c1", "delegate",
                      json.dumps({"task": "umulig opgave"}))]),
        AssistantTurn(content="", tool_calls=[ToolCall("c2", "shell",       # sub step 1
                      json.dumps({"command": "echo 1"}))]),
        AssistantTurn(content="", tool_calls=[ToolCall("c3", "shell",       # sub step 2 → hits cap
                      json.dumps({"command": "echo 2"}))]),
        AssistantTurn(content="Færdig.", tool_calls=[]),                    # main wrap-up
    ])
    events = []
    factory = lambda store, disabled: ToolRegistry(
        [t for t in (DelegateTool(), ShellTool()) if t.name not in (disabled or set())])
    eng = _exec_engine(d, llm, events, factory, max_steps=2)  # sub_cap=2 → the sub hits the cap
    await eng._run(WorkItem("exec1", "p1", "Opgave", think=False))

    completes = [e for e in events if e.get("type") == "delegation_complete"]
    assert completes, "a delegation_complete event must be emitted"
    assert completes[0].get("ok") is False            # NOT a false ok=True on a capped sub-agent
    rows = await d.list_delegations("exec1")
    assert rows[0]["status"] == "error"


async def test_delegated_subagent_gets_full_security_wiring(tmp_path):
    import os
    from glyph.tools.shell import ShellTool
    d = await Database.connect(":memory:")
    await d.create_project("p1", "P")
    await d.create_session("exec1", "p1", "Exec")
    work = str(tmp_path / "proj")
    os.makedirs(work, exist_ok=True)
    await d.set_session_working_dir("exec1", work)
    llm = _SeqLLM([
        AssistantTurn(content="", tool_calls=[ToolCall("c1", "delegate",
                      json.dumps({"task": "noget arbejde"}))]),
        AssistantTurn(content="Sub færdig.", tool_calls=[]),   # sub-agent
        AssistantTurn(content="Færdig.", tool_calls=[]),        # main wrap-up
    ])
    shells, files_tools = [], []

    def factory(store, disabled):
        sh, fl = ShellTool(), FilesTool()
        shells.append(sh)
        files_tools.append(fl)
        return ToolRegistry([t for t in (DelegateTool(), sh, fl) if t.name not in (disabled or set())])

    events = []
    eng = _exec_engine(d, llm, events, factory)
    await eng._run(WorkItem("exec1", "p1", "Opgave", think=False))

    # shells[-1] / files_tools[-1] are the SUB-agent's (main registry is created first, sub second).
    sub_shell = shells[-1]
    sub_files = files_tools[-1]
    assert sub_shell.cwd == work                       # runs in the project, not Glyph's own cwd
    assert sub_shell.password_provider is not None      # can sudo
    assert sub_files.base_dir == work                   # files confined to the project
    assert sub_files.approver is not None               # asks before leaving the project


async def test_delegated_subagent_respects_boss_approval_gate(tmp_path):
    """Security: when boss-approves mode is ON, sub-agent shell+python must also be gated."""
    import os
    from glyph.tools.shell import ShellTool
    from glyph.builtin.tools import PythonTool
    d = await Database.connect(":memory:")
    await d.create_project("p1", "P")
    await d.create_session("exec1", "p1", "Exec")
    work = str(tmp_path / "proj")
    os.makedirs(work, exist_ok=True)
    await d.set_session_working_dir("exec1", work)
    llm = _SeqLLM([
        AssistantTurn(content="", tool_calls=[ToolCall("c1", "delegate",
                      json.dumps({"task": "noget arbejde"}))]),
        AssistantTurn(content="Sub færdig.", tool_calls=[]),   # sub-agent
        AssistantTurn(content="Færdig.", tool_calls=[]),        # main wrap-up
    ])
    shells, py_tools = [], []

    def factory(store, disabled):
        sh, py = ShellTool(), PythonTool()
        shells.append(sh)
        py_tools.append(py)
        return ToolRegistry([t for t in (DelegateTool(), sh, py) if t.name not in (disabled or set())])

    events = []
    eng = _exec_engine(d, llm, events, factory,
                       approvals=_AutoApprove(), approval_required=lambda: True)
    await eng._run(WorkItem("exec1", "p1", "Opgave", think=False))

    # shells[-1] / py_tools[-1] are the SUB-agent's tools (main registry created first, sub second).
    sub_shell = shells[-1]
    sub_py = py_tools[-1]
    # The sub-agent shell MUST be gated — this is the security fix.
    assert sub_shell.require_approval is True, "sub-agent shell must be gated in boss-approve mode"
    assert sub_shell.approver is not None, "sub-agent shell must have an approver in boss-approve mode"
    # Python likewise.
    assert sub_py.require_approval is True, "sub-agent python must be gated in boss-approve mode"
    assert sub_py.approver is not None, "sub-agent python must have an approver in boss-approve mode"


async def test_delegated_subagent_gets_the_github_gate(tmp_path):
    """Security: delegation must not bypass the github push/PR gate — a sub-agent's github tool
    must get BOTH a manager (so it's not inert) AND an approver (so push/open_pr are gated)."""
    import os
    from glyph.tools.shell import ShellTool
    from glyph.tools.github import GithubTool
    d = await Database.connect(":memory:")
    await d.create_project("p1", "P")
    await d.create_session("exec1", "p1", "Exec")
    work = str(tmp_path / "proj")
    os.makedirs(work, exist_ok=True)
    await d.set_session_working_dir("exec1", work)
    llm = _SeqLLM([
        AssistantTurn(content="", tool_calls=[ToolCall("c1", "delegate",
                      json.dumps({"task": "noget arbejde"}))]),
        AssistantTurn(content="Sub færdig.", tool_calls=[]),   # sub-agent
        AssistantTurn(content="Færdig.", tool_calls=[]),        # main wrap-up
    ])
    github_tools = []

    def factory(store, disabled):
        sh, gt = ShellTool(), GithubTool()
        github_tools.append(gt)
        return ToolRegistry([t for t in (DelegateTool(), sh, gt) if t.name not in (disabled or set())])

    events = []
    eng = _exec_engine(d, llm, events, factory,
                       approvals=_AutoApprove(), approval_required=lambda: True)
    await eng._run(WorkItem("exec1", "p1", "Opgave", think=False))

    # github_tools[-1] is the SUB-agent's tool (main registry created first, sub second).
    sub_gh = github_tools[-1]
    assert sub_gh.manager is not None, "sub-agent github tool must be wired to a manager"
    assert sub_gh.approver is not None, "sub-agent github tool must have an approver (the push gate)"


async def test_approval_gate_not_applied_when_approval_off(tmp_path):
    """Approval-off path must be unchanged: no require_approval/approver on sub-agent shell."""
    import os
    from glyph.tools.shell import ShellTool
    d = await Database.connect(":memory:")
    await d.create_project("p1", "P")
    await d.create_session("exec1", "p1", "Exec")
    work = str(tmp_path / "proj")
    os.makedirs(work, exist_ok=True)
    await d.set_session_working_dir("exec1", work)
    llm = _SeqLLM([
        AssistantTurn(content="", tool_calls=[ToolCall("c1", "delegate",
                      json.dumps({"task": "noget arbejde"}))]),
        AssistantTurn(content="Sub færdig.", tool_calls=[]),
        AssistantTurn(content="Færdig.", tool_calls=[]),
    ])
    shells = []

    def factory(store, disabled):
        sh = ShellTool()
        shells.append(sh)
        return ToolRegistry([t for t in (DelegateTool(), sh) if t.name not in (disabled or set())])

    events = []
    # approval_required=None → gate must NOT be applied
    eng = _exec_engine(d, llm, events, factory, approvals=None, approval_required=None)
    await eng._run(WorkItem("exec1", "p1", "Opgave", think=False))

    sub_shell = shells[-1]
    assert not getattr(sub_shell, "require_approval", False), \
        "sub-agent shell must NOT be gated when approval is off"


async def test_a_cancelled_delegation_is_recorded_rather_than_left_running():
    """`set_delegation_result` sits AFTER the sub-agent's run, so a cancellation never reached it and
    the row stayed `running` forever. Observed on a finished session: both delegated reviewers were
    cut off by the 180s tool timeout, and the panel went on showing two sub-agents at work on a run
    that was over — a claim the user cannot check and has no reason to doubt.

    The timeout that caused this is gone (a sub-agent is bounded by its own step cap, not a wall
    clock), but any cancellation leaves the same lie, so the record is written on the way out."""
    import asyncio

    class _CancelOnSubAgent(_ByRun):
        """First turn delegates; the sub-agent's own turn is cancelled mid-flight. The sub-agent runs
        in the background (9/10), so the cancel ends ITS task; the orchestrator goes on and wraps up."""
        def __init__(self):
            super().__init__([AssistantTurn(content="", tool_calls=[ToolCall("c1", "delegate",
                                            json.dumps({"task": "review the api"}))]),
                              AssistantTurn(content="The review was cut off.", tool_calls=[])],
                             "review the api", [asyncio.CancelledError()])

    d = await Database.connect(":memory:")
    await d.create_project("p1", "P")
    await d.create_session("exec1", "p1", "Exec", kind="execution")
    llm = _CancelOnSubAgent()
    eng = Engine.__new__(Engine)
    eng.db = d
    eng.broadcast = lambda data: None
    eng.store_factory = lambda pid, eid=None: _NullStore()
    eng.registry_factory = lambda store, disabled: ToolRegistry(
        [t for t in (DelegateTool(), FilesTool()) if t.name not in (disabled or set())])
    eng.llm_factory = lambda model: llm
    eng.model_resolver = lambda session: ("m0", "")
    eng.embedder = None
    eng.process_manager = None
    eng.approvals = None
    eng.approval_required = None
    eng.context_limit = 8192
    eng.context_resolver = None
    eng.prompt_router = None
    eng.step_limit = None
    eng.max_steps = 6
    eng.verify_enabled = None
    eng.reflect_enabled = None

    async def _no_history(*a, **k):
        return []
    eng._build_history = _no_history

    async def _no_persist(*a, **k):
        return None
    eng._persist = _no_persist

    eng._stop_sessions = set()
    eng._global_loaded = True
    eng._global_in = 0
    eng._global_out = 0
    eng._checkpoints = {}
    eng._llm_settings = {}

    try:
        await eng._run(WorkItem("exec1", "p1", "Review it", think=False))
    except asyncio.CancelledError:
        pass                      # the cancellation still propagates — it is not swallowed

    rows = await d.list_delegations("exec1")
    assert len(rows) == 1
    assert rows[0]["status"] != "running", "a cancelled sub-agent must not still claim to be working"
    assert rows[0]["status"] == "error"
    assert "cancelled" in (rows[0]["result"] or "").lower()


async def _delegations_of(args, tasks):
    """The delegation rows of a run whose model sends one `delegate` call with `args`; a sub-agent
    (its first user message one of `tasks`) answers at once."""
    class _Llm:
        def __init__(self):
            self.main = [AssistantTurn(content="", tool_calls=[ToolCall("c1", "delegate",
                                                                        json.dumps(args))]),
                         AssistantTurn(content="Alle tre er færdige.", tool_calls=[])]

        async def complete(self, messages, tools, on_token=None, on_reasoning=None,
                           should_stop=None):
            first = str(next((m.get("content", "") for m in messages if m.get("role") == "user"),
                             "")).strip()
            if first in [t.strip() for t in tasks]:
                return AssistantTurn(content="Færdig.", tool_calls=[])
            return self.main.pop(0) if len(self.main) > 1 else self.main[0]

    d = await Database.connect(":memory:")
    await d.create_project("p1", "P")
    await d.create_session("exec1", "p1", "Exec", kind="execution")
    llm = _Llm()
    eng = Engine.__new__(Engine)
    eng.db = d
    eng.broadcast = lambda data: None
    eng.store_factory = lambda pid, eid=None: _NullStore()
    eng.registry_factory = lambda store, disabled: ToolRegistry(
        [t for t in (DelegateTool(), FilesTool()) if t.name not in (disabled or set())])
    eng.llm_factory = lambda model: llm
    eng.model_resolver = lambda session: ("m0", "")
    eng.embedder = None
    eng.process_manager = None
    eng.approvals = None
    eng.approval_required = None
    eng.context_limit = 8192
    eng.context_resolver = None
    eng.prompt_router = None
    eng.step_limit = None
    eng.max_steps = 6
    eng.verify_enabled = None
    eng.reflect_enabled = None

    async def _no_history(*a, **k):
        return []
    eng._build_history = _no_history

    async def _no_persist(*a, **k):
        return None
    eng._persist = _no_persist

    eng._stop_sessions = set()
    eng._global_loaded = True
    eng._global_in = 0
    eng._global_out = 0
    eng._checkpoints = {}
    eng._llm_settings = {}
    await eng._run(WorkItem("exec1", "p1", "Ryd op i tre repos", think=False))
    return await d.list_delegations("exec1")


async def test_three_tasks_spelled_in_one_string_are_three_delegations():
    """Session 6bacac55 (2026-10-16): `tasks` held ONE string spelling a JSON list of three, with raw
    newlines in its strings. Only delegation 6e1021f4 was created, and the model waited for three."""
    from pathlib import Path
    args = json.loads((Path(__file__).parent / "fixtures" / "delegate_tasks_one_json_string.json")
                      .read_text())
    spelled = json.loads(args["tasks"][0], strict=False)

    rows = await _delegations_of(args, spelled)
    assert sorted(r["task"] for r in rows) == sorted(spelled)
    assert sorted(r["call_id"] for r in rows) == ["c1_1", "c1_2", "c1_3"]


async def test_three_task_objects_in_the_list_are_three_delegations():
    """Session 6bacac55 (2026-10-15 15:51:26): `tasks` was a list of `{"playbook", "tasks"}` objects,
    and the whole call was refused with three validation errors."""
    from pathlib import Path
    args = json.loads((Path(__file__).parent / "fixtures" / "delegate_tasks_list_of_objects.json")
                      .read_text())
    tasks = [item["tasks"][0] for item in args["tasks"]]
    rows = await _delegations_of(args, tasks)
    assert sorted(r["task"] for r in rows) == sorted(tasks)
    assert sorted(r["call_id"] for r in rows) == ["c1_1", "c1_2", "c1_3"]
    assert {r["playbook"] for r in rows} == {"review"}
