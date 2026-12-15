"""A command waiting for a person's approval is not a command that hung.

2026-10-02, session e699bd56 ("run P2 A v3r1"). A verifier sub-agent ran three shell commands that
touch /tmp — `rm -rf /tmp/glyph-verify-baseline`, one of them with `"timeout_sec": 30`. Each came
back after 180 s as `{"ok": false, "error": "tool 'shell' timed out after 180s"}`. None of them ran:
`rm -rf` outside the project is put to the person ("boss approves" mode, llm_approve_risky=1), the
session was neither auto-approved nor unattended, and nobody was there. The wait for that answer
happened INSIDE the loop's per-tool clock (TOOL_TIMEOUT=180), so the clock measured the person, then
reported the tool as hung — and the command's own 30 s bound, which only starts when it runs, never
started at all. 180 001 ms for a command bounded at 30 s is the proof: its own clock never ran.

The same shape as the password prompts of 2026-09-20 (glyph/agent/humanwait.py), one gate over:
`_password_for` marked its wait as the person's time; `ApprovalManager.request` did not, so every
approval card — shell, python, files outside the project, GitHub, MCP — was timed as work.

Each approval card also outlived its asker: the call was cancelled at 180 s and nothing withdrew the
card, so three stale questions sat on screen for commands that would never run.
"""
import asyncio
import json
import os
import time

import pytest
from pydantic import BaseModel

from glyph import config
from glyph.agent.approval import ApprovalManager
from glyph.agent.engine import Engine
from glyph.agent.llm import AssistantTurn, ToolCall
from glyph.agent.loop import run_agent
from glyph.knowledge.store import KnowledgeStore
from glyph.tools.base import Tool, ToolRegistry
from glyph.tools.shell import ShellTool

from tests.backend.test_engine import ScriptedLLM


async def _until(pred, timeout: float = 10.0, what: str = "condition"):
    """On the clock, never on event-loop turns (see test_prompt_log._wait_for_the_question)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        got = pred()
        if got:
            return got
        await asyncio.sleep(0.01)
    raise AssertionError(f"timed out waiting for {what}")


# ── the mechanism: any gate's wait is the person's, not the tool's ────────────────────────────

class _NoArgs(BaseModel):
    pass


async def test_a_tool_waiting_on_an_approval_card_is_not_timed_out(monkeypatch):
    """Every gate asks through `ApprovalManager.request` from inside a tool's bounded call. The
    person who answers after the tool's bound is not a hung tool."""
    monkeypatch.setattr(config, "TOOL_TIMEOUT", 0.3)
    approvals = ApprovalManager()

    class Gated(Tool):
        name = "gated"
        description = "asks first"
        args_model = _NoArgs

        async def run(self, args):
            approvals.note_prompt({"id": "a1", "type": "approval_requested", "session_id": "s1"})
            yes = await approvals.request("a1")
            return {"ok": True, "approved": yes}

    async def answer_late():
        await _until(lambda: "a1" in approvals._pending, what="the card")
        await asyncio.sleep(0.8)                       # longer than the tool's whole bound
        approvals.resolve("a1", True)

    out: list = []
    answering = asyncio.ensure_future(answer_late())
    turns = [AssistantTurn(content="", tool_calls=[ToolCall("c1", "gated", "{}")]),
             AssistantTurn(content="done", tool_calls=[])]
    await run_agent("go", ScriptedLLM(turns), ToolRegistry([Gated()]), out.append,
                    max_steps=4, verify_before_done=False)
    await answering
    results = [e.result for e in out if getattr(e, "type", None) == "tool_call_result"]
    assert results == [{"ok": True, "approved": True}], results


# ── the incident's own path: the engine's shell gate, a command outside the project ───────────

def _engine(db, tmp_path, llm, approvals, broadcasts):
    return Engine(db=db, llm_factory=lambda model=None: llm,
                  registry_factory=lambda store=None, disabled=None: ToolRegistry([ShellTool()]),
                  store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
                  broadcast=broadcasts.append, reflect_enabled=lambda: False,
                  verify_enabled=lambda: False, approvals=approvals,
                  approval_required=lambda: True)


