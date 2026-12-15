"""Size decides the path: a finding too large for one pull request becomes a plan.

A pure `path_for` reads the proposal and answers "fix" or "plan". Plan is a new session in the
project, working in the proposal's repository, whose one task is the finding itself run with the
`plan-task` skill — it writes a task tree and builds nothing. The proposal becomes `planned`, which
is not open: not counted by the cap on what waits for the person, never picked by autopilot, kept
by scans."""
import asyncio
import json

import pytest

from glyph.improve.dispatch import dispatch_fix_run, dispatch_plan_run, path_for
from glyph.knowledge.improve import Proposal, ProposalStore
from glyph.agent.locks import RepoLocks


class FakeEngine:
    def __init__(self):
        self.enqueued = []
        self.repo_locks = RepoLocks()

    async def enqueue(self, session_id, project_id, text, **kw):
        self.enqueued.append({"session_id": session_id, "project_id": project_id,
                              "text": text, "kw": kw})
        return True


def _prop(**over) -> Proposal:
    base = dict(id="prop-1", category="design", area="", title="Split the settings module",
                rationale="one file carries four unrelated concerns",
                planned_change="move each concern into its own module and route callers to it",
                tier="subjective", source={}, est_risk="med", status="proposed")
    base.update(over)
    return Proposal(**base)


def _save(tmp_path, monkeypatch, *proposals):
    pdir = tmp_path / "pdata"
    ProposalStore(str(pdir)).save(list(proposals))
    import glyph.improve.dispatch as dispatch_mod
    monkeypatch.setattr(dispatch_mod, "project_dir", lambda pid: str(pdir))
    return pdir


def _load(pdir, pid="prop-1") -> Proposal:
    return next(p for p in ProposalStore(str(pdir)).load() if p.id == pid)


# ---- path_for: the size table ----------------------------------------------------------------

@pytest.mark.parametrize("over, expected", [
    (dict(tier="verifiable", area="src/a"), "fix"),
    (dict(tier="verifiable", area=""), "fix"),
    (dict(tier="subjective", area="src/a"), "fix"),
    (dict(tier="subjective", area=""), "plan"),
    (dict(tier="subjective", area="   "), "plan"),
    (dict(tier="advisory", area="src/a"), "plan"),
    # evidence seen in two repositories: no one pull request can hold it
    (dict(tier="verifiable", area="src/a", part="api",
          sites=[{"part": "api", "file": "a.py", "line": 1, "text": "x"},
                 {"part": "web", "file": "b.ts", "line": 2, "text": "y"}]), "plan"),
    # the proposal's own part counts as one of them
    (dict(tier="subjective", area="src/a", part="api",
          sites=[{"part": "web", "file": "b.ts", "line": 2, "text": "y"}]), "plan"),
    # several sites, one repository — still one pull request
    (dict(tier="verifiable", area="src/a", part="api",
          sites=[{"part": "api", "file": "a.py", "line": 1, "text": "x"},
                 {"part": "api", "file": "c.py", "line": 9, "text": "z"}]), "fix"),
    # an unrecorded part is not a second repository
    (dict(tier="verifiable", area="src/a", part="",
          sites=[{"part": "api", "file": "a.py", "line": 1, "text": "x"},
                 {"part": "", "file": "c.py", "line": 9, "text": "z"}]), "fix"),
])
def test_path_for_decides_by_size(over, expected):
    assert path_for(_prop(**over)) == expected
    # the board and autopilot read proposals as dicts — same answer
    assert path_for(_prop(**over).to_dict()) == expected


# ---- dispatch_plan_run ---------------------------------------------------------------------------

async def test_plan_creates_a_session_in_the_proposals_repository_and_queues_a_plan_task(
        db, tmp_path, monkeypatch):
    code = tmp_path / "code"; code.mkdir()
    pdir = _save(tmp_path, monkeypatch, _prop(
        sites=[{"part": "", "file": "settings.py", "line": 12, "text": "class Settings"}]))
    await db.create_project("p1", "P", root_dir=str(code))
    engine = FakeEngine()

    res = await dispatch_plan_run(db, engine, "p1", "prop-1")

    assert res["ok"] is True and res["status"] == "planned"
    sid = res["session_id"]
    session = await db.get_session(sid)
    assert session["title"] == "Plan: Split the settings module"
    assert session["working_dir"] == str(code)
    # No proposal link on the session: a session carrying a proposal id is a FIX run to the engine
    # (prepare_fix checks out a fix branch for it). A plan builds nothing and branches nothing.
    assert await db.get_session_proposal(sid) is None

    assert len(engine.enqueued) == 1
    job = engine.enqueued[0]
    assert job["session_id"] == sid and job["project_id"] == "p1"
    assert job["kw"].get("force_skill") == "plan-task"
    text = job["text"]
    assert text.startswith("Plan this approved finding as a task tree. Build nothing yet.")
    assert "Finding: Split the settings module" in text
    assert "Why: one file carries four unrelated concerns" in text
    assert "What should change: move each concern into its own module" in text
    assert "settings.py:12" in text
    assert "every intermediate state still works" in text
    assert "machine check" in text

    p = _load(pdir)
    assert p.status == "planned"
    assert p.source.get("plan_session_id") == sid


