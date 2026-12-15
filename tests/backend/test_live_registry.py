"""What a running session has said that is not yet written down (glyph/live.py).

A screen that opens a session mid-run used to see the database alone. A run's steps are written at
task boundaries and its answer only when it completes, so a session reopened on the phone mid-answer
showed "running" and nothing moving until the next message landed. The tail is what was missing."""
import json

from glyph import live as live_mod
from glyph.live import LiveRegistry, EPOCH, PROGRESS_CAP, RESULT_CAP


def _ev(t, **kw):
    return {"type": t, "session_id": "s1", **kw}


def test_every_session_event_is_stamped_in_order():
    r = LiveRegistry()
    a, b = _ev("notice", message="a"), _ev("notice", message="b")
    r.stamp(a); r.stamp(b)
    assert (a["seq"], b["seq"]) == (1, 2)
    assert a["epoch"] == b["epoch"] == EPOCH


def test_a_project_event_is_left_alone():
    r = LiveRegistry()
    d = {"type": "picture", "project_id": "p1"}
    r.stamp(d)
    assert "seq" not in d and "epoch" not in d


def test_sessions_count_separately():
    r = LiveRegistry()
    a, b = _ev("notice", message="a"), {"type": "notice", "session_id": "s2", "message": "b"}
    r.stamp(a); r.stamp(b)
    assert a["seq"] == b["seq"] == 1


def test_no_tail_outside_a_run():
    r = LiveRegistry()
    r.stamp(_ev("notice", message="a"))
    snap = r.snapshot("s1")
    assert snap["running"] is False and snap["tail"] == [] and snap["seq"] == 1


def test_tokens_of_one_voice_are_folded_into_one_entry():
    r = LiveRegistry(); r.begin("s1")
    for d in ("Hel", "lo", " world"):
        r.stamp(_ev("assistant_token", delta=d, delegation_id=None))
    tail = r.snapshot("s1")["tail"]
    assert len(tail) == 1
    assert tail[0]["delta"] == "Hello world"
    assert (tail[0]["seq_first"], tail[0]["seq"]) == (1, 3)


def test_two_voices_are_never_folded_together():
    r = LiveRegistry(); r.begin("s1")
    r.stamp(_ev("assistant_token", delta="a", delegation_id=None))
    r.stamp(_ev("assistant_token", delta="b", delegation_id="d1"))
    r.stamp(_ev("reasoning_token", delta="c", delegation_id="d1"))
    assert [e["delta"] for e in r.snapshot("s1")["tail"]] == ["a", "b", "c"]


def test_the_broadcast_dict_is_not_the_tail_entry():
    """The hub hands the same dict to every socket. Folding into it would change what was sent."""
    r = LiveRegistry(); r.begin("s1")
    first = _ev("assistant_token", delta="a", delegation_id=None)
    r.stamp(first)
    r.stamp(_ev("assistant_token", delta="b", delegation_id=None))
    assert first["delta"] == "a"


def test_tool_progress_keeps_only_its_latest_text():
    """Each progress text is the whole state ("step 12/40"), and every screen replaces the shown one
    (sessionState 'tool_call_progress', cli render). Joined, the tail read "step 1/40step 2/40"."""
    r = LiveRegistry(); r.begin("s1")
    r.stamp(_ev("tool_call_progress", id="t1", tool="shell", text="step 1/40"))
    r.stamp(_ev("tool_call_progress", id="t1", tool="shell", text="step 2/40"))
    tail = r.snapshot("s1")["tail"]
    assert len(tail) == 1 and tail[0]["text"] == "step 2/40"
    assert (tail[0]["seq_first"], tail[0]["seq"]) == (1, 2)


def test_a_long_progress_text_keeps_its_last_part():
    r = LiveRegistry(); r.begin("s1")
    r.stamp(_ev("tool_call_progress", id="t1", tool="shell", text="old"))
    r.stamp(_ev("tool_call_progress", id="t1", tool="shell", text="x" * PROGRESS_CAP + "END"))
    tail = r.snapshot("s1")["tail"]
    assert len(tail) == 1
    assert len(tail[0]["text"]) == PROGRESS_CAP and tail[0]["text"].endswith("END")
    assert "old" not in tail[0]["text"]


