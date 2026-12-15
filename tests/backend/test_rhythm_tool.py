"""`set_rhythm`: the person's own words set a schedule, parsed in code — never one a model made up."""
from __future__ import annotations

import pytest

from glyph.builtin.rhythm_tools import SetRhythmArgs, SetRhythmTool


async def _tool(db, said: list[str]) -> SetRhythmTool:
    await db.create_project("p1", "P")
    t = SetRhythmTool()
    t.db, t.session_id, t.project_id = db, "s1", "p1"

    async def messages():
        return said
    t.messages_provider = messages
    t.tz = lambda: "Europe/Copenhagen"
    return t


async def test_set_rhythm_refuses_words_the_person_did_not_say(db):
    t = await _tool(db, ["can you tidy the inbox now and then?"])
    out = await t.run(SetRhythmArgs(quote="every Monday morning", task_text="tidy the inbox"))
    assert out["ok"] is False and "quote the person's words" in out["error"]
    assert await db.list_crons("p1") == []


async def test_unparsed_words_return_what_is_missing(db):
    t = await _tool(db, ["tidy the inbox sometimes please"])
    out = await t.run(SetRhythmArgs(quote="tidy the inbox sometimes", task_text="tidy the inbox"))
    assert out == {"ok": False, "missing": "how often",
                   "note": "ask the person how often, in their words; never invent a schedule"}
    assert await db.list_crons("p1") == []


async def test_set_rhythm_echoes_the_assumed_time(db):
    t = await _tool(db, ["Please tidy the inbox every Monday, thanks"])
    out = await t.run(SetRhythmArgs(quote="every Monday", task_text="tidy the inbox"))
    assert out["ok"] is True
    assert out["assumed"] == ["time of day: 08:00"]
    assert "you did not say a time; 08:00 assumed" in out["describe"]
    assert len(out["next_runs"]) == 3 and all("Mon " in n and " 08:00 " in n for n in out["next_runs"])
    [row] = await db.list_crons("p1")
    assert row["words"] == "every Monday" and row["work"] == "task" and row["task_text"] == "tidy the inbox"
    assert row["source"].startswith("said in s1 on ")


async def test_a_task_rhythm_needs_its_task(db):
    t = await _tool(db, ["every Monday"])
    out = await t.run(SetRhythmArgs(quote="every Monday"))
    assert out["ok"] is False and "task" in out["error"]


async def test_unknown_work_refused(db):
    t = await _tool(db, ["every Monday"])
    out = await t.run(SetRhythmArgs(quote="every Monday", work="party", task_text="x"))
    assert out["ok"] is False


async def test_remove_takes_the_persons_words_and_an_id_of_this_project(db):
    t = await _tool(db, ["every Monday", "stop the Monday one"])
    made = await t.run(SetRhythmArgs(quote="every Monday", task_text="tidy"))
    bad = await t.run(SetRhythmArgs(quote="stop the Monday one", action="remove", id="nope"))
    assert bad["ok"] is False and bad["rhythms"][0]["id"] == made["id"]
    ok = await t.run(SetRhythmArgs(quote="stop the Monday one", action="remove", id=made["id"]))
    assert ok["ok"] is True and await db.list_crons("p1") == []


async def test_unwired_says_so():
    assert (await SetRhythmTool().run(SetRhythmArgs(quote="x")))["ok"] is False


def test_a_review_run_may_not_set_a_rhythm():
    from glyph.agent.engine import REVIEW_BLOCKED
    assert "set_rhythm" in REVIEW_BLOCKED