async def test_a_multi_part_finding_works_in_its_own_part_and_names_every_repository(
        db, tmp_path, monkeypatch):
    api = tmp_path / "api"; api.mkdir()
    web = tmp_path / "web"; web.mkdir()
    _save(tmp_path, monkeypatch, _prop(
        tier="verifiable", area="src", part="web",
        sites=[{"part": "web", "file": "src/client.ts", "line": 40, "text": "fetch('/v1/x')"},
               {"part": "api", "file": "routes.py", "line": 7, "text": "@get('/v2/x')"}]))
    await db.create_project("p1", "P")
    await db.create_part("p1", "api", str(api))
    await db.create_part("p1", "web", str(web))
    engine = FakeEngine()

    res = await dispatch_plan_run(db, engine, "p1", "prop-1")

    assert res["ok"] is True
    assert (await db.get_session(res["session_id"]))["working_dir"] == str(web)
    text = engine.enqueued[0]["text"]
    assert "web/src/client.ts:40" in text and "api/routes.py:7" in text
    assert "Repositories: api, web" in text


async def test_pressing_plan_twice_returns_the_existing_session(db, tmp_path, monkeypatch):
    code = tmp_path / "code"; code.mkdir()
    _save(tmp_path, monkeypatch, _prop())
    await db.create_project("p1", "P", root_dir=str(code))
    engine = FakeEngine()

    first = await dispatch_plan_run(db, engine, "p1", "prop-1")
    second = await dispatch_plan_run(db, engine, "p1", "prop-1")

    assert second["ok"] is True and second["session_id"] == first["session_id"]
    assert second.get("already") is True and not first.get("already")
    assert len(engine.enqueued) == 1, "a second press must not queue a second plan"


async def test_two_presses_at_once_still_make_one_plan(db, tmp_path, monkeypatch):
    code = tmp_path / "code"; code.mkdir()
    _save(tmp_path, monkeypatch, _prop())
    await db.create_project("p1", "P", root_dir=str(code))
    engine = FakeEngine()

    a, b = await asyncio.gather(dispatch_plan_run(db, engine, "p1", "prop-1"),
                                dispatch_plan_run(db, engine, "p1", "prop-1"))

    assert a["session_id"] == b["session_id"]
    assert len(engine.enqueued) == 1


async def test_a_plan_whose_session_was_deleted_can_be_made_again(db, tmp_path, monkeypatch):
    code = tmp_path / "code"; code.mkdir()
    pdir = _save(tmp_path, monkeypatch, _prop(status="planned",
                                              source={"plan_session_id": "gone"}))
    await db.create_project("p1", "P", root_dir=str(code))
    engine = FakeEngine()

    res = await dispatch_plan_run(db, engine, "p1", "prop-1")

    assert res["ok"] is True and res["session_id"] != "gone"
    assert _load(pdir).source["plan_session_id"] == res["session_id"]


async def test_a_small_finding_is_not_planned(db, tmp_path, monkeypatch):
    code = tmp_path / "code"; code.mkdir()
    pdir = _save(tmp_path, monkeypatch, _prop(tier="verifiable", area="src"))
    await db.create_project("p1", "P", root_dir=str(code))
    engine = FakeEngine()

    res = await dispatch_plan_run(db, engine, "p1", "prop-1")

    assert res["ok"] is False and "fix" in res["error"]
    assert not engine.enqueued
    assert _load(pdir).status == "proposed"


