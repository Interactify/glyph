"""You could not speak to Glyph while it worked.

A message sent during a plan run went to the back of the queue — and the queue is the plan, so the
answer arrived after the whole thing finished. On a six-day run that is not a delay, it is a
different product: the user's whole complaint was that Glyph does not feel like talking to someone,
and being unable to say anything for three days is the sharpest form of it.

True concurrency is out and was never the ask: the queue has one worker, and a local model server
takes one call at a time by default, so the model could not answer while it worked in any case.
What it CAN do is answer at the next task boundary — the same seam `should_pause` already uses — so
the wait becomes "until this task finishes" rather than "until the plan finishes". Measured on the
real run, a task was typically a couple of minutes.

Who answers is the coordinator, which may also act (tests/backend/test_the_coordinator_in_a_run.py);
these tests are the mailbox and the walk's seam."""
import pytest

from glyph.agent.interject import Interjection, pending_question


def test_a_message_during_a_run_is_picked_up_at_the_next_boundary():
    box = Interjection()
    assert pending_question(box) is None

    box.put("How is it going?")
    assert pending_question(box) == "How is it going?"


def test_it_is_taken_only_once():
    """Answered at one boundary, not re-answered at every boundary after it."""
    box = Interjection()
    box.put("How is it going?")
    assert pending_question(box) == "How is it going?"
    assert pending_question(box) is None


def test_the_newest_message_wins_and_nothing_is_lost_silently():
    """If two arrive before a boundary, both are carried — a question you asked and never got an
    answer to is the failure this exists to remove."""
    box = Interjection()
    box.put("How is it going?")
    box.put("And is the camera done?")
    q = pending_question(box)
    assert "How is it going?" in q and "camera" in q


# ── the seam: the walk asks, the engine answers ─────────────────────────────────────────────────

from glyph import config
from glyph.agent.plan_executor import execute_plan
from glyph.knowledge.blueprint import BlueprintStore, TaskNode


def _tree(tmp_path, ids=("a", "b", "c")):
    s = BlueprintStore(str(tmp_path / "p"))
    s.write_node("s1", TaskNode(id="root", title="root", children=list(ids)))
    for i in ids:
        s.write_node("s1", TaskNode(id=i, title=f"Task {i}", parent="root"))
    return s


async def _walk(store, on_message):
    async def run_leaf(node, feedback="", escalate=False):
        return (f"d-{node.id}", "built")

    async def verify_leaf(node, result):
        return (True, "")

    async def on_blocked(node, fb):
        return "skip"

    return await execute_plan(store, "s1", run_leaf, verify_leaf, on_blocked, lambda *a: None,
                              on_message=on_message)


async def test_the_walk_checks_for_a_message_between_tasks(tmp_path):
    asked = []

    async def on_message():
        asked.append(1)

    await _walk(_tree(tmp_path), on_message)
    assert len(asked) >= 3, "once per task boundary, so an answer is never more than a task away"


async def test_the_plan_carries_on_after_answering(tmp_path):
    """Answering is not stopping. The pause already exists for stopping, and conflating the two
    would make asking a question cost you the run."""
    async def on_message():
        return None

    s = _tree(tmp_path)
    res = await _walk(s, on_message)
    assert res["complete"] is True


async def test_an_answer_that_breaks_does_not_break_the_plan(tmp_path):
    async def on_message():
        raise RuntimeError("the model fell over")

    res = await _walk(_tree(tmp_path), on_message)
    assert res["complete"] is True


async def test_no_handler_behaves_exactly_as_before(tmp_path):
    res = await _walk(_tree(tmp_path), None)
    assert res["complete"] is True