def test_a_large_tool_result_is_cut_and_says_so():
    r = LiveRegistry(); r.begin("s1")
    r.stamp(_ev("tool_call_result", id="t1", tool="read", ok=True, summary="",
                result={"text": "y" * (RESULT_CAP * 2)}))
    res = r.snapshot("s1")["tail"][0]["result"]
    assert res["truncated"] is True and len(res["preview"]) == RESULT_CAP


def test_a_screenshot_never_enters_the_tail_but_is_still_stamped():
    r = LiveRegistry(); r.begin("s1")
    d = _ev("screenshot", b64="aGk=" * 100000, caption="")
    r.stamp(d)
    assert d["seq"] == 1 and r.snapshot("s1")["tail"] == []


def test_a_written_step_leaves_the_tail():
    r = LiveRegistry(); r.begin("s1")
    for d in (_ev("tool_call_start", id="t1", tool="shell", args_raw="{}"),
              _ev("tool_call_result", id="t1", tool="shell", ok=True, summary="", result={}),
              _ev("notice", message="later")):
        r.stamp(d)
    r.persisted("s1", 2)
    snap = r.snapshot("s1")
    assert [e["type"] for e in snap["tail"]] == ["notice"]
    assert snap["persisted_upto"] == 2


def test_unwritten_tokens_survive_a_flush():
    """A sub-agent's thinking is carried across flushes (`_persist(streams=…)`) until its step
    starts or its message completes. Dropping its tokens at the flush would hand a joiner the
    second half of a thought."""
    r = LiveRegistry(); r.begin("s1")
    r.stamp(_ev("assistant_token", delta="thinking about ", delegation_id="d1"))   # 1
    r.stamp(_ev("delegation_complete", id="d0"))                                   # 2
    r.persisted("s1", 2)
    assert [e["type"] for e in r.snapshot("s1")["tail"]] == ["assistant_token"]
    r.stamp(_ev("tool_call_start", id="t9", tool="shell", args_raw="{}", delegation_id="d1"))  # 3
    r.persisted("s1", 3)
    assert [e["type"] for e in r.snapshot("s1")["tail"]] == ["tool_call_start"], \
        "the thought is written by its tool_call_start; the step itself only at its result"


def test_reasoning_is_written_only_with_the_message():
    r = LiveRegistry(); r.begin("s1")
    r.stamp(_ev("reasoning_token", delta="hmm", delegation_id=None))               # 1
    r.stamp(_ev("tool_call_start", id="t1", tool="x", args_raw="{}", delegation_id=None))  # 2
    r.persisted("s1", 2)
    assert [e["type"] for e in r.snapshot("s1")["tail"]] == ["reasoning_token", "tool_call_start"]
    r.stamp(_ev("tool_call_result", id="t1", tool="x", ok=True, summary="", result={},
                delegation_id=None))                                               # 3
    r.stamp(_ev("assistant_message_complete", content="ok", delegation_id=None))   # 4
    r.persisted("s1", 4)
    assert r.snapshot("s1")["tail"] == []


def test_end_closes_the_tail_and_marks_everything_written():
    r = LiveRegistry(); r.begin("s1")
    r.stamp(_ev("notice", message="a")); r.stamp(_ev("notice", message="b"))
    r.end("s1")
    snap = r.snapshot("s1")
    assert snap["running"] is False and snap["tail"] == [] and snap["persisted_upto"] == 2


def test_begin_starts_a_fresh_tail_and_seq_keeps_rising():
    r = LiveRegistry(); r.begin("s1")
    r.stamp(_ev("notice", message="a")); r.end("s1")
    r.begin("s1"); d = _ev("notice", message="b"); r.stamp(d)
    assert d["seq"] == 2 and [e["message"] for e in r.snapshot("s1")["tail"]] == ["b"]


def test_an_oversized_tail_drops_its_oldest_and_says_so(monkeypatch):
    monkeypatch.setattr(live_mod, "TAIL_CAP_BYTES", 2000)
    r = LiveRegistry(); r.begin("s1")
    for i in range(50):
        r.stamp(_ev("notice", message=f"step {i} " + "z" * 50))
    snap = r.snapshot("s1")
    assert snap["truncated"] is True
    assert snap["tail"][-1]["message"].startswith("step 49")
    assert sum(len(json.dumps(e)) for e in snap["tail"]) <= 2000


def test_snapshot_is_a_copy():
    r = LiveRegistry(); r.begin("s1")
    r.stamp(_ev("notice", message="a"))
    r.snapshot("s1")["tail"][0]["message"] = "changed"
    assert r.snapshot("s1")["tail"][0]["message"] == "a"


