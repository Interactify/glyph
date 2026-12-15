"""What the whole-branch review of the carried context found, each pinned by the case that broke it."""
import json

import pytest

from glyph.agent import carried
from glyph.agent import events as ev
from glyph.agent.carried import fold_oldest, folded_ids, history_from, trim_tool_bodies
from glyph.agent.engine import Engine
from glyph.agent.llm import AssistantTurn
from glyph.agent.loop import _compact_run_messages, run_agent
from glyph.builtin.tools import RecallTool
from glyph.knowledge.store import KnowledgeStore
from glyph.persistence.db import Database
from glyph.tools.base import ToolRegistry


@pytest.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "db.sqlite"))
    await d.create_project("p1", "Media", root_dir="")
    await d.create_session("s1", "p1", "Session")
    try:
        yield d
    finally:
        await d.close()


class _Says:
    def __init__(self, reply="S", fail=False):
        self.reply, self.fail, self.calls = reply, fail, 0

    async def complete(self, messages, tools, on_token=None, *a, **k):
        self.calls += 1
        if self.fail:
            raise RuntimeError("server busy")
        return AssistantTurn(content=self.reply, tool_calls=[], usage={})


def _prose(n):
    msgs, runs = [], []
    for i in range(n):
        runs.append(len(msgs))
        msgs += [{"role": "user", "content": f"task {i}"}, {"role": "assistant", "content": f"answer {i}"}]
    return {"messages": msgs, "runs": runs}


# C1 — Edit and Regenerate rewind the rows; the snapshot must not bring back what they removed.

async def test_truncating_the_session_drops_the_carried_snapshot(db):
    await db.add_message("u1", "s1", "user", "delete the staging database", seq=1)
    await db.set_session_context("s1", {"messages": [{"role": "user", "content": "delete the staging database"}],
                                        "runs": [0]}, answered_user_id="u1", covers_seq=1)
    await db.truncate_session_from("s1", "u1")
    assert await db.get_session_context("s1") is None


async def test_compressing_by_hand_drops_the_carried_snapshot(db):
    from glyph.agent.compaction import compress_session
    for i in range(6):
        await db.add_message(f"u{i}", "s1", "user", f"turn {i}", seq=2 * i)
        await db.add_message(f"a{i}", "s1", "assistant", f"reply {i}", seq=2 * i + 1)
    await db.set_session_context("s1", _prose(2), answered_user_id="u1", covers_seq=3)
    await compress_session(db, "s1", _Says("summary"))
    assert await db.get_session_context("s1") is None


# I1 — a second fold keeps the first fold's ledger.

async def test_a_second_fold_keeps_the_first_folds_ledger():
    first = await fold_oldest(_prose(5), _Says("one"), ['shell phpunit → exit 0  [recall("e1")]'])
    grown = {"messages": first["messages"] + _prose(4)["messages"],
             "runs": first["runs"] + [len(first["messages"]) + r for r in _prose(4)["runs"]]}
    second = await fold_oldest(grown, _Says("two"), ['shell ls → exit 0  [recall("e2")]'])
    head = second["messages"][0]["content"]
    assert 'recall("e1")' in head and 'recall("e2")' in head


# I2 — stage 1 keeps the text-paradigm handle, so stage 2 still finds the call.

def test_stage1_keeps_the_tool_response_handle():
    snap = _prose(4)
    snap["messages"][1] = {"role": "user", "content": '<tool_response id="t0">\n' + "y" * 8_000 + "\n</tool_response>"}
    assert folded_ids(snap) == ["t0"]
    trim_tool_bodies(snap, {"t0": "ran t0"}, target_tokens=1)
    assert folded_ids(snap) == ["t0"]
    assert 'recall("t0")' in snap["messages"][1]["content"]


# I3 — a failed fold changes nothing; and the whole fold has one bound.

async def test_a_failed_fold_leaves_the_runs_in_place():
    snap = _prose(5)
    out = await fold_oldest(snap, _Says(fail=True), ['shell ls → exit 0  [recall("e9")]'])
    assert out is snap and out["messages"][0] == {"role": "user", "content": "task 0"}


