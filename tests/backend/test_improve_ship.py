"""Shipping one passed fix: push → PR → merge → pull.

Branch delivery piles accepted fixes on `improve/autopilot` for a person to read all at once, which
is the opposite of the reason the board takes work one item at a time. Ship mode closes the loop —
but only where the repository has been opted in, and never by ending the shift on a failure."""
import pytest

from glyph.improve.ship import MERGE_STRATEGY, may_ship, ship_fix

REPO = {"slug": "acme__api", "local_path": "/repo", "url": "https://github.com/acme/api",
        "default_branch": "main", "autonomy_level": "auto"}
PROPOSAL = {"id": "p1", "status": "delivered", "title": "Pin lodash",
            "source": {"orig_branch": "main", "fix_branch": "improve/fix-p1"}}


class FakeRepos:
    def __init__(self, *, pr=None, merge=None, sync=None):
        self._pr = pr if pr is not None else {"ok": True, "pr_url": "https://github.com/acme/api/pull/7"}
        self._merge = merge if merge is not None else {"ok": True}
        self._sync = sync if sync is not None else {"ok": True}
        self.merged = []
        self.synced = []

    async def merge_pr(self, slug, number, strategy="squash", delete_branch=True):
        self.merged.append((slug, number, strategy, delete_branch))
        return self._merge

    async def sync(self, slug):
        self.synced.append(slug)
        return self._sync


async def _noop_run(*a, **k):
    return ""


def _with_pr(monkeypatch, result):
    async def fake_open(repo_manager, repo, proposal, *, run_command, base_branch=""):
        return result
    monkeypatch.setattr("glyph.improve.pr.open_fix_pr", fake_open)


def test_a_repo_that_was_never_opted_in_is_not_shipped_to():
    allowed, why = may_ship({**REPO, "autonomy_level": "propose"})
    assert allowed is False
    assert "acme__api" in why and "auto" in why


def test_a_part_with_no_github_repo_says_so():
    allowed, why = may_ship(None)
    assert allowed is False and "no GitHub repository" in why


def test_an_opted_in_repo_may_be_shipped_to():
    assert may_ship(REPO) == (True, "")


async def test_it_opens_the_pr_merges_it_and_pulls_the_merge_back(monkeypatch):
    """The pull matters: without it the next fix branches off a default branch that is now behind,
    and every later PR carries a stale base."""
    _with_pr(monkeypatch, {"ok": True, "pr_url": "https://github.com/acme/api/pull/7"})
    repos = FakeRepos()
    res = await ship_fix(repos, REPO, PROPOSAL, run_command=_noop_run)
    assert res["ok"] is True and res["merged"] is True
    assert res["pr_url"].endswith("/pull/7") and res["pr_number"] == 7
    assert repos.merged == [("acme__api", 7, MERGE_STRATEGY, True)]
    assert repos.synced == ["acme__api"]


async def test_a_repo_on_propose_is_refused_before_anything_is_pushed(monkeypatch):
    def explode(*a, **k):
        raise AssertionError("opened a PR on a repo that was never opted in")
    monkeypatch.setattr("glyph.improve.pr.open_fix_pr", explode)
    res = await ship_fix(FakeRepos(), {**REPO, "autonomy_level": "propose"}, PROPOSAL,
                         run_command=_noop_run)
    assert res["ok"] is False and res["merged"] is False and "auto" in res["reason"]


async def test_a_pr_that_cannot_be_opened_is_a_reason_not_an_exception(monkeypatch):
    """One unshippable fix must not end the shift — the caller puts the reason on the issue and
    picks up the next item."""
    _with_pr(monkeypatch, {"ok": False, "error": "working tree not clean"})
    repos = FakeRepos()
    res = await ship_fix(repos, REPO, PROPOSAL, run_command=_noop_run)
    assert res["ok"] is False and res["reason"] == "working tree not clean"
    assert repos.merged == []


async def test_a_pr_that_will_not_merge_keeps_its_url(monkeypatch):
    """Usually the default branch moved underneath it. The PR is open and reviewable, which is a
    fine place for it to wait — losing the link would be the real damage."""
    _with_pr(monkeypatch, {"ok": True, "pr_url": "https://github.com/acme/api/pull/7"})
    repos = FakeRepos(merge={"ok": False, "error": "not mergeable"})
    res = await ship_fix(repos, REPO, PROPOSAL, run_command=_noop_run)
    assert res["ok"] is False and res["merged"] is False
    assert res["pr_url"].endswith("/pull/7") and res["pr_number"] == 7
    assert "not mergeable" in res["reason"]