async def _session(db, tmp_path):
    work = tmp_path / "proj"
    work.mkdir()
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "run P2")
    await db.set_session_working_dir("s1", str(work))
    outside = tmp_path / "outside" / "glyph-verify-baseline"     # not in the project: it asks
    outside.mkdir(parents=True)
    return outside


async def test_an_approved_command_runs_however_long_the_person_took(db, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "TOOL_TIMEOUT", 0.5)
    outside = await _session(db, tmp_path)
    cmd = f"rm -rf {outside}"
    llm = ScriptedLLM([
        AssistantTurn(content="", tool_calls=[ToolCall("c1", "shell", json.dumps(
            {"command": cmd, "timeout_sec": 1}))]),
        AssistantTurn(content="cleaned up", tool_calls=[]),
    ])
    approvals = ApprovalManager()
    broadcasts: list = []
    engine = _engine(db, tmp_path, llm, approvals, broadcasts)

    async def person():
        card = await _until(lambda: next((b for b in broadcasts
                                          if b.get("type") == "approval_requested"), None),
                            what="the approval card")
        assert card["command"] == cmd
        await asyncio.sleep(1.5)        # past the tool's bound AND past the command's own 1 s
        approvals.resolve(card["id"], True)

    answering = asyncio.ensure_future(person())
    engine.start()
    # verify=False: this is about the approval card. Its scripted model has no turn left for a
    # verifier, and a verifier that cannot answer now asks the person (NoVerdict) — nobody here would.
    await engine.enqueue("s1", "p1", "clean the baseline", verify=False)
    await engine.resume()
    await engine.queue_idle(timeout=30)
    await answering

    result = next(b for b in broadcasts if b.get("type") == "tool_call_result")["result"]
    assert result.get("ok") is True, f"the command never ran: {result}"
    assert not outside.exists(), "approved, and still not run"


async def test_the_approval_is_journalled_with_its_outcome(db, tmp_path, monkeypatch):
    """The record that was missing when this was investigated: approvals, like passwords, are
    written down as asked and as settled — the question, never anything else."""
    outside = await _session(db, tmp_path)
    cmd = f"rm -rf {outside}"
    llm = ScriptedLLM([
        AssistantTurn(content="", tool_calls=[ToolCall("c1", "shell", json.dumps({"command": cmd}))]),
        AssistantTurn(content="ok", tool_calls=[]),
    ])
    approvals = ApprovalManager()
    broadcasts: list = []
    engine = _engine(db, tmp_path, llm, approvals, broadcasts)

    async def person():
        card = await _until(lambda: next((b for b in broadcasts
                                          if b.get("type") == "approval_requested"), None),
                            what="the approval card")
        approvals.resolve(card["id"], False)

    answering = asyncio.ensure_future(person())
    engine.start()
    # verify=False: this is about the approval card. Its scripted model has no turn left for a
    # verifier, and a verifier that cannot answer now asks the person (NoVerdict) — nobody here would.
    await engine.enqueue("s1", "p1", "clean the baseline", verify=False)
    await engine.resume()
    await engine.queue_idle(timeout=30)
    await answering

    rows = await db.prompts_for("s1")
    assert [(r["kind"], r["label"], r["outcome"]) for r in rows] == [("approval", cmd, "denied")]
    result = next(b for b in broadcasts if b.get("type") == "tool_call_result")["result"]
    assert result.get("denied") is True and "timed out" not in json.dumps(result)
    assert outside.exists()


