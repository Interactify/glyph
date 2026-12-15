"""Verification checks the work that was done, the way its kind asks, and says so when it could not.

Session 6bacac55… (Acme), 2026-10-16: the person asked for a last review of a Laravel upgrade
plan. The run edited one file, /…/acme/UPGRADE_LARAVEL.md, at the solution root and in no git
repository. The session folder was a Next.js marketing site. The verifier was told to "verify the
work in this workspace … NEVER navigate outside it", ran the code playbook (130 shell calls, 29
previews of the website), never opened the document, outgrew its 32,768-token window and ended with
no text. The gate read that silence as "Verification REJECTED the work. Concrete findings:" followed
by nothing.

Design: docs/superpowers/specs/2026-10-16-verify-where-and-what-design.md
"""
import json

import pytest
import pytest_asyncio

from glyph.agent import events as ev
from glyph.agent.llm import AssistantTurn, ToolCall
from glyph.agent.loop import _window_from_error, run_agent, screenshot_dropped_notice
from glyph.agent.verification import (DOCUMENT_VERIFICATION_PLAYBOOK, NoVerdict,
                                      VERIFICATION_PLAYBOOK, deliverable_kind, no_verdict_line)
from glyph.builtin.tools import FilesTool
from glyph.tools.base import ToolRegistry
from glyph.tools.shell import ShellTool


class ScriptedLLM:
    def __init__(self, turns):
        self.turns = list(turns)
        self.calls = 0
        self.seen: list[list[dict]] = []

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        self.seen.append([dict(m) for m in messages])
        turn = self.turns[min(self.calls, len(self.turns) - 1)]
        self.calls += 1
        return turn


def _write(path, content="x\n"):
    return AssistantTurn(content="", tool_calls=[ToolCall("c1", "files", json.dumps(
        {"action": "write", "path": str(path), "content": content}))])


def _layout(tmp_path):
    """The incident's shape: a session folder (a website) with the document one level up, outside
    it and outside any repository."""
    site = tmp_path / "solution" / "site"
    site.mkdir(parents=True)
    doc = tmp_path / "solution" / "UPGRADE_LARAVEL.md"
    return site, doc


# ── Defect 1 + 2, the loop's half: it hands the verifier what it changed, and the kind ──────────

async def test_a_docs_only_run_outside_the_folder_names_that_file_to_the_verifier(tmp_path):
    site, doc = _layout(tmp_path)
    files = FilesTool()
    files.base_dir = str(site)
    seen = []

    async def verifier(messages, **kw):
        seen.append(kw)
        return True, "APPROVED"

    out = []
    await run_agent("Do a last review of the upgrade plan", ScriptedLLM(
        [_write(doc, "# Plan\n"), AssistantTurn(content="Reviewed.", tool_calls=[])]),
        ToolRegistry([files]), out.append, verifier=verifier)
    assert len(seen) == 1
    assert list(seen[0]["changed"]) == [str(doc)]
    assert seen[0]["kind"] == "document"


async def test_a_run_that_changed_code_is_verified_as_code(tmp_path):
    files = FilesTool()
    files.base_dir = str(tmp_path)
    seen = []

    async def verifier(messages, **kw):
        seen.append(kw)
        return True, "APPROVED"

    await run_agent("fix it", ScriptedLLM(
        [_write(tmp_path / "notes.md"), _write(tmp_path / "app.py", "x=1\n"),
         AssistantTurn(content="Fixed.", tool_calls=[])]),
        ToolRegistry([files]), lambda e: None, verifier=verifier)
    assert seen[0]["kind"] == "code"
    assert set(seen[0]["changed"]) == {str(tmp_path / "notes.md"), str(tmp_path / "app.py")}


def test_the_kind_is_decided_by_code_from_what_changed():
    assert deliverable_kind(["/a/PLAN.md", "/a/notes.txt"], code_changed=False) == "document"
    assert deliverable_kind(["/a/PLAN.md"], code_changed=True) == "code"   # a shell write, an image…
    assert deliverable_kind(["/a/PLAN.md", "/a/app.py"], code_changed=True) == "code"
    assert deliverable_kind([], code_changed=True) == "code"
    assert deliverable_kind([], code_changed=False) == "code"   # nothing known: the strict playbook


# ── Defect 3, the loop's half: no verdict is not a rejection ────────────────────────────────────

def _no_verdict():
    return NoVerdict(no_verdict_line(model="Qwen3.8-Flash-Next", outgrew=True, window=32768))


async def _docs_run(tmp_path, verifier, escalate):
    site, doc = _layout(tmp_path)
    files = FilesTool()
    files.base_dir = str(site)
    llm = ScriptedLLM([_write(doc, "# Plan\n")]
                      + [AssistantTurn(content="Reviewed.", tool_calls=[]) for _ in range(8)])
    out = []
    await run_agent("Do a last review of the upgrade plan", llm, ToolRegistry([files]), out.append,
                    verifier=verifier, on_verify_escalate=escalate)
    return llm, out


