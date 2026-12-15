import pytest

from glyph.improve.deliver import part_status, deliver_part

_REPO = {"slug": "acme/app", "local_path": "/repo", "default_branch": "main",
        "url": "https://github.com/acme/app"}


def _rc(script):
    """A fake run_command(argv, cwd) -> str, dispatched on the git subcommand (argv[1])."""
    async def run(argv, cwd):
        return script.get(tuple(argv[1:3]), "")
    return run


# --- part_status: the observable moment -------------------------------------------------------

@pytest.mark.asyncio
async def test_deliverable_branch_ahead_of_default():
    rc = _rc({("rev-parse", "--abbrev-ref"): "fix/x\n",
             ("status", "--porcelain"): "",
             ("rev-list", "--count"): "1\n"})
    res = await part_status("/repo", _REPO, run_command=rc)
    assert res["examined"] is True
    assert res["branch"] == "fix/x" and res["default_branch"] == "main"
    assert res["ahead"] == 1 and res["dirty"] is False
    assert res["has_repo"] is True
    assert res["deliverable"] is True
    assert res["reason"] is None


@pytest.mark.asyncio
async def test_a_leftover_atlas_is_reported_as_uncommitted_work():
    """`part_status` read past `docs/atlas/` and answered `dirty: False`, so the card told the
    person their repository had nothing uncommitted while their own edit sat in it. Nothing
    generates that directory any more."""
    rc = _rc({("rev-parse", "--abbrev-ref"): "fix/x\n",
             ("status", "--porcelain"): " M docs/atlas/manifest.json\n",
             ("rev-list", "--count"): "1\n"})
    res = await part_status("/repo", _REPO, run_command=rc)
    assert res["examined"] is True
    assert res["dirty"] is True


@pytest.mark.asyncio
async def test_on_default_branch_is_nothing_to_deliver_even_when_dirty():
    """acme-render-v2: branch=main ahead=0 uncommitted=1 — an unrelated dirty file, not
    something to deliver."""
    rc = _rc({("rev-parse", "--abbrev-ref"): "main\n",
             ("status", "--porcelain"): " M some_file.py\n"})
    res = await part_status("/repo", _REPO, run_command=rc)
    assert res["examined"] is True
    assert res["branch"] == "main" and res["default_branch"] == "main"
    assert res["ahead"] == 0 and res["dirty"] is True
    assert res["deliverable"] is False
    assert "nothing to deliver" in res["reason"]


@pytest.mark.asyncio
async def test_clean_repo_is_nothing_to_deliver():
    """acme-socket-redis / acme.example: branch=main ahead=0 uncommitted=0."""
    rc = _rc({("rev-parse", "--abbrev-ref"): "main\n",
             ("status", "--porcelain"): ""})
    res = await part_status("/repo", _REPO, run_command=rc)
    assert res["examined"] is True and res["deliverable"] is False
    assert res["dirty"] is False and res["ahead"] == 0
    assert "nothing to deliver" in res["reason"]


@pytest.mark.asyncio
async def test_branch_off_default_with_zero_commits_is_nothing_to_deliver():
    rc = _rc({("rev-parse", "--abbrev-ref"): "fix/x\n",
             ("status", "--porcelain"): "",
             ("rev-list", "--count"): "0\n"})
    res = await part_status("/repo", _REPO, run_command=rc)
    assert res["deliverable"] is False
    assert "no commits ahead" in res["reason"]


@pytest.mark.asyncio
async def test_no_registered_repo_is_its_own_reason():
    rc = _rc({("rev-parse", "--abbrev-ref"): "fix/x\n",
             ("status", "--porcelain"): "",
             ("rev-list", "--count"): "1\n",
             ("symbolic-ref", "refs/remotes/origin/HEAD"): "refs/remotes/origin/main\n"})
    res = await part_status("/repo", None, run_command=rc)
    assert res["examined"] is True
    assert res["has_repo"] is False
    assert res["deliverable"] is False
    assert "no GitHub repository" in res["reason"]


