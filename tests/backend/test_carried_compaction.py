"""Over the budget, old tool results become pointers to themselves — once.

Stage 1 of compaction between runs. It is cheap and loses nothing: a result's body goes, its
headline and a `recall("id")` pointer stay, and the id is the tool_events row the cross-run recall
already reads. It is written back into the snapshot, so it does not re-fire on the next run: a prompt
that changes at every run start is a cold read at every run start."""
import json

import pytest

from glyph.agent.carried import trim_tool_bodies
from glyph.agent.engine import Engine
from glyph.agent.loop import _estimate_tokens
from glyph.builtin.tools import RecallArgs, RecallTool
from glyph.persistence.db import Database


def _run(i: int, chars: int) -> list[dict]:
    cid = f"r{i}"
    return [{"role": "user", "content": f"task {i}"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": cid, "type": "function", "function": {"name": "shell", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": cid, "content": f"BODY{i} " + "x" * chars},
            {"role": "assistant", "content": f"answer {i}"}]


def _snapshot(n_runs: int, chars: int) -> dict:
    msgs, runs = [], []
    for i in range(n_runs):
        runs.append(len(msgs))
        msgs += _run(i, chars)
    return {"messages": msgs, "runs": runs}


@pytest.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "db.sqlite"))
    await d.create_project("p1", "Media", root_dir="")
    await d.create_session("s1", "p1", "Session")
    await d.create_session("s2", "p1", "Other")
    try:
        yield d
    finally:
        await d.close()


async def _events(db, snap, session="s1"):
    for m in snap["messages"]:
        if m.get("role") == "tool":
            await db.add_tool_event(m["tool_call_id"], session, "shell", "{}",
                                    json.dumps({"ok": True, "stdout": m["content"]}), True,
                                    summary=f"ran {m['tool_call_id']}")


def _bodies(snap) -> list[str]:
    return [m["content"] for m in snap["messages"] if m.get("role") == "tool"]


async def test_stage1_replaces_old_bodies_with_a_resolvable_pointer(db):
    snap = _snapshot(5, 50_000)
    await _events(db, snap)
    summaries = {f"r{i}": f"ran r{i}" for i in range(5)}
    assert trim_tool_bodies(snap, summaries, target_tokens=40_000) is True
    bodies = _bodies(snap)
    assert 'recall("r0")' in bodies[0] and 'recall("r1")' in bodies[1]
    assert all(b.startswith(f"BODY{i} ") for i, b in zip(range(2, 5), bodies[2:])), "the last 3 runs are kept"

    tool = RecallTool()
    tool.db, tool.session_id = db, "s1"
    out = await tool.run(RecallArgs(id="r0"))
    assert out["ok"] and "BODY0" in out["content"]


async def test_recall_from_another_session_does_not_resolve(db):
    snap = _snapshot(1, 1_000)
    await _events(db, snap, session="s2")
    tool = RecallTool()
    tool.db, tool.session_id = db, "s1"
    assert (await tool.run(RecallArgs(id="r0")))["ok"] is False


def test_a_result_with_no_stored_event_keeps_no_pointer():
    snap = _snapshot(4, 5_000)
    trim_tool_bodies(snap, {}, target_tokens=1)
    first = _bodies(snap)[0]
    assert "recall(" not in first and "older result trimmed" in first


def test_text_paradigm_results_are_trimmed_by_their_handle():
    snap = _snapshot(4, 2_000)
    snap["messages"][2] = {"role": "user", "content": '<tool_response id="r0">\n' + "y" * 8_000 + "\n</tool_response>"}
    trim_tool_bodies(snap, {"r0": "ran r0"}, target_tokens=1)
    c = snap["messages"][2]["content"]
    assert c.startswith('<tool_response id="r0">\nran r0') and 'recall("r0")' in c, "the handle is kept"


def _engine(db, broadcasts):
    eng = Engine.__new__(Engine)
    eng.db = db
    eng._llm_settings = {}
    eng.broadcast = broadcasts.append
    return eng


async def test_build_history_compacts_once_and_is_sticky(db):
    snap = _snapshot(6, 55_000)                     # ≈ 82k tokens by the estimate
    assert _estimate_tokens(snap["messages"]) > 75_000
    await _events(db, snap)
    await db.add_message("u1", "s1", "user", "task 5", seq=1)
    await db.set_session_context("s1", snap, answered_user_id="u1", covers_seq=1)
    await db.add_message("u2", "s1", "user", "now", seq=2)
    seen = []
    eng = _engine(db, seen)

    history = await eng._build_history("s1", None, limit=1_048_576, model="m", large=True, budget=100_000)
    assert any('recall("r0")' in (m.get("content") or "") for m in history)
    assert _estimate_tokens(history) < 50_000 + 5_000
    stored = (await db.get_session_context("s1"))["body"]
    assert stored["messages"] == history, "written back: the next run starts from the trimmed list"
    assert [b["type"] for b in seen] == ["context_compressed"]

    seen.clear()
    again = await eng._build_history("s1", None, limit=1_048_576, model="m", large=True, budget=100_000)
    assert again == history and seen == [], "nothing re-fires under the trigger"


async def test_nothing_is_compacted_before_it_has_to_be(db):
    """Not at 60%, not at 70%: between runs Glyph compacts no earlier than a run itself would trim."""
    from glyph.agent import carried as _c
    assert (_c.TRIGGER, _c.TARGET) == (0.75, 0.5)
    snap = _snapshot(5, 55_000)                     # ≈ 69k tokens, under 0.75 x 100k
    await db.add_message("u1", "s1", "user", "task 3", seq=1)
    await db.set_session_context("s1", snap, answered_user_id="u1", covers_seq=1)
    seen = []
    history = await _engine(db, seen)._build_history("s1", None, limit=1_048_576, model="m", large=True,
                                                     budget=100_000)
    assert history == snap["messages"] and seen == []
