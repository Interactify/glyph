"""The engine's side of the ledger scope: extraction runs once, in code, before the model; the
eight dimensions are drafted from a confirmed ledger."""
import json
from types import SimpleNamespace

from glyph.agent.engine import Engine
from glyph.agent.llm import AssistantTurn
from glyph.knowledge.blueprint import BlueprintStore
from glyph.knowledge.requirements import LedgerStore
from glyph.knowledge.scope import SCOPE_DIMENSIONS


class _DB:
    def __init__(self, msgs): self.msgs = msgs
    async def get_messages(self, sid): return [{"role": "user", "content": m} for m in self.msgs]
    async def get_session(self, sid): return {"id": sid, "working_dir": "", "brief": ""}


class _LLM:
    def __init__(self, payload): self.payload, self.calls = payload, 0
    async def complete(self, messages, tools, *a, **k):
        self.calls += 1
        return AssistantTurn(content=json.dumps(self.payload), tool_calls=[])


def _engine(db):
    e = Engine.__new__(Engine)
    e.db = db
    return e


async def test_extraction_fills_the_ledger_once(tmp_path):
    db = _DB(["Man skal kunne høre lyde der er tilknyttet dem."])
    llm = _LLM({"requirements": [{"area": "Codex", "text": "sounds", "kind": "feature",
                                  "quote": "høre lyde der er tilknyttet dem"}]})
    item = SimpleNamespace(session_id="s1")
    store = SimpleNamespace(project_dir=tmp_path)
    LedgerStore(str(tmp_path)).save("s1", LedgerStore(str(tmp_path)).load("s1"))   # ledger exists
    note = await _engine(db)._prepare_ledger(item, store, llm)
    note2 = await _engine(db)._prepare_ledger(item, store, llm)
    led = LedgerStore(str(tmp_path)).load("s1")
    assert [r.id for r in led.requirements] == ["R1"] and led.extracted
    assert llm.calls == 1 and note == "" and note2 == ""


async def test_failed_extraction_is_said_once(tmp_path):
    db = _DB(["hej"])
    llm = _LLM({"requirements": []})
    item = SimpleNamespace(session_id="s1")
    store = SimpleNamespace(project_dir=tmp_path)
    LedgerStore(str(tmp_path)).save("s1", LedgerStore(str(tmp_path)).load("s1"))
    note = await _engine(db)._prepare_ledger(item, store, llm)
    assert "could not pre-fill" in note
    assert await _engine(db)._prepare_ledger(item, store, llm) == ""


async def test_truncated_messages_are_said_even_when_candidates_were_found(tmp_path):
    # a message too big to fit the extractor's prompt budget is dropped and counted, even though
    # the (short, always-kept) first message still yields a candidate requirement
    db = _DB(["Man skal kunne høre lyde.", "x" * 30000])
    llm = _LLM({"requirements": [{"area": "Codex", "text": "sounds", "kind": "feature",
                                  "quote": "høre lyde"}]})
    item = SimpleNamespace(session_id="s1")
    store = SimpleNamespace(project_dir=tmp_path)
    LedgerStore(str(tmp_path)).save("s1", LedgerStore(str(tmp_path)).load("s1"))
    note = await _engine(db)._prepare_ledger(item, store, llm)
    assert "1" in note and "did not fit" in note
    led = LedgerStore(str(tmp_path)).load("s1")
    assert led.requirements and led.extracted and led.extraction_note == note
    assert await _engine(db)._prepare_ledger(item, store, llm) == ""


# ---------------------------------------------------------------------------
# Extraction is a mechanical read-and-cite job. Measured against a real reasoning model
# (GLM-5.3-Flash) on a real 2193-character RTS message: with the run's own client (thinking on)
# extraction timed out at the old 180s bound, 0 candidates, silent fallback to "could not pre-fill
# requirements"; with thinking off, 48s and 38 candidates, 0 rejected. So `_prepare_ledger` must
# build its own client with thinking off — modeled on `_classify_ending`'s `_ending_client` — and
# never mutate the run's own `llm` (setting effort on a shared object would switch the run's
# thinking off too).
# ---------------------------------------------------------------------------

class _EffortLLM(_LLM):
    """Tracks effort so a test can tell whether THIS object was mutated."""
    def __init__(self, payload):
        super().__init__(payload)
        self.effort = None

    def set_effort(self, value): self.effort = value


def _engine_with_factory(db, *, factory, resolver=None):
    e = _engine(db)
    e.llm_factory = factory
    e.model_resolver = resolver or (lambda session: (None, None))
    return e


