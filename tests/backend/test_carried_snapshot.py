"""What the model saw is kept after the run.

Between runs Glyph rebuilt the prompt from user and assistant rows only, so run N+1 saw what run N
SAID and not what it SAW: a claim with no tool call behind it read exactly like a checked one (the
public_path warning lived from 16/10 to 22/10 that way). The snapshot keeps the run's own messages —
calls and results included — as the model last held them."""
import json
import uuid

import pytest

from glyph.agent import events as ev
from glyph.agent.carried import snapshot_after_run
from glyph.agent.engine import Engine
from glyph.persistence.db import Database

SYSTEM = {"role": "system", "content": "persona + memory + tools"}
CALL = {"role": "assistant", "content": "", "tool_calls": [
    {"id": "c1", "type": "function", "function": {"name": "shell", "arguments": '{"command": "phpunit"}'}}]}
RESULT = {"role": "tool", "tool_call_id": "c1", "content": '{"ok": true, "exit_code": 0, "stdout": "98 passed"}'}


def test_snapshot_holds_the_runs_tool_call_and_result():
    snap = snapshot_after_run([SYSTEM, {"role": "user", "content": "fix it"}, CALL, RESULT],
                              history_len=0, prior=None, final_reply="done")
    msgs = snap["messages"]
    assert msgs[0] == {"role": "user", "content": "fix it"}
    assert CALL in msgs and RESULT in msgs
    assert msgs[-1] == {"role": "assistant", "content": "done"}
    assert snap["runs"] == [0]


def test_snapshot_drops_the_system_prompt():
    snap = snapshot_after_run([SYSTEM, {"role": "user", "content": "q"}], 0, None, "a")
    assert all(m.get("content") != SYSTEM["content"] for m in snap["messages"])


def test_the_final_reply_is_not_added_twice():
    snap = snapshot_after_run([SYSTEM, {"role": "user", "content": "q"},
                               {"role": "assistant", "content": "a"}], 0, None, "a")
    assert [m["content"] for m in snap["messages"]] == ["q", "a"]


def test_snapshot_strips_images():
    shot = {"role": "user", "content": [
        {"type": "text", "text": "screenshot"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,iVBORw0KGgo"}}]}
    snap = snapshot_after_run([SYSTEM, {"role": "user", "content": "look"}, shot], 0, None, "seen")
    dumped = json.dumps(snap)
    assert "base64" not in dumped and "[image omitted]" in dumped


def test_second_run_appends_its_start():
    prior = snapshot_after_run([SYSTEM, {"role": "user", "content": "fix it"}, CALL, RESULT], 0, None, "done")
    assert len(prior["messages"]) == 4
    transcript = [SYSTEM] + prior["messages"] + [{"role": "user", "content": "next"},
                                                 {"role": "assistant", "content": "ok"}]
    snap = snapshot_after_run(transcript, history_len=4, prior=prior, final_reply="ok")
    assert snap["runs"] == [0, 4]
    assert snap["messages"][:4] == prior["messages"]


def test_a_first_snapshot_over_prose_history_counts_the_prose_as_one_block():
    transcript = [SYSTEM, {"role": "user", "content": "old"}, {"role": "assistant", "content": "old a"},
                  {"role": "user", "content": "new"}]
    assert snapshot_after_run(transcript, 2, None, "new a")["runs"] == [0, 2]


@pytest.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "db.sqlite"))
    await d.create_project("p1", "Media", root_dir="")
    await d.create_session("s1", "p1", "Session")
    try:
        yield d
    finally:
        await d.close()


async def test_db_round_trip(db):
    assert await db.get_session_context("s1") is None
    await db.set_session_context("s1", {"messages": [{"role": "user", "content": "a"}], "runs": [0]},
                                 answered_user_id="u1", covers_seq=7)
    got = await db.get_session_context("s1")
    assert got["body"]["messages"][0]["content"] == "a"
    assert got["answered_user_id"] == "u1" and got["covers_seq"] == 7
    await db.set_session_context("s1", {"messages": [], "runs": []}, answered_user_id="u2", covers_seq=9)
    assert (await db.get_session_context("s1"))["answered_user_id"] == "u2"


async def test_deleting_the_session_deletes_its_snapshot(db):
    await db.set_session_context("s1", {"messages": [], "runs": []}, answered_user_id=None, covers_seq=0)
    await db.delete_session("s1")
    assert await db.get_session_context("s1") is None


def _engine(db):
    eng = Engine.__new__(Engine)
    eng.db = db
    return eng


async def test_engine_saves_the_run_with_its_reply(db):
    await db.add_message("u1", "s1", "user", "fix it", seq=1)
    events = [ev.AssistantMessageComplete(content="sub said", delegation_id="d1"),
              ev.AssistantMessageComplete(content="done")]
    await _engine(db)._save_carried("s1", [SYSTEM, {"role": "user", "content": "fix it"}, CALL, RESULT],
                                    history_len=0, events=events, budget=300_000, answered_user_id="u1")
    got = await db.get_session_context("s1")
    assert got["body"]["messages"][-1] == {"role": "assistant", "content": "done"}
    assert got["answered_user_id"] == "u1" and got["covers_seq"] >= 1


async def test_engine_saves_nothing_for_a_small_budget(db):
    await _engine(db)._save_carried("s1", [SYSTEM, {"role": "user", "content": "q"}], 0, [], 38_400, None)
    assert await db.get_session_context("s1") is None


async def test_a_failed_save_never_raises(db):
    await _engine(db)._save_carried("s1", None, 0, [], 300_000, None)          # no transcript
    eng = _engine(None)
    await eng._save_carried("s1", [SYSTEM], 0, [], 300_000, None)             # no database