@pytest.mark.asyncio
async def test_unreadable_git_state_is_not_examined_not_confused_with_clean():
    """The bug this whole feature is designed around: 'nothing to deliver' and 'not examined' must
    never look the same."""
    rc = _rc({})   # every git call fails silently, as run_command does on a real failure
    res = await part_status("/repo", _REPO, run_command=rc)
    assert res["examined"] is False
    assert res["deliverable"] is False
    assert res["branch"] is None and res["ahead"] is None and res["dirty"] is None
    assert "could not read" in res["reason"]


@pytest.mark.asyncio
async def test_undeterminable_default_branch_is_not_examined():
    rc = _rc({("rev-parse", "--abbrev-ref"): "fix/x\n",
             ("branch", "-r"): "origin/a\norigin/b\n"})   # ambiguous, no repo to fall back on
    res = await part_status("/repo", None, run_command=rc)
    assert res["examined"] is False
    assert res["branch"] == "fix/x"
    assert "default branch" in res["reason"]


@pytest.mark.asyncio
async def test_undeterminable_ahead_count_is_not_examined():
    rc = _rc({("rev-parse", "--abbrev-ref"): "fix/x\n",
             ("status", "--porcelain"): ""})   # rev-list --count never scripted -> ""
    res = await part_status("/repo", _REPO, run_command=rc)
    assert res["examined"] is False
    assert "commits ahead" in res["reason"]


# --- PR lookup merged into the status ----------------------------------------------------------

class _FakeRMFound:
    async def find_pr_for_branch(self, slug, branch):
        return {"ok": True, "pulls": [{"number": 9, "url": "https://gh/pr/9", "state": "OPEN"}]}


class _FakeRMEmpty:
    async def find_pr_for_branch(self, slug, branch):
        return {"ok": True, "pulls": []}


class _FakeRMFails:
    async def find_pr_for_branch(self, slug, branch):
        return {"ok": False, "error": "needs the `gh` CLI on the host."}


@pytest.mark.asyncio
async def test_pr_lookup_reports_the_existing_pr():
    rc = _rc({("rev-parse", "--abbrev-ref"): "fix/x\n",
             ("status", "--porcelain"): "",
             ("rev-list", "--count"): "1\n"})
    res = await part_status("/repo", _REPO, run_command=rc, repo_manager=_FakeRMFound())
    assert res["pr"] == {"exists": True, "url": "https://gh/pr/9", "number": 9}


@pytest.mark.asyncio
async def test_pr_lookup_reports_no_pr():
    rc = _rc({("rev-parse", "--abbrev-ref"): "fix/x\n",
             ("status", "--porcelain"): "",
             ("rev-list", "--count"): "1\n"})
    res = await part_status("/repo", _REPO, run_command=rc, repo_manager=_FakeRMEmpty())
    assert res["pr"] == {"exists": False, "url": None, "number": None}


@pytest.mark.asyncio
async def test_pr_lookup_unknown_when_it_cannot_be_checked():
    rc = _rc({("rev-parse", "--abbrev-ref"): "fix/x\n",
             ("status", "--porcelain"): "",
             ("rev-list", "--count"): "1\n"})
    res = await part_status("/repo", _REPO, run_command=rc, repo_manager=_FakeRMFails())
    assert res["pr"] is None


@pytest.mark.asyncio
async def test_pr_lookup_skipped_without_a_registered_repo():
    rc = _rc({("rev-parse", "--abbrev-ref"): "fix/x\n",
             ("status", "--porcelain"): "",
             ("rev-list", "--count"): "1\n",
             ("symbolic-ref", "refs/remotes/origin/HEAD"): "refs/remotes/origin/main\n"})
    res = await part_status("/repo", None, run_command=rc, repo_manager=_FakeRMFound())
    assert res["pr"] is None


