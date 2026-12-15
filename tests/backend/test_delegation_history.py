"""The isolation `delegate` builds during a run was undone the moment the run ended.

`sub_emit` forwards every sub-agent event to the parent's emit, which persists the sub-agent's final
message as a plain assistant row on the PARENT's session. On the session's next turn _build_history
rebuilt it into the orchestrator's prompt as if the orchestrator had written it — so the context
delegation exists to protect filled up with exactly what was kept out of it."""
import uuid

import pytest

from glyph.agent.engine import Engine
from glyph.persistence.db import Database


@pytest.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "db.sqlite"))
    await d.create_project("p1", "Media", root_dir="")
    await d.create_session("s1", "p1", "Session")
    try:
        yield d
    finally:
        await d.close()


async def test_a_sub_agents_message_is_stored_marked(db):
    await db.add_message(uuid.uuid4().hex, "s1", "assistant", "sub said this",
                         delegation_id="d1")
    rows = await db.get_messages("s1")
    assert rows[0]["delegation_id"] == "d1"
    await db.add_message(uuid.uuid4().hex, "s1", "assistant", "the orchestrator said this")
    assert (await db.get_messages("s1"))[1]["delegation_id"] is None


async def test_a_second_turns_history_contains_no_sub_agent_message(db):
    await db.add_message(uuid.uuid4().hex, "s1", "user", "work out the prefix", seq=1)
    await db.add_message(uuid.uuid4().hex, "s1", "assistant", "SUB-AGENT REPORT", seq=2,
                         delegation_id="d1")
    await db.add_message(uuid.uuid4().hex, "s1", "assistant", "the prefix is /api", seq=3)
    await db.add_message(uuid.uuid4().hex, "s1", "user", "and the build dir?", seq=4)

    eng = Engine.__new__(Engine)
    eng.db = db
    eng._llm_settings = {}
    history = await eng._build_history("s1", None, limit=100_000, large=True)   # no compaction

    contents = [m["content"] for m in history]
    assert "SUB-AGENT REPORT" not in contents
    assert "the prefix is /api" in contents
    assert "work out the prefix" in contents             # the last user turn is dropped, not this one


async def test_the_sub_agents_message_is_still_visible_to_the_user(db):
    """Excluded from the LLM's history, still visible to the user — the same split `thought`,
    `note` and `learned` rows already live under.

    Where it is visible moved. It used to sit in the main timeline, which rendered it as a plain
    assistant row: a sub-agent's words in the orchestrator's mouth, in a stream that held 7,004
    delegated tool events in one real session. It is now in the sub-agent's own thread, behind the
    single line the conversation shows for that sub-agent — attributed, and still complete.
    """
    await db.add_delegation("d1", "s1", None, "Opgave", seq=1)
    await db.add_message(uuid.uuid4().hex, "s1", "assistant", "SUB-AGENT REPORT", seq=2,
                         delegation_id="d1")

    assert not any(i.get("content") == "SUB-AGENT REPORT" for i in await db.get_timeline("s1")), \
        "not as something the orchestrator said"
    assert any(i["kind"] == "delegation" and i["id"] == "d1" for i in await db.get_timeline("s1")), \
        "the sub-agent itself is on the timeline, as one line"
    assert any(i.get("content") == "SUB-AGENT REPORT"
               for i in await db.get_delegation_thread("d1")), "and its report is one click away"


async def test_compaction_does_not_fold_a_sub_agents_message_into_the_summary(db):
    """Capping the returned value and filtering the rebuild both fail if the summariser puts it
    back — the leak would just take one more hop."""
    from glyph.agent.compaction import compress_session

    for i in range(8):
        await db.add_message(uuid.uuid4().hex, "s1", "user", f"turn {i}", seq=i * 2)
        await db.add_message(uuid.uuid4().hex, "s1", "assistant", f"reply {i}", seq=i * 2 + 1)
    await db.add_message(uuid.uuid4().hex, "s1", "assistant", "SUB-AGENT REPORT", seq=99,
                         delegation_id="d1")

    seen: list = []

    class _Llm:
        # The real signature is positional: compaction.py:39 calls complete(convo, [], None) and
        # llm.py:458 is complete(self, messages, tools, on_token=None, on_reasoning=None,
        # should_stop=None). A narrower stub raises TypeError before the body runs, and the test can
        # never go green.
        async def complete(self, messages, tools=None, on_token=None, on_reasoning=None,
                           should_stop=None, **kw):
            seen.extend(m.get("content", "") for m in messages)
            raise RuntimeError("stop here — the input is what this test is about")

    with pytest.raises(RuntimeError):
        await compress_session(db, "s1", _Llm())
    assert not any("SUB-AGENT REPORT" in str(c) for c in seen)


