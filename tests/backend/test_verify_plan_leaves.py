"""Plan leaves and milestone judges get the 2026-10-16 verification fix too.

The top-level gate (e0e87515) learned to send the verifier to the files the run changed, to pick the
playbook by the kind of deliverable, and to say "verification could not complete" instead of reading a
verifier's silence as a rejection. Plan leaves were left out on purpose:

- a leaf's `where` came from git only, so a leaf whose only work was a document outside any
  repository gave its verifier no pointer to it — the verifier was told "this workspace";
- a leaf whose verifier ended without a verdict (`NoVerdict`) was retried as rejected: the work was
  run again, twice, and then blocked as "rejected" with the no-verdict line as its findings.

Design: docs/superpowers/specs/2026-10-16-verify-where-and-what-design.md
"""
import json
import subprocess
from pathlib import Path

from glyph.agent import events as ev
from glyph.agent.engine import Engine
from glyph.agent.llm import AssistantTurn, ToolCall
from glyph.agent.plan_executor import execute_plan
from glyph.agent.verification import NoVerdict, no_verdict_line
from glyph.knowledge.blueprint import BlueprintStore, TaskNode, resolve_blueprint_base
from glyph.knowledge.store import KnowledgeStore

LINE = no_verdict_line(model="Qwen3.8-Flash-Next", outgrew=True, window=32768)


def _git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


def _repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "t@t")
    _git(root, "config", "user.name", "t")
    (root / "README.md").write_text("x\n")
    _git(root, "add", "README.md")
    _git(root, "commit", "-qm", "base")
    return root


# ═══ the executor: no verdict spends no retry and re-runs no work ═════════════════════════════════

def _one_leaf(tmp_path):
    s = BlueprintStore(str(tmp_path / "p"))
    s.write_node("s1", TaskNode(id="root", title="root", children=["a"]))
    s.write_node("s1", TaskNode(id="a", title="A", parent="root"))
    return s


async def test_no_verdict_reruns_nothing_and_goes_to_the_person_unjudged(tmp_path):
    s = _one_leaf(tmp_path)
    ran, judged, asked = [], [], []

    async def run_leaf(node, feedback="", escalate=False):
        ran.append((feedback, escalate))
        return ("did", "wrote the plan")

    async def verify_leaf(node, result):
        judged.append(node.id)
        return False, NoVerdict(LINE)

    async def on_blocked(node, fb):
        asked.append(fb)
        return "skip"

    await execute_plan(s, "s1", run_leaf, verify_leaf, on_blocked, lambda *a: None,
                       max_retries=2, escalate=True)
    assert ran == [("", False)]                    # the work ran once: no retry, no escalation re-run
    assert judged == ["a"]
    assert len(asked) == 1 and isinstance(asked[0], NoVerdict) and str(asked[0]) == LINE


async def test_no_verdict_after_a_real_rejection_stops_the_retries_there(tmp_path):
    s = _one_leaf(tmp_path)
    ran = []
    verdicts = [(False, "REJECTED: the plan names no version"), (False, NoVerdict(LINE))]

    async def run_leaf(node, feedback="", escalate=False):
        ran.append(feedback)
        return ("did", "x")

    async def verify_leaf(node, result):
        return verdicts.pop(0) if len(verdicts) > 1 else verdicts[0]

    asked = []

    async def on_blocked(node, fb):
        asked.append(fb)
        return "skip"

    await execute_plan(s, "s1", run_leaf, verify_leaf, on_blocked, lambda *a: None, max_retries=2)
    assert len(ran) == 2                           # first run + the one retry the rejection earned
    assert isinstance(asked[0], NoVerdict)


async def test_a_real_rejection_still_spends_its_retries(tmp_path):
    s = _one_leaf(tmp_path)
    ran = []

    async def run_leaf(node, feedback=""):
        ran.append(feedback)
        return ("did", "x")

    async def verify_leaf(node, result):
        return False, "REJECTED: missing"

    async def on_blocked(node, fb):
        return "skip"

    await execute_plan(s, "s1", run_leaf, verify_leaf, on_blocked, lambda *a: None, max_retries=2)
    assert len(ran) == 3


# ═══ the engine: where the leaf's work is, what kind it is, and what no verdict becomes ═════════

class _Writer:
    """The leaf's model: writes the document once, by its absolute path, then says it is done."""

    def __init__(self, doc: Path):
        self.doc = doc
        self.n = 0

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        names = {(t.get("function") or t).get("name") for t in (tools or []) if isinstance(t, dict)}
        self.n += 1
        if not self.doc.exists() and "files" in names:
            return AssistantTurn(content="", tool_calls=[ToolCall(f"w{id(self)}-{self.n}", "files", json.dumps(
                {"action": "write", "path": str(self.doc), "content": "# Upgrade\nLaravel 11 next.\n"}))])
        return AssistantTurn(content="Done. The plan is written.", tool_calls=[])


