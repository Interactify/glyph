"""Every PR the improve loop opens targets the project's working line.

The line means "this project's automated work goes here, so it can be tested before it reaches
production". Wiring it into autopilot's ship path alone was half a feature: pressing Open PR on a
card, sending the autopilot branch up, or accepting an initiative all still targeted the default
branch. Observed live — a card whose PR was opened by hand read "merge 1 commit into main" on a
project whose line was `beta`.
"""
import pytest

from glyph.persistence.db import Database
from glyph.knowledge.improve import Proposal, ProposalStore
from glyph.agent.locks import RepoLocks


def _prop(pid, status="delivered", category="bugfix", **src):
    return Proposal(id=pid, category=category, area="a.py", title="t", rationale="r",
                    planned_change="c", tier="verifiable",
                    source={"base_ref": "b", "orig_branch": "main", "fix_branch": "improve/x", **src},
                    est_risk="low", status=status)


@pytest.fixture
async def project(tmp_path, monkeypatch):
    from glyph import server
    pdir = tmp_path / "app" / "p1"; pdir.mkdir(parents=True)
    code = tmp_path / "code"; code.mkdir()
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P", root_dir=str(code))
    await db.set_autopilot("p1", work_branch="beta")
    server.app.state.db = db
    monkeypatch.setattr(server, "project_dir", lambda pid: str(tmp_path / "app" / pid))

    async def fake_repo(pid, root=""):
        return {"slug": "acme/app", "local_path": str(code), "default_branch": "main"}
    monkeypatch.setattr(server, "_github_repo_for_project", fake_repo)
    return server, ProposalStore(str(pdir)), tmp_path


async def test_the_open_pr_button_targets_the_working_line(project, monkeypatch):
    server, store, _ = project
    import asyncio
    import glyph.improve.pr as prmod
    server.app.state.engine = type("E", (), {"repo_locks": RepoLocks()})()
    store.save([_prop("1")])
    seen = {}

    async def fake_pr(rm, repo, prop, *, run_command, base_branch=""):
        seen["base"] = base_branch
        return {"ok": True, "pr_url": "https://gh/pr/9"}
    monkeypatch.setattr(prmod, "open_fix_pr", fake_pr)
    monkeypatch.setattr(server, "_repo_manager", lambda: object())

    res = await server.open_proposal_pr("p1", "1")
    assert res["ok"] is True and seen["base"] == "beta"


class FakeRM:
    def __init__(self):
        self.calls = []

    async def push_and_open_pr(self, slug, branch, title, body, base=None):
        self.calls.append({"branch": branch, "base": base})
        return {"ok": True, "pr_url": "https://gh/pr/1"}


async def test_the_autopilot_branch_pr_targets_the_working_line(project, monkeypatch):
    server, _store, _ = project
    import asyncio
    server.app.state.engine = type("E", (), {"repo_locks": RepoLocks()})()
    rm = FakeRM()
    monkeypatch.setattr(server, "_repo_manager", lambda: rm)

    res = await server.autopilot_open_pr("p1")
    assert res["ok"] is True
    assert rm.calls[0]["base"] == "beta"


async def test_an_accepted_initiative_targets_the_working_line(project, monkeypatch):
    server, store, _ = project
    import asyncio
    store.save([_prop("2", status="review", category="initiative", initiative_branch="feat/x")])
    server.app.state.engine = type("E", (), {"repo_locks": RepoLocks()})()
    rm = FakeRM()
    monkeypatch.setattr(server, "_repo_manager", lambda: rm)

    await server.accept_initiative("p1", "2")
    assert rm.calls and rm.calls[0]["base"] == "beta"


async def test_no_working_line_leaves_every_pr_on_the_default_branch(project, monkeypatch):
    server, store, _ = project
    import asyncio, glyph.improve.pr as prmod
    await server.app.state.db.set_autopilot("p1", work_branch="")
    store.save([_prop("1")])
    seen = {}

    async def fake_pr(rm, repo, prop, *, run_command, base_branch=""):
        seen["base"] = base_branch
        return {"ok": True, "pr_url": "https://gh/pr/9"}
    monkeypatch.setattr(prmod, "open_fix_pr", fake_pr)
    monkeypatch.setattr(server, "_repo_manager", lambda: object())
    # Both calls below reach `app.state.engine.repo_locks`, so the engine goes up here rather than
    # between them — the first call used to run on whatever engine an earlier test had left on
    # the process-global app.state. Through monkeypatch, so this one does not leak onward either.
    monkeypatch.setattr(server.app.state, "engine",
                        type("E", (), {"repo_locks": RepoLocks()})(), raising=False)
    await server.open_proposal_pr("p1", "1")
    assert seen["base"] == ""

    rm = FakeRM()
    monkeypatch.setattr(server, "_repo_manager", lambda: rm)
    await server.autopilot_open_pr("p1")
    assert rm.calls[0]["base"] is None
