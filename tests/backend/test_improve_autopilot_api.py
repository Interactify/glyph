import asyncio
import json
import pytest

from glyph.persistence.db import Database
from glyph.knowledge.improve import Proposal, ProposalStore
from glyph.agent.locks import RepoLocks


def _prop(pid, **src):
    return Proposal(id=pid, category="bugfix", area="a.py", title="t", rationale="r",
                    planned_change="c", tier="verifiable",
                    source={"fix_branch": f"f-{pid}", "orig_branch": "main", **src},
                    est_risk="low", status="delivered")


@pytest.mark.asyncio
async def test_autopilot_play_requires_project_folder(tmp_path):
    from glyph import server
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P")                 # no root_dir
    server.app.state.db = db
    res = await server.improve_autopilot("p1", server.AutopilotAction(action="play"))
    assert res["ok"] is False and "project folder" in res["error"]


@pytest.mark.asyncio
async def test_autopilot_play_then_pause(tmp_path, monkeypatch):
    from glyph import server
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    (tmp_path / "code").mkdir()
    await db.create_project("p1", "P", root_dir=str(tmp_path / "code"))
    server.app.state.db = db
    server.app.state.engine = type("E", (), {"repo_locks": RepoLocks()})()   # play holds the git lock
    server._autopilot_tasks.pop("p1", None)

    started = asyncio.Event()
    async def fake_run(project_id, root):
        started.set()
        await asyncio.sleep(3600)                      # stay alive until cancelled
    monkeypatch.setattr(server, "_run_autopilot", fake_run)

    res = await server.improve_autopilot("p1", server.AutopilotAction(action="play"))
    assert res["state"] == "running"
    await asyncio.wait_for(started.wait(), timeout=2)
    assert (await db.get_autopilot("p1"))["state"] == "running"
    assert "p1" in server._autopilot_tasks

    # play again is idempotent (does not spawn a second task)
    again = await server.improve_autopilot("p1", server.AutopilotAction(action="play"))
    assert again["state"] == "running"

    task = server._autopilot_tasks.get("p1")
    res = await server.improve_autopilot("p1", server.AutopilotAction(action="pause"))
    assert res["state"] == "paused"
    assert (await db.get_autopilot("p1"))["state"] == "paused"
    server._autopilot_tasks.pop("p1", None)
    with pytest.raises(asyncio.CancelledError):         # drain the cancelled task cleanly
        await task


@pytest.mark.asyncio
async def test_recover_tree_commits_leftover_on_a_fix_branch(monkeypatch):
    from glyph import server
    state = {"branch": "improve/fix-js-yaml", "dirty": True}
    calls = []
    async def fake_rc(argv, cwd):
        calls.append(argv)
        if argv[:2] == ["git", "status"]:
            return " M package.json\n" if state["dirty"] else ""
        if argv[:3] == ["git", "rev-parse", "--abbrev-ref"] and "origin/HEAD" in argv:
            return "origin/main\n"
        if argv[:3] == ["git", "rev-parse", "--abbrev-ref"]:
            return state["branch"] + "\n"
        if "commit" in argv:
            state["dirty"] = False
            return ""
        if argv[:2] == ["git", "checkout"]:
            state["branch"] = argv[2]
            return ""
        return ""
    monkeypatch.setattr(server, "_run_command", fake_rc)
    res = await server._autopilot_recover_tree("/root")
    assert res["ok"] is True and res["recovered_from"] == "improve/fix-js-yaml"
    assert any("commit" in c for c in calls)                 # leftover committed to the fix branch
    assert ["git", "checkout", "main"] in calls              # returned to the default branch


@pytest.mark.asyncio
async def test_recover_tree_refuses_dirty_user_branch(monkeypatch):
    from glyph import server
    async def fake_rc(argv, cwd):
        if argv[:2] == ["git", "status"]:
            return " M src/app.tsx\n"                        # dirty…
        if argv[:3] == ["git", "rev-parse", "--abbrev-ref"]:
            return "main\n"                                  # …on the user's own branch → never touch it
        return ""
    monkeypatch.setattr(server, "_run_command", fake_rc)
    res = await server._autopilot_recover_tree("/root")
    assert res["ok"] is False and "uncommitted changes on 'main'" in res["error"]


@pytest.mark.asyncio
async def test_recover_tree_noop_when_clean(monkeypatch):
    from glyph import server
    async def fake_rc(argv, cwd):
        return ""                                            # git status empty = clean
    monkeypatch.setattr(server, "_run_command", fake_rc)
    assert await server._autopilot_recover_tree("/root") == {"ok": True}


@pytest.mark.asyncio
async def test_reset_running_autopilots_on_restart(tmp_path):
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P")
    await db.set_autopilot("p1", state="running", fixed=3, failed=1)
    await db.reset_running_autopilots()                # simulates a server restart
    ap = await db.get_autopilot("p1")
    assert ap["state"] == "paused"                     # never silently resumes
    assert ap["fixed"] == 3 and ap["failed"] == 1      # counters preserved


