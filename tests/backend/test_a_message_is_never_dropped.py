"""A message typed into a running session is answered or queued — never silently kept.

`user_said` diverts on status == "running" alone, but the ONLY reader of the interjection box is
the boundary hook inside the execute_plan branch. Status is "running" for every queue item, so a
message typed during an ordinary task, a deep-research run or an autopilot shift was stored in
memory and read by nothing — where it used to be enqueued and executed. Worse, it stays in memory:
the next plan that session runs answers a question from days earlier as if it had just been asked.
"""
import uuid

from glyph.agent.engine import Engine
from glyph.agent.interject import Interjection, pending_question
from glyph.persistence.db import Database


async def _eng(tmp_path):
    d = await Database.connect(str(tmp_path / "db.sqlite"))
    await d.create_project("p1", "P")
    await d.create_session("s1", "p1", "T")
    e = Engine.__new__(Engine)
    e.db = d
    e._interject = {}
    e._plan_sessions = set()
    e.enqueued = []

    async def fake_enqueue(session_id, project_id, text, **kw):
        e.enqueued.append((session_id, text, kw))
    e.enqueue = fake_enqueue
    return e, d


async def test_a_message_during_an_ordinary_run_is_queued_not_pocketed(tmp_path):
    e, d = await _eng(tmp_path)
    await d.set_session_status("s1", "running")          # running, but NOT a plan

    handled = await e.user_said("s1", "p1", "Tilføj også dark mode, tak.")

    assert handled is False, "nothing would ever read it, so it must go to the queue"
    assert e.enqueued and e.enqueued[0][1] == "Tilføj også dark mode, tak."
    assert not pending_question(e._interject.get("s1"))


async def test_the_message_keeps_everything_attached_to_it(tmp_path):
    e, d = await _eng(tmp_path)
    await d.set_session_status("s1", "running")

    await e.user_said("s1", "p1", "Kør den med det her billede", attachments=["a1"],
                      deep_research=True, force_skill="godot-game")

    kw = e.enqueued[0][2]
    assert kw.get("attachments") == ["a1"]
    assert kw.get("deep_research") is True
    assert kw.get("force_skill") == "godot-game"


async def test_a_message_during_a_plan_is_answered_at_the_next_boundary(tmp_path):
    e, d = await _eng(tmp_path)
    await d.set_session_status("s1", "running")
    e._plan_sessions.add("s1")

    handled = await e.user_said("s1", "p1", "Er kameraet færdigt?")

    assert handled is True
    assert not e.enqueued
    assert pending_question(e._interject.get("s1")) == "Er kameraet færdigt?"


async def test_a_question_nobody_answered_does_not_haunt_the_next_plan(tmp_path):
    e, d = await _eng(tmp_path)
    await d.set_session_status("s1", "running")
    e._plan_sessions.add("s1")
    await e.user_said("s1", "p1", "Er kameraet færdigt?")

    # What the end of a plan run does: the unanswered question becomes a request of its own now,
    # instead of staying in a mailbox the NEXT plan would answer days later.
    await e.settle_interjections("s1", stopped=False, failed=False)

    assert not pending_question(e._interject.get("s1"))
    assert [t for _s, t, _kw in e.enqueued] == ["Er kameraet færdigt?"]


async def test_a_question_survives_an_answer_that_failed():
    # pending_question empties the mailbox, then the model call happens. If that call falls over,
    # the question is simply gone — never retried at any later boundary.
    box = Interjection()
    box.put("Er kameraet færdigt?")
    q = pending_question(box)
    assert q == "Er kameraet færdigt?" and not box

    box.put_back(q)

    assert pending_question(box) == "Er kameraet færdigt?"


async def test_a_question_put_back_is_asked_before_anything_said_since():
    box = Interjection()
    box.put("Først")
    q = pending_question(box)
    box.put("Imens")
    box.put_back(q)
    assert pending_question(box) == "Først\nImens"


