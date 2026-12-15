"""Ideas on the person's rhythm: an `ideas` cron makes an unattended `ideas` session with a task
built in code, the run cannot write or run anything, and what it filed is told once, in the morning
digest (phase 6) — counted from the proposal ledger, never model prose, never a notification
per run.
"""
from __future__ import annotations

import pytest
import pytest_asyncio

from glyph.agent.engine import IDEAS_BLOCKED, REVIEW_BLOCKED, _run_kind_blocked_tools
from glyph.agent.scheduler import WORK_RUNS, Scheduler
from glyph.business.ideas import IDEAS_INSTRUCTION, ideas_task, rhythm_of
from glyph.knowledge.improve import Proposal, ProposalStore
from glyph.knowledge.rhythm import parse_rhythm
from glyph.persistence.db import Database


@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    await d.create_project("p1", "P")
    try:
        yield d
    finally:
        await d.close()


class FakeEngine:
    def __init__(self):
        self.enqueued = []
        self.unattended = []
        self.order = []

    async def enqueue(self, session_id, project_id, text, **kw):
        self.order.append("enqueue")
        self.enqueued.append((session_id, project_id, text))

    async def set_unattended(self, session_id, enabled):
        self.order.append("unattended")
        self.unattended.append((session_id, enabled))


def test_the_ideas_task_is_code_built_and_carries_the_content_rule():
    task = ideas_task("every Monday morning", "")
    assert IDEAS_INSTRUCTION in task
    for step in ("business_picture", "search", "file_ideas", "action=ask"):
        assert step in task
    s = IDEAS_INSTRUCTION.lower()
    assert "testimonial" in s and "archetype" in s
    assert "customers, competitors, prices or results" in s


def test_ideas_runs_block_writers():
    # (phase 6: `product_check` runs scans and audits and writes findings — not an ideas run's job)
    assert IDEAS_BLOCKED == (REVIEW_BLOCKED - {"file_ideas"}) | {"preview", "product_check"}
    blocked = _run_kind_blocked_tools({"kind": "ideas"})
    # computer use: an ideas run is unattended, and only a normal conversation may operate an app
    assert blocked == frozenset(IDEAS_BLOCKED) | {"computer"}
    # I1: no browser (click/type/sign_in on pages an unattended run found) and no dev servers.
    for writer in ("shell", "python", "delegate", "github", "propose_improvements", "set_rhythm",
                   "task_write", "remember", "browser", "preview"):
        assert writer in blocked, writer
    for reader in ("search", "business_picture", "file_ideas"):
        assert reader not in blocked, reader
    # A review run judges finished work: it may not file ideas.
    assert "file_ideas" in _run_kind_blocked_tools({"kind": "review"})


def test_nobody_reads_an_ideas_run_so_no_second_opinion():
    from glyph.agent.second_opinion import NEVER_KINDS
    assert "ideas" in NEVER_KINDS


def _idea(pid, title, session_id, rhythm="every Monday morning"):
    return Proposal(id=pid, category="initiative", area="", title=title, rationale="",
                    planned_change="", tier="subjective", est_risk="med", status="proposed",
                    found_by="model", source={"kind": "idea", "session_id": session_id,
                                              "rhythm": rhythm, "sources": []})


async def test_ideas_fold_into_the_daily_digest_instead_of_notifying_per_run(db, tmp_path):
    """Phase 6: a digest of the night, not a stream. An ideas run posts no notification of its own;
    the ideas it filed are counted in the next morning digest, from the ledger, with the rhythm they
    came from — and a run that filed nothing adds nothing."""
    from datetime import datetime, timezone
    from glyph.agent.scheduler import Scheduler
    pdir = tmp_path / "proj"
    night = "2026-09-28T01:00:00+00:00"                # stamped explicitly: never the real clock
    ideas = [_idea("a", "Resumable uploads", "s1"), _idea("b", "Team folders", "s1")]
    for p in ideas:
        p.created_at = p.status_at = night
    ProposalStore(str(pdir)).save(ideas)

    sched = Scheduler(db, object(), project_dir=lambda pid: str(pdir), tz=timezone.utc)
    morning = datetime(2026, 9, 28, 6, 30, tzinfo=timezone.utc).timestamp()
    assert await sched.maybe_digest(morning) == ["p1"]
    rows = await db.list_notifications()
    assert len(rows) == 1 and rows[0]["kind"] == "digest"
    assert "2 ideas" in rows[0]["title"]
    assert "idea: Resumable uploads (from 'every Monday morning')" in rows[0]["body"]
    assert "idea: Team folders (from 'every Monday morning')" in rows[0]["body"]
    # No ideas-kind notification exists any more.
    assert not any(r["kind"] == "ideas" for r in rows)


class _Approvals:
    """Enough of an approval channel for the engine to wire its clarify asker."""
    def pending(self, session_id):
        return []

    async def request(self, cid):
        raise AssertionError("a person was asked in a run nobody watches")