async def test_one_lock_per_session():
    r = LiveRegistry()
    assert r.lock("s1") is r.lock("s1") and r.lock("s1") is not r.lock("s2")


# -- final review: what a flush may trim is only what `_persist` wrote --------------------------

def test_a_step_still_running_at_a_flush_stays_in_the_tail():
    """Parallel calls: the loop emits every start, then runs them. One branch's screenshot result
    schedules a flush while its sibling is still running. `_persist` writes a step only at its
    result, so the sibling's start (and its progress) is nowhere else: dropped, a joiner had no
    running row, and the result found nothing to land on."""
    r = LiveRegistry(); r.begin("s1")
    r.stamp(_ev("tool_call_start", id="a", tool="browser", args_raw="{}"))           # 1
    r.stamp(_ev("tool_call_start", id="b", tool="shell", args_raw="{}"))             # 2
    r.stamp(_ev("tool_call_progress", id="b", tool="shell", text="building"))        # 3
    r.stamp(_ev("screenshot", b64="aGk=", caption=""))                               # 4
    r.stamp(_ev("tool_call_result", id="a", tool="browser", ok=True, summary="", result={}))  # 5
    r.persisted("s1", 5)
    tail = r.snapshot("s1")["tail"]
    assert [(e["type"], e["id"]) for e in tail] == [("tool_call_start", "b"), ("tool_call_progress", "b")]
    r.stamp(_ev("tool_call_result", id="b", tool="shell", ok=True, summary="", result={}))    # 6
    r.persisted("s1", 6)
    assert r.snapshot("s1")["tail"] == [], "its result written: the step is in the database now"


def test_a_result_for_another_voice_does_not_release_a_start():
    """Local models reuse ids like `call_0` across sub-agents."""
    r = LiveRegistry(); r.begin("s1")
    r.stamp(_ev("tool_call_start", id="call_0", tool="shell", args_raw="{}", delegation_id="d1"))
    r.stamp(_ev("tool_call_result", id="call_0", tool="shell", ok=True, summary="", result={},
                delegation_id="d2"))
    r.persisted("s1", 2)
    assert [e["delegation_id"] for e in r.snapshot("s1")["tail"]] == ["d1"]


def test_run_state_survives_a_flush_as_its_latest_word():
    """`_persist` never writes a phase, a run start, a loop meter, the operated app or the context
    reading. Every plan leaf ends in a delegation_complete flush, so after the first one a joiner
    had no cockpit header, no current task and no meter. The latest of each is kept; an older one
    of the same kind and voice says nothing the latest does not."""
    r = LiveRegistry(); r.begin("s1")
    r.stamp(_ev("run_started", task="build it"))                                     # 1
    r.stamp(_ev("activity_phase", phase="work", title="T1", model="m", node_id="n1"))  # 2
    r.stamp(_ev("context_usage", used=10, limit=100))                                # 3
    r.stamp(_ev("loop_progress", count=1, limit=5))                                  # 4
    r.stamp(_ev("computer_status", app="Safari"))                                    # 5
    r.stamp(_ev("session_status", status="running"))                                 # 6
    r.stamp(_ev("activity_phase", phase="work", title="T2", model="m", node_id="n2"))  # 7
    r.stamp(_ev("context_usage", used=20, limit=100))                                # 8
    r.stamp(_ev("notice", message="written"))                                        # 9
    r.stamp(_ev("token_usage", prompt=5, completion=1))                              # 10
    r.persisted("s1", 10)
    tail = r.snapshot("s1")["tail"]
    assert [e["type"] for e in tail] == ["run_started", "loop_progress", "computer_status",
                                         "session_status", "activity_phase", "context_usage"]
    assert tail[4]["title"] == "T2" and tail[5]["used"] == 20


def test_a_finished_sub_agents_state_leaves_with_it():
    r = LiveRegistry(); r.begin("s1")
    r.stamp(_ev("run_started", task="leaf", delegation_id="d1"))                     # 1
    r.stamp(_ev("run_started", task="leaf 2", delegation_id="d2"))                   # 2
    r.stamp(_ev("delegation_complete", id="d1", ok=True, result=""))                 # 3
    r.persisted("s1", 3)
    assert [e.get("delegation_id") for e in r.snapshot("s1")["tail"]] == ["d2"]