async def test_prepare_ledger_uses_a_dedicated_client_with_thinking_off(tmp_path):
    db = _DB(["Man skal kunne høre lyde der er tilknyttet dem."])
    run_llm = _EffortLLM({"requirements": []})           # the run's own client — must stay untouched
    extract_llm = _EffortLLM({"requirements": [
        {"area": "Codex", "text": "sounds", "kind": "feature",
         "quote": "høre lyde der er tilknyttet dem"}]})
    item = SimpleNamespace(session_id="s1")
    store = SimpleNamespace(project_dir=tmp_path)
    LedgerStore(str(tmp_path)).save("s1", LedgerStore(str(tmp_path)).load("s1"))
    e = _engine_with_factory(db, factory=lambda model: extract_llm)
    note = await e._prepare_ledger(item, store, run_llm)
    assert note == "" and extract_llm.calls == 1 and run_llm.calls == 0
    assert extract_llm.effort == "off"
    assert run_llm.effort is None          # the run's client is untouched
    led = LedgerStore(str(tmp_path)).load("s1")
    assert [r.id for r in led.requirements] == ["R1"]


async def test_prepare_ledger_falls_back_to_the_run_client_when_the_factory_returns_it(tmp_path):
    db = _DB(["Man skal kunne høre lyde der er tilknyttet dem."])
    run_llm = _EffortLLM({"requirements": [{"area": "Codex", "text": "sounds", "kind": "feature",
                                            "quote": "høre lyde der er tilknyttet dem"}]})
    item = SimpleNamespace(session_id="s1")
    store = SimpleNamespace(project_dir=tmp_path)
    LedgerStore(str(tmp_path)).save("s1", LedgerStore(str(tmp_path)).load("s1"))
    e = _engine_with_factory(db, factory=lambda model: run_llm)     # a fake that hands back the SAME object
    note = await e._prepare_ledger(item, store, run_llm)
    assert note == "" and run_llm.calls == 1
    assert run_llm.effort is None      # never mutated when it IS the run's client
    led = LedgerStore(str(tmp_path)).load("s1")
    assert [r.id for r in led.requirements] == ["R1"]


async def test_dimensions_are_drafted_from_a_confirmed_ledger(tmp_path):
    st = LedgerStore(str(tmp_path))
    st.add("s1", [{"area": "Game", "text": "an RTS", "kind": "feature", "source": "interview"}])
    led = st.load("s1"); led.confirmed = True; led.areas[0].status = "settled"; st.save("s1", led)
    llm = _LLM({k: f"v-{k}" for k, _ in SCOPE_DIMENSIONS})
    await _engine(_DB([]))._draft_scope_from_ledger(SimpleNamespace(session_id="s1"),
                                                    SimpleNamespace(project_dir=tmp_path), llm)
    assert BlueprintStore(str(tmp_path)).scope_complete("s1")


# ---------------------------------------------------------------------------
# The feature has to ARM on the real entry path: NewProjectFlow/BlueprintPanel
# enqueue a project-build run and never create a ledger, so the ENGINE creates
# one — but only for a demonstrably FRESH project build.
# ---------------------------------------------------------------------------

def _pb_engine(db, tmp_path):
    e = Engine.__new__(Engine)
    e.db = db
    e._llm_settings = {}
    return e


async def test_a_fresh_project_build_run_creates_the_spec(tmp_path):
    from glyph.knowledge.project_spec import SpecStore
    e = _pb_engine(_DB([]), tmp_path)
    phase, _problems, active = await e._project_build_phase(
        SimpleNamespace(session_id="s1"), SimpleNamespace(project_dir=tmp_path))
    assert active is False and phase == "interview"
    spec = SpecStore(str(tmp_path)).load("s1")
    assert spec.mode == "new" and spec.confirmed is False


async def test_a_session_that_already_scoped_stays_legacy(tmp_path):
    BlueprintStore(str(tmp_path)).set_scope("s1", "purpose", "an RTS")
    e = _pb_engine(_DB([]), tmp_path)
    _phase, _problems, active = await e._project_build_phase(
        SimpleNamespace(session_id="s1"), SimpleNamespace(project_dir=tmp_path))
    assert active is False
    assert not LedgerStore(str(tmp_path)).exists("s1")


async def test_a_session_with_a_tree_stays_legacy(tmp_path):
    from glyph.knowledge.blueprint import TaskNode
    BlueprintStore(str(tmp_path)).write_node("s1", TaskNode(id="01-a", title="A"))
    e = _pb_engine(_DB([]), tmp_path)
    _phase, _problems, active = await e._project_build_phase(
        SimpleNamespace(session_id="s1"), SimpleNamespace(project_dir=tmp_path))
    assert active is False
    assert not LedgerStore(str(tmp_path)).exists("s1")


