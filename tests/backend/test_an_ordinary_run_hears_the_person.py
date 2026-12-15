"""What the person says reaches the running conversation at its next step.

The person, 2026-10-14: "I thought we had a main conversation one can write in, and the tasks get
delegated." While an ordinary run worked — or waited on its background sub-agents — a message went
to the queue behind the whole run. It now goes into the run's own inbox: the loop takes it at the
top of its next step, and a wait on sub-agents wakes for it."""
from __future__ import annotations

import asyncio
import json

from glyph.agent.engine import Engine
from glyph.agent.interject import Interjection
from glyph.agent.llm import AssistantTurn, ToolCall
from glyph.agent.loop import run_agent
from glyph.builtin.tools import DelegateTool
from glyph.persistence.db import Database
from glyph.tools.base import ToolRegistry
from glyph.tools.shell import ShellTool
from tests.backend.test_parallel_delegates import _server

SAID = "Husk også at filterboksen ikke må forsvinde."


class _Seeing:
    def __init__(self, turns, on_call=None, parallel=None):
        self.turns, self.seen, self.on_call = list(turns), [], on_call
        if parallel is not None:
            self.server = _server(parallel)

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None, **kw):
        self.seen.append([dict(m) for m in messages])
        if self.on_call is not None:
            self.on_call(len(self.seen))
        return self.turns.pop(0) if self.turns else AssistantTurn(content="Done.", tool_calls=[])


def _shell(i):
    return AssistantTurn(content="", tool_calls=[ToolCall(f"c{i}", "shell",
                                                          json.dumps({"command": f"echo {i}"}))])


def _last_user(messages):
    return next(m["content"] for m in reversed(messages) if m.get("role") == "user")


async def test_a_message_reaches_the_running_loop_at_its_next_step():
    box = Interjection()
    llm = _Seeing([_shell(1), AssistantTurn(content="Begge dele er med.", tool_calls=[])],
                  on_call=lambda n: box.put(SAID) if n == 1 else None)
    await run_agent("Ret filteret.", llm, ToolRegistry([ShellTool()]), lambda e: None,
                    verify_before_done=False, inbox=box)
    assert _last_user(llm.seen[1]) == SAID
    assert not box


async def test_a_message_after_the_last_step_is_answered_before_the_run_ends():
    box = Interjection()
    llm = _Seeing([AssistantTurn(content="Filteret er rettet.", tool_calls=[]),
                   AssistantTurn(content="Og boksen bliver nu stående.", tool_calls=[])],
                  on_call=lambda n: box.put(SAID) if n == 1 else None)
    out = []
    await run_agent("Ret filteret.", llm, ToolRegistry([ShellTool()]), out.append,
                    verify_before_done=False, inbox=box)
    assert len(llm.seen) == 2 and _last_user(llm.seen[1]) == SAID
    finals = [e.content for e in out if e.type == "assistant_message_complete"]
    assert finals == ["Filteret er rettet.", "Og boksen bliver nu stående."]


async def test_a_background_wait_wakes_for_the_person():
    box = Interjection()
    forever = asyncio.Event()

    async def runner(task, playbook=None):
        await forever.wait()                         # never finishes during the test
        return "findings"

    d = DelegateTool()
    d.runner = runner
    llm = _Seeing([AssistantTurn(content="", tool_calls=[ToolCall(
                       "c1", "delegate", json.dumps({"tasks": ["Review api"], "playbook": "review"}))]),
                   AssistantTurn(content="Jeg venter på reviewet.", tool_calls=[]),
                   AssistantTurn(content="Ja, filterboksen er med.", tool_calls=[])],
                  parallel=4)

    async def speak_later():
        await asyncio.sleep(0.2)
        box.put(SAID)

    async def stop_after():
        while len(llm.seen) < 3:
            await asyncio.sleep(0.02)
        forever.set()

    asyncio.get_running_loop().create_task(speak_later())
    stopper = asyncio.get_running_loop().create_task(stop_after())
    async with asyncio.timeout(10):
        await run_agent("Review it.", llm, ToolRegistry([d]), lambda e: None,
                        verify_before_done=False, inbox=box)
    await stopper
    assert _last_user(llm.seen[2]) == SAID, "the model was not woken for the person's message"