async def test_the_whole_fold_has_one_bound():
    import asyncio
    import time

    class _Slow:
        async def complete(self, *a, **k):
            await asyncio.sleep(0.2)
            return AssistantTurn(content="s", tool_calls=[], usage={})

    snap = _prose(12)
    for m in snap["messages"]:
        m["content"] += " " + "w" * 4_000
    t0 = time.monotonic()
    out = await fold_oldest(snap, _Slow(), [], chunk_tokens=1_100, timeout_s=0.5)
    assert time.monotonic() - t0 < 1.0, "a bound per chunk would have let ~9 chunks run 0.2 s each"
    assert out is snap


# I4 — a head folded alone is not folded again.

async def test_a_lone_head_is_not_folded_again():
    llm = _Says("v1")
    first = await fold_oldest(_prose(4), llm, [])          # head + 3 kept runs
    again = await fold_oldest(first, _Says("v2"), [])
    assert again is first


# I5 — a carried result cut inside a run keeps a pointer the recall tool can resolve.

def test_in_run_trim_points_carried_results_at_recall():
    msgs = [{"role": "system", "content": "sys"},
            {"role": "tool", "tool_call_id": "old1", "content": "R" * 40_000},
            {"role": "user", "content": "task"}] + [
        {"role": "tool", "tool_call_id": f"c{i}", "content": "x" * 300} for i in range(10)]
    _compact_run_messages(msgs, limit=5_000, keep_recent=2, recall_store={}, calib=1.0,
                          resolvable={"old1"})
    assert 'recall("old1")' in msgs[1]["content"]


# I6 — a correction replaces the fact it names, never a neighbour that looks like it.

def test_replace_memory_prefers_the_exact_fact(tmp_path):
    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))
    staging = "Staging deploy: ssh deploy@staging.example.com then run make deploy in /srv/app"
    prod = "Production deploy: ssh deploy@prod.example.com then run make deploy in /srv/app"
    path = tmp_path / "p" / "MEMORY.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"- {staging}\n- {prod}\n", encoding="utf-8")
    assert store.replace_memory(prod, "Production deploy goes through CI now", "project") is True
    facts = store.read_memory()["project"]
    assert staging in facts and prod not in facts and "Production deploy goes through CI now" in facts


def test_replace_memory_will_not_guess_between_two_lookalikes(tmp_path):
    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))
    path = tmp_path / "p" / "MEMORY.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("- the api runs on port 8080 in staging\n- the api runs on port 8080 in production\n",
                    encoding="utf-8")
    assert store.replace_memory("the api runs on port 8080", "x", "project") is False
    assert len(store.read_memory()["project"]) == 2


# I7 — no resting reading the next run will not start from.

async def test_no_resting_reading_when_this_run_saved_no_snapshot(db):
    await db.set_session_context("s1", {"messages": [{"role": "user", "content": "x" * 400_000}], "runs": [0]},
                                 answered_user_id=None, covers_seq=0)   # an older, larger snapshot
    eng = Engine.__new__(Engine)
    eng.db = db
    out = []
    await eng._emit_resting("s1", out.append, [ev.ContextUsage(used=30_000, limit=38_400, peak=30_000)],
                            budget=38_400, window=38_400, model="m", saved=False)
    assert out == []


# I8 — a task with an attachment is not repeated at the end of the history.

def test_a_task_with_an_attachment_is_held_once():
    snap = {"messages": [{"role": "user", "content": [{"type": "text", "text": "look at this mockup"},
                                                     {"type": "text", "text": carried.IMAGE_STAND_IN}]},
                         {"role": "assistant", "content": "seen"}], "runs": [0]}
    rows = [{"role": "user", "content": "look at this mockup", "seq": 1},
            {"role": "user", "content": "next", "seq": 9}]
    assert history_from(snap, rows, covers_seq=4) == snap["messages"]


