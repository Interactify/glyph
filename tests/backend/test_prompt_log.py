"""The record of what Glyph asked a person, and what came of it.

On 2026-09-20 a run asked for a password three times while the user was away. The question "why
three?" could only be answered because the run was still blocked and the live server could be
asked: password prompts were persisted NOWHERE — not in `messages`, not in `tool_events`. Once a
run ends, an incident like that is unreconstructable.

What is recorded is the QUESTION and its outcome. Never the answer.
"""
import asyncio
import time

import pytest

from glyph.agent.approval import ApprovalManager
from glyph.agent.engine import Engine
from glyph.knowledge.store import KnowledgeStore
from glyph.tools.base import ToolRegistry

from tests.backend.test_engine import ScriptedLLM


def _engine(db, tmp_path, approvals):
    return Engine(db=db, llm_factory=lambda model=None: ScriptedLLM([]),
                  registry_factory=lambda store=None, disabled=None: ToolRegistry([]),
                  store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
                  broadcast=lambda d: None, reflect_enabled=lambda: False,
                  verify_enabled=lambda: False, approvals=approvals)


async def test_a_prompt_is_recorded_when_it_is_asked_and_when_it_is_settled(db):
    await db.log_prompt("p1", "s1", "password", "sudo password for alice@host")
    rows = await db.prompts_for("s1")
    assert len(rows) == 1
    assert rows[0]["label"] == "sudo password for alice@host"
    assert rows[0]["outcome"] is None, "not settled yet"
    assert rows[0]["asked_at"]

    await db.settle_prompt("p1", "answered")
    rows = await db.prompts_for("s1")
    assert rows[0]["outcome"] == "answered"
    assert rows[0]["settled_at"]


async def test_the_answer_is_never_written_down(db):
    """The whole point of the prompt is that the secret goes to a socket, not to disk. This test
    exists so that a later hand adding "and the value, for debugging" fails here."""
    secret = "hunter2-do-not-store"
    await db.log_prompt("p1", "s1", "password", "sudo password for alice@host")
    await db.settle_prompt("p1", "answered")

    cur = await db.conn.execute("SELECT * FROM prompt_log")
    dumped = " ".join(str(v) for row in await cur.fetchall() for v in dict(row).values())
    assert secret not in dumped
    assert "password" in dumped, "the row must still say what was asked for"


async def test_settling_a_prompt_that_was_never_logged_is_harmless(db):
    await db.settle_prompt("nope", "answered")      # must not raise
    assert await db.prompts_for("s1") == []


async def test_prompts_come_back_in_the_order_they_were_asked(db):
    for i in range(3):
        await db.log_prompt(f"p{i}", "s1", "password", f"ssh password for host-{i}")
    assert [r["id"] for r in await db.prompts_for("s1")] == ["p0", "p1", "p2"]


async def test_one_session_does_not_see_another_session_s_prompts(db):
    await db.log_prompt("p1", "s1", "password", "sudo password for a")
    await db.log_prompt("p2", "s2", "password", "sudo password for b")
    assert [r["id"] for r in await db.prompts_for("s1")] == ["p1"]


# ── what the engine records as it asks ────────────────────────────────────────

async def _ask(engine, seen):
    return asyncio.ensure_future(
        engine._password_for("s1", seen.append, False, "ssh:h", "ssh password for h"))


async def _wait_for_the_question(seen, timeout: float = 5.0):
    """Wait for the prompt to be emitted — on the clock, not on event-loop turns.

    `for _ in range(50): await asyncio.sleep(0)` yields fifty times and advances time by none of
    it, so it only worked while nothing before the emit suspended. Journalling the prompt first
    put a database write there, and under `-n auto` the fifty yields ran out before it landed."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if seen:
            return seen[0].id
        await asyncio.sleep(0.005)
    raise AssertionError("no prompt was emitted")


async def test_an_answered_prompt_is_recorded_as_answered(db, tmp_path):
    approvals = ApprovalManager()
    engine = _engine(db, tmp_path, approvals)
    seen: list = []
    asking = await _ask(engine, seen)
    pid = await _wait_for_the_question(seen)

    approvals.resolve(pid, "hunter2-do-not-store")
    assert await asking == "hunter2-do-not-store"

    row = (await db.prompts_for("s1"))[0]
    assert row["id"] == pid
    assert row["label"] == "ssh password for h"
    assert row["outcome"] == "answered"


async def test_a_withdrawn_prompt_is_recorded_as_withdrawn(db, tmp_path):
    approvals = ApprovalManager()
    engine = _engine(db, tmp_path, approvals)
    seen: list = []
    asking = await _ask(engine, seen)
    await _wait_for_the_question(seen)

    asking.cancel()                      # the command that asked has died
    with pytest.raises(asyncio.CancelledError):
        await asking

    assert (await db.prompts_for("s1"))[0]["outcome"] == "withdrawn"


async def test_a_denied_prompt_is_recorded_as_denied(db, tmp_path):
    approvals = ApprovalManager()
    engine = _engine(db, tmp_path, approvals)
    seen: list = []
    asking = await _ask(engine, seen)
    pid = await _wait_for_the_question(seen)

    approvals.resolve(pid, False)        # what Stop does
    assert await asking is None

    assert (await db.prompts_for("s1"))[0]["outcome"] == "denied"


async def test_asking_for_a_password_counts_as_waiting_for_a_person(db, tmp_path):
    """The exemption only reaches real prompts if the place that asks says so. `_password_for` is
    that place — for the sudo password and the ssh one alike, which is what makes both safe."""
    from glyph.agent import humanwait

    approvals = ApprovalManager()
    engine = _engine(db, tmp_path, approvals)
    wait = humanwait.HumanWait()
    token = humanwait.current.set(wait)
    try:
        seen: list = []
        asking = await _ask(engine, seen)
        pid = await _wait_for_the_question(seen)
        await asyncio.sleep(0.05)                  # they are reading the prompt
        assert wait.elapsed() > 0, "the time at the prompt is not being counted as theirs"
        approvals.resolve(pid, "hunter2-do-not-store")
        await asking
    finally:
        humanwait.current.reset(token)

    assert wait.since is None, "the wait must end when the answer arrives"
    assert wait.elapsed() >= 0.05