async def test_a_verifiers_message_is_marked_so_a_second_turns_history_excludes_it(db, monkeypatch):
    """`_make_verifier`'s `sub_emit` is structurally identical to `delegate`'s and forwards to the
    SAME `emit` closure — but nothing ever set `current_delegation["id"]` around the verifier's
    `run_agent` call, so `emit`'s stamping check (`if current_delegation["id"] and ...`) never
    fired and the verifier's verdict landed unmarked. The filters this file already proved correct
    do nothing for a row that was never marked in the first place."""
    from glyph.agent import events as ev
    from glyph.agent.engine import Engine
    from glyph.tools.base import ToolRegistry

    eng = Engine.__new__(Engine)
    eng.db = db
    eng._llm_settings = {}
    eng._stop_sessions = set()
    eng.registry_factory = lambda store, disabled: ToolRegistry([])
    eng.llm_factory = lambda model: object()
    eng.embedder = None

    # Stands in for _run's own current_delegation dict and its emit closure (engine.py ~908-935):
    # the ONLY thing that stamps delegation_id onto a forwarded event is
    # `if current_delegation["id"] and ... event.delegation_id is None: object.__setattr__(...)`.
    # Reproduced verbatim here because that logic lives inline in _run and isn't otherwise
    # reachable without driving the whole run pipeline.
    current_delegation = {"id": None, "actor": None}
    collected: list = []

    def emit(event):
        if current_delegation["id"] and hasattr(event, "delegation_id") and \
                getattr(event, "delegation_id", "skip") is None:
            object.__setattr__(event, "delegation_id", current_delegation["id"])
        collected.append(event)

    async def fake_run_agent(task, llm, registry, emit_fn, **kwargs):
        emit_fn(ev.AssistantMessageComplete(content="VERIFIER SAID THIS"))

    monkeypatch.setattr("glyph.agent.loop.run_agent", fake_run_agent)

    verifier = eng._make_verifier(
        "p1", "s1", None, "", set(), 100_000, 5, emit, work_dir="",
        current_delegation=current_delegation,
    )
    await verifier([{"role": "user", "content": "work out the prefix"}])

    msg_events = [e for e in collected if getattr(e, "type", None) == "assistant_message_complete"]
    assert msg_events, "fake_run_agent's event never reached emit"
    assert msg_events[0].delegation_id, \
        "the verifier's message must be stamped, or the (already-correct) filters downstream " \
        "have nothing to exclude"
    # current_delegation must be restored — a verifier run must not leak its mark onto whatever
    # the orchestrator does next.
    assert current_delegation["id"] is None

    # Now the same second-turn proof used for `delegate` above: persist as _persist would, and
    # confirm a second turn's rebuilt history excludes it.
    await db.add_message(uuid.uuid4().hex, "s1", "user", "work out the prefix", seq=1)
    await db.add_message(uuid.uuid4().hex, "s1", "assistant", msg_events[0].content, seq=2,
                         delegation_id=msg_events[0].delegation_id)
    await db.add_message(uuid.uuid4().hex, "s1", "assistant", "the verified answer", seq=3)
    await db.add_message(uuid.uuid4().hex, "s1", "user", "and next?", seq=4)

    eng2 = Engine.__new__(Engine)
    eng2.db = db
    eng2._llm_settings = {}
    history = await eng2._build_history("s1", None, limit=100_000, large=True)
    contents = [m["content"] for m in history]
    assert "VERIFIER SAID THIS" not in contents
    assert "the verified answer" in contents


async def test_branching_a_session_carries_the_delegation_mark_through_the_copy(db):
    """`branch_session` (backs POST /api/sessions/{id}/branch, a real wired feature) copies
    messages up to a point into a new session. Its SELECT didn't include delegation_id and its
    add_message call didn't pass it, so a branch taken at or after a sub-agent's message silently
    stripped the mark — reopening the leak one hop removed from the branched session's very first
    rebuild."""
    from glyph.agent.engine import Engine

    await db.add_message(uuid.uuid4().hex, "s1", "user", "work out the prefix", seq=1)
    mid = uuid.uuid4().hex
    await db.add_message(mid, "s1", "assistant", "SUB-AGENT REPORT", seq=2, delegation_id="d1")

    await db.branch_session("s1", mid, "s2", "Branch")

    rows = await db.get_messages("s2")
    assert any(r["delegation_id"] == "d1" for r in rows), \
        "branch_session dropped delegation_id on copy"

    await db.add_message(uuid.uuid4().hex, "s2", "user", "continue", seq=3)
    eng = Engine.__new__(Engine)
    eng.db = db
    eng._llm_settings = {}
    history = await eng._build_history("s2", None, limit=100_000, large=True)
    contents = [m["content"] for m in history]
    assert "SUB-AGENT REPORT" not in contents
