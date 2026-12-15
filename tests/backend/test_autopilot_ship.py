"""Ship mode inside the shift: a passed fix goes issue → PR → merge, per item, in its own repo.

The default (`delivery='branch'`) stacks every accepted fix onto `improve/autopilot` and waits for a
person to read the pile. Ship mode closes the loop instead — and must degrade rather than stall: a
repository that was never opted in, or a PR that will not merge, falls back or hands over, and the
shift carries on to the next item."""
import asyncio

import pytest

from glyph.knowledge.improve import Proposal, ProposalStore
from glyph.persistence.db import Database
from glyph.agent.locks import RepoLocks


def _prop(pid, part="", status="delivered"):
    return Proposal(id=pid, category="dependencies", area="package.json", title=f"Fix {pid}",
                    rationale="r", planned_change="c", tier="verifiable",
                    source={"tool": "npm-audit", "rule_id": pid, "file": "package.json", "line": 1,
                            "orig_branch": "main", "fix_branch": f"improve/fix-{pid}"},
                    est_risk="low", status=status, part=part)


async def _project(tmp_path, monkeypatch, server, *, autonomy="auto"):
    pdir = tmp_path / "app" / "p1"; pdir.mkdir(parents=True)
    api_root = tmp_path / "api"; api_root.mkdir()
    web_root = tmp_path / "web"; web_root.mkdir()
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P")
    await db.create_part("p1", "api", str(api_root))
    await db.create_part("p1", "web", str(web_root))
    await db.add_github_repo("acme__api", "https://github.com/acme/api", str(api_root), "main",
                             "gated_pr", "p1", autonomy)
    await db.add_github_repo("acme__web", "https://github.com/acme/web", str(web_root), "main",
                             "gated_pr", "p1", autonomy)
    server.app.state.db = db
    server.app.state.engine = type("E", (), {"repo_locks": RepoLocks()})()
    monkeypatch.setattr(server, "project_dir", lambda pid: str(pdir))
    monkeypatch.setattr(server, "_record_outcome", lambda *a, **k: None)

    async def no_issue(*a, **k):
        return None
    monkeypatch.setattr(server, "_report_on_issue", no_issue)
    return db, str(pdir), str(api_root), str(web_root)


class FakeRepos:
    def __init__(self, merge=None):
        self._merge = merge if merge is not None else {"ok": True}
        self.merged = []

    async def merge_pr(self, slug, number, strategy="squash", delete_branch=True):
        self.merged.append((slug, number))
        return self._merge

    async def sync(self, slug):
        return {"ok": True}


def _pr_opens(monkeypatch, url="https://github.com/acme/web/pull/12"):
    async def fake_open(repo_manager, repo, proposal, *, run_command, base_branch=""):
        return {"ok": True, "pr_url": url}
    monkeypatch.setattr("glyph.improve.pr.open_fix_pr", fake_open)


@pytest.mark.asyncio
async def test_a_passed_fix_is_merged_in_its_own_repository(tmp_path, monkeypatch):
    from glyph import server
    db, pdir, api_root, web_root = await _project(tmp_path, monkeypatch, server)
    ProposalStore(pdir).save([_prop("1", part="web")])
    await db.set_autopilot("p1", delivery="ship")
    _pr_opens(monkeypatch)
    repos = FakeRepos()
    monkeypatch.setattr(server, "_repo_manager", lambda: repos)

    async def no_branch_delivery(*a, **k):
        raise AssertionError("fell back to branch delivery after a successful ship")
    monkeypatch.setattr("glyph.improve.merge.deliver_to_branch", no_branch_delivery)

    *_rest, deliver, _reclaim, _refill, _on_state, _note, _holder = server._autopilot_deps("p1", api_root)
    await deliver({"id": "1", "category": "dependencies", "part": "web"})

    assert repos.merged == [("acme__web", 12)]         # web's repo, not api (the default part)
    saved = ProposalStore(pdir).load()[0]
    assert saved.status == "merged"
    assert saved.source["pr_url"].endswith("/pull/12")


