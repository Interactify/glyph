"""When pointers are not enough, the oldest runs are folded — beside a log the model did not write.

Stage 2 of compaction between runs. A summary written by a model is prose like any other, and prose
was what let "public_path() moves at L9" live for a week with nothing behind it. So the summary is
told to carry a claim only with the ledger line it rests on, and the ledger itself — what was run,
its exit code, the test totals it printed — comes from tool_events, never from the summary."""
import json

import pytest

from glyph.agent.carried import FOLD_PROMPT, fold_oldest, ledger_lines


def _ev(id, tool, args, result, ok=True):
    return {"id": id, "tool": tool, "args_json": json.dumps(args), "result_json": json.dumps(result),
            "ok": 1 if ok else 0}


def test_ledger_reads_exit_codes_and_test_totals_from_tool_events():
    lines = ledger_lines([
        _ev("e1", "shell", {"command": "vendor/bin/phpunit"},
            {"ok": True, "exit_code": 0, "stdout": "OK (98 tests, 312 assertions)"}),
        _ev("e2", "files", {"action": "read", "path": "a.php"}, {"ok": True, "content": "<?php"}),
        _ev("e3", "shell", {"command": "php artisan migrate"}, {"ok": False, "exit_code": 1, "stderr": "boom"},
            ok=False),
        _ev("e4", "shell", {"command": "pytest"}, {"ok": True, "exit_code": 1, "stdout": "3 failed, 40 passed"}),
    ])
    assert "vendor/bin/phpunit" in lines[0] and "exit 0 — OK (98 tests)" in lines[0]
    assert "read a.php" in lines[1] and "ok" in lines[1]
    assert "exit 1" in lines[2]
    assert "40 passed" in lines[3] and "3 failed" in lines[3]
    assert all(f'recall("e{i}")' in line for i, line in zip(range(1, 5), lines))


class _Recorder:
    def __init__(self, reply="S", fail=False):
        self.reply, self.fail, self.calls = reply, fail, []

    async def complete(self, messages, tools, on_token=None, *a, **k):
        from glyph.agent.llm import AssistantTurn
        self.calls.append(messages)
        if self.fail:
            raise RuntimeError("model down")
        return AssistantTurn(content=self.reply, tool_calls=[], usage={})


def _snapshot(n):
    msgs, runs = [], []
    for i in range(n):
        runs.append(len(msgs))
        msgs += [{"role": "user", "content": f"task {i}"}, {"role": "assistant", "content": f"answer {i}"}]
    return {"messages": msgs, "runs": runs}


async def test_fold_keeps_the_last_three_runs_verbatim_and_says_said_vs_checked():
    snap = _snapshot(6)
    kept = snap["messages"][snap["runs"][3]:]
    llm = _Recorder()
    out = await fold_oldest(snap, llm, ["shell phpunit → exit 0 — OK (98 tests)  [recall(\"e1\")]"])
    assert out["messages"][1:] == kept
    assert out["runs"] == [0, 1, 3, 5]
    head = out["messages"][0]["content"]
    assert "S" in head and 'recall("e1")' in head and "from the tool log" in head
    sent = json.dumps(llm.calls[0])
    assert "said, not checked" in sent and "task 0" in sent and "OK (98 tests)" in sent
    assert "said, not checked" in FOLD_PROMPT


async def test_a_fold_whose_model_fails_changes_nothing():
    """A busy server before a run start must not cost the session its oldest runs for good."""
    snap = _snapshot(5)
    out = await fold_oldest(snap, _Recorder(fail=True), ["shell ls → exit 0  [recall(\"e9\")]"])
    assert out is snap


async def test_fold_with_too_few_runs_changes_nothing():
    snap = _snapshot(3)
    out = await fold_oldest(snap, _Recorder(), [])
    assert out == snap


async def test_a_large_fold_is_summarised_in_chunks_oldest_first():
    snap = _snapshot(8)
    for m in snap["messages"][:10]:
        m["content"] += " " + "w" * 4_000
    llm = _Recorder()
    await fold_oldest(snap, llm, [], chunk_tokens=2_500)
    assert len(llm.calls) > 1
    assert "task 0" in json.dumps(llm.calls[0]) and "task 0" not in json.dumps(llm.calls[-1])
    assert "Summary so far" in json.dumps(llm.calls[1])


@pytest.fixture
async def db(tmp_path):
    from glyph.persistence.db import Database
    d = await Database.connect(str(tmp_path / "db.sqlite"))
    await d.create_project("p1", "Media", root_dir="")
    await d.create_session("s1", "p1", "Session")
    try:
        yield d
    finally:
        await d.close()


async def test_build_history_folds_when_pointers_are_not_enough(db):
    """Prose, not tool output, is what fills this one: stage 1 has nothing to cut."""
    from glyph.agent.engine import Engine
    snap = _snapshot(8)
    for m in snap["messages"]:
        m["content"] += " " + "p" * 40_000              # ≈ 10k tokens each, ≈ 160k in all
    await db.add_message("u1", "s1", "user", "task 7", seq=1)
    await db.set_session_context("s1", snap, answered_user_id="u1", covers_seq=1)
    eng = Engine.__new__(Engine)
    eng.db, eng._llm_settings = db, {}
    seen = []
    eng.broadcast = seen.append
    llm = _Recorder(reply="folded")
    history = await eng._build_history("s1", None, limit=1_048_576, model="m", large=True,
                                       budget=200_000, summary_llm=llm)
    assert history[0]["content"].startswith("Summary of earlier work") and "folded" in history[0]["content"]
    assert history[1]["content"].startswith("task 5"), "the last three runs are kept verbatim"
    assert (await db.get_session_context("s1"))["body"]["messages"] == history
    assert [b["type"] for b in seen] == ["context_compressed"]


async def test_a_fold_that_hangs_is_bounded_and_changes_nothing():
    """It runs outside the agent loop, where nothing else would ever end a stalled call."""
    import asyncio

    class _Hangs:
        async def complete(self, *a, **k):
            await asyncio.sleep(30)

    snap = _snapshot(5)
    out = await fold_oldest(snap, _Hangs(), ["shell ls → exit 0  [recall(\"e9\")]"], timeout_s=0.05)
    assert out is snap
