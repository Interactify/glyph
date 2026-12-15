"""Dispatching a read-only investigation of one proposal."""
import json

from glyph.improve.dispatch import dispatch_explore_run


class FakeEngine:
    def __init__(self):
        self.enqueued = []

    async def enqueue(self, session_id, project_id, text, **kw):
        self.enqueued.append({"session_id": session_id, "project_id": project_id,
                              "text": text, "kw": kw})


def _write_proposal(tmp_path, monkeypatch, **overrides):
    proposal = {"id": "prop-1", "category": "security", "area": "backend", "title": "Bump lodash",
                "rationale": "known advisory", "planned_change": "bump to 4.17.21",
                "tier": "verifiable", "est_risk": "low", "status": "proposed", "source": {}}
    proposal["source"].update(overrides.pop("source", {}))
    proposal.update(overrides)
    pdir = tmp_path / "pdata"
    (pdir / "improve").mkdir(parents=True)
    (pdir / "improve" / "proposals.json").write_text(json.dumps({"proposals": [proposal]}),
                                                      encoding="utf-8")
    import glyph.improve.dispatch as dispatch_mod
    monkeypatch.setattr(dispatch_mod, "project_dir", lambda pid: str(pdir))
    return pdir


async def test_explore_dispatch_creates_a_read_only_session_and_enqueues_it(db, tmp_path, monkeypatch):
    _write_proposal(tmp_path, monkeypatch)
    await db.create_project("p1", "P", root_dir=str(tmp_path))

    engine = FakeEngine()
    result = await dispatch_explore_run(db, engine, "p1", "prop-1", run_command=None)

    assert result["ok"] is True
    session = await db.get_session(result["session_id"])
    assert session["kind"] == "explore", "the read-only gate keys on kind='explore'"
    assert await db.get_session_proposal(result["session_id"]) == "prop-1"
    assert session["working_dir"] == str(tmp_path)
    assert len(engine.enqueued) == 1, "an investigation must go through the queue like every other run"
    assert engine.enqueued[0]["kw"].get("verify") is False, "nothing was changed — there is no gate to run"


async def test_the_directive_explains_the_proposal_and_carries_the_output_contract(db, tmp_path,
                                                                                    monkeypatch):
    _write_proposal(tmp_path, monkeypatch)
    await db.create_project("p1", "P", root_dir=str(tmp_path))

    engine = FakeEngine()
    await dispatch_explore_run(db, engine, "p1", "prop-1", run_command=None)

    text = engine.enqueued[0]["text"]
    assert "Bump lodash" in text
    assert "bump to 4.17.21" in text
    assert "EXPLORE_REPORT" in text, "the output contract must be in the directive"
    assert "NOT fixing" in text, "it must still know it is not here to change anything"


async def test_a_missing_proposal_is_refused(db, tmp_path, monkeypatch):
    _write_proposal(tmp_path, monkeypatch)
    await db.create_project("p1", "P", root_dir=str(tmp_path))

    engine = FakeEngine()
    result = await dispatch_explore_run(db, engine, "p1", "no-such-id", run_command=None)
    assert result["ok"] is False
    assert not engine.enqueued


async def test_a_multi_repo_proposal_that_names_no_part_is_refused_rather_than_guessed(db, tmp_path,
                                                                                        monkeypatch):
    """Same discipline `_root_for` already enforces for a fix: investigating the wrong repository
    would be worse than useless, since the report would then be confidently wrong."""
    api_root = tmp_path / "api"; api_root.mkdir()
    web_root = tmp_path / "web"; web_root.mkdir()
    _write_proposal(tmp_path, monkeypatch, part="")
    await db.create_project("p1", "P")
    await db.create_part("p1", "api", str(api_root))
    await db.create_part("p1", "web", str(web_root))

    engine = FakeEngine()
    result = await dispatch_explore_run(db, engine, "p1", "prop-1", run_command=None)
    assert result["ok"] is False
    assert not engine.enqueued


async def test_a_multi_repo_proposal_that_names_its_part_is_scoped_to_it(db, tmp_path, monkeypatch):
    api_root = tmp_path / "api"; api_root.mkdir()
    web_root = tmp_path / "web"; web_root.mkdir()
    _write_proposal(tmp_path, monkeypatch, part="web")
    await db.create_project("p1", "P")
    await db.create_part("p1", "api", str(api_root))
    await db.create_part("p1", "web", str(web_root))

    engine = FakeEngine()
    result = await dispatch_explore_run(db, engine, "p1", "prop-1", run_command=None)
    assert result["ok"] is True
    session = await db.get_session(result["session_id"])
    assert session["working_dir"] == str(web_root)


