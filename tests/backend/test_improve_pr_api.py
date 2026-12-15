import asyncio

import pytest

from glyph.persistence.db import Database
from glyph.knowledge.improve import Proposal, ProposalStore
from glyph.agent.locks import RepoLocks


def _prop(pid, status="delivered", source=None):
    return Proposal(id=pid, category="bugfix", area="a.py", title="t", rationale="r", planned_change="c",
                    tier="verifiable",
                    source=source or {"base_ref": "b", "orig_branch": "main", "fix_branch": "improve/x"},
                    est_risk="low", status=status)


@pytest.mark.asyncio
async def test_get_improve_reports_github_flag(tmp_path, monkeypatch):
    from glyph import server
    pdir = tmp_path / "app" / "p1"; pdir.mkdir(parents=True)
    db = await Database.connect(str(tmp_path / "db.sqlite")); await db.create_project("p1", "P")
    server.app.state.db = db
    monkeypatch.setattr(server, "project_dir", lambda pid: str(tmp_path / "app" / pid))

    assert (await server.get_improve("p1"))["github"] is False
    await db.add_github_repo("acme/app", "url", str(tmp_path / "code"), "main", project_id="p1")
    assert (await server.get_improve("p1"))["github"] is True


@pytest.mark.asyncio
async def test_open_pr_endpoint_marks_pr_open(tmp_path, monkeypatch):
    from glyph import server
    import glyph.improve.pr as prmod
    pdir = tmp_path / "app" / "p1"; pdir.mkdir(parents=True)
    ProposalStore(str(pdir)).save([_prop("1")])
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P", root_dir=str(tmp_path / "code"))   # project root == the clone
    server.app.state.db = db
    server.app.state.engine = type("E", (), {"repo_locks": RepoLocks()})()
    monkeypatch.setattr(server, "project_dir", lambda pid: str(tmp_path / "app" / pid))

    async def fake_repo(pid, root=""):
        return {"slug": "acme/app", "local_path": str(tmp_path / "code"), "default_branch": "main"}
    monkeypatch.setattr(server, "_github_repo_for_project", fake_repo)
    monkeypatch.setattr(server, "_repo_manager", lambda: object())

    async def fake_pr(rm, repo, prop, *, run_command, base_branch=""):
        return {"ok": True, "pr_url": "https://gh/pr/9"}
    monkeypatch.setattr(prmod, "open_fix_pr", fake_pr)

    res = await server.open_proposal_pr("p1", "1")
    assert res["ok"] is True and res["pr_url"] == "https://gh/pr/9"
    loaded = ProposalStore(str(pdir)).load()[0]
    assert loaded.status == "pr_open" and loaded.source["pr_url"] == "https://gh/pr/9"


@pytest.mark.asyncio
async def test_open_pr_rejects_non_github_project(tmp_path, monkeypatch):
    from glyph import server
    pdir = tmp_path / "app" / "p1"; pdir.mkdir(parents=True)
    ProposalStore(str(pdir)).save([_prop("1")])
    # A project that HAS a directory but is not a github repo — which is what this test's name
    # says. It used to be created with no root_dir at all, conflating two different refusals; the
    # repo check now runs after the directory is resolved, so that setup answered "no project
    # directory", which was the more accurate of the two.
    (tmp_path / "code").mkdir()
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P", root_dir=str(tmp_path / "code"))
    server.app.state.db = db
    monkeypatch.setattr(server, "project_dir", lambda pid: str(tmp_path / "app" / pid))

    async def no_repo(pid, root=""):
        return None
    monkeypatch.setattr(server, "_github_repo_for_project", no_repo)

    res = await server.open_proposal_pr("p1", "1")
    assert res["ok"] is False and "github" in res["error"]
    assert ProposalStore(str(pdir)).load()[0].status == "delivered"   # unchanged


@pytest.mark.asyncio
async def test_open_pr_rejects_when_root_is_not_the_clone(tmp_path, monkeypatch):
    from glyph import server
    pdir = tmp_path / "app" / "p1"; pdir.mkdir(parents=True)
    ProposalStore(str(pdir)).save([_prop("1")])
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P", root_dir=str(tmp_path / "elsewhere"))   # NOT the clone path
    server.app.state.db = db
    monkeypatch.setattr(server, "project_dir", lambda pid: str(tmp_path / "app" / pid))

    async def fake_repo(pid, root=""):
        return {"slug": "acme/app", "local_path": str(tmp_path / "code"), "default_branch": "main"}
    monkeypatch.setattr(server, "_github_repo_for_project", fake_repo)

    res = await server.open_proposal_pr("p1", "1")
    assert res["ok"] is False and "clone" in res["error"]


@pytest.mark.asyncio
async def test_open_pr_refused_while_fix_in_progress(tmp_path, monkeypatch):
    from glyph import server
    pdir = tmp_path / "app" / "p1"; pdir.mkdir(parents=True)
    ProposalStore(str(pdir)).save([_prop("1"), _prop("2", status="in_progress")])
    db = await Database.connect(str(tmp_path / "db.sqlite")); await db.create_project("p1", "P")
    server.app.state.db = db
    monkeypatch.setattr(server, "project_dir", lambda pid: str(tmp_path / "app" / pid))
    res = await server.open_proposal_pr("p1", "1")
    assert res["ok"] is False and "running" in res["error"]