async def _engine_run(tmp_path, monkeypatch, *, kind: str, text: str, reply: str = "done",
                      unattended: bool = False, approvals=None, setup=None):
    """One real run of a session of `kind` over the real build_registry. Returns (registries built,
    engine, db, store)."""
    from glyph import server
    from glyph.agent.engine import Engine
    from glyph.agent.llm import AssistantTurn
    from glyph.knowledge.store import KnowledgeStore
    monkeypatch.setattr(server, "mcp_manager", None)
    d = await Database.connect(str(tmp_path / "e.db"))
    await d.create_project("p1", "P")
    (tmp_path / "repo").mkdir(exist_ok=True)
    await d.create_part("p1", "repo", str(tmp_path / "repo"))
    await d.create_session("s1", "p1", "S", kind=kind)
    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))
    built = []

    def factory(store=None, disabled=None, *, project_id=None):
        reg = server.build_registry(None, disabled)
        built.append(reg)
        return reg

    class _LLM:
        async def complete(self, messages, tools, **_kw):
            return AssistantTurn(content=reply, tool_calls=[])

    eng = Engine(db=d, llm_factory=lambda model=None: _LLM(), registry_factory=factory,
                 store_factory=lambda pid: store, broadcast=lambda _e: None,
                 reflect_enabled=lambda: False, verify_enabled=lambda: False, llm_settings={},
                 approvals=approvals)
    if setup is not None:
        setup(eng)                         # e.g. the host's product-check runner (phase 6 I6)
    if unattended:
        await eng.set_unattended("s1", True)
    eng.start()
    await eng.enqueue("s1", "p1", text)
    await eng.resume()
    await eng.queue_idle()
    return built, eng, d, store


async def test_an_ideas_run_cannot_write_files_browse_or_start_servers(tmp_path, monkeypatch):
    """I2 (files read-only was untested) and I1 (no browser, no preview) — on the real engine."""
    built, _eng, d, _store = await _engine_run(tmp_path, monkeypatch, kind="ideas",
                                               text=ideas_task("every Monday morning", ""))
    try:
        reg = built[0]
        assert reg.get("files") is not None and reg.get("files").read_only is True
        assert reg.get("browser") is None and reg.get("preview") is None
        assert reg.get("shell") is None and reg.get("python") is None
    finally:
        await d.close()


async def test_an_unattended_run_records_the_question_and_stores_no_answer(tmp_path, monkeypatch):
    """I3: the engine's wiring is what keeps a run nobody watches from answering for the person."""
    from glyph.knowledge.project_facts import ProjectFacts
    from glyph.tools.business_picture import BusinessPictureArgs
    built, eng, d, store = await _engine_run(tmp_path, monkeypatch, kind="ideas", unattended=True,
                                             text=ideas_task("every Monday morning", ""),
                                             approvals=_Approvals())
    try:
        tool = built[0].get("business_picture")
        assert tool.unattended() is True
        out = await tool.run(BusinessPictureArgs(action="ask", key="audience",
                                                 decides="which idea to file first"))
        assert out["pending"] is True
        facts = ProjectFacts(str(store.project_dir))
        assert facts.get("audience") is None
        assert [q["key"] for q in facts.open_questions()] == ["audience"]
        # Even the asker the tool holds answers nothing while nobody watches.
        assert await tool.asker("Who?", ["a"]) == ""
    finally:
        await d.close()


async def test_an_ideas_run_posts_no_notification_of_its_own(tmp_path, monkeypatch):
    """Phase 6 replaced phase 5's per-run notification (M12) with the morning digest."""
    from glyph.agent.engine import Engine
    assert not hasattr(Engine, "_notify_ideas")
    _built, _eng, d, _store = await _engine_run(tmp_path, monkeypatch, kind="ideas",
                                                text=ideas_task("every Monday morning", ""))
    try:
        assert await d.list_notifications() == []
    finally:
        await d.close()


async def test_a_plain_run_has_no_file_ideas(tmp_path, monkeypatch):
    built, _eng, d, _store = await _engine_run(tmp_path, monkeypatch, kind="normal", text="hello")
    try:
        # file_ideas can verify nothing outside an ideas run: absent, not one more listed name (M8).
        assert built[0].get("file_ideas") is None
    finally:
        await d.close()


async def test_set_rhythm_only_takes_words_the_person_wrote(tmp_path, monkeypatch):
    """I5: the model's own line must never satisfy the person's-words check."""
    from glyph.builtin.rhythm_tools import SetRhythmArgs
    built, _eng, d, _store = await _engine_run(
        tmp_path, monkeypatch, kind="normal", text="can you keep an eye on the error log?",
        reply="Sure — I could check the error log every hour.")
    try:
        tool = built[0].get("set_rhythm")
        tool.tz = lambda: "Europe/Copenhagen"
        out = await tool.run(SetRhythmArgs(quote="every hour", task_text="check the error log"))
        assert out["ok"] is False and "quote the person's words" in out["error"]
        assert await d.list_crons("p1") == []
        ok = await tool.run(SetRhythmArgs(quote="keep an eye on the error log",
                                          task_text="check the error log"))
        assert ok["ok"] is False and ok.get("missing")     # their words, no frequency: asked back
    finally:
        await d.close()


def test_the_search_tool_records_what_each_result_said():
    from glyph.tools.search import SearchTool
    t = SearchTool(providers=[])
    t.seen_sources = {}
    t._record_sources([{"url": "https://e.org/a", "title": "A title", "content": "the snippet"}])
    assert t.seen_sources == {"https://e.org/a": "A title\nthe snippet"}