@pytest.mark.asyncio
async def test_branch_delivery_is_still_the_default(tmp_path, monkeypatch):
    from glyph import server
    db, pdir, api_root, web_root = await _project(tmp_path, monkeypatch, server)
    ProposalStore(pdir).save([_prop("1", part="web")])
    # no delivery set at all — an existing project must not start shipping because it upgraded

    def explode(*a, **k):
        raise AssertionError("opened a PR without being asked to ship")
    monkeypatch.setattr("glyph.improve.pr.open_fix_pr", explode)

    delivered_in = []
    async def fake_branch(root, proposal, *, run_command, **kw):
        delivered_in.append(root)
        return {"ok": True}
    monkeypatch.setattr("glyph.improve.merge.deliver_to_branch", fake_branch)

    *_rest, deliver, _reclaim, _refill, _on_state, _note, _holder = server._autopilot_deps("p1", api_root)
    await deliver({"id": "1", "category": "dependencies", "part": "web"})
    assert delivered_in == [web_root]                  # and still in the proposal's OWN repository


@pytest.mark.asyncio
async def test_a_repo_that_was_never_opted_in_falls_back_to_the_branch(tmp_path, monkeypatch):
    """Ship mode is the project saying what to do; `autonomy_level` is the repository saying whether
    Glyph may act outwardly on it at all. A loop that merges to a default branch must not have more
    authority over a repo than the rest of Glyph does."""
    from glyph import server
    db, pdir, api_root, web_root = await _project(tmp_path, monkeypatch, server, autonomy="propose")
    ProposalStore(pdir).save([_prop("1", part="web")])
    await db.set_autopilot("p1", delivery="ship")

    def explode(*a, **k):
        raise AssertionError("pushed to a repository that was never opted in")
    monkeypatch.setattr("glyph.improve.pr.open_fix_pr", explode)

    delivered_in = []
    async def fake_branch(root, proposal, *, run_command, **kw):
        delivered_in.append(root)
        return {"ok": True}
    monkeypatch.setattr("glyph.improve.merge.deliver_to_branch", fake_branch)

    *_rest, deliver, _reclaim, _refill, _on_state, _note, _holder = server._autopilot_deps("p1", api_root)
    await deliver({"id": "1", "category": "dependencies", "part": "web"})
    assert delivered_in == [web_root]
    assert any("auto" in line["text"] for line in server._autopilot_logs.get("p1", []))


@pytest.mark.asyncio
async def test_an_unmergeable_pr_is_left_open_and_not_pushed_twice(tmp_path, monkeypatch):
    """The commits are already on the remote. Falling back to branch delivery here would put the
    same work in two places and leave the PR looking abandoned."""
    from glyph import server
    db, pdir, api_root, web_root = await _project(tmp_path, monkeypatch, server)
    ProposalStore(pdir).save([_prop("1", part="web")])
    await db.set_autopilot("p1", delivery="ship")
    _pr_opens(monkeypatch)
    monkeypatch.setattr(server, "_repo_manager",
                        lambda: FakeRepos(merge={"ok": False, "error": "not mergeable"}))

    async def no_branch_delivery(*a, **k):
        raise AssertionError("pushed the same commits a second time")
    monkeypatch.setattr("glyph.improve.merge.deliver_to_branch", no_branch_delivery)

    *_rest, deliver, _reclaim, _refill, _on_state, _note, _holder = server._autopilot_deps("p1", api_root)
    await deliver({"id": "1", "category": "dependencies", "part": "web"})

    saved = ProposalStore(pdir).load()[0]
    assert saved.status == "pr_open"
    assert saved.source["pr_url"].endswith("/pull/12")
    assert "not mergeable" in saved.source["manual_reason"]


@pytest.mark.asyncio
async def test_a_pr_that_could_not_be_opened_falls_back_to_the_branch(tmp_path, monkeypatch):
    """Nothing was pushed, so the branch is still a perfectly good place for the work."""
    from glyph import server
    db, pdir, api_root, web_root = await _project(tmp_path, monkeypatch, server)
    ProposalStore(pdir).save([_prop("1", part="web")])
    await db.set_autopilot("p1", delivery="ship")

    async def fails(repo_manager, repo, proposal, *, run_command, base_branch=""):
        return {"ok": False, "error": "working tree not clean"}
    monkeypatch.setattr("glyph.improve.pr.open_fix_pr", fails)
    monkeypatch.setattr(server, "_repo_manager", lambda: FakeRepos())

    delivered_in = []
    async def fake_branch(root, proposal, *, run_command, **kw):
        delivered_in.append(root)
        return {"ok": True}
    monkeypatch.setattr("glyph.improve.merge.deliver_to_branch", fake_branch)

    *_rest, deliver, _reclaim, _refill, _on_state, _note, _holder = server._autopilot_deps("p1", api_root)
    await deliver({"id": "1", "category": "dependencies", "part": "web"})
    assert delivered_in == [web_root]


