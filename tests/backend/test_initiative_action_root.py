"""A Glyph project can be several repositories (its *parts*). accept_initiative, reject_initiative and
recapture_initiative all act on a built initiative's branch in ITS repository — merging/opening a PR,
deleting the branch, or capturing screenshots — and must do it in the repository the initiative is
actually about, not the project's default root_dir. Mirrors test_improve_proposal_root.py's coverage
of the sibling fix/merge/PR endpoints: on a multi-part project, an initiative that doesn't name its
part must be REFUSED rather than guessed at."""
import asyncio

import pytest

from glyph.persistence.db import Database
from glyph.knowledge.improve import Proposal, ProposalStore
from glyph.agent.locks import RepoLocks


def _init_prop(pid, part="", status="review", branch="initiative/1"):
    return Proposal(id=pid, category="initiative", area="", title="Add live chat", rationale="r",
                    planned_change="c", tier="subjective",
                    source={"initiative_branch": branch}, est_risk="low", status=status, part=part)


async def _multi_part_project(tmp_path, monkeypatch, server):
    pdir = tmp_path / "app" / "p1"; pdir.mkdir(parents=True)
    api_root = tmp_path / "api"; api_root.mkdir()
    web_root = tmp_path / "web"; web_root.mkdir()
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P")
    await db.create_part("p1", "api", str(api_root))
    await db.create_part("p1", "web", str(web_root))
    server.app.state.db = db
    monkeypatch.setattr(server, "project_dir", lambda pid: str(pdir))
    return db, str(pdir), str(api_root), str(web_root)


class _FakeRepoManager:
    def __init__(self):
        self.calls = []

    async def push_and_open_pr(self, slug, branch, *, title, body, base=None):
        self.calls.append((slug, branch))
        return {"ok": True, "pr_url": "https://gh/pr/1"}


# ---- accept_initiative -------------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_accept_opens_the_pr_from_the_named_parts_directory(tmp_path, monkeypatch):
    from glyph import server
    db, pdir, api_root, web_root = await _multi_part_project(tmp_path, monkeypatch, server)
    ProposalStore(pdir).save([_init_prop("1", part="web")])
    server.app.state.engine = type("E", (), {"repo_locks": RepoLocks()})()

    seen_root = []
    async def fake_repo(pid, root=""):
        seen_root.append(root)
        return {"slug": "acme/web", "local_path": web_root, "default_branch": "main"}
    monkeypatch.setattr(server, "_github_repo_for_project", fake_repo)
    rm = _FakeRepoManager()
    monkeypatch.setattr(server, "_repo_manager", lambda: rm)

    res = await server.accept_initiative("p1", "1")
    assert res["ok"] is True and res["pr_url"] == "https://gh/pr/1"
    assert seen_root == [web_root]                        # resolved the NAMED part, not api (the default)
    assert rm.calls == [("acme/web", "initiative/1")]
    assert ProposalStore(pdir).load()[0].status == "accepted"


@pytest.mark.asyncio
async def test_accept_refuses_an_initiative_that_does_not_name_a_part(tmp_path, monkeypatch):
    from glyph import server
    db, pdir, api_root, web_root = await _multi_part_project(tmp_path, monkeypatch, server)
    ProposalStore(pdir).save([_init_prop("1", part="")])
    server.app.state.engine = type("E", (), {"repo_locks": RepoLocks()})()

    async def fake_repo(pid, root=""):
        raise AssertionError("must not touch any checkout when the part is unknown")
    monkeypatch.setattr(server, "_github_repo_for_project", fake_repo)

    res = await server.accept_initiative("p1", "1")
    assert res["ok"] is False
    assert "repository" in res["error"] and "scan" in res["error"]
    assert ProposalStore(pdir).load()[0].status == "review"       # unchanged


@pytest.mark.asyncio
async def test_accept_still_refuses_a_non_review_initiative_before_touching_git(tmp_path, monkeypatch):
    """The existing status guard must still run BEFORE any repository is resolved — the ordinary
    'no such initiative' / 'not awaiting review' refusals are unrelated to parts."""
    from glyph import server
    db, pdir, api_root, web_root = await _multi_part_project(tmp_path, monkeypatch, server)
    ProposalStore(pdir).save([_init_prop("1", part="web", status="proposed")])
    server.app.state.engine = type("E", (), {"repo_locks": RepoLocks()})()

    async def fake_repo(pid, root=""):
        raise AssertionError("must not resolve a repository before the status check")
    monkeypatch.setattr(server, "_github_repo_for_project", fake_repo)

    res = await server.accept_initiative("p1", "1")
    assert res["ok"] is False and "awaiting review" in res["error"]