async def _eng(tmp_path):
    d = await Database.connect(str(tmp_path / "db.sqlite"))
    await d.create_project("p1", "P")
    await d.create_session("s1", "p1", "T")
    e = Engine.__new__(Engine)
    e.db = d
    e._interject, e._plan_sessions, e._chat_sessions = {}, set(), set()
    e._stop_sessions, e._bg_tasks, e.enqueued = set(), set(), []

    async def fake_enqueue(session_id, project_id, text, **kw):
        e.enqueued.append((session_id, text, kw))
        return True
    e.enqueue = fake_enqueue
    return e, d


async def test_user_said_routes_to_a_running_ordinary_run(tmp_path):
    e, d = await _eng(tmp_path)
    box = e._open_inbox("s1")
    assert await e.user_said("s1", "p1", SAID) is True
    assert box.take() == [SAID] and not e.enqueued


async def test_a_message_with_files_is_still_queued(tmp_path):
    e, d = await _eng(tmp_path)
    e._open_inbox("s1")
    assert await e.user_said("s1", "p1", "Se billedet", attachments=["a1"]) is False
    assert e.enqueued and e.enqueued[0][2].get("attachments") == ["a1"]


async def test_what_the_run_never_took_is_queued_after_it(tmp_path):
    e, d = await _eng(tmp_path)
    e._open_inbox("s1")
    await e.user_said("s1", "p1", SAID)
    await e.settle_interjections("s1", stopped=False, failed=False)
    assert [t for _s, t, _kw in e.enqueued] == [SAID]
    assert "s1" not in e._chat_sessions


# ── what the final review found ────────────────────────────────────────────────────────────────

async def test_a_message_after_stop_is_queued_not_dropped(tmp_path):
    """C1: Stop takes a while to land; "Stop. Do Y instead." typed meanwhile must not vanish."""
    e, d = await _eng(tmp_path)
    e._open_inbox("s1")
    e._stop_sessions.add("s1")
    assert await e.user_said("s1", "p1", "Stop. Lav Y i stedet.") is False
    assert [t for _s, t, _kw in e.enqueued] == ["Stop. Lav Y i stedet."]
    assert await d.list_interjections() == []


async def test_new_work_after_an_approved_verdict_is_verified_again(tmp_path):
    """I1: the verifier approved, then the person spoke and the run changed more code: that change
    is verified too — a passed verdict covers only what it saw."""
    from glyph.builtin.tools import FilesTool
    box = Interjection()
    reg = ToolRegistry([ShellTool(), FilesTool()])
    write = lambda i: AssistantTurn(content="", tool_calls=[ToolCall(f"w{i}", "files", json.dumps(
        {"action": "write", "path": str(tmp_path / f"f{i}.py"), "content": f"x={i}\n"}))])
    llm = _Seeing([write(1), AssistantTurn(content="Rettet.", tool_calls=[]),
                   write(2), AssistantTurn(content="Også den.", tool_calls=[])])
    verdicts = []

    async def verifier(messages, **_):
        verdicts.append(1)
        if len(verdicts) == 1:
            box.put(SAID)                        # the person speaks as the first verdict lands
        return (True, "ok")
    await run_agent("Ret filteret.", llm, reg, lambda e: None, verifier=verifier, inbox=box)
    assert len(verdicts) == 2, "the change made after the person spoke was never verified"


async def test_an_answered_message_is_not_queued_again_when_the_run_fails_later(tmp_path):
    """I3: a message the loop took and the model answered steps ago is settled — a later error in
    the run does not send it round again."""
    box = Interjection(on_settled=lambda ids: None)
    box.put(SAID, id="i1")
    llm = _Seeing([_shell(1), _shell(2), AssistantTurn(content="Færdig.", tool_calls=[])])
    await run_agent("Ret filteret.", llm, ToolRegistry([ShellTool()]), lambda e: None,
                    verify_before_done=False, inbox=box)
    assert box.unsettled() == [], "a message the model was shown is still held as unanswered"


async def test_the_runs_work_so_far_is_written_before_the_persons_message(tmp_path):
    """I4: an ordinary run writes its events at its end; the person's message, written at once,
    landed ABOVE everything the run had done before it. The run's work so far is flushed first."""
    e, d = await _eng(tmp_path)
    e._open_inbox("s1")

    async def flush():
        await d.add_message("w1", "s1", "assistant", "Jeg har læst filteret.",
                            seq=await d.next_seq("s1"))
    e._flushers = {"s1": flush}
    await e.user_said("s1", "p1", SAID)
    rows = [(m["role"], m["content"]) for m in await d.get_messages("s1")]
    assert rows == [("assistant", "Jeg har læst filteret."), ("user", SAID)]