async def test_plan_refuses_a_missing_proposal_and_an_unresolvable_repository(db, tmp_path,
                                                                             monkeypatch):
    api = tmp_path / "api"; api.mkdir()
    web = tmp_path / "web"; web.mkdir()
    _save(tmp_path, monkeypatch, _prop(part=""))
    await db.create_project("p1", "P")
    await db.create_part("p1", "api", str(api))
    await db.create_part("p1", "web", str(web))
    engine = FakeEngine()

    assert (await dispatch_plan_run(db, engine, "p1", "nope"))["ok"] is False
    res = await dispatch_plan_run(db, engine, "p1", "prop-1")
    assert res["ok"] is False and res["error"] == "no project directory"
    assert not engine.enqueued


# ---- Fix refuses a plan-path finding --------------------------------------------------------------

@pytest.mark.parametrize("over", [
    dict(tier="advisory", area="src"),
    dict(tier="subjective", area=""),
    dict(tier="verifiable", area="src", part="api",
         sites=[{"part": "web", "file": "b.ts", "line": 2, "text": "y"}]),
])
async def test_fix_on_a_plan_path_finding_points_to_plan(db, tmp_path, monkeypatch, over):
    code = tmp_path / "code"; code.mkdir()
    pdir = _save(tmp_path, monkeypatch, _prop(**over))
    await db.create_project("p1", "P", root_dir=str(code))
    engine = FakeEngine()

    async def rc(argv, cwd):
        return ""
    res = await dispatch_fix_run(db, engine, "p1", "prop-1", run_command=rc)

    assert res == {"ok": False, "session_id": None, "status": "needs_plan",
                   "error": "too large for one pull request — plan it instead"}
    assert not engine.enqueued
    assert _load(pdir).status == "proposed", "refusing is not a verdict on the card"


# ---- planned is not open ----------------------------------------------------------------------

def test_planned_is_not_counted_by_the_cap():
    from glyph.improve.attention import AWAITING_CAP, admit
    existing = [_prop(id=f"pl-{i}", status="planned") for i in range(AWAITING_CAP)]
    out = admit(existing, [_prop(id="new", tier="verifiable", area="src")])
    assert [w.id for w, displaced in out.written] == ["new"]
    assert all(displaced is None for _, displaced in out.written)


def test_a_scan_keeps_a_planned_finding(tmp_path):
    store = ProposalStore(str(tmp_path))
    kept = _prop(id="k", category="bugfix", status="planned",
                 source={"tool": "ruff", "rule_id": "E1", "file": "a.py", "line": 1,
                         "plan_session_id": "s"})
    store.save([kept])
    fresh = _prop(id="k", category="bugfix", status="proposed",
                  source={"tool": "ruff", "rule_id": "E1", "file": "a.py", "line": 1})
    out = store.replace_for_categories({"bugfix"}, [fresh])
    assert [(p.id, p.status) for p in out] == [("k", "planned")]


async def _autopilot_rig(tmp_path, monkeypatch, proposals):
    from glyph import server
    from glyph.persistence.db import Database
    db = await Database.connect(str(tmp_path / "ap.sqlite"))
    (tmp_path / "code").mkdir()
    await db.create_project("p1", "P", root_dir=str(tmp_path / "code"))
    server.app.state.db = db
    pdir = tmp_path / "app" / "p1"
    monkeypatch.setattr(server, "project_dir", lambda pid: str(pdir))
    ProposalStore(str(pdir)).save(list(proposals))
    return server, db


async def test_autopilot_picks_neither_a_planned_nor_a_plan_path_finding(tmp_path, monkeypatch):
    server, db = await _autopilot_rig(tmp_path, monkeypatch, [
        _prop(id="planned", category="bugfix", tier="verifiable", area="src", status="planned",
              source={"severity": "high"}),
        _prop(id="large", category="bugfix", tier="advisory", area="src",
              source={"severity": "high"}),
        _prop(id="small", category="bugfix", tier="verifiable", area="src",
              source={"severity": "low"}),
    ])
    try:
        pick, *_rest = server._autopilot_deps("p1", str(tmp_path / "code"))
        chosen = await pick(set(), set())
        assert chosen is not None and chosen["id"] == "small"
        assert await pick({"small"}, set()) is None
    finally:
        await db.close()


# ---- the routes -------------------------------------------------------------------------------

async def test_plan_route_calls_the_dispatcher(tmp_path, monkeypatch):
    from glyph import server
    seen = {}

    async def fake(db_, engine, project_id, proposal_id):
        seen["args"] = (project_id, proposal_id)
        return {"ok": True, "session_id": "s-1", "status": "planned", "error": ""}

    monkeypatch.setattr(server, "dispatch_plan_run", fake)
    monkeypatch.setattr(server.app.state, "db", None, raising=False)
    monkeypatch.setattr(server.app.state, "engine", None, raising=False)
    res = await server.plan_proposal("p1", "prop-1")
    assert res["session_id"] == "s-1" and seen["args"] == ("p1", "prop-1")