# ---- reject_initiative --------------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_reject_deletes_the_branch_in_the_named_parts_directory(tmp_path, monkeypatch):
    from glyph import server
    import glyph.improve.merge as mergemod
    db, pdir, api_root, web_root = await _multi_part_project(tmp_path, monkeypatch, server)
    ProposalStore(pdir).save([_init_prop("1", part="web")])
    server.app.state.engine = type("E", (), {"repo_locks": RepoLocks()})()

    seen = {}
    async def fake_delete(working_dir, branch, *, run_command):
        seen["root"] = working_dir
        seen["branch"] = branch
        return {"ok": True}
    monkeypatch.setattr(mergemod, "delete_branch", fake_delete)

    res = await server.reject_initiative("p1", "1")
    assert res["ok"] is True and res["branch_deleted"] is True
    assert seen == {"root": web_root, "branch": "initiative/1"}
    assert ProposalStore(pdir).load()[0].status == "rejected"


@pytest.mark.asyncio
async def test_reject_refuses_an_initiative_that_does_not_name_a_part_when_it_has_a_branch(tmp_path, monkeypatch):
    from glyph import server
    import glyph.improve.merge as mergemod
    db, pdir, api_root, web_root = await _multi_part_project(tmp_path, monkeypatch, server)
    ProposalStore(pdir).save([_init_prop("1", part="")])
    server.app.state.engine = type("E", (), {"repo_locks": RepoLocks()})()

    async def fake_delete(working_dir, branch, *, run_command):
        raise AssertionError("must not touch any checkout when the part is unknown")
    monkeypatch.setattr(mergemod, "delete_branch", fake_delete)

    res = await server.reject_initiative("p1", "1")
    assert res["ok"] is False
    assert "repository" in res["error"] and "scan" in res["error"]
    assert ProposalStore(pdir).load()[0].status == "review"       # unchanged — never marked rejected


@pytest.mark.asyncio
async def test_reject_with_no_branch_never_needs_to_resolve_a_repository(tmp_path, monkeypatch):
    """No branch was ever recorded (e.g. the build never got that far) — there is nothing to delete,
    so this must succeed even for an initiative with no part on a multi-part project. Resolving a
    repository it doesn't need would turn a harmless reject into a spurious refusal."""
    from glyph import server
    db, pdir, api_root, web_root = await _multi_part_project(tmp_path, monkeypatch, server)
    ProposalStore(pdir).save([_init_prop("1", part="", branch="")])
    server.app.state.engine = type("E", (), {"repo_locks": RepoLocks()})()

    res = await server.reject_initiative("p1", "1")
    assert res["ok"] is True and res["branch_deleted"] is True   # vacuously "ok" — nothing to delete
    assert ProposalStore(pdir).load()[0].status == "rejected"


# ---- recapture_initiative -----------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_recapture_shoots_the_preview_in_the_named_parts_directory(tmp_path, monkeypatch):
    from glyph import server
    db, pdir, api_root, web_root = await _multi_part_project(tmp_path, monkeypatch, server)
    ProposalStore(pdir).save([_init_prop("1", part="web")])

    seen = {}
    async def fake_shots(project_id, root, branch, orig):
        seen["root"] = root
        return ["before", "after"]
    monkeypatch.setattr(server, "_capture_initiative_shots", fake_shots)

    res = await server.recapture_initiative("p1", "1")
    assert res["ok"] is True and res["shots"] == ["before", "after"]
    assert seen["root"] == web_root
    assert ProposalStore(pdir).load()[0].source.get("review_shots") == ["before", "after"]


@pytest.mark.asyncio
async def test_recapture_refuses_an_initiative_that_does_not_name_a_part(tmp_path, monkeypatch):
    from glyph import server
    db, pdir, api_root, web_root = await _multi_part_project(tmp_path, monkeypatch, server)
    ProposalStore(pdir).save([_init_prop("1", part="")])

    async def fake_shots(project_id, root, branch, orig):
        raise AssertionError("must not touch any checkout when the part is unknown")
    monkeypatch.setattr(server, "_capture_initiative_shots", fake_shots)

    res = await server.recapture_initiative("p1", "1")
    assert res["ok"] is False
    assert "repository" in res["error"] and "scan" in res["error"]