async def test_a_pr_url_with_no_number_is_reported_not_discarded(monkeypatch):
    _with_pr(monkeypatch, {"ok": True, "pr_url": "https://github.com/acme/api/pulls"})
    repos = FakeRepos()
    res = await ship_fix(repos, REPO, PROPOSAL, run_command=_noop_run)
    assert res["ok"] is False and res["pr_url"].endswith("/pulls")
    assert repos.merged == []


async def test_a_failed_pull_does_not_unmerge_the_merge(monkeypatch):
    """The merge already happened. Reporting failure here would report the wrong thing."""
    _with_pr(monkeypatch, {"ok": True, "pr_url": "https://github.com/acme/api/pull/7"})
    repos = FakeRepos(sync={"ok": False, "error": "no network"})
    res = await ship_fix(repos, REPO, PROPOSAL, run_command=_noop_run)
    assert res["ok"] is True and res["merged"] is True
    assert "could not pull it back" in res["reason"]


async def test_a_pushed_branch_with_no_pr_says_it_was_pushed(monkeypatch):
    """`open_fix_pr` pushes BEFORE the PR can fail — `gh` missing from the host is enough. The
    caller must be able to tell that apart from "nothing left the machine", or it delivers the same
    commits a second time and leaves an orphan branch on origin that no PR points at."""
    async def pushed_no_pr(repo_manager, repo, proposal, *, run_command):
        return {"ok": False, "pushed": True,
                "error": "branch pushed but PR failed: PR creation needs the `gh` CLI on the host."}
    monkeypatch.setattr("glyph.improve.pr.open_fix_pr", pushed_no_pr)

    res = await ship_fix(FakeRepos(), REPO, PROPOSAL, run_command=_noop_run)
    assert res["ok"] is False and res["merged"] is False
    assert res["pushed"] is True


async def test_nothing_pushed_is_reported_as_nothing_pushed(monkeypatch):
    _with_pr(monkeypatch, {"ok": False, "error": "working tree not clean"})
    res = await ship_fix(FakeRepos(), REPO, PROPOSAL, run_command=_noop_run)
    assert res["pushed"] is False


async def test_a_raised_exception_becomes_a_reason_not_the_end_of_the_shift(monkeypatch):
    """`Autopilot.run` awaits `deliver` bare, so anything raised here ends the whole shift. One
    `gh` call hitting RepoManager's own unhandled 120s timeout would have cost 88 of 91 items."""
    async def boom(repo_manager, repo, proposal, *, run_command, base_branch=""):
        raise TimeoutError("gh pr create timed out")
    monkeypatch.setattr("glyph.improve.pr.open_fix_pr", boom)

    res = await ship_fix(FakeRepos(), REPO, PROPOSAL, run_command=_noop_run)
    assert res["ok"] is False and "timed out" in res["reason"]
    assert res["pushed"] is True          # unknown → assume pushed, or the commits go up twice


async def test_a_merge_that_raises_keeps_the_pr_url(monkeypatch):
    _with_pr(monkeypatch, {"ok": True, "pr_url": "https://github.com/acme/api/pull/7"})

    class Raises(FakeRepos):
        async def merge_pr(self, slug, number, strategy="squash", delete_branch=True):
            raise RuntimeError("network went away")

    res = await ship_fix(Raises(), REPO, PROPOSAL, run_command=_noop_run)
    assert res["ok"] is False and res["pr_url"].endswith("/pull/7")
    assert "network went away" in res["reason"]


async def test_a_pull_that_raises_does_not_unmerge_the_merge(monkeypatch):
    _with_pr(monkeypatch, {"ok": True, "pr_url": "https://github.com/acme/api/pull/7"})

    class Raises(FakeRepos):
        async def sync(self, slug):
            raise RuntimeError("no network")

    res = await ship_fix(Raises(), REPO, PROPOSAL, run_command=_noop_run)
    assert res["ok"] is True and res["merged"] is True


async def test_the_pr_targets_the_working_line_when_the_project_has_one(monkeypatch):
    """Ship mode is where the working line pays off: there is no local merge at all, so nominating
    `beta` is only a change of the PR's base — issue, review and merge are unchanged."""
    seen = {}

    async def fake_open(repo_manager, repo, proposal, *, run_command, base_branch=""):
        seen["base_branch"] = base_branch
        return {"ok": True, "pr_url": "https://github.com/acme/api/pull/7"}
    monkeypatch.setattr("glyph.improve.pr.open_fix_pr", fake_open)
    repos = FakeRepos()
    res = await ship_fix(repos, REPO, PROPOSAL, run_command=_noop_run, base_branch="beta")
    assert res["ok"] is True and seen["base_branch"] == "beta"