@pytest.mark.asyncio
async def test_get_autopilot_default(tmp_path):
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    ap = await db.get_autopilot("nope")
    assert ap["state"] == "off" and ap["fixed"] == 0
    assert ap["categories"] is None                    # None = never configured = all enabled default


@pytest.mark.asyncio
async def test_autopilot_categories_roundtrip_and_validation(tmp_path):
    from glyph import server
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P")
    server.app.state.db = db
    res = await server.set_autopilot_categories("p1", server.AutopilotCategories(categories=["ui", "bogus", "dependencies"]))
    assert set(res["categories"]) == {"ui", "dependencies"}          # invalid category dropped
    assert set((await db.get_autopilot("p1"))["categories"]) == {"ui", "dependencies"}
    # explicit empty = "none" (distinct from the None default) — unchecking everything must NOT run all
    await server.set_autopilot_categories("p1", server.AutopilotCategories(categories=[]))
    assert (await db.get_autopilot("p1"))["categories"] == []


def test_detect_ui_area_picks_the_frontend_folder(tmp_path):
    from glyph import server
    (tmp_path / "backend").mkdir(); (tmp_path / "backend" / "app.py").write_text("x = 1\n")
    (tmp_path / "frontend" / "src").mkdir(parents=True)
    (tmp_path / "frontend" / "src" / "App.tsx").write_text("export const A = () => null\n")
    assert server._detect_ui_area(str(tmp_path)) == "frontend"       # not alphabetical 'backend'


@pytest.mark.asyncio
async def test_subjective_refill_scopes_to_source_folder_without_atlas(tmp_path, monkeypatch):
    from glyph import server
    root = tmp_path / "code"; (root / "src").mkdir(parents=True)
    (root / "src" / "a.tsx").write_text("export const A = 1\n")
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P", root_dir=str(root))
    server.app.state.db = db
    pdir = tmp_path / "app" / "p1"
    monkeypatch.setattr(server, "project_dir", lambda pid: str(pdir))

    payload = json.dumps([{"category": "ux", "title": "Add a loading state", "rationale": "r", "planned_change": "c"}])
    class _T:
        content = payload
    class FakeLLM:
        async def complete(self, m, t, on_token=None):
            return _T()
    monkeypatch.setattr(server, "build_llm", lambda *a, **k: FakeLLM())
    # The second check, confirming everything (explicit): this test is about the scoping.
    from tests.backend.second_check_fakes import ConfirmAllEngine
    monkeypatch.setattr(server.app.state, "engine", ConfirmAllEngine(), raising=False)

    await server._autopilot_subjective_refill("p1", str(root), set(), {"ui", "ux", "design", "improvement"})
    props = ProposalStore(str(pdir)).load()
    assert props and all(p.area for p in props)         # scoped to a real folder, never area='' → fixable
    assert any(p.area == "src" for p in props)


@pytest.mark.asyncio
async def test_play_seeds_activity_log_and_get_improve_surfaces_it(tmp_path, monkeypatch):
    from glyph import server
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    (tmp_path / "code").mkdir()
    await db.create_project("p1", "P", root_dir=str(tmp_path / "code"))
    server.app.state.db = db
    server.app.state.engine = type("E", (), {"repo_locks": RepoLocks()})()
    server._autopilot_tasks.pop("p1", None)
    server._autopilot_logs.pop("p1", None)
    monkeypatch.setattr(server, "project_dir", lambda pid: str(tmp_path / "app" / pid))
    async def fake_run(pid, root):
        await asyncio.sleep(3600)
    monkeypatch.setattr(server, "_run_autopilot", fake_run)

    await server.improve_autopilot("p1", server.AutopilotAction(action="play"))
    assert any("started" in l["text"].lower() for l in server._autopilot_logs["p1"])
    resp = await server.get_improve("p1")
    assert any("started" in l["text"].lower() for l in resp["autopilot_log"])   # feed rehydrates on load

    task = server._autopilot_tasks.pop("p1", None)
    if task:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


@pytest.mark.asyncio
async def test_reclaim_delivers_dispatched_not_manual(tmp_path, monkeypatch):
    from glyph import server
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P", root_dir=str(tmp_path / "code"))
    server.app.state.db = db
    server.app.state.engine = type("E", (), {"repo_locks": RepoLocks()})()
    pdir = tmp_path / "app" / "p1"
    monkeypatch.setattr(server, "project_dir", lambda pid: str(pdir))
    ProposalStore(str(pdir)).save([
        _prop("auto", autopilot_dispatched=True),           # autopilot's → reclaim
        _prop("manual"),                                    # user's manual fix → leave alone
        _prop("done", autopilot_dispatched=True, autopilot_delivered=True),  # already on branch → skip
    ])
    delivered = []
    async def fake_deliver(working_dir, proposal, *, run_command, branch="improve/autopilot"):
        delivered.append(proposal["id"])
        return {"ok": True}
    monkeypatch.setattr("glyph.improve.merge.deliver_to_branch", fake_deliver)

    _, _, _, _, reclaim, _, _, _, _ = server._autopilot_deps("p1", str(tmp_path / "code"))
    await reclaim()
    assert delivered == ["auto"]                            # only the un-delivered autopilot fix
    props = {p.id: p for p in ProposalStore(str(pdir)).load()}
    assert props["auto"].source.get("autopilot_delivered") is True
    assert "autopilot_delivered" not in props["manual"].source