def test_a_short_reply_is_not_taken_as_held_by_a_tool_result():
    snap = {"messages": [{"role": "user", "content": '<tool_response id="t1">\nyes, the file exists\n</tool_response>'}],
            "runs": [0]}
    rows = [{"role": "user", "content": "yes", "seq": 1}, {"role": "user", "content": "next", "seq": 9}]
    assert history_from(snap, rows, covers_seq=4)[-1] == {"role": "user", "content": "yes"}


# M1 (graded Important) — recall ids in a ledger line expose recall too.

class _Tools:
    def __init__(self):
        self.tools = None

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        self.tools = self.tools or [t["function"]["name"] for t in (tools or [])]
        return AssistantTurn(content="done", tool_calls=[], usage={})


async def test_a_ledger_line_exposes_recall():
    llm = _Tools()
    head = {"role": "user", "content": 'Summary…\n\nWhat was run (from the tool log, not from the summary):\n'
                                       'shell phpunit → exit 0  [recall("e1")]'}
    await run_agent("q", llm, ToolRegistry([RecallTool()], core=[]), lambda e: None, history=[head],
                    context_limit=300_000, model="m", max_steps=3)
    assert "recall" in llm.tools


# M8 — every run_agent caller (judge, coordinator, research) gates at the model's budget.

async def test_a_run_with_no_budget_passed_takes_its_models_budget(monkeypatch):
    from glyph.agent import context_budget as cb
    from tests.backend.test_context_budget import _Blob, _pointers, _Script
    monkeypatch.setattr(cb, "MEASURED_CEILINGS", {"glm-5.3-flash": 300_000})
    llm = _Script(chars=120_000, turns=12)
    await run_agent("t", llm, ToolRegistry([_Blob()]), lambda e: None, max_steps=20,
                    context_limit=1_048_576, model="GLM-5.3-Flash", large_model=True)
    assert _pointers(llm.seen[-1]) > 0, "a judge takes its model's budget like the main run"


# M5 — a history that did not start from the snapshot does not inherit its run indices.

def test_a_snapshot_over_a_fallback_history_starts_its_runs_afresh():
    prior = {"messages": [{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"},
                          {"role": "user", "content": "c"}, {"role": "assistant", "content": "d"}],
             "runs": [0, 1, 3]}
    prose = [{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}]   # the fallback
    transcript = [{"role": "system", "content": "s"}] + prose + [{"role": "user", "content": "e"}]
    snap = carried.snapshot_after_run(transcript, history_len=2, prior=prior, final_reply="f")
    assert snap["runs"] == [0, 2]


# M6 — a correction whose new fact names the project path is skipped, not turned into a deletion.

async def test_a_correction_naming_the_project_path_keeps_the_old_fact(tmp_path):
    from glyph.knowledge.curator import reflect_and_save
    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))
    store.append_memory("the build output goes to dist/", "project")
    reply = json.dumps({"skills": [], "memory": [], "replaces": [
        {"old": "the build output goes to dist/", "new": f"the build output goes to {tmp_path}/out"}]})

    class _One:
        async def complete(self, *a, **k):
            return AssistantTurn(content=reply, tool_calls=[])
    saved = await reflect_and_save([{"role": "user", "content": "x"}], _One(), store, work_dir=str(tmp_path))
    assert store.read_memory()["project"] == ["the build output goes to dist/"] and saved["replaced"] == []


# M2 — a small window's tool logs are bounded across the whole history, not per reply only.

def test_tool_logs_cover_only_the_latest_replies():
    convo, events = [], []
    for i in range(20):
        convo += [{"role": "user", "content": f"q{i}", "seq": 10 * i},
                  {"role": "assistant", "content": f"a{i}", "seq": 10 * i + 5}]
        events.append({"id": f"e{i}", "tool": "shell", "args_json": '{"command": "ls"}',
                       "result_json": '{"exit_code": 0}', "ok": 1, "seq": 10 * i + 2, "delegation_id": None})
    out = carried.with_tool_logs(convo, events)
    logs = [m for m in out if m["content"].startswith("[tool log")]
    assert len(logs) == carried.LOG_REPLIES and 'recall("e19")' in logs[-1]["content"]