def test_a_sub_agents_stream_that_ended_in_no_message_is_released_at_its_end():
    """A researcher's last stream is its finding, not a message: `_persist` drops it at its
    delegation_complete. With no writer, its tokens sat in the tail until the run ended."""
    r = LiveRegistry(); r.begin("s1")
    r.stamp(_ev("assistant_token", delta="the finding", delegation_id="d1"))         # 1
    r.stamp(_ev("reasoning_token", delta="hmm", delegation_id="d1"))                 # 2
    r.stamp(_ev("assistant_token", delta="still going", delegation_id="d2"))         # 3
    r.stamp(_ev("delegation_complete", id="d1", ok=True, result=""))                 # 4
    r.persisted("s1", 4)
    assert [(e["type"], e["delegation_id"]) for e in r.snapshot("s1")["tail"]] == [("assistant_token", "d2")]


def test_truncated_clears_once_everything_evicted_is_written(monkeypatch):
    monkeypatch.setattr(live_mod, "TAIL_CAP_BYTES", 2000)
    r = LiveRegistry(); r.begin("s1")
    for i in range(50):
        r.stamp(_ev("notice", message=f"step {i} " + "z" * 50))
    assert r.snapshot("s1")["truncated"] is True
    r.persisted("s1", 10)
    assert r.snapshot("s1")["truncated"] is True, "evicted steps past 10 are not written yet"
    r.persisted("s1", 50)
    assert r.snapshot("s1")["truncated"] is False


def test_tokens_fold_only_across_consecutive_seqs():
    """A screen that saw part of a folded entry carries on by cutting off the part it saw, which it
    counts the same way: one entry per unbroken run of seqs. A screenshot (stamped, never kept) or
    an entry a flush trimmed in between made the server fold where the screen had started anew."""
    r = LiveRegistry(); r.begin("s1")
    r.stamp(_ev("assistant_token", delta="a", delegation_id="d1"))                   # 1
    r.stamp(_ev("screenshot", b64="aGk=", caption=""))                               # 2
    r.stamp(_ev("assistant_token", delta="b", delegation_id="d1"))                   # 3
    r.stamp(_ev("notice", message="written"))                                        # 4
    r.persisted("s1", 4)
    r.stamp(_ev("assistant_token", delta="c", delegation_id="d1"))                   # 5
    r.stamp(_ev("assistant_token", delta="d", delegation_id="d1"))                   # 6
    assert [(e["seq_first"], e["seq"], e["delta"]) for e in r.snapshot("s1")["tail"]] == \
        [(1, 1, "a"), (3, 3, "b"), (5, 6, "cd")]


# -- residual R2: an evicted entry no row holds keeps `truncated` up ---------------------------

def test_evicting_what_no_row_will_hold_keeps_truncated(monkeypatch):
    """The front of the tail is exactly what lives longest unwritten: the run's start, a step with
    no result yet. Clearing `truncated` once the evicted seqs were behind the line read their loss
    as written: tail empty, no note, the run start and the running step nowhere."""
    monkeypatch.setattr(live_mod, "TAIL_CAP_BYTES", 2000)
    r = LiveRegistry(); r.begin("s1")
    r.stamp(_ev("run_started", task="build it"))                                         # 1
    r.stamp(_ev("tool_call_start", id="t1", tool="shell", args_raw="long " * 20))         # 2
    for i in range(30):
        r.stamp(_ev("notice", message=f"step {i} " + "z" * 50))                          # 3..32
    assert r.snapshot("s1")["truncated"] is True
    r.persisted("s1", 32)
    assert r.snapshot("s1")["truncated"] is True
    r.begin("s1")
    assert r.snapshot("s1")["truncated"] is False


def test_evicting_a_step_whose_result_is_already_in_the_tail_clears_once_written(monkeypatch):
    monkeypatch.setattr(live_mod, "TAIL_CAP_BYTES", 2000)
    r = LiveRegistry(); r.begin("s1")
    r.stamp(_ev("tool_call_start", id="t1", tool="shell", args_raw="{}"))                # 1
    r.stamp(_ev("tool_call_result", id="t1", tool="shell", ok=True, summary="", result={}))  # 2
    for i in range(30):
        r.stamp(_ev("notice", message=f"step {i} " + "z" * 50))                          # 3..32
    assert r.snapshot("s1")["truncated"] is True
    r.persisted("s1", 32)
    assert r.snapshot("s1")["truncated"] is False