async def test_a_verifier_that_ended_without_a_verdict_burns_no_retry_and_asks_the_person(tmp_path):
    calls, asked = [], []

    async def verifier(messages, **_):
        calls.append(1)
        return False, _no_verdict()

    async def escalate(feedback, **kw):
        asked.append((str(feedback), kw))
        return "stop"

    llm, out = await _docs_run(tmp_path, verifier, escalate)
    assert len(calls) == 1                       # not re-run three times by the fix-loop
    assert len(asked) == 1 and asked[0][1].get("incomplete") is True
    # the model is never told the work was rejected, and never asked to "fix" anything
    said_to_model = "\n".join(str(m.get("content", "")) for m in llm.seen[-1])
    assert "REJECTED" not in said_to_model
    assert llm.calls == 2                        # the write, the answer — and nothing after
    notices = [e.message for e in out if e.type == "notice"]
    assert any("could not complete" in n and "32,768" in n for n in notices)
    final = next(e.content for e in reversed(out) if e.type == "assistant_message_complete")
    assert "could not get the work approved" not in final.lower()
    assert "REJECTED" not in final and "not verified" in final.lower()
    assert "32,768" in final


async def test_retry_after_no_verdict_reruns_only_the_verification(tmp_path):
    answers = [(False, _no_verdict()), (True, "fine\nAPPROVED")]

    async def verifier(messages, **_):
        return answers.pop(0)

    async def escalate(feedback, **_):
        return "retry"

    llm, out = await _docs_run(tmp_path, verifier, escalate)
    assert answers == []                         # verified twice
    assert llm.calls == 2                        # the model did no extra round in between
    final = next(e.content for e in reversed(out) if e.type == "assistant_message_complete")
    assert final == "Reviewed."


async def test_approve_after_no_verdict_surfaces_the_work_with_an_honest_note(tmp_path):
    async def verifier(messages, **_):
        return False, _no_verdict()

    async def escalate(feedback, **_):
        return "override"

    llm, out = await _docs_run(tmp_path, verifier, escalate)
    final = next(e.content for e in reversed(out) if e.type == "assistant_message_complete")
    assert final == "Reviewed."
    notices = [e.message for e in out if e.type == "notice"]
    assert not any("despite a REJECTED verdict" in n for n in notices)
    assert any("without a verdict" in n for n in notices)


async def test_no_escalation_hook_still_never_surfaces_unverified_work_as_done(tmp_path):
    async def verifier(messages, **_):
        return False, _no_verdict()

    llm, out = await _docs_run(tmp_path, verifier, None)
    final = next(e.content for e in reversed(out) if e.type == "assistant_message_complete")
    assert final != "Reviewed." and "not verified" in final.lower()


async def test_a_real_rejection_still_runs_the_fix_loop(tmp_path):
    calls = []

    async def verifier(messages, **_):
        calls.append(1)
        return False, "The plan names a file that does not exist.\nREJECTED"

    async def escalate(feedback, **_):
        return "stop"

    llm, out = await _docs_run(tmp_path, verifier, escalate)
    assert len(calls) == 3
    assert any("REJECTED" in str(m.get("content", "")) for m in llm.seen[-1])


def test_the_line_says_why_and_that_the_work_was_not_judged():
    line = no_verdict_line(model="Qwen3.8-Flash-Next", outgrew=True, window=32768)
    assert "Qwen3.8-Flash-Next" in line and "32,768" in line and "not judged" in line.lower()
    assert "REJECTED" not in line
    assert "stopped" in no_verdict_line(stopped=True).lower()
    assert "boom" in no_verdict_line(error="boom")
    assert "without a verdict" in no_verdict_line()


# ── The engine's half: where it is told to look, which playbook, which tools ────────────────────

from glyph.agent.engine import Engine
from glyph.knowledge.store import KnowledgeStore
from glyph.persistence.db import Database
from glyph.tools.preview import PreviewTool


@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    try:
        yield d
    finally:
        await d.close()


class Judge:
    """A verifier model: reads the document by its absolute path, then gives its verdict."""

    def __init__(self, doc, last="Reads right.\nAPPROVED"):
        self.doc, self.last = doc, last
        self.prompts: list[str] = []
        self.tools: list[list[str]] = []
        self.results: list[str] = []

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        self.prompts.append("\n".join(str(m.get("content", "")) for m in messages))
        self.tools.append([t["function"]["name"] for t in (tools or [])])
        if len(self.prompts) == 1:
            return AssistantTurn(content="", tool_calls=[ToolCall("r1", "files", json.dumps(
                {"action": "read", "path": str(self.doc)}))])
        self.results.append(str(messages[-1].get("content", "")))
        return AssistantTurn(content=self.last, tool_calls=[])