@pytest.mark.asyncio
async def test_pr_lookup_skipped_on_the_default_branch():
    rc = _rc({("rev-parse", "--abbrev-ref"): "main\n",
             ("status", "--porcelain"): ""})
    res = await part_status("/repo", _REPO, run_command=rc, repo_manager=_FakeRMFound())
    assert res["pr"] is None


# --- deliver_part: push + open PR (and optionally an issue first) -----------------------------

class FakeRM:
    def __init__(self, push_ok=True, pr_ok=True, create_issue_ok=True):
        self.push_ok, self.pr_ok, self.create_issue_ok = push_ok, pr_ok, create_issue_ok
        self.pushed = None
        self.pr = None
        self.pr_body = ""
        self.pr_head = None
        self.pr_labels = None
        self.ensured = []
        self.comments = []
        self.issues_created = []
        self.listed_issues = []

    async def ensure_label(self, slug, name, color="ededed", description=""):
        self.ensured.append(name)
        return {"ok": True}

    async def push(self, slug, branch):
        self.pushed = (slug, branch)
        return {"ok": self.push_ok, "branch": branch} if self.push_ok \
            else {"ok": False, "error": "remote moved"}

    async def open_pr(self, slug, title, body, base=None, head=None, labels=None):
        self.pr = (slug, title, base)
        self.pr_head = head
        self.pr_body = body
        self.pr_labels = labels
        return {"ok": self.pr_ok, "pr_url": "https://gh/pr/1"} if self.pr_ok \
            else {"ok": False, "error": "gh missing"}

    async def comment_issue(self, slug, number, body):
        self.comments.append((slug, number, body))
        return {"ok": True}

    async def list_issues(self, slug, state="open"):
        return {"ok": True, "issues": self.listed_issues}

    async def create_issue(self, slug, title, body, labels=None):
        self.issues_created.append((slug, title, body, labels))
        return {"ok": self.create_issue_ok, "issue_url": "https://github.com/acme/app/issues/5"} \
            if self.create_issue_ok else {"ok": False, "error": "no permission"}


@pytest.mark.asyncio
async def test_deliver_part_pushes_and_opens_pr():
    rm = FakeRM()
    res = await deliver_part(rm, _REPO, "fix/x", "main", "Fix the thing", "sess1")
    assert res["ok"] is True and res["pr_url"] == "https://gh/pr/1"
    assert rm.pushed == ("acme/app", "fix/x")
    assert rm.pr_head == "fix/x"          # named explicitly — no tracking ref to infer from
    assert rm.pr[2] == "main"
    assert res["issue_url"] is None and res["issue_number"] is None


@pytest.mark.asyncio
async def test_deliver_part_surfaces_push_failure_without_opening_a_pr():
    rm = FakeRM(push_ok=False)
    res = await deliver_part(rm, _REPO, "fix/x", "main", "Fix the thing", "sess1")
    assert res["ok"] is False and "remote moved" in res["error"]
    assert rm.pr is None


@pytest.mark.asyncio
async def test_deliver_part_reports_pr_failure_after_a_successful_push():
    rm = FakeRM(pr_ok=False)
    res = await deliver_part(rm, _REPO, "fix/x", "main", "Fix the thing", "sess1")
    assert res["ok"] is False and "branch pushed but PR failed" in res["error"]
    assert rm.pushed == ("acme/app", "fix/x")


@pytest.mark.asyncio
async def test_a_label_that_cannot_be_created_does_not_sink_the_pr():
    class NoLabels(FakeRM):
        async def ensure_label(self, slug, name, color="ededed", description=""):
            raise RuntimeError("no permission")
    rm = NoLabels()
    res = await deliver_part(rm, _REPO, "fix/x", "main", "Fix the thing", "sess1")
    assert res["ok"] is True
    assert rm.pr_labels in (None, [])


@pytest.mark.asyncio
async def test_issue_is_opt_in_and_off_by_default():
    rm = FakeRM()
    await deliver_part(rm, _REPO, "fix/x", "main", "Fix the thing", "sess1")
    assert rm.issues_created == []