# ---------------------------------------------------------------------------
# The 3-attempt cap must count planning ATTEMPTS, not phase resolutions.
# `_project_build_phase` runs up to four times per run (once before the model,
# once per nudge iteration, once after), so one planning run could trip the cap
# on a tree nobody had touched; and a review that PASSED never cleared the
# counter, so a later "plan the rest" started pre-loaded.
# ---------------------------------------------------------------------------

class _ReadyDB:
    def __init__(self, wd): self.wd = wd
    async def get_messages(self, sid): return []
    async def get_session(self, sid): return {"id": sid, "working_dir": self.wd, "brief": ""}


def _ready_session(tmp_path, *, leaves):
    """A session that resolves to phase 'ready': scope complete, one component, a tree."""
    from glyph.knowledge.blueprint import TaskNode
    from glyph.knowledge.components import ComponentStore, make_component
    from glyph.knowledge.requirements import LedgerStore as _LS
    proj, wd = str(tmp_path / "proj"), str(tmp_path / "wd")
    bp = BlueprintStore(proj)
    for k in ("purpose", "audience", "features", "content", "technology", "design",
              "success_criteria", "scope_boundaries"):
        bp.set_scope("s1", k, "x")
    ComponentStore(wd).save([make_component("Core", purpose="core", paths=["src"])])
    for n in leaves:
        bp.write_node("s1", n)
    st = _LS(proj)
    st.add("s1", [{"area": "Codex", "text": "sounds", "kind": "feature", "source": "interview"}])
    led = st.load("s1"); led.confirmed = True; led.areas[0].status = "settled"; st.save("s1", led)
    return proj, wd, TaskNode


async def test_one_planning_run_spends_at_most_one_attempt(tmp_path):
    from glyph.knowledge.blueprint import TaskNode
    proj, wd, _ = _ready_session(tmp_path, leaves=[
        TaskNode(id="01-a", title="A", acceptance="a", covers=["R1"], components=["core"]),
        TaskNode(id="02-b", title="B", acceptance="a", components=["core"])])       # both single-leaf phases → rejected
    e = _pb_engine(_ReadyDB(wd), tmp_path)
    item, store = SimpleNamespace(session_id="s1"), SimpleNamespace(project_dir=proj)
    # the four resolutions of ONE run: before the model, twice in the nudge loop, once after
    for advance in (False, False, False, True):
        phase, _p, _a = await e._project_build_phase(item, store, advance=advance)
        assert phase == "tree"
    assert LedgerStore(proj).load("s1").tree_attempts == 1


async def test_a_review_that_passes_clears_the_counter(tmp_path):
    from glyph.knowledge.blueprint import TaskNode
    proj, wd, _ = _ready_session(tmp_path, leaves=[
        TaskNode(id="01-a", title="A", children=["01a"]),
        TaskNode(id="01a", title="a", parent="01-a", acceptance="a", covers=["R1"],
                 components=["core"]),
        TaskNode(id="01b", title="b", parent="01-a", acceptance="a", components=["core"])])
    BlueprintStore(proj).write_node("s1", TaskNode(id="01-a", title="A",
                                                   children=["01a", "01b"]))
    st = LedgerStore(proj)
    led = st.load("s1"); led.tree_attempts = 2
    led.tree_error_codes = ["phase-single-leaf||02-b"]; st.save("s1", led)
    e = _pb_engine(_ReadyDB(wd), tmp_path)
    phase, _p, _a = await e._project_build_phase(
        SimpleNamespace(session_id="s1"), SimpleNamespace(project_dir=proj), advance=True)
    assert phase == "ready"
    after = st.load("s1")
    assert after.tree_attempts == 0 and after.tree_error_codes == []


# ---------------------------------------------------------------------------
# The person confirms the requirements in a scope run, and that run ends. Nothing queued the next
# phase: Glyph said "the task tree is being built", the session sat `done` with no run queued and
# no tree, and the Plan tab had no Continue to press (session 41c73286, 2026-10-29).
# ---------------------------------------------------------------------------

class _Queue:
    def __init__(self, result=True): self.calls, self.result = [], result
    async def __call__(self, session_id, project_id, text, **kw):
        self.calls.append((session_id, project_id, text, kw))
        return self.result


def _chain_engine(queue):
    e = _engine(_DB([]))
    e._stop_sessions = set()
    e.enqueue = queue
    return e


def _work(**kw):
    base = dict(session_id="s1", project_id="p1", think=True, depth="grundig", verify=True,
                reasoning_effort="", stop_pressed=False)
    base.update(kw)
    return SimpleNamespace(**base)


def _confirmed_ledger(tmp_path, confirmed=True):
    st = LedgerStore(str(tmp_path))
    st.add("s1", [{"area": "Admin", "text": "clean up", "kind": "feature", "source": "interview"}])
    led = st.load("s1"); led.confirmed = confirmed; st.save("s1", led)