async def test_an_advisory_proposal_can_still_be_explored(db, tmp_path, monkeypatch):
    """An advisory proposal can never be Fixed, but investigating whether the premise holds and
    whether it's worth pursuing manually is still useful — Explore is not gated on tier."""
    _write_proposal(tmp_path, monkeypatch, tier="advisory")
    await db.create_project("p1", "P", root_dir=str(tmp_path))

    engine = FakeEngine()
    result = await dispatch_explore_run(db, engine, "p1", "prop-1", run_command=None)
    assert result["ok"] is True


async def test_an_investigation_already_running_is_not_dispatched_twice(db, tmp_path, monkeypatch):
    pdir = _write_proposal(tmp_path, monkeypatch)
    await db.create_project("p1", "P", root_dir=str(tmp_path))
    await db.create_session("running-1", "p1", "Explore", kind="explore", proposal_id="prop-1")
    await db.set_session_status("running-1", "running")
    from glyph.knowledge.improve import ProposalStore
    ProposalStore(str(pdir)).update("prop-1", source={"explore_session_id": "running-1"})

    engine = FakeEngine()
    result = await dispatch_explore_run(db, engine, "p1", "prop-1", run_command=None)
    assert result["ok"] is False
    assert not engine.enqueued


async def test_a_finished_explore_session_does_not_block_a_new_one(db, tmp_path, monkeypatch):
    pdir = _write_proposal(tmp_path, monkeypatch)
    await db.create_project("p1", "P", root_dir=str(tmp_path))
    await db.create_session("done-1", "p1", "Explore", kind="explore", proposal_id="prop-1")
    await db.set_session_status("done-1", "done")
    from glyph.knowledge.improve import ProposalStore
    ProposalStore(str(pdir)).update("prop-1", source={"explore_session_id": "done-1"})

    engine = FakeEngine()
    result = await dispatch_explore_run(db, engine, "p1", "prop-1", run_command=None)
    assert result["ok"] is True
    assert result["session_id"] != "done-1"


async def test_no_project_directory_is_refused(db, tmp_path, monkeypatch):
    pdir = tmp_path / "pdata"
    (pdir / "improve").mkdir(parents=True)
    proposal = {"id": "prop-1", "category": "security", "area": "backend", "title": "t",
                "rationale": "r", "planned_change": "c", "tier": "verifiable", "est_risk": "low",
                "status": "proposed", "source": {}}
    (pdir / "improve" / "proposals.json").write_text(json.dumps({"proposals": [proposal]}),
                                                      encoding="utf-8")
    import glyph.improve.dispatch as dispatch_mod
    monkeypatch.setattr(dispatch_mod, "project_dir", lambda pid: str(pdir))
    await db.create_project("p1", "P")           # no root_dir, no parts

    engine = FakeEngine()
    result = await dispatch_explore_run(db, engine, "p1", "prop-1", run_command=None)
    assert result["ok"] is False
    assert not engine.enqueued


async def _dispatch_and_capture(db, tmp_path, monkeypatch):
    _write_proposal(tmp_path, monkeypatch)
    await db.create_project("p1", "P", root_dir=str(tmp_path))
    engine = FakeEngine()
    await dispatch_explore_run(db, engine, "p1", "prop-1", run_command=None)
    return engine.enqueued[0]["text"]


async def test_the_directive_tells_it_to_run_things_and_to_say_what_it_ran(db, tmp_path, monkeypatch):
    """An investigation that cannot execute is the one that produced two false claims: a library's
    behaviour that `node -e` settles in seconds, and a count that counted the wrong thing."""
    directive = await _dispatch_and_capture(db, tmp_path, monkeypatch)
    assert "`shell`" in directive and "run things" in directive
    assert "node -e" in directive                      # the dependency case, by name
    assert "COUNT" in directive and "LOOK at what it matched" in directive
    assert "checked_by" in directive


async def test_the_directive_still_forbids_changing_the_code(db, tmp_path, monkeypatch):
    """The relaxation is about running, not writing. `files` stays read-only in the engine; this is
    the half the model reads."""
    directive = await _dispatch_and_capture(db, tmp_path, monkeypatch)
    assert "no edits, no commits, no branches, no pushes" in directive
    assert "Leave the checkout exactly as you found it" in directive
