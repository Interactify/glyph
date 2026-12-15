import unittest.mock as mock

from glyph.agent.engine import Engine
from glyph.agent.llm import AssistantTurn
from glyph.knowledge.blueprint import TaskNode
from glyph.tools.base import ToolRegistry
from glyph.tools.shell import ShellTool


class _OneShotLLM:
    def __init__(self, content): self.content = content; self.calls = 0
    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        self.calls += 1
        return AssistantTurn(content=self.content, tool_calls=[])


async def test_make_verifier_spawns_subagent_and_parses_verdict():
    eng = Engine.__new__(Engine)
    eng.broadcast = lambda data: None
    eng.registry_factory = lambda store, disabled: ToolRegistry([ShellTool()])
    eng.llm_factory = lambda model: _OneShotLLM("APPROVED\nall green")
    eng._stop_sessions = set()
    eng._llm_settings = {}
    verifier = eng._make_verifier(project_id="p1", session_id="s1", store=None,
                                  main_model="m0", disabled_tools=set(), limit=8192,
                                  sub_cap=6, emit=lambda e: None)
    ok, feedback = await verifier([{"role": "user", "content": "build something"}])
    assert ok is True and "green" in feedback


async def test_make_verifier_rejects_on_rejected():
    eng = Engine.__new__(Engine)
    eng.broadcast = lambda data: None
    eng.registry_factory = lambda store, disabled: ToolRegistry([ShellTool()])
    eng.llm_factory = lambda model: _OneShotLLM("REJECTED: build fails")
    eng._stop_sessions = set()
    eng._llm_settings = {}
    verifier = eng._make_verifier(project_id="p1", session_id="s1", store=None,
                                  main_model="m0", disabled_tools=set(), limit=8192,
                                  sub_cap=6, emit=lambda e: None)
    ok, feedback = await verifier([{"role": "user", "content": "x"}])
    assert ok is False and "fails" in feedback


async def test_make_verifier_still_accepts_the_old_danish_tokens():
    # A record verified before the rename, or an older model's habit, must keep parsing.
    eng = Engine.__new__(Engine)
    eng.broadcast = lambda data: None
    eng.registry_factory = lambda store, disabled: ToolRegistry([ShellTool()])
    eng.llm_factory = lambda model: _OneShotLLM("AFVIST: build fejler")
    eng._stop_sessions = set()
    eng._llm_settings = {}
    verifier = eng._make_verifier(project_id="p1", session_id="s1", store=None,
                                  main_model="m0", disabled_tools=set(), limit=8192,
                                  sub_cap=6, emit=lambda e: None)
    ok, feedback = await verifier([{"role": "user", "content": "x"}])
    assert ok is False and "fejler" in feedback


# ---------------------------------------------------------------------------
# Task 6: verification floor — verify_leaf must NOT auto-pass on zero signal. Through the real engine:
# these used to run against a copy of verify_leaf that had drifted from the engine's (it ignored
# independence, so it still asserted a passing file_exists closes a task without the verifier).
# ---------------------------------------------------------------------------

from tests.backend.test_the_three_open_ends import _run_plan, _unowned_repo  # noqa: E402


def _judge(answer):
    return lambda node_id, acceptance: (answer, "GODKENDT" if answer else "AFVIST — build fejler")


async def test_verify_leaf_zero_checks_verifier_enabled_is_required(db, tmp_path, monkeypatch):
    """Greenfield: no checks, none detected, verification on → the verifier decides."""
    store, asked = await _run_plan(db, tmp_path, monkeypatch, prepare=_unowned_repo,
                                   nodes=[TaskNode(id="t1", title="Create app")], acts={}, judge=_judge(True))
    assert asked == ["t1"]
    assert store.get_node("s1", "t1").status == "done"


async def test_verify_leaf_zero_checks_verifier_can_reject(db, tmp_path, monkeypatch):
    store, asked = await _run_plan(db, tmp_path, monkeypatch, prepare=_unowned_repo,
                                   nodes=[TaskNode(id="t1", title="Create app")], acts={}, judge=_judge(False))
    assert "t1" in asked
    assert store.get_node("s1", "t1").status == "blocked"


async def test_verify_leaf_zero_checks_verifier_disabled_passes_through(db, tmp_path, monkeypatch):
    store, asked = await _run_plan(db, tmp_path, monkeypatch, prepare=_unowned_repo, verify=False,
                                   nodes=[TaskNode(id="t1", title="Create app")], acts={}, judge=_judge(False))
    assert asked == []
    assert store.get_node("s1", "t1").status == "done"