async def _chain(e, tmp_path, item=None, *, phase="scope", ledger_active=True,
                 confirmed_at_start=False, collected=()):
    notes = []
    queued = await e._continue_to_next_phase(
        item or _work(), SimpleNamespace(project_dir=tmp_path), notes.append, list(collected),
        phase=phase, ledger_active=ledger_active, confirmed_at_start=confirmed_at_start)
    return queued, notes


async def test_the_run_that_confirms_queues_the_next_phase(tmp_path):
    _confirmed_ledger(tmp_path)
    q = _Queue()
    queued, notes = await _chain(_chain_engine(q), tmp_path)
    assert queued is True and len(q.calls) == 1
    sid, pid, text, kw = q.calls[0]
    assert (sid, pid, text) == ("s1", "p1", "Continue the project build.")
    assert kw["force_skill"] == "project-build"
    assert kw.get("run_mode", "normal") == "normal"          # planning, never execution
    assert len(notes) == 1 and "task tree" in notes[0].message


async def test_no_next_phase_while_the_requirements_are_unconfirmed(tmp_path):
    _confirmed_ledger(tmp_path, confirmed=False)
    q = _Queue()
    assert (await _chain(_chain_engine(q), tmp_path))[0] is False and q.calls == []


async def test_a_run_that_started_confirmed_does_not_queue_itself_again(tmp_path):
    # its draft failed and it resolved to scope anyway: queueing here would repeat on every end
    _confirmed_ledger(tmp_path)
    q = _Queue()
    assert (await _chain(_chain_engine(q), tmp_path, confirmed_at_start=True))[0] is False
    assert q.calls == []


async def test_only_a_project_build_phase_or_a_ledger_scope_run_queues(tmp_path):
    _confirmed_ledger(tmp_path)
    q = _Queue()
    for kw in ({"phase": None}, {"ledger_active": False}):
        assert (await _chain(_chain_engine(q), tmp_path, **kw))[0] is False
    assert q.calls == []


async def test_a_stopped_or_failed_run_does_not_queue(tmp_path):
    _confirmed_ledger(tmp_path)
    q = _Queue()
    e = _chain_engine(q)
    assert (await _chain(e, tmp_path, _work(stop_pressed=True)))[0] is False
    e._stop_sessions.add("s1")
    assert (await _chain(e, tmp_path))[0] is False
    e._stop_sessions.clear()
    failed = SimpleNamespace(type="run_error", message="boom")
    assert (await _chain(e, tmp_path, collected=[failed]))[0] is False
    assert q.calls == []


async def test_a_refused_queue_says_nothing(tmp_path):
    _confirmed_ledger(tmp_path)
    queued, notes = await _chain(_chain_engine(_Queue(result=False)), tmp_path)
    assert queued is False and notes == []


# A components run went on to write the whole tree; the plan review rejected it and nobody was told
# (same session). A run that ends in a LATER phase than it started in queues the next run.

def _resolving(e, phase, problems=""):
    async def _resolve(item, store, *, advance=False):
        assert advance is False                       # reading the phase must not spend an attempt
        return phase, problems, True
    e._project_build_phase = _resolve
    return e


async def test_a_components_run_that_left_a_rejected_tree_queues_the_fix(tmp_path):
    q = _Queue()
    e = _resolving(_chain_engine(q), "tree", "- Quality goal R3 needs a reference")
    queued, notes = await _chain(e, tmp_path, phase="components")
    assert queued is True and len(q.calls) == 1
    assert q.calls[0][2] == "Continue the project build." and q.calls[0][3]["force_skill"] == "project-build"
    assert "plan review" in notes[0].message


async def test_a_scope_run_whose_dimensions_were_drafted_moves_on_too(tmp_path):
    _confirmed_ledger(tmp_path)
    q = _Queue()
    assert (await _chain(_resolving(_chain_engine(q), "components"), tmp_path,
                         phase="scope"))[0] is True


async def test_no_run_when_the_phase_did_not_move_forward_or_is_finished(tmp_path):
    q = _Queue()
    for start, now in (("tree", "tree"), ("components", "components"), ("tree", "ready"),
                       ("tree", "stuck"), ("components", "ready"), ("tree", "components")):
        assert (await _chain(_resolving(_chain_engine(q), now), tmp_path, phase=start))[0] is False, (start, now)
    assert q.calls == []


async def test_a_stopped_or_failed_run_never_moves_on(tmp_path):
    q = _Queue()
    e = _resolving(_chain_engine(q), "tree", "problems")
    assert (await _chain(e, tmp_path, _work(stop_pressed=True), phase="components"))[0] is False
    failed = SimpleNamespace(type="run_error", message="boom")
    assert (await _chain(e, tmp_path, phase="components", collected=[failed]))[0] is False
    assert q.calls == []