async def test_the_run_tail_every_path_shares_forgets_what_was_never_answered(tmp_path):
    """_finish_run is the tail EVERY path goes through, plan or not. Asserted by RUNNING it: the
    source-string version of this test was green while the call sat in a branch that a raise
    skipped, which is the exact failure it was supposed to catch."""
    from glyph.agent.interject import Interjection

    e, d = await _eng(tmp_path)
    e._interject["s1"] = Interjection()
    e._interject["s1"].put("Er kameraet færdigt?")
    e._plan_sessions.add("s1")
    e.broadcast = lambda ev: None
    e._emit_change_summary = None

    called = {"settled": False}

    async def _settle(sid):
        called["settled"] = True
        return 0
    d.settle_running_delegations = _settle

    item = type("I", (), {"session_id": "s1", "project_id": "p1", "text": "t"})()
    try:
        await Engine._finish_run(e, item, final_status="done", work_dir="", emit=lambda ev: None,
                                 collected=[], transcript="", store=None, utility_llm=None,
                                 llm=None, base_role="", reflect=False)
    except Exception:
        pass          # the tail does much more than this; what matters is what it did FIRST

    assert not pending_question(e._interject.get("s1")), "the unanswered question must be dropped"
    assert "s1" not in e._plan_sessions, "and the session is no longer a plan session"
    assert called["settled"], "and no sub-agent is left claiming to run"


async def test_a_plan_that_raises_does_not_leave_the_session_marked_as_a_plan(tmp_path):
    """The mark is added just before execute_plan and taken away in the run tail — and the tail is
    an ordinary statement, not a finally. The queue worker catches the exception, sets the session
    to "error" and moves on, so the mark survives for the life of the process. Every LATER,
    ordinary run on that session then pockets what the user types, which is the whole defect this
    was written to remove."""
    e, d = await _eng(tmp_path)

    async def a_plan_that_dies():
        e._plan_sessions.add("s1")
        try:
            raise RuntimeError("db is locked")
        finally:
            e._plan_sessions.discard("s1")      # what the engine must do around execute_plan

    try:
        await a_plan_that_dies()
    except RuntimeError:
        pass

    await d.set_session_status("s1", "running")          # a later, ordinary run
    handled = await e.user_said("s1", "p1", "Kør også testene", attachments=["a1"])

    assert handled is False
    assert e.enqueued and e.enqueued[0][2].get("attachments") == ["a1"]


async def test_the_engine_really_wraps_the_plan_in_that_finally():
    import inspect
    import re
    from glyph.agent.engine import Engine
    src = re.sub(r"\s+", " ", inspect.getsource(Engine._run))
    assert re.search(r"_plan_sessions\.add\([^)]*\) try:", src), \
        "the mark must be added immediately before a try that owns it"
    assert re.search(r"finally: self\._plan_sessions\.discard", src), \
        "and taken away in a finally, or a raise strands it for the life of the process"


async def test_a_message_during_the_plan_tail_is_queued_not_pocketed(tmp_path):
    """After the last boundary there is no reader left, and the tail runs for a while: the census,
    two notification round trips, a disk walk. A message accepted there is written into the
    conversation and then dropped when the tail clears the box."""
    e, d = await _eng(tmp_path)
    await d.set_session_status("s1", "running")
    e._plan_sessions.add("s1")
    e._plan_sessions.discard("s1")      # execute_plan has returned; the tail is running

    handled = await e.user_said("s1", "p1", "Kan du også lave en README?")

    assert handled is False, "nothing would read it now, so it becomes the next task"
    assert e.enqueued


async def test_a_message_with_files_is_work_not_a_question(tmp_path):
    """A question gets answered between tasks; files are not a question. Diverting a message that
    carries attachments would drop them on the way — the composer is open mid-run now, so the clip
    beside it has to be able to send, and what it sends has to survive."""
    e, d = await _eng(tmp_path)
    await d.set_session_status("s1", "running")
    e._plan_sessions.add("s1")               # a plan IS running: a plain message would divert

    handled = await e.user_said("s1", "p1", "Se det her billede", attachments=["a1"])

    assert handled is False, "it goes to the queue, where its files survive"
    assert e.enqueued[0][2].get("attachments") == ["a1"]


async def test_a_plain_message_during_a_plan_still_gets_answered(tmp_path):
    e, d = await _eng(tmp_path)
    await d.set_session_status("s1", "running")
    e._plan_sessions.add("s1")

    assert await e.user_said("s1", "p1", "Er kameraet færdigt?") is True
