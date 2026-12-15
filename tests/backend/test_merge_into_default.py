"""Merge a branch into the default branch from the Changes tab.

Two routes, chosen by whether Glyph manages the repository on GitHub:
- local: fast-forward the default branch to the branch WITHOUT touching the checkout
  (`git fetch . <branch>:<default>`), and refuse — changing nothing — when it cannot fast-forward;
- github: push → open (or reuse) a PR into the default branch → merge it, held to the repository's
  autonomy dial.

Local tests use real git in tmp_path; GitHub tests use a fake RepoManager. Nothing here touches a
real repository or the network.
"""
import os
import subprocess
from types import SimpleNamespace

import pytest

from glyph.improve.deliver import merge_offer, merge_locally, merge_on_github


async def run_command(argv, cwd):
    """server.py::_run_command's contract: stdout only, the exit code dropped."""
    return subprocess.run(argv, cwd=cwd, capture_output=True, text=True).stdout


def _sh(*argv, cwd=None):
    return subprocess.run(argv, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def _repo(path):
    path.mkdir(parents=True, exist_ok=True)
    _sh("git", "init", "-q", "-b", "master", str(path))
    for key, value in (("user.email", "t@t"), ("user.name", "t"), ("commit.gpgsign", "false")):
        _sh("git", "config", key, value, cwd=str(path))
    _commit(path, "base.txt", "base")
    return path


def _commit(path, name, message):
    (path / name).write_text(message + "\n")
    _sh("git", "add", name, cwd=str(path))
    _sh("git", "commit", "-qm", message, cwd=str(path))


def _sha(path, ref):
    return _sh("git", "rev-parse", ref, cwd=str(path))


def _on_feature(tmp_path, n=2):
    repo = _repo(tmp_path / "r")
    _sh("git", "checkout", "-qb", "feature", cwd=str(repo))
    for i in range(n):
        _commit(repo, f"f{i}.txt", f"feature {i}")
    return repo


# ---- the offer ---------------------------------------------------------------------------------

async def test_a_local_branch_ahead_of_master_is_offered_a_local_merge(tmp_path):
    repo = _on_feature(tmp_path, n=2)
    offer = await merge_offer(str(repo), None, run_command=run_command)
    assert offer == {"branch": "feature", "sha": _sha(repo, "feature"), "default_branch": "master",
                     "is_work_line": False, "ahead": 2, "route": "local", "allowed": True,
                     "reason": "", "own_branch": False}


async def test_no_offer_on_the_default_branch(tmp_path):
    repo = _repo(tmp_path / "r")
    assert await merge_offer(str(repo), None, run_command=run_command) is None


async def test_no_offer_on_the_projects_work_line(tmp_path):
    repo = _on_feature(tmp_path)
    assert await merge_offer(str(repo), None, run_command=run_command,
                             work_branch="feature") is None


async def test_no_offer_when_the_branch_has_nothing_the_default_lacks(tmp_path):
    repo = _repo(tmp_path / "r")
    _sh("git", "checkout", "-qb", "feature", cwd=str(repo))
    assert await merge_offer(str(repo), None, run_command=run_command) is None


async def test_a_default_that_moved_on_is_offered_but_not_allowed(tmp_path):
    repo = _on_feature(tmp_path)
    _sh("git", "checkout", "-q", "master", cwd=str(repo))
    _commit(repo, "m.txt", "master moved")
    _sh("git", "checkout", "-q", "feature", cwd=str(repo))
    offer = await merge_offer(str(repo), None, run_command=run_command)
    assert offer["route"] == "local" and offer["allowed"] is False
    assert "master has moved on since feature branched off" in offer["reason"]
    assert "ask Glyph in a conversation to merge them" in offer["reason"]


async def test_a_github_repo_is_offered_the_pull_request_route(tmp_path):
    repo = _on_feature(tmp_path)
    gh = {"slug": "o/r", "default_branch": "master", "autonomy_level": "propose",
          "local_path": str(repo)}
    offer = await merge_offer(str(repo), gh, run_command=run_command)
    assert offer["route"] == "github" and offer["allowed"] is True


async def test_a_manual_repo_is_offered_but_refused_with_the_reason(tmp_path):
    repo = _on_feature(tmp_path)
    gh = {"slug": "o/r", "default_branch": "master", "autonomy_level": "manual",
          "local_path": str(repo)}
    offer = await merge_offer(str(repo), gh, run_command=run_command)
    assert offer["route"] == "github" and offer["allowed"] is False
    assert "Manual" in offer["reason"]


# ---- the local merge ---------------------------------------------------------------------------

async def test_the_local_merge_fast_forwards_master_and_leaves_the_checkout_alone(tmp_path):
    repo = _on_feature(tmp_path, n=2)
    (repo / "wip.txt").write_text("uncommitted\n")          # the person's work in progress
    feature = _sha(repo, "feature")
    res = await merge_locally(str(repo), "feature", "master", run_command=run_command)
    assert res["ok"] is True, res
    assert _sha(repo, "master") == feature
    assert _sh("git", "rev-parse", "--abbrev-ref", "HEAD", cwd=str(repo)) == "feature"
    assert (repo / "wip.txt").read_text() == "uncommitted\n"
    assert await merge_offer(str(repo), None, run_command=run_command) is None


async def test_the_local_merge_refuses_and_changes_nothing_when_master_moved_on(tmp_path):
    repo = _on_feature(tmp_path)
    _sh("git", "checkout", "-q", "master", cwd=str(repo))
    _commit(repo, "m.txt", "master moved")
    _sh("git", "checkout", "-q", "feature", cwd=str(repo))
    before = _sha(repo, "master")
    res = await merge_locally(str(repo), "feature", "master", run_command=run_command)
    assert res["ok"] is False
    assert "master has moved on since feature branched off" in res["error"]
    assert _sha(repo, "master") == before


async def test_the_local_merge_refuses_a_default_checked_out_in_another_worktree(tmp_path):
    repo = _on_feature(tmp_path)
    _sh("git", "worktree", "add", "-q", str(tmp_path / "wt"), "master", cwd=str(repo))
    before = _sha(repo, "master")
    res = await merge_locally(str(repo), "feature", "master", run_command=run_command)
    assert res["ok"] is False and "checked out" in res["error"]
    assert _sha(repo, "master") == before


async def test_the_local_merge_refuses_a_branch_that_is_no_longer_checked_out(tmp_path):
    """The row was drawn from `feature`; if the checkout moved since, the press is about a branch
    the person is no longer looking at."""
    repo = _on_feature(tmp_path)
    _sh("git", "checkout", "-qb", "other", cwd=str(repo))
    res = await merge_locally(str(repo), "feature", "master", run_command=run_command)
    assert res["ok"] is False and "other" in res["error"]


# ---- the GitHub route --------------------------------------------------------------------------

class FakeManager:
    def __init__(self, *, existing=None, base="master", merge_ok=True, settings=None, pr=None):
        self.calls = []
        self.pr = pr or {}
        self.existing = existing
        self.base = base
        self.merge_ok = merge_ok
        self.settings = settings

    async def push(self, slug, branch=None):
        self.calls.append(("push", branch))
        return {"ok": True, "slug": slug, "branch": branch}

    async def find_pr_for_branch(self, slug, branch):
        self.calls.append(("find", branch))
        pulls = [self.existing] if self.existing else []
        return {"ok": True, "pulls": pulls}

    async def open_pr(self, slug, title, body, base=None, head=None, labels=None):
        self.calls.append(("open_pr", base, head))
        return {"ok": True, "pr_url": "https://github.com/o/r/pull/7"}

    async def pr_merge_facts(self, slug, number):
        self.calls.append(("facts", number))
        return {"ok": True, "pr": {"number": number, "state": "OPEN", "mergeable": "UNKNOWN",
                                   "baseRefName": self.base, "headRefName": "feature", **self.pr}}

    async def merge_settings(self, slug):
        return self.settings

    async def merge_pr(self, slug, number, strategy="squash", delete_branch=True):
        self.calls.append(("merge", number, strategy, delete_branch))
        return {"ok": True} if self.merge_ok else {"ok": False, "error": "it conflicts"}

    async def update_local_branch(self, slug, branch):
        self.calls.append(("update", branch))
        return {"ok": True}


GH = {"slug": "o/r", "default_branch": "master", "autonomy_level": "propose", "local_path": "/x"}


async def test_github_route_pushes_opens_a_pr_into_the_default_and_merges_it():
    mgr = FakeManager()
    res = await merge_on_github(mgr, GH, "feature", "master")
    assert res["ok"] is True, res
    assert res["pr_url"] == "https://github.com/o/r/pull/7" and res["number"] == 7
    names = [c[0] for c in mgr.calls]
    assert names == ["push", "find", "open_pr", "facts", "merge", "update"]
    assert ("open_pr", "master", "feature") in mgr.calls
    # A merge commit keeps the branch's own commits reachable from the default branch, so the
    # Changes tab's "N commits not in master" reads 0 afterwards; the branch is not deleted.
    assert ("merge", 7, "merge", False) in mgr.calls
    assert ("update", "master") in mgr.calls


async def test_github_route_reuses_an_open_pr_for_the_branch():
    mgr = FakeManager(existing={"number": 3, "url": "https://github.com/o/r/pull/3"})
    res = await merge_on_github(mgr, GH, "feature", "master")
    assert res["ok"] is True and res["number"] == 3
    assert not any(c[0] == "open_pr" for c in mgr.calls)


async def test_github_route_refuses_an_open_pr_into_another_branch():
    mgr = FakeManager(existing={"number": 3, "url": "https://github.com/o/r/pull/3"}, base="beta")
    res = await merge_on_github(mgr, GH, "feature", "master")
    assert res["ok"] is False and "beta" in res["error"]
    assert not any(c[0] == "merge" for c in mgr.calls)


async def test_github_route_respects_the_repos_allowed_merge_methods():
    mgr = FakeManager(settings={"mergeCommitAllowed": False, "squashMergeAllowed": True})
    res = await merge_on_github(mgr, GH, "feature", "master")
    assert res["ok"] is True
    assert ("merge", 7, "squash", False) in mgr.calls


async def test_github_route_reports_a_merge_github_refused_with_the_pr_link():
    mgr = FakeManager(merge_ok=False)
    res = await merge_on_github(mgr, GH, "feature", "master")
    assert res["ok"] is False and "it conflicts" in res["error"]
    assert res["pr_url"] == "https://github.com/o/r/pull/7"


async def test_github_route_refused_by_policy_does_nothing():
    mgr = FakeManager()
    res = await merge_on_github(mgr, {**GH, "autonomy_level": "manual"}, "feature", "master")
    assert res["ok"] is False and "Manual" in res["error"]
    assert mgr.calls == []


# ---- the endpoints -----------------------------------------------------------------------------

async def _setup(tmp_path, root):
    from glyph import server
    from glyph.persistence.db import Database
    from glyph.agent.locks import RepoLocks
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    server.app.state.db = db
    server.app.state.engine = SimpleNamespace(repo_locks=RepoLocks())
    await db.create_project("p1", "P")
    await db.create_part("p1", "api", root)
    return server, db


async def test_status_carries_the_merge_offer(tmp_path):
    repo = _on_feature(tmp_path, n=1)
    server, _db = await _setup(tmp_path, str(repo))
    res = await server.source_control_status("p1")
    row = res["repos"][0]
    assert row["merge"]["route"] == "local" and row["merge"]["ahead"] == 1
    assert row["merge"]["default_branch"] == "master"


async def test_status_has_no_offer_on_the_projects_work_line(tmp_path):
    repo = _on_feature(tmp_path, n=1)
    server, db = await _setup(tmp_path, str(repo))
    await db.set_autopilot("p1", work_branch="feature")
    res = await server.source_control_status("p1")
    assert res["repos"][0]["merge"] is None


async def test_merge_endpoint_fast_forwards_locally(tmp_path):
    repo = _on_feature(tmp_path, n=1)
    server, _db = await _setup(tmp_path, str(repo))
    res = await server.source_control_merge(
        "p1", server.SourceControlMerge(root=str(repo), branch="feature",
                                        sha=_sha(repo, "feature")))
    assert res["ok"] is True and res["route"] == "local", res
    assert _sha(repo, "master") == _sha(repo, "feature")


async def test_merge_endpoint_refuses_a_folder_outside_the_project(tmp_path):
    repo = _on_feature(tmp_path, n=1)
    server, _db = await _setup(tmp_path, str(repo))
    res = await server.source_control_merge(
        "p1", server.SourceControlMerge(root=str(tmp_path / "elsewhere"), branch="feature",
                                        sha="x"))
    assert res["ok"] is False and "this project" in res["error"]


async def test_merge_endpoint_takes_the_github_route_for_a_managed_repo(tmp_path, monkeypatch):
    repo = _on_feature(tmp_path, n=1)
    server, db = await _setup(tmp_path, str(repo))
    await db.add_github_repo("o/r", "https://github.com/o/r", str(repo), "master",
                             "gated_pr", "p1", "propose")
    mgr = FakeManager()
    monkeypatch.setattr(server, "_repo_manager", lambda: mgr)
    before = _sha(repo, "master")
    res = await server.source_control_merge(
        "p1", server.SourceControlMerge(root=str(repo), branch="feature",
                                        sha=_sha(repo, "feature")))
    assert res["ok"] is True and res["route"] == "github", res
    assert res["pr_url"] == "https://github.com/o/r/pull/7"
    assert _sha(repo, "master") == before            # the local ff path was NOT taken


# ---- RepoManager.update_local_branch, against real git and a bare remote on disk ---------------

async def test_update_local_branch_fast_forwards_without_touching_the_checkout(tmp_path):
    from glyph.github.manager import RepoManager
    bare = tmp_path / "remote.git"
    _sh("git", "init", "-q", "--bare", "-b", "master", str(bare))
    repo = _repo(tmp_path / "r")
    _sh("git", "remote", "add", "origin", str(bare), cwd=str(repo))
    _sh("git", "push", "-q", "origin", "master", cwd=str(repo))
    # Someone else's merge lands on origin/master.
    other = tmp_path / "other"
    _sh("git", "clone", "-q", str(bare), str(other))
    for key, value in (("user.email", "t@t"), ("user.name", "t"), ("commit.gpgsign", "false")):
        _sh("git", "config", key, value, cwd=str(other))
    _commit(other, "merged.txt", "merged on GitHub")
    _sh("git", "push", "-q", "origin", "master", cwd=str(other))
    _sh("git", "checkout", "-qb", "feature", cwd=str(repo))
    (repo / "wip.txt").write_text("uncommitted\n")

    class DB:
        async def get_github_repo(self, slug):
            return {"slug": slug, "local_path": str(repo), "url": "https://github.com/o/r"}

    mgr = RepoManager(DB(), lambda: "", str(tmp_path / "ws"))
    res = await mgr.update_local_branch("o/r", "master")
    assert res["ok"] is True, res
    assert _sha(repo, "master") == _sha(other, "master")
    assert _sh("git", "rev-parse", "--abbrev-ref", "HEAD", cwd=str(repo)) == "feature"
    assert (repo / "wip.txt").read_text() == "uncommitted\n"


# ---- review fixes (9/10) -----------------------------------------------------------------------

def _work_line_topology(tmp_path):
    """main <- beta (the project's work line, 5 commits) <- improve/fix-1 (1 commit)."""
    repo = _repo(tmp_path / "r")
    _sh("git", "branch", "-m", "master", "main", cwd=str(repo))
    _sh("git", "checkout", "-qb", "beta", cwd=str(repo))
    for i in range(5):
        _commit(repo, f"b{i}.txt", f"beta {i}")
    _sh("git", "checkout", "-qb", "improve/fix-1", cwd=str(repo))
    _commit(repo, "fix.txt", "the fix")
    return repo


async def test_a_branch_cut_from_the_work_line_merges_into_the_work_line_not_main(tmp_path):
    repo = _work_line_topology(tmp_path)
    offer = await merge_offer(str(repo), None, run_command=run_command, work_branch="beta")
    assert offer["default_branch"] == "beta" and offer["ahead"] == 1 and offer["is_work_line"]
    main_before = _sha(repo, "main")
    res = await merge_locally(str(repo), offer["branch"], offer["default_branch"],
                              run_command=run_command)
    assert res["ok"] is True, res
    assert _sha(repo, "beta") == _sha(repo, "improve/fix-1")
    assert _sha(repo, "main") == main_before                      # production untouched


async def test_the_github_route_opens_its_pr_into_the_work_line(tmp_path, monkeypatch):
    repo = _work_line_topology(tmp_path)
    server, db = await _setup(tmp_path, str(repo))
    await db.set_autopilot("p1", work_branch="beta")
    await db.add_github_repo("o/r", "https://github.com/o/r", str(repo), "main",
                             "gated_pr", "p1", "propose")
    mgr = FakeManager(base="beta")
    monkeypatch.setattr(server, "_repo_manager", lambda: mgr)
    row = (await server.source_control_status("p1"))["repos"][0]["merge"]
    assert row["default_branch"] == "beta" and row["route"] == "github"
    assert row["own_branch"] is True                  # improve/fix-*: its remote copy may be forced
    res = await server.source_control_merge(
        "p1", server.SourceControlMerge(root=str(repo), branch="improve/fix-1", sha=row["sha"]))
    assert res["ok"] is True, res
    assert ("open_pr", "beta", "improve/fix-1") in mgr.calls


async def test_on_github_ahead_is_counted_against_origin_first(tmp_path):
    """A stale local default inflated the count: origin/master already holds the first commit."""
    repo = _on_feature(tmp_path, n=2)
    first = _sh("git", "rev-list", "--reverse", "master..feature", cwd=str(repo)).splitlines()[0]
    _sh("git", "update-ref", "refs/remotes/origin/master", first, cwd=str(repo))
    gh = {"slug": "o/r", "default_branch": "master", "autonomy_level": "propose"}
    assert (await merge_offer(str(repo), gh, run_command=run_command))["ahead"] == 1
    assert (await merge_offer(str(repo), None, run_command=run_command))["ahead"] == 2


async def test_a_squash_merge_says_the_branch_will_still_be_listed():
    mgr = FakeManager(settings={"mergeCommitAllowed": False, "squashMergeAllowed": True})
    res = await merge_on_github(mgr, GH, "feature", "master")
    assert res["ok"] is True
    assert res["note"].startswith("merged as a squash — feature's own commits stay outside master, "
                                  "so it will still be listed here")


async def test_a_merge_commit_has_no_note():
    res = await merge_on_github(FakeManager(), GH, "feature", "master")
    assert res["ok"] is True and res["note"] == ""


async def test_a_draft_pr_is_refused_even_while_github_says_unknown():
    mgr = FakeManager(existing={"number": 3, "url": "https://github.com/o/r/pull/3"},
                      pr={"isDraft": True})
    res = await merge_on_github(mgr, GH, "feature", "master")
    assert res["ok"] is False and "draft" in res["error"]
    assert not any(c[0] == "merge" for c in mgr.calls)


async def test_the_route_refuses_when_the_branch_moved_since_it_was_shown(tmp_path):
    repo = _on_feature(tmp_path, n=1)
    server, _db = await _setup(tmp_path, str(repo))
    shown = _sha(repo, "feature")
    _commit(repo, "late.txt", "landed after the poll")
    before = _sha(repo, "master")
    res = await server.source_control_merge(
        "p1", server.SourceControlMerge(root=str(repo), branch="feature", sha=shown))
    assert res["ok"] is False and "new commits" in res["error"]
    assert _sha(repo, "master") == before


async def test_the_route_refuses_a_request_naming_no_branch(tmp_path):
    repo = _on_feature(tmp_path, n=1)
    server, _db = await _setup(tmp_path, str(repo))
    before = _sha(repo, "master")
    res = await server.source_control_merge("p1", server.SourceControlMerge(root=str(repo)))
    assert res["ok"] is False and "no branch" in res["error"]
    assert _sha(repo, "master") == before