# --- merging the PR from inside Glyph ------------------------------------------------------------

def _pr_open(pid="1", url="https://github.com/acme/app/pull/72"):
    return _prop(pid, status="pr_open",
                 source={"base_ref": "b", "orig_branch": "main", "fix_branch": "improve/x",
                         "pr_url": url})


class _RM:
    def __init__(self, ok=True, error=""):
        self.ok, self.error = ok, error
        self.merged = None
        self.synced = []

    async def merge_pr(self, slug, number, strategy="squash", delete_branch=True):
        self.merged = (slug, number, strategy)
        return {"ok": True, "number": number} if self.ok else {"ok": False, "error": self.error}

    async def sync(self, slug):
        self.synced.append(slug)
        return {"ok": True}


async def _setup(tmp_path, monkeypatch, proposals, rm):
    from glyph import server
    pdir = tmp_path / "app" / "p1"; pdir.mkdir(parents=True)
    ProposalStore(str(pdir)).save(proposals)
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P", root_dir=str(tmp_path / "code"))
    server.app.state.db = db
    monkeypatch.setattr(server, "project_dir", lambda pid: str(tmp_path / "app" / pid))

    async def fake_repo(pid, root=""):
        return {"slug": "acme/app", "local_path": str(tmp_path / "code"), "default_branch": "main"}
    monkeypatch.setattr(server, "_github_repo_for_project", fake_repo)
    monkeypatch.setattr(server, "_repo_manager", lambda: rm)
    return server, str(pdir)


@pytest.mark.asyncio
async def test_merge_pr_endpoint_marks_merged(tmp_path, monkeypatch):
    rm = _RM()
    server, pdir = await _setup(tmp_path, monkeypatch, [_pr_open()], rm)
    res = await server.merge_proposal_pr("p1", "1", server.MergePr())
    assert res["ok"] is True
    assert rm.merged == ("acme/app", 72, "squash")
    assert ProposalStore(pdir).load()[0].status == "merged"


@pytest.mark.asyncio
async def test_merge_pr_syncs_the_local_clone_afterwards(tmp_path, monkeypatch):
    """The merge happened on GitHub, so the clone is now behind. The next fix branches FROM this
    clone — leaving it stale would build the next fix on code that no longer matches the default
    branch, and the merge after that gets to resolve the conflict."""
    rm = _RM()
    server, _ = await _setup(tmp_path, monkeypatch, [_pr_open()], rm)
    res = await server.merge_proposal_pr("p1", "1", server.MergePr())
    assert rm.synced == ["acme/app"] and res["synced"] is True


@pytest.mark.asyncio
async def test_merge_pr_refuses_a_proposal_with_no_open_pr(tmp_path, monkeypatch):
    rm = _RM()
    server, pdir = await _setup(tmp_path, monkeypatch, [_prop("1")], rm)   # delivered, not pr_open
    res = await server.merge_proposal_pr("p1", "1", server.MergePr())
    assert res["ok"] is False and "PR" in res["error"]
    assert rm.merged is None
    assert ProposalStore(pdir).load()[0].status == "delivered"


@pytest.mark.asyncio
async def test_merge_pr_refuses_a_pr_url_it_cannot_read_a_number_from(tmp_path, monkeypatch):
    rm = _RM()
    server, _ = await _setup(tmp_path, monkeypatch, [_pr_open(url="https://gh/whatever")], rm)
    res = await server.merge_proposal_pr("p1", "1", server.MergePr())
    assert res["ok"] is False and rm.merged is None


@pytest.mark.asyncio
async def test_merge_pr_leaves_the_status_alone_when_github_refuses(tmp_path, monkeypatch):
    rm = _RM(ok=False, error="Pull request is not mergeable")
    server, pdir = await _setup(tmp_path, monkeypatch, [_pr_open()], rm)
    res = await server.merge_proposal_pr("p1", "1", server.MergePr())
    assert res["ok"] is False and "not mergeable" in res["error"]
    assert ProposalStore(pdir).load()[0].status == "pr_open"   # still open — nothing was lost
    assert rm.synced == []


@pytest.mark.asyncio
async def test_merge_pr_passes_the_requested_strategy(tmp_path, monkeypatch):
    rm = _RM()
    server, _ = await _setup(tmp_path, monkeypatch, [_pr_open()], rm)
    await server.merge_proposal_pr("p1", "1", server.MergePr(strategy="rebase"))
    assert rm.merged[2] == "rebase"


@pytest.mark.asyncio
async def test_merge_pr_still_reports_success_if_the_sync_fails(tmp_path, monkeypatch):
    """The merge landed on GitHub — that is the irreversible part and it is done. A clone that could
    not be refreshed is worth saying, not worth calling the merge a failure over."""
    class NoSync(_RM):
        async def sync(self, slug):
            return {"ok": False, "error": "dirty tree"}
    rm = NoSync()
    server, pdir = await _setup(tmp_path, monkeypatch, [_pr_open()], rm)
    res = await server.merge_proposal_pr("p1", "1", server.MergePr())
    assert res["ok"] is True and res["synced"] is False
    assert ProposalStore(pdir).load()[0].status == "merged"