@pytest.mark.asyncio
async def test_an_item_that_names_no_repository_is_skipped_not_guessed(tmp_path, monkeypatch):
    """Working it in the default part would commit to the wrong checkout, invisibly."""
    from glyph import server
    db, pdir, api_root, web_root = await _project(tmp_path, monkeypatch, server)
    ProposalStore(pdir).save([_prop("1", part="")])

    async def no_branch_delivery(*a, **k):
        raise AssertionError("delivered an item that doesn't say which repository it belongs to")
    monkeypatch.setattr("glyph.improve.merge.deliver_to_branch", no_branch_delivery)

    *_rest, deliver, _reclaim, _refill, _on_state, _note, _holder = server._autopilot_deps("p1", api_root)
    await deliver({"id": "1", "category": "dependencies", "part": ""})
    assert "no repository recorded" in ProposalStore(pdir).load()[0].source["deliver_blocked"]


class RecordingRepos:
    """Records which repository each issue call was made against."""

    def __init__(self):
        self.calls = []

    async def list_issues(self, slug, state):
        self.calls.append(("list", slug))
        return {"ok": True, "issues": []}

    async def is_public(self, slug):
        return False                      # private tracker → a dependency finding may be filed

    async def create_issue(self, slug, title, body, labels=None):
        self.calls.append(("create", slug))
        # `issue_url` is the key RepoManager.create_issue actually returns; the number is read
        # back out of it. A double that answers `url` instead makes this silently file nothing.
        return {"ok": True, "issue_url": f"https://github.com/acme/web/issues/5"}

    async def ensure_label(self, slug, name, colour, desc):
        return {"ok": True}

    async def label_issue(self, slug, number, add=None, remove=None):
        return {"ok": True}

    async def comment_issue(self, slug, number, body):
        self.calls.append(("comment", slug))
        return {"ok": True}


@pytest.mark.asyncio
async def test_the_issue_is_filed_on_the_repository_the_fix_is_in(tmp_path, monkeypatch):
    """`_github_repo_for_project` with no directory returns whichever row the database lists first.
    That was right while a project meant one repository; with four adopted parts it means every
    issue lands on the same repo, describing work in a different one."""
    from glyph import server
    db, pdir, api_root, web_root = await _project(tmp_path, monkeypatch, server)
    ProposalStore(pdir).save([_prop("1", part="web", status="proposed")])
    repos = RecordingRepos()
    monkeypatch.setattr(server, "_repo_manager", lambda: repos)

    number = await server._ensure_work_issue("p1", "1")
    assert number == 5
    assert {slug for _kind, slug in repos.calls} == {"acme__web"}


@pytest.mark.asyncio
async def test_giving_up_on_a_slow_fix_stops_it_and_releases_the_repository(tmp_path, monkeypatch):
    """The watchdog stamped a reason and returned, leaving the run going and the proposal
    `in_progress` — so `_lease_is_live` reported a live fix forever and every later dispatch was
    refused with "another fix is using this repository right now". One over-long fix, and the rest
    of a 79-item board was never worked."""
    from glyph import server
    db, pdir, api_root, web_root = await _project(tmp_path, monkeypatch, server)
    prop = _prop("1", part="api", status="in_progress")
    prop.source = {**prop.source, "fix_session_id": "s-slow"}
    ProposalStore(pdir).save([prop])

    stopped = []
    server.app.state.engine = type("E", (), {
        "repo_locks": RepoLocks(),
        "request_stop": lambda self, sid: stopped.append(sid),
    })()
    # the poll never sees a terminal status, so the cap is what ends it — without waiting 2 hours
    _real_sleep = asyncio.sleep

    async def _instant(_seconds, *a, **k):
        await _real_sleep(0)
    monkeypatch.setattr(server.asyncio, "sleep", _instant)

    *_r, wait_terminal, _deliver, _reclaim, _refill, _on_state, _note, _holder = \
        server._autopilot_deps("p1", api_root)
    verdict = await wait_terminal({"id": "1", "category": "dependencies", "part": "api"})

    assert verdict == "failed"
    assert stopped == ["s-slow"], "the run it stopped waiting for must actually be stopped"
    saved = ProposalStore(pdir).load()[0]
    assert saved.status == "needs_manual", "…and the lease released, or it outlives the run"
    assert "timed out" in saved.source["manual_reason"]