async def test_typing_to_a_running_session_reaches_the_mailbox_not_the_queue(db, tmp_path):
    """The last link, and the one a user actually touches. Typing into a session whose plan is
    running used to append a queue item — behind the plan. It has to reach the boundary instead."""
    from glyph.agent.engine import Engine
    from glyph.agent.interject import pending_question
    from glyph.knowledge.store import KnowledgeStore
    from glyph.tools.base import ToolRegistry
    from glyph.agent.llm import AssistantTurn
    from glyph.server import LLM_SETTINGS

    class _Quiet:
        model = "m"
        async def complete(self, *a, **kw):
            return AssistantTurn(content="ok", tool_calls=[], usage={})
        def use_profile(self, name): pass

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    eng = Engine(db=db, llm_factory=lambda model=None: _Quiet(),
                 registry_factory=lambda store=None, disabled=None: ToolRegistry([]),
                 store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
                 broadcast=lambda e: None, llm_settings=LLM_SETTINGS)

    await db.set_session_status("s1", "running")
    # A PLAN is running — the only run with a boundary that reads the mailbox. Status alone is not
    # enough: it reads "running" for an ordinary task, a deep-research run and an autopilot shift
    # too, and diverting those put the message somewhere nothing would ever read it.
    eng._plan_sessions.add("s1")
    before = len(await db.list_queue_items())
    handled = await eng.user_said("s1", "p1", "Hvordan går det?")

    assert handled is True, "it was taken as something to answer, not something to queue"
    assert len(await db.list_queue_items()) == before, "and nothing was appended behind the plan"
    assert pending_question(eng._interject.get("s1")) == "Hvordan går det?"

    rows = await db.get_messages("s1")
    assert any(r["role"] == "user" and "Hvordan går det?" in (r["content"] or "") for r in rows), \
        "what you typed still has to appear in the conversation"


async def test_typing_to_an_idle_session_still_queues_a_task(db, tmp_path):
    """Nothing changes when no plan is running — this must not turn ordinary requests into chatter."""
    from glyph.agent.engine import Engine
    from glyph.knowledge.store import KnowledgeStore
    from glyph.tools.base import ToolRegistry
    from glyph.agent.llm import AssistantTurn
    from glyph.server import LLM_SETTINGS

    class _Quiet:
        model = "m"
        async def complete(self, *a, **kw):
            return AssistantTurn(content="ok", tool_calls=[], usage={})
        def use_profile(self, name): pass

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    eng = Engine(db=db, llm_factory=lambda model=None: _Quiet(),
                 registry_factory=lambda store=None, disabled=None: ToolRegistry([]),
                 store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
                 broadcast=lambda e: None, llm_settings=LLM_SETTINGS)

    before = len(await db.list_queue_items())
    handled = await eng.user_said("s1", "p1", "Build me a thing.")

    assert handled is False and len(await db.list_queue_items()) == before + 1


async def test_the_chat_route_uses_it(monkeypatch, tmp_path):
    """The route a person's typing actually goes through. Without this the whole path is a module
    with tests and no caller — the shape three features nearly shipped in this week."""
    from fastapi.testclient import TestClient
    from glyph import config, server

    monkeypatch.setattr(config, "GLYPH_HOME", str(tmp_path))
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "s.db"))
    with TestClient(server.app) as client:
        pid = client.post("/api/projects", json={"name": "P"}).json()["id"]
        sid = client.post(f"/api/projects/{pid}/sessions", json={"title": "S"}).json()["id"]
        seen = {}

        async def fake(session_id, project_id, text, **kw):
            seen["text"] = text
            return True

        monkeypatch.setattr(server.engine, "user_said", fake)
        r = client.post(f"/api/sessions/{sid}/tasks", json={"text": "Hvordan går det?"})

        assert r.json()["ok"] is True
        assert seen.get("text") == "Hvordan går det?", "the route must go through user_said"


async def test_a_message_typed_during_the_last_task_is_still_answered(tmp_path):
    """The walk reads the mailbox BEFORE each task, so a message typed during the final one hit no
    boundary at all: the plan finished and the question was never seen. The answer is worth as much
    after the last task as before it."""
    from glyph.agent.interject import Interjection, pending_question

    box = Interjection()
    answered: list = []

    async def run_leaf(node, feedback="", escalate=False):
        box.put(f"typed while {node.id} was running")
        return (f"d-{node.id}", "built")

    async def verify_leaf(node, result):
        return (True, "")

    async def on_message():
        q = pending_question(box)
        if q:
            answered.append(q)

    res = await execute_plan(_tree(tmp_path, ("a",)), "s1", run_leaf, verify_leaf,
                             lambda n, f: "skip", lambda *a: None, on_message=on_message)

    assert res["complete"] is True
    assert answered == ["typed while a was running"], "the only task IS the last task"
    assert not box