async def test_verify_leaf_a_failing_structural_check_rejects_without_the_verifier(db, tmp_path, monkeypatch):
    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo,
        nodes=[TaskNode(id="t2", title="Create file", checks=[{"type": "file_exists", "path": "x.txt", "name": "x"}])],
        acts={}, judge=_judge(True))
    assert "t2" not in asked
    assert store.get_node("s1", "t2").status == "blocked"


async def test_verify_leaf_a_passing_file_exists_smoke_does_not_close_the_task_alone(db, tmp_path, monkeypatch):
    """The file may have been there before the task began: the verifier decides, and its no blocks."""
    def prepare(work):
        _unowned_repo(work)
        (work / "index.html").write_text("<h1>hi</h1>")

    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=prepare,
        nodes=[TaskNode(id="t3", title="Create page", acceptance="index.html should exist")],
        acts={}, judge=_judge(False))
    assert "t3" in asked
    assert store.get_node("s1", "t3").status == "blocked"


async def test_verify_leaf_a_missing_smoke_file_falls_through_to_the_verifier(db, tmp_path, monkeypatch):
    """A guessed path is zero signal, never a rejection by itself."""
    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo,
        nodes=[TaskNode(id="t4", title="Create page", acceptance="index.html should exist")],
        acts={}, judge=_judge(True))
    assert "t4" in asked
    assert store.get_node("s1", "t4").status == "done"


class _PromptCapturingLLM:
    def __init__(self, content="GODKENDT"):
        self.content = content
        self.seen_user = None
    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        if self.seen_user is None:
            self.seen_user = next((m["content"] for m in messages if m.get("role") == "user"), "")
        return AssistantTurn(content=self.content, tool_calls=[])


async def test_verifier_is_told_what_was_promised():
    """The core fix: the verifier's prompt carries the TASK and ACCEPTANCE — for years it judged
    a diff with no idea what the diff was supposed to deliver."""
    eng = Engine.__new__(Engine)
    eng.broadcast = lambda data: None
    eng.registry_factory = lambda store, disabled: ToolRegistry([ShellTool()])
    llm = _PromptCapturingLLM()
    eng.llm_factory = lambda model: llm
    eng._stop_sessions = set()
    eng._llm_settings = {}
    verifier = eng._make_verifier(project_id="p1", session_id="s1", store=None,
                                  main_model="m0", disabled_tools=set(), limit=8192,
                                  sub_cap=6, emit=lambda e: None)
    await verifier([{"role": "assistant", "content": "I built the login page"}],
                   task="Build the login page", acceptance="a /login route renders a form")
    prompt = llm.seen_user
    assert "TASK ASSIGNED" in prompt and "Build the login page" in prompt
    assert "ACCEPTANCE CRITERION" in prompt and "/login route" in prompt
    assert "WORKER'S REPORT" in prompt and "I built the login page" in prompt
    assert "FIRST confirm the promised deliverable" in prompt


async def test_verifier_falls_back_to_the_conversations_first_user_message():
    """On the top-level run path nobody passes task= — the first user message IS the task."""
    eng = Engine.__new__(Engine)
    eng.broadcast = lambda data: None
    eng.registry_factory = lambda store, disabled: ToolRegistry([ShellTool()])
    llm = _PromptCapturingLLM()
    eng.llm_factory = lambda model: llm
    eng._stop_sessions = set()
    eng._llm_settings = {}
    verifier = eng._make_verifier(project_id="p1", session_id="s1", store=None,
                                  main_model="m0", disabled_tools=set(), limit=8192,
                                  sub_cap=6, emit=lambda e: None)
    await verifier([{"role": "user", "content": "byg en webshop"},
                    {"role": "assistant", "content": "done"}])
    assert "byg en webshop" in llm.seen_user


async def test_verifier_registry_is_wired_and_github_is_stripped():
    """wire() runs the run-scoped confinement (python cwd etc.) — and github is re-stripped after,
    preserving the read-only invariant."""
    from glyph.builtin.tools import PythonTool

    from glyph.tools.base import Tool
    from pydantic import BaseModel

    class _NoArgs(BaseModel):
        pass

    class _FakeGithub(Tool):
        name = "github"
        description = "fake"
        args_model = _NoArgs
        def __init__(self):
            self.manager = None
            self.approver = None
        async def run(self, args):
            return {}

    py = PythonTool()
    gt = _FakeGithub()
    wired = []

    def wire(reg):
        wired.append(True)
        py.cwd = "/the/project"                 # what _wire_sub_shell now does unconditionally
        gt.manager = object()                   # what _wire_sub_shell does for github
        gt.approver = object()

    eng = Engine.__new__(Engine)
    eng.broadcast = lambda data: None
    eng.registry_factory = lambda store, disabled: ToolRegistry([ShellTool(), py, gt])
    eng.llm_factory = lambda model: _OneShotLLM("GODKENDT")
    eng._stop_sessions = set()
    eng._llm_settings = {}
    verifier = eng._make_verifier(project_id="p1", session_id="s1", store=None,
                                  main_model="m0", disabled_tools=set(), limit=8192,
                                  sub_cap=6, emit=lambda e: None, wire=wire)
    ok, _ = await verifier([{"role": "assistant", "content": "done"}], task="t")
    assert ok and wired == [True]
    assert py.cwd == "/the/project"             # confinement arrived via wire()
    assert gt.manager is None and gt.approver is None   # …but github stays inert