async def test_the_board_receives_each_proposals_path(tmp_path, monkeypatch):
    server, db = await _autopilot_rig(tmp_path, monkeypatch, [
        _prop(id="large", tier="advisory", area="src"),
        _prop(id="small", tier="verifiable", area="src"),
    ])
    try:
        res = await server.get_improve("p1")
        paths = {p["id"]: p["path"] for p in res["proposals"]}
        assert paths == {"large": "plan", "small": "fix"}
        # derived for the board, never written into the ledger
        raw = json.loads((tmp_path / "app" / "p1" / "improve" / "proposals.json").read_text())
        assert all("path" not in p for p in raw["proposals"])
    finally:
        await db.close()


# ---- Fix round 1 ---------------------------------------------------------------------------------

async def test_two_presses_with_a_slow_session_write_still_make_one_plan(db, tmp_path, monkeypatch):
    """Reproduces the reported race: claiming before the session row existed let a second press,
    10 ms behind, read the claimed id as a DELETED plan and make its own."""
    code = tmp_path / "code"; code.mkdir()
    _save(tmp_path, monkeypatch, _prop())
    await db.create_project("p1", "P", root_dir=str(code))
    engine = FakeEngine()
    real = db.create_session

    async def slow_create(*a, **k):
        await asyncio.sleep(0.05)
        return await real(*a, **k)

    monkeypatch.setattr(db, "create_session", slow_create)

    async def later():
        await asyncio.sleep(0.01)
        return await dispatch_plan_run(db, engine, "p1", "prop-1")

    a, b = await asyncio.gather(dispatch_plan_run(db, engine, "p1", "prop-1"), later())

    assert a["ok"] and b["ok"] and a["session_id"] == b["session_id"]
    assert len(engine.enqueued) == 1
    plans = [s for s in await db.list_sessions("p1") if str(s.get("title", "")).startswith("Plan:")]
    assert [s["id"] for s in plans] == [a["session_id"]], "the losing press must remove its own row"


async def test_a_plan_that_cannot_be_queued_rolls_the_card_back(db, tmp_path, monkeypatch):
    code = tmp_path / "code"; code.mkdir()
    pdir = _save(tmp_path, monkeypatch, _prop())
    await db.create_project("p1", "P", root_dir=str(code))

    class Refusing(FakeEngine):
        async def enqueue(self, *a, **k):
            return False

    res = await dispatch_plan_run(db, Refusing(), "p1", "prop-1")

    assert res["ok"] is False and "could not be queued" in res["error"]
    p = _load(pdir)
    assert p.status == "proposed" and "plan_session_id" not in p.source
    assert not [s for s in await db.list_sessions("p1") if str(s.get("title", "")).startswith("Plan:")]


async def test_a_plan_that_raises_on_enqueue_keeps_the_previous_plan_link(db, tmp_path, monkeypatch):
    code = tmp_path / "code"; code.mkdir()
    pdir = _save(tmp_path, monkeypatch, _prop(status="planned", source={"plan_session_id": "gone"}))
    await db.create_project("p1", "P", root_dir=str(code))

    class Broken(FakeEngine):
        async def enqueue(self, *a, **k):
            raise RuntimeError("queue closed")

    res = await dispatch_plan_run(db, Broken(), "p1", "prop-1")

    assert res["ok"] is False and "queue closed" in res["error"]
    p = _load(pdir)
    assert p.status == "planned" and p.source["plan_session_id"] == "gone"


def test_an_initiative_is_never_a_plan():
    assert path_for(_prop(category="initiative", tier="subjective", area="")) == "fix"


def test_settling_a_finished_plan_delivers_its_finding_as_accepted(tmp_path):
    from glyph.improve.dispatch import settle_planned_findings
    from glyph.steward.outcomes import OutcomeStore
    store = ProposalStore(str(tmp_path))
    store.save([_prop(id="mine", status="planned", source={"plan_session_id": "s1"}),
                _prop(id="other", status="planned", source={"plan_session_id": "s2"}),
                _prop(id="dismissed", status="dismissed", source={"plan_session_id": "s1"})])

    assert settle_planned_findings(str(tmp_path), "s1") == ["mine"]

    by_id = {p.id: p for p in store.load()}
    assert by_id["mine"].status == "delivered" and by_id["mine"].source["plan_done"] is True
    assert by_id["other"].status == "planned"
    assert by_id["dismissed"].status == "dismissed"
    tally = OutcomeStore(str(tmp_path)).load()
    assert tally.get("design", {}).get("accepted") == 1 and not tally.get("design", {}).get("rejected")