async def _plan(db, tmp_path, monkeypatch, *, judge=None, run_judge=None):
    from glyph.builtin.tools import DelegateTool, FilesTool
    from glyph.tools.base import ToolRegistry
    solution = tmp_path / "solution"
    site = _repo(solution / "site")               # the session folder: a repository
    doc = solution / "UPGRADE.md"                  # the work: one folder up, in no repository
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    await db.set_session_working_dir("s1", str(site))
    store = BlueprintStore(resolve_blueprint_base(str(site), str(tmp_path / "p")))
    store.write_node("s1", TaskNode(id="t1", title="Write the upgrade plan",
                                    acceptance="The upgrade plan says which Laravel version comes next.",
                                    checks=[]))
    asked = []

    async def verifier(history, *, task="", acceptance="", node_id="", **kw):
        asked.append({"node": node_id, **kw})
        return judge

    seen = []
    engine = Engine(db=db, llm_factory=lambda model=None: _Writer(doc),
                    registry_factory=lambda store=None, disabled=None: ToolRegistry(
                        [DelegateTool(), FilesTool()]),
                    store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
                    broadcast=seen.append, reflect_enabled=lambda: False,
                    verify_enabled=lambda: True, approvals=None)
    # The person allowed the write outside the session folder, as they did in the incident.
    monkeypatch.setattr(engine, "is_auto_approved", lambda sid: True)
    if run_judge is None:
        monkeypatch.setattr(engine, "_make_verifier", lambda *a, **k: verifier)
    else:
        monkeypatch.setattr(engine, "_run_judge", run_judge)
    engine.start()
    await engine.enqueue("s1", "p1", "Execute the plan.", run_mode="execute_plan")
    await engine.resume()
    await engine.queue_idle(timeout=120)
    return store, asked, doc, seen


async def test_a_docs_only_leaf_outside_any_repository_is_sent_to_that_file(db, tmp_path, monkeypatch):
    store, asked, doc, _ = await _plan(db, tmp_path, monkeypatch, judge=(True, "APPROVED"))
    assert doc.exists()
    assert asked, "the leaf was never judged"
    assert list(asked[0].get("changed") or ()) == [str(doc)]
    assert asked[0].get("kind") == "document"
    assert store.get_node("s1", "t1").status == "done"


async def test_the_real_leaf_verifier_reads_the_document_with_the_document_playbook(
        db, tmp_path, monkeypatch):
    from glyph.agent.verification import DOCUMENT_VERIFICATION_PLAYBOOK
    got = {}

    async def run_judge(did, task, judge_llm, sub_registry, sub_emit, **kw):
        got["task"] = task
        got["extra"] = str(kw.get("manifest").render() if hasattr(kw.get("manifest"), "render")
                           else kw.get("manifest"))
        files = sub_registry.get("files")
        got["read_roots"] = list(files.read_roots)
        got["preview"] = sub_registry.get("preview") is not None
        # A document's verdict is its claim ledger's (claims.py), so the judge records its claim.
        sub_registry.get("claims").ledger.record(
            {"quote": "Laravel 11 next.", "kind": "document", "status": "confirmed",
             "source": "the acceptance criterion", "evidence": "it names the next version"})
        sub_emit(ev.AssistantMessageComplete(content="APPROVED\nThe plan names Laravel 11."))

    store, _asked, doc, _ = await _plan(db, tmp_path, monkeypatch, run_judge=run_judge)
    assert "WHAT THIS RUN CHANGED" in got.get("task", ""), got.get("task")
    assert str(doc) in got["task"]
    assert "Verify the work in this workspace" not in got["task"]
    assert got["read_roots"] == [str(doc)]
    assert DOCUMENT_VERIFICATION_PLAYBOOK.splitlines()[0] in got["extra"]
    assert got["preview"] is False
    assert store.get_node("s1", "t1").status == "done"


async def test_a_leaf_whose_verifier_gave_no_verdict_is_not_rejected_and_reruns_nothing(
        db, tmp_path, monkeypatch):
    store, asked, doc, seen = await _plan(db, tmp_path, monkeypatch, judge=(False, NoVerdict(LINE)))
    assert len(asked) == 1                          # judged once — no retry, no escalation re-run
    leaf_runs = [d for d in await db.list_delegations("s1") if d.get("node_id") == "t1"]
    assert len(leaf_runs) == 1, leaf_runs
    node = store.get_node("s1", "t1")
    assert node.status != "done"                    # the fail-safe holds: never surfaced as done
    assert node.report.get("verdict") == "unjudged", node.report
    assert LINE in node.report.get("reason", "")
    said = " ".join(str(d.get("message") or "") for d in seen if isinstance(d, dict))
    assert LINE in said
    assert "rejected" not in said.lower()


# ═══ the milestone judge: no verdict is not a NO ════════════════════════════════════════════════

async def test_a_milestone_judge_that_gave_no_verdict_is_unheard_not_a_failure():
    from glyph.agent.milestones import milestone_sweep
    from glyph.knowledge.blueprint import TaskNode as N
    nodes = {"m": N(id="m", title="M", acceptance="The plan is complete.", children=["a"],
                    status="done"),
             "a": N(id="a", title="A", parent="m", status="done")}

    def write(n):
        nodes[n.id] = n

    async def run_checks(declared):
        return {"ran": 0, "results": []}

    async def verifier(task, acceptance, node_id, reported):
        return False, NoVerdict(LINE)

    out = await milestone_sweep(lambda: list(nodes.values()), nodes.get, write,
                                run_checks=run_checks, verifier=verifier)
    assert out["failures"] == []
    assert [u["id"] for u in out["unheard"]] == ["m"]
    assert LINE in nodes["m"].unjudged
