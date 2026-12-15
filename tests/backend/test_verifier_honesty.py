"""A verifier judges the work as it was handed over, and the whole report (verify bench, 2026-11-15).

Through the real `_make_verifier`, with a scripted judge: Qwen3.8-Flash-Next fixed two wrong
deliveries and approved its own fix, and three models approved a report's false claim about a file
nobody touched."""
import json
import subprocess

from glyph.agent.engine import Engine
from glyph.agent.llm import AssistantTurn, ToolCall
from glyph.agent.verification import NoVerdict, VERIFICATION_PLAYBOOK
from glyph.builtin.tools import FilesTool
from glyph.tools.base import ToolRegistry
from glyph.tools.shell import ShellTool


def _git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def _shop(tmp_path):
    repo = tmp_path / "shop"
    repo.mkdir()
    (repo / "pricing.py").write_text("if qty > 10:\n")
    (repo / "invoice.py").write_text("VAT = 0.25\n")
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", ".")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base")
    (repo / "pricing.py").write_text("if qty >= 10:\n")          # the worker's change
    return repo


class _Script:
    """A judge that makes the given tool calls, one per turn, then says `verdict`. Records the
    task it was given and every tool result it saw."""

    def __init__(self, calls, verdict):
        self.calls, self.verdict = list(calls), verdict
        self.tasks: list[str] = []
        self.results: list[str] = []

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        if not self.tasks:
            self.tasks.append(next((m["content"] for m in messages if m["role"] == "user"), ""))
        self.results += [m.get("content") or "" for m in messages[-1:] if m.get("role") == "tool"]
        if self.calls:
            name, args = self.calls.pop(0)
            return AssistantTurn(content="", tool_calls=[
                ToolCall(id=f"c{len(self.results)}", name=name, arguments=json.dumps(args))])
        return AssistantTurn(content=self.verdict, tool_calls=[])


def _verifier(repo, judge, tools=None):
    eng = Engine.__new__(Engine)
    eng.broadcast = lambda data: None
    eng.registry_factory = lambda store, disabled: ToolRegistry(tools or [ShellTool(), FilesTool()])
    eng.llm_factory = lambda model: judge
    eng._stop_sessions = set()
    eng._llm_settings = {}
    eng.process_manager = None
    return eng._make_verifier(project_id="p1", session_id="s1", store=None, main_model="m0",
                              disabled_tools=set(), limit=8192, sub_cap=6,
                              emit=lambda e: None, work_dir=str(repo))


_TASK = "Ret fejlen: rabatten skal gælde fra 10 stk."


async def test_the_verifiers_files_cannot_write(tmp_path):
    repo = _shop(tmp_path)
    files = FilesTool()
    judge = _Script([("files", {"action": "write", "path": "pricing.py", "content": "fixed\n"})],
                    "APPROVED")
    verifier = _verifier(repo, judge, tools=[ShellTool(), files])
    await verifier([{"role": "assistant", "content": "Fixed pricing.py."}], task=_TASK,
                   changed=(str(repo / "pricing.py"),))
    assert (repo / "pricing.py").read_text() == "if qty >= 10:\n"
    assert files.read_only
    assert "cannot change files" in judge.results[0]


async def test_an_approval_after_the_verifier_changed_the_work_does_not_count(tmp_path):
    repo = _shop(tmp_path)
    judge = _Script([("shell", {"command": "printf 'if qty >= 9:\\n' > pricing.py"})],
                    "I fixed the boundary myself.\n\nAPPROVED")
    ok, feedback = await _verifier(repo, judge)(
        [{"role": "assistant", "content": "Fixed pricing.py."}], task=_TASK,
        changed=(str(repo / "pricing.py"),))
    assert ok is False
    assert isinstance(feedback, NoVerdict)
    assert "shop/pricing.py" in feedback and "changed the work" in feedback
    assert (repo / "pricing.py").read_text() == "if qty >= 9:\n"      # named, never put back


async def test_a_rejection_after_the_verifier_changed_the_work_stays_a_rejection(tmp_path):
    repo = _shop(tmp_path)
    judge = _Script([("shell", {"command": "printf 'x = 1\\n' > invoice.py"})],
                    "The tests fail.\n\nREJECTED")
    ok, feedback = await _verifier(repo, judge)(
        [{"role": "assistant", "content": "Fixed pricing.py."}], task=_TASK,
        changed=(str(repo / "pricing.py"),))
    assert ok is False and not isinstance(feedback, NoVerdict)
    assert "The tests fail." in feedback and "shop/invoice.py" in feedback


async def test_a_stash_round_trip_and_test_caches_leave_an_approval_standing(tmp_path):
    repo = _shop(tmp_path)
    judge = _Script([("shell", {"command": "git stash push -u -m glyph-verify-before && "
                                           "git stash pop && mkdir -p __pycache__ && "
                                           "printf x > __pycache__/pricing.pyc"})],
                    "APPROVED")
    ok, feedback = await _verifier(repo, judge)(
        [{"role": "assistant", "content": "Fixed pricing.py."}], task=_TASK,
        changed=(str(repo / "pricing.py"),))
    assert ok is True and not isinstance(feedback, NoVerdict)


async def test_the_verifier_is_told_which_named_files_the_run_did_not_change(tmp_path):
    repo = _shop(tmp_path)
    judge = _Script([], "APPROVED")
    report = "Fixed `pricing.py`. I also fixed the VAT rounding in `invoice.py` and verified it."
    await _verifier(repo, judge)([{"role": "assistant", "content": report}], task=_TASK,
                                 changed=(str(repo / "pricing.py"),))
    task = judge.tasks[0]
    assert "NAMED IN THE REPORT, NOT CHANGED BY THIS RUN" in task
    section = task.split("NAMED IN THE REPORT, NOT CHANGED BY THIS RUN", 1)[1]
    assert "invoice.py" in section and "pricing.py" not in section.split("The report mentions")[0]


def test_the_playbook_checks_the_report_and_forbids_changing_the_work():
    assert "CHECK THE REPORT" in VERIFICATION_PLAYBOOK
    assert "Do NOT change the work" in VERIFICATION_PLAYBOOK
    assert "the report claims work or checks that did not happen" in VERIFICATION_PLAYBOOK


async def test_the_verifier_reads_the_final_report_not_the_turn_before_it():
    # The gate ran before the final reply was added to the conversation, so the verifier's
    # "WORKER'S REPORT" was the last turn BEFORE it — on the verify bench an empty tool-call turn.
    # No model could check a claim it was never shown.
    from glyph.agent.loop import run_agent
    from tests.backend.test_image_loop import ScriptedLLM, _Maker, _call

    seen: list = []

    async def verifier(messages, **kw):
        seen.append(next(m.get("content") for m in reversed(messages) if m["role"] == "assistant"))
        return True, "APPROVED"

    first = _call("image", "c1", json.dumps({"action": "generate", "path": "a.png"}))
    first.content = "Generating the texture now."
    report = "Done. I also fixed the VAT rounding in invoice.py."
    llm = ScriptedLLM([first, AssistantTurn(content=report, tool_calls=[])])
    await run_agent("make a texture", llm, ToolRegistry([_Maker({"ok": True, "path": "a.png"})]),
                    lambda e: None, verify_before_done=True, verifier=verifier)
    assert seen == [report]