async def _engine_verifier(db, tmp_path, judge, site):
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))
    out = []

    async def refuse(path, action):          # nobody is there to approve a read outside the folder
        return False

    def registry(store=None, disabled=None):
        files = FilesTool()
        files.approver = refuse
        return ToolRegistry([files, ShellTool(), PreviewTool()])

    engine = Engine(db=db, llm_factory=lambda model=None: judge, registry_factory=registry,
                    store_factory=lambda pid: store, broadcast=lambda d: None)
    verifier = engine._make_verifier(project_id="p1", session_id="s1", store=store, main_model="m",
                                     disabled_tools=set(), limit=32768, sub_cap=6, emit=out.append,
                                     work_dir=str(site))
    return verifier, out


async def test_the_verifier_is_sent_to_the_document_and_may_read_it(db, tmp_path):
    site, doc = _layout(tmp_path)
    doc.write_text("# Upgrade plan\nStep 1: Laravel 8 -> 9 (THE-DOC-BODY)\n")
    class Recording(Judge):
        """Reads the plan, then records its one claim — a document's verdict is its ledger's."""

        async def complete(self, messages, tools, **kw):
            if len(self.prompts) == 1:
                self.prompts.append("\n".join(str(m.get("content", "")) for m in messages))
                self.tools.append([t["function"]["name"] for t in (tools or [])])
                self.results.append(str(messages[-1].get("content", "")))
                return AssistantTurn(content="", tool_calls=[ToolCall("c2", "claims", json.dumps(
                    {"entries": [{"quote": "Step 1: Laravel 8 -> 9 (THE-DOC-BODY)", "kind": "code",
                                  "status": "confirmed", "source": "composer.json",
                                  "evidence": "laravel/framework ^8.0"}]}))])
            return await super().complete(messages, tools, **kw)

    judge = Recording(doc)
    verifier, out = await _engine_verifier(db, tmp_path, judge, site)
    ok, report = await verifier([{"role": "user", "content": "Do a last review of the plan"}],
                                task="", changed=(str(doc),), kind="document")
    first = judge.prompts[0]
    assert str(doc) in first                                  # told where the work is
    assert "everything you need is here" not in first         # and not that it is somewhere else
    assert DOCUMENT_VERIFICATION_PLAYBOOK[:60] in first
    assert VERIFICATION_PLAYBOOK[:60] not in first            # no build/test/preview recipe
    assert "preview" not in judge.tools[0]                    # code, not prose: it cannot screenshot
    assert "THE-DOC-BODY" in judge.results[0]                 # the read outside the folder worked
    assert ok is True


async def test_code_work_keeps_the_code_playbook_and_preview(db, tmp_path):
    site, _doc = _layout(tmp_path)
    app = site / "app.py"
    app.write_text("x = 1\n")
    judge = Judge(app)
    verifier, _out = await _engine_verifier(db, tmp_path, judge, site)
    await verifier([{"role": "user", "content": "fix"}], changed=(str(app),), kind="code")
    assert VERIFICATION_PLAYBOOK[:60] in judge.prompts[0]
    assert "preview" in judge.tools[0]


async def test_a_judge_that_ends_empty_is_no_verdict_not_a_rejection(db, tmp_path):
    site, doc = _layout(tmp_path)
    doc.write_text("# Plan\n")
    judge = Judge(doc, last="")
    verifier, out = await _engine_verifier(db, tmp_path, judge, site)
    ok, report = await verifier([{"role": "user", "content": "review"}],
                                changed=(str(doc),), kind="document")
    assert ok is False                                        # the fail-safe holds
    assert isinstance(report, NoVerdict)
    reports = [e for e in out if e.type == "verification_report"]
    assert reports and reports[-1].incomplete is True and reports[-1].ok is False


async def test_a_judge_that_outgrew_its_window_says_so(db, tmp_path):
    site, doc = _layout(tmp_path)
    doc.write_text("# Plan\n")

    class Overflowing(Judge):
        async def complete(self, messages, tools, **kw):
            if len(self.prompts) >= 1:
                raise RuntimeError("Error code: 400 - {'error': {'message': "
                                   "'prompt 32778 tokens exceeds 32768'}}")
            return await super().complete(messages, tools, **kw)

    verifier, out = await _engine_verifier(db, tmp_path, Overflowing(doc), site)
    ok, report = await verifier([{"role": "user", "content": "review"}],
                                changed=(str(doc),), kind="document")
    assert ok is False and isinstance(report, NoVerdict)
    assert "32,768" in str(report) and "window" in str(report)


# ── The notes that told the person what happened ────────────────────────────────────────────────

def test_vengines_overflow_names_its_window():
    assert _window_from_error(
        "Error code: 400 - {'error': {'message': 'prompt 32778 tokens exceeds 32768'}}") == 32768


def test_a_dropped_screenshot_on_an_overflow_names_the_window_as_the_cause():
    text = screenshot_dropped_notice(
        "Error code: 400 - {'error': {'message': 'prompt 32778 tokens exceeds 32768'}}")
    assert "context window (32,768 tokens)" in text
    low = text.lower()
    assert low.index("window") < low.index("screenshot")    # the cause first, the image second