@pytest.mark.asyncio
async def test_setting_the_working_line_reports_which_repositories_have_it(tmp_path, monkeypatch):
    """One name across a project that may be several repositories. The answer has to say, per
    repository, whether the branch is there — the user's cue to create it, not Glyph's."""
    from glyph import server
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    (tmp_path / "code").mkdir()
    await db.create_project("p1", "P", root_dir=str(tmp_path / "code"))
    server.app.state.db = db

    async def fake_run(argv, cwd):
        if argv[:2] == ["git", "symbolic-ref"]:
            return "refs/remotes/origin/main\n"
        if argv[:2] == ["git", "rev-parse"] and "--verify" in argv:
            return ""                       # the line exists nowhere yet
        return ""
    monkeypatch.setattr(server, "_run_command", fake_run)

    res = await server.set_autopilot_work_branch("p1", server.AutopilotWorkBranch(branch="beta"))
    assert res["ok"] is True and res["branch"] == "beta"
    assert res["parts"] and all(p["exists"] is False for p in res["parts"])
    assert (await db.get_autopilot("p1"))["work_branch"] == "beta"

    cleared = await server.set_autopilot_work_branch("p1", server.AutopilotWorkBranch(branch=""))
    assert cleared["branch"] == "" and cleared["parts"] == []


@pytest.mark.asyncio
async def test_creating_the_working_line_also_pushes_it(tmp_path, monkeypatch):
    """A line that exists only in the clone cannot be a PR base — GitHub answers "Base ref must be
    a branch" and the fix branch is already pushed by then. Creating it means creating it where the
    PRs will point."""
    from glyph import server
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    (tmp_path / "code").mkdir()
    await db.create_project("p1", "P", root_dir=str(tmp_path / "code"))
    await db.create_part("p1", "api", str(tmp_path / "code"), repo_slug="acme__api")
    server.app.state.db = db

    made = set()
    calls = []

    async def fake_run(argv, cwd):
        calls.append(argv)
        if argv[:2] == ["git", "symbolic-ref"]:
            return "refs/remotes/origin/main\n"
        if argv[:2] == ["git", "branch"]:
            made.add(argv[2]); return ""
        if argv[:2] == ["git", "rev-parse"] and "--verify" in argv:
            return "abc\n" if argv[-1] in made else ""
        if argv[:2] == ["git", "rev-parse"]:
            return "abc\n"
        return ""
    monkeypatch.setattr(server, "_run_command", fake_run)

    pushed = []

    class FakeRM:
        async def push(self, slug, branch=None):
            pushed.append((slug, branch))
            return {"ok": True}
    monkeypatch.setattr(server, "_repo_manager", lambda: FakeRM())

    res = await server.set_autopilot_work_branch(
        "p1", server.AutopilotWorkBranch(branch="beta", create=True))
    assert res["ok"] is True
    assert pushed == [("acme__api", "beta")]
    assert res["created"] == ["api"]
    # Glyph pushes to a URL, not to `origin`, so git writes no remote-tracking ref — and without one
    # the status has to ask the network every time it is read. Record it ourselves: the push just
    # sent this exact sha.
    assert ["git", "update-ref", "refs/remotes/origin/beta", "abc"] in calls


@pytest.mark.asyncio
async def test_an_ordinary_single_repo_project_pushes_the_line_too(tmp_path, monkeypatch):
    """`project_part` rows exist only for multi-repo solutions, so an ordinary GitHub project has
    none and `_project_parts` names it "". Looking the slug up by that name found nothing, the push
    was skipped with no problem recorded, and the panel toasted success — then went on saying "not
    on GitHub" behind a button that could not change it. The repository is still a repository."""
    from glyph import server
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    code = tmp_path / "code"; code.mkdir()
    await db.create_project("p1", "P", root_dir=str(code))
    await db.add_github_repo("acme__app", "https://github.com/acme/app", str(code), "main",
                             project_id="p1")                    # ...and NO parts row
    server.app.state.db = db

    made = set()

    async def fake_run(argv, cwd):
        if argv[:2] == ["git", "symbolic-ref"]:
            return "refs/remotes/origin/main\n"
        if argv[:2] == ["git", "branch"]:
            made.add(argv[2]); return ""
        if argv[:2] == ["git", "rev-parse"] and "--verify" in argv:
            return "abc\n" if argv[-1] in made else ""
        if argv[:2] == ["git", "rev-parse"]:
            return "abc\n"
        return ""
    monkeypatch.setattr(server, "_run_command", fake_run)

    pushed = []

    class FakeRM:
        async def push(self, slug, branch=None):
            pushed.append((slug, branch))
            return {"ok": True}
    monkeypatch.setattr(server, "_repo_manager", lambda: FakeRM())

    res = await server.set_autopilot_work_branch(
        "p1", server.AutopilotWorkBranch(branch="beta", create=True))
    assert res["ok"] is True and res["problems"] == []
    assert pushed == [("acme__app", "beta")]