async def test_autopilot_refill_counts_only_what_the_loop_can_take(tmp_path, monkeypatch):
    """`_proposed()` measures what a refill added. A finding that needs a Plan is not new work for
    the loop, so a refill that only added those must read as having added nothing."""
    server, db = await _autopilot_rig(tmp_path, monkeypatch, [
        _prop(id="large", category="bugfix", tier="advisory", area="src"),
        _prop(id="small", category="bugfix", tier="verifiable", area="src"),
        _prop(id="init", category="initiative", tier="subjective", area=""),
    ])
    try:
        deps = server._autopilot_deps("p1", str(tmp_path / "code"))
        # `_proposed` is a closure; reach it through `refill`'s free variables.
        refill = deps[5]
        cells = dict(zip(refill.__code__.co_freevars, refill.__closure__))
        proposed = cells["_proposed"].cell_contents
        assert sorted(p.id for p in proposed()) == ["init", "small"]
    finally:
        await db.close()


# ---- the engine settles the finding when its plan is done ---------------------------------------

class _Worker:
    """The sub-agent: writes a real file, so the deliverable census sees work was produced."""

    def __init__(self, work):
        self.work = work

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        from glyph.agent.llm import AssistantTurn
        (self.work / "split.py").write_text("# the split\n")
        return AssistantTurn(content="Done.", tool_calls=[])


async def _run_plan_session(db, tmp_path, *, judge):
    from glyph.agent.engine import Engine
    from glyph.builtin.tools import DelegateTool
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode, resolve_blueprint_base
    from glyph.knowledge.store import KnowledgeStore
    from glyph.tools.base import ToolRegistry
    work = tmp_path / "work"; work.mkdir()
    await db.create_project("p1", "P", root_dir=str(work))
    await db.create_session("plan-s", "p1", "Plan: Split the settings module")
    await db.set_session_working_dir("plan-s", str(work))
    bp = BlueprintStore(resolve_blueprint_base(str(work), str(tmp_path / "p")))
    bp.write_node("plan-s", TaskNode(id="a", title="Write the split", acceptance="the split exists"))

    async def verifier(history, *, task="", acceptance="", node_id="", **_):
        return judge()

    engine = Engine(db=db, llm_factory=lambda model=None: _Worker(work),
                    registry_factory=lambda store=None, disabled=None: ToolRegistry([DelegateTool()]),
                    store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
                    broadcast=lambda d: None, reflect_enabled=lambda: False,
                    verify_enabled=lambda: True)
    engine._make_verifier = lambda *a, **k: verifier
    engine.start()
    await engine.enqueue("plan-s", "p1", "Execute the plan.", run_mode="execute_plan")
    await engine.resume()
    await engine.queue_idle(timeout=60)
    return (await db.get_session("plan-s"))["status"]


async def test_a_finished_plan_delivers_the_finding_it_was_made_for(db, tmp_path):
    from glyph.improve.dispatch import project_dir
    from glyph.steward.outcomes import OutcomeStore
    store = ProposalStore(project_dir("p1"))
    store.save([_prop(status="planned", source={"plan_session_id": "plan-s"})])

    status = await _run_plan_session(db, tmp_path, judge=lambda: (True, "it holds"))

    assert status == "done"
    p = store.load()[0]
    assert p.status == "delivered" and p.source.get("plan_done") is True
    assert OutcomeStore(project_dir("p1")).load()["design"]["accepted"] == 1


async def test_a_plan_that_did_not_finish_leaves_the_finding_planned(db, tmp_path):
    from glyph.improve.dispatch import project_dir
    from glyph.steward.outcomes import OutcomeStore
    store = ProposalStore(project_dir("p1"))
    store.save([_prop(status="planned", source={"plan_session_id": "plan-s"})])

    status = await _run_plan_session(db, tmp_path, judge=lambda: (False, "no split was written"))

    assert status != "done"
    assert store.load()[0].status == "planned"
    assert OutcomeStore(project_dir("p1")).load() == {}