def test_playbook_missing_deliverable_is_rejected():
    """Guard the prompt itself: greenfield leniency must never excuse a missing deliverable."""
    from glyph.agent.verification import VERIFICATION_PLAYBOOK
    assert "NEVER excuses a MISSING DELIVERABLE" in VERIFICATION_PLAYBOOK
    assert "A report about work is not the work" in VERIFICATION_PLAYBOOK
    assert "the verdict is REJECTED" in VERIFICATION_PLAYBOOK


async def test_verify_leaf_all_skipped_results_fall_to_the_verifier(db, tmp_path, monkeypatch):
    """ran > 0 but every result is a skip (red before and after) = zero actual signal — the
    zero-checks case in disguise, which must reach the verifier, not trivially pass."""
    import glyph.agent.accept_runner as _ar

    def prepare(work):
        _unowned_repo(work)
        (work / "red.sh").write_text("exit 1\n")

    monkeypatch.setattr(_ar, "detect_project_checks", lambda wd: [{"cmd": "sh red.sh", "name": "sh red.sh"}])
    store, asked = await _run_plan(db, tmp_path, monkeypatch, prepare=prepare,
                                   nodes=[TaskNode(id="t1", title="Create app")], acts={}, judge=_judge(False))
    assert "t1" in asked
    assert store.get_node("s1", "t1").status == "blocked"


class _CapturingLLM:
    """Records the verifier's system prompt, then approves."""

    def __init__(self, seen): self.seen = seen

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        self.seen.append(next((m["content"] for m in messages if m["role"] == "system"), ""))
        return AssistantTurn(content="looks right\nGODKENDT", tool_calls=[])


async def _verifier_prompt(db, tmp_path, monkeypatch, *, proposal_id=None, source=None):
    import json
    from glyph.knowledge.store import KnowledgeStore
    if proposal_id:
        pdir = tmp_path / "pdata"
        (pdir / "improve").mkdir(parents=True)
        (pdir / "improve" / "proposals.json").write_text(json.dumps({"proposals": [
            {"id": proposal_id, "category": "dependencies", "area": "package.json",
             "title": "Pin lodash", "rationale": "r", "planned_change": "c",
             "tier": "verifiable", "est_risk": "low", "status": "in_progress",
             "source": source or {}}]}))
        import glyph.improve.dispatch as dispatch_mod
        monkeypatch.setattr(dispatch_mod, "project_dir", lambda pid: str(pdir))

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "Fix", proposal_id=proposal_id)

    seen: list[str] = []
    eng = Engine.__new__(Engine)
    eng.db = db
    eng.broadcast = lambda data: None
    eng.registry_factory = lambda store, disabled: ToolRegistry([ShellTool()])
    eng.llm_factory = lambda model: _CapturingLLM(seen)
    eng._stop_sessions = set()
    eng._llm_settings = {}
    eng.embedder = None
    eng.process_manager = None
    verifier = eng._make_verifier(project_id="p1", session_id="s1",
                                  store=KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
                                  main_model="m0", disabled_tools=set(), limit=8192,
                                  sub_cap=6, emit=lambda e: None, work_dir=str(tmp_path))
    await verifier([{"role": "user", "content": "fix the advisory"}])
    assert seen, "the verifier never ran"
    return seen[0]


async def test_a_fix_runs_verifier_is_told_the_work_is_committed(db, tmp_path, monkeypatch):
    """The end-to-end half: a session carrying a proposal_id gets the committed-work note, built
    from that proposal's own base_ref and fix_branch. Without it the verifier runs `git status` on
    a clean tree and reports that nothing was changed — observed on a real run."""
    prompt = await _verifier_prompt(
        db, tmp_path, monkeypatch, proposal_id="prop-1",
        source={"base_ref": "fef26c2", "fix_branch": "improve/fix-prop-1"})
    assert "git diff fef26c2..HEAD" in prompt
    assert "improve/fix-prop-1" in prompt


async def test_an_ordinary_session_verifier_gets_no_committed_note(db, tmp_path, monkeypatch):
    """A chat task really does leave its work uncommitted — the playbook is right for it."""
    prompt = await _verifier_prompt(db, tmp_path, monkeypatch)
    assert "THE WORK IS COMMITTED" not in prompt