async def test_a_card_whose_asker_is_gone_is_withdrawn(db, tmp_path):
    """The call that asked was cancelled (its run stopped around it): the card goes, and the
    journal says it was withdrawn rather than leaving a question nobody will ever act on."""
    approvals = ApprovalManager()
    engine = _engine(db, tmp_path, ScriptedLLM([]), approvals, [])
    seen: list = []
    asking = asyncio.ensure_future(engine._ask_approval("s1", seen.append, "rm -rf /tmp/x"))
    card = await _until(lambda: next((e for e in seen
                                      if getattr(e, "type", None) == "approval_requested"), None),
                        what="the approval card")
    await _until(lambda: card.id in approvals._pending, what="the wait")
    asking.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asking
    assert [e.id for e in seen if getattr(e, "type", None) == "prompt_withdrawn"] == [card.id]
    assert approvals.pending("s1") == []
    assert [(r["kind"], r["outcome"]) for r in await db.prompts_for("s1")] == [("approval", "withdrawn")]


# ── every ending of a card is recorded as what it was ─────────────────────────────────────────

def _server_emit(approvals, seen):
    """The emit as the server wires it: a prompt event is noted on the ApprovalManager (that is what
    `deny_session` and the unattended backstop read), stamped with its session."""
    def emit(event):
        seen.append(event)
        if getattr(event, "type", None) == "approval_requested":
            approvals.note_prompt({**event.model_dump(), "session_id": "s1"})
    return emit


async def _card(seen, approvals):
    card = await _until(lambda: next((e for e in seen
                                      if getattr(e, "type", None) == "approval_requested"), None),
                        what="the approval card")
    await _until(lambda: card.id in approvals._pending, what="the wait")
    return card


async def test_a_stop_withdraws_the_card_and_is_recorded_as_stopped(db, tmp_path):
    """Stop answers every pending card False so the run can end. That is not the person's "no":
    recorded as `denied`, and with the card left on screen, "needs you" kept asking about a
    command whose run was already over."""
    approvals = ApprovalManager()
    engine = _engine(db, tmp_path, ScriptedLLM([]), approvals, [])
    seen: list = []
    asking = asyncio.ensure_future(engine._ask_approval("s1", _server_emit(approvals, seen),
                                                        "rm -rf /tmp/x"))
    card = await _card(seen, approvals)
    engine.request_stop("s1")
    assert await asking is False
    assert [e.id for e in seen if getattr(e, "type", None) == "prompt_withdrawn"] == [card.id]
    assert [r["outcome"] for r in await db.prompts_for("s1")] == ["stopped"]


async def test_a_no_is_recorded_as_denied_and_not_withdrawn(db, tmp_path):
    approvals = ApprovalManager()
    engine = _engine(db, tmp_path, ScriptedLLM([]), approvals, [])
    seen: list = []
    asking = asyncio.ensure_future(engine._ask_approval("s1", _server_emit(approvals, seen),
                                                        "rm -rf /tmp/x"))
    card = await _card(seen, approvals)
    approvals.resolve(card.id, False)
    assert await asking is False
    assert not [e for e in seen if getattr(e, "type", None) == "prompt_withdrawn"]
    assert [r["outcome"] for r in await db.prompts_for("s1")] == ["denied"]


async def test_the_unattended_backstops_yes_is_not_recorded_as_a_persons_answer(db, tmp_path):
    approvals = ApprovalManager(unattended=lambda sid: sid == "s1")
    engine = _engine(db, tmp_path, ScriptedLLM([]), approvals, [])
    seen: list = []
    assert await engine._ask_approval("s1", _server_emit(approvals, seen), "rm -rf /tmp/x") is True
    assert [r["outcome"] for r in await db.prompts_for("s1")] == ["unattended"]


async def test_a_sub_agents_card_is_recorded_under_its_delegation(db, tmp_path):
    from glyph.agent.engine import DelegationSlot
    approvals = ApprovalManager()
    engine = _engine(db, tmp_path, ScriptedLLM([]), approvals, [])
    slot = DelegationSlot()
    slot["id"] = "verify-1"
    seen: list = []
    asking = asyncio.ensure_future(engine._ask_approval("s1", _server_emit(approvals, seen),
                                                        "rm -rf /tmp/x", delegation=slot))
    card = await _card(seen, approvals)
    approvals.resolve(card.id, True)
    assert await asking is True
    rows = await db.prompts_for("s1")
    assert [(r["delegation_id"], r["outcome"]) for r in rows] == [("verify-1", "answered")]