@pytest.mark.asyncio
async def test_open_issue_files_it_before_the_pr_and_the_pr_closes_it():
    rm = FakeRM()
    res = await deliver_part(rm, _REPO, "fix/x", "main", "Fix the thing", "sess1", open_issue=True)
    assert res["ok"] is True
    assert len(rm.issues_created) == 1
    assert res["issue_url"] == "https://github.com/acme/app/issues/5"
    assert res["issue_number"] == 5
    assert "Closes #5" in rm.pr_body
    assert rm.comments == [("acme/app", 5, "Opened a PR for this: https://gh/pr/1")]


@pytest.mark.asyncio
async def test_open_issue_reuses_an_existing_duplicate_instead_of_filing_a_second_one():
    rm = FakeRM()
    rm.listed_issues = [{"number": 3, "title": "Deliver: Fix the thing", "url": "https://gh/i/3"}]
    res = await deliver_part(rm, _REPO, "fix/x", "main", "Fix the thing", "sess1", open_issue=True)
    assert rm.issues_created == []
    assert res["issue_number"] == 3


@pytest.mark.asyncio
async def test_a_failed_issue_does_not_block_the_pr():
    rm = FakeRM(create_issue_ok=False)
    res = await deliver_part(rm, _REPO, "fix/x", "main", "Fix the thing", "sess1", open_issue=True)
    assert res["ok"] is True and res["pr_url"] == "https://gh/pr/1"
    assert res["issue_error"] == "no permission"
    assert res["issue_number"] is None
    assert "Closes #" not in rm.pr_body


# --- a branch is a session's fix only when the session made a commit on it ---------------------
# A read-only review of Acme (2026-10-09) ended under "The fix is on beta in
# acme-api. [Deliver]". The session changed nothing; `beta` is simply the line the repository
# sits on, ahead of `main` by commits made weeks before the session existed. "Ahead of the default"
# says there is work on the branch — not whose.

import os
import subprocess
import time


def _git(root, *args, when=None):
    env = dict(os.environ)
    if when is not None:
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = f"@{int(when)} +0000"
    subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@e.com", *args], cwd=root,
                   check=True, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def beta_ahead_of_main(root, *, weeks_ago=3):
    """`main`, and `beta` two commits ahead of it — both made `weeks_ago` weeks back."""
    root.mkdir(parents=True, exist_ok=True)
    old = time.time() - weeks_ago * 7 * 86400
    _git(root, "init", "-q", "-b", "main")
    _git(root, "commit", "-q", "--allow-empty", "-m", "first", when=old)
    _git(root, "checkout", "-q", "-b", "beta")
    _git(root, "commit", "-q", "--allow-empty", "-m", "beta one", when=old + 60)
    _git(root, "commit", "-q", "--allow-empty", "-m", "beta two", when=old + 120)
    return root


async def _real_rc(argv, cwd):
    out = subprocess.run(argv, cwd=cwd, capture_output=True, text=True)
    return out.stdout


@pytest.mark.asyncio
async def test_a_branch_ahead_with_no_commit_since_the_session_began_is_not_its_fix(tmp_path):
    repo = beta_ahead_of_main(tmp_path / "api")
    began = time.time() - 3600
    res = await part_status(str(repo), _REPO, run_command=_real_rc, since=began)
    assert res["examined"] is True and res["branch"] == "beta" and res["ahead"] == 2
    assert res["deliverable"] is False
    assert "since this session" in res["reason"], res["reason"]


@pytest.mark.asyncio
async def test_a_commit_the_session_made_on_the_branch_makes_it_deliverable(tmp_path):
    repo = beta_ahead_of_main(tmp_path / "api")
    began = time.time() - 3600
    _git(repo, "commit", "-q", "--allow-empty", "-m", "the session's fix")
    res = await part_status(str(repo), _REPO, run_command=_real_rc, since=began)
    assert res["deliverable"] is True and res["ahead"] == 3, res
