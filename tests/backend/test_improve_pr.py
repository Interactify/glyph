import pytest

from glyph.improve.pr import open_fix_pr

_REPO = {"slug": "acme/app", "local_path": "/repo", "default_branch": "main"}
_DELIVERED = {"id": "p1", "category": "bugfix", "title": "[F401] x", "rationale": "unused import",
              "status": "delivered",
              "source": {"base_ref": "b", "orig_branch": "main", "fix_branch": "improve/fix-x"}}


class FakeRM:
    def __init__(self, push_ok=True, pr_ok=True):
        self.push_ok, self.pr_ok = push_ok, pr_ok
        self.pushed = None
        self.pr = None
        self.pr_body = ""
        self.pr_labels = None
        self.ensured = []
        self.comments = []

    async def ensure_label(self, slug, name, color="ededed", description=""):
        self.ensured.append(name)
        return {"ok": True}

    async def push(self, slug, branch):
        self.pushed = (slug, branch)
        return {"ok": self.push_ok, "branch": branch} if self.push_ok else {"ok": False, "error": "remote moved"}

    async def open_pr(self, slug, title, body, base=None, head=None, labels=None):
        self.pr = (slug, title, base)
        self.pr_head = head
        self.pr_body = body
        self.pr_labels = labels
        return {"ok": self.pr_ok, "pr_url": "https://gh/pr/1"} if self.pr_ok else {"ok": False, "error": "gh missing"}

    async def comment_issue(self, slug, number, body):
        self.comments.append((slug, number, body))
        return {"ok": True}


@pytest.mark.asyncio
async def test_open_fix_pr_pushes_opens_and_restores():
    calls = []

    async def rc(argv, cwd):
        calls.append(argv)
        if argv[:2] == ["git", "rev-parse"]:
            return "improve/fix-x\n"                     # checkout to fix branch landed
        return ""
    rm = FakeRM()
    res = await open_fix_pr(rm, _REPO, _DELIVERED, run_command=rc)
    assert res["ok"] is True and res["pr_url"] == "https://gh/pr/1"
    assert rm.pushed == ("acme/app", "improve/fix-x")
    assert rm.pr[2] == "main"                            # PR base = default branch
    assert ["git", "checkout", "improve/fix-x"] in calls
    assert ["git", "checkout", "main"] in calls          # restored the user's branch


@pytest.mark.asyncio
async def test_open_fix_pr_rejects_non_delivered():
    rm = FakeRM()

    async def rc(argv, cwd):
        return ""
    res = await open_fix_pr(rm, _REPO, {**_DELIVERED, "status": "failed"}, run_command=rc)
    assert res["ok"] is False and "delivered" in res["error"]
    assert rm.pushed is None


@pytest.mark.asyncio
async def test_open_fix_pr_refuses_a_tree_it_cannot_set_aside():
    """A dirty tree no longer stops a PR — the user's work is set aside for the length of the
    delivery and given back. What still stops it is a tree that cannot be MADE clean: here the stash
    silently does nothing, so the checkout onto the fix branch would carry the user's changes there
    and the PR would publish them under the fix's name. That was always the guard's real reason."""
    rm = FakeRM()

    async def rc(argv, cwd):
        if argv[:2] == ["git", "status"]:
            return " M some_file.py\n"                   # dirty
        return ""                                        # …and the stash cannot empty it
    res = await open_fix_pr(rm, _REPO, _DELIVERED, run_command=rc)
    assert res["ok"] is False and "uncommitted work" in res["error"]
    assert rm.pushed is None


@pytest.mark.asyncio
async def test_open_fix_pr_surfaces_push_failure_and_restores():
    calls = []

    async def rc(argv, cwd):
        calls.append(argv)
        if argv[:2] == ["git", "rev-parse"]:
            return "improve/fix-x\n"
        return ""
    rm = FakeRM(push_ok=False)
    res = await open_fix_pr(rm, _REPO, _DELIVERED, run_command=rc)
    assert res["ok"] is False and "remote moved" in res["error"]
    assert ["git", "checkout", "main"] in calls          # still restored despite the failure


@pytest.mark.asyncio
async def test_open_fix_pr_closes_the_linked_issue():
    # a proposal filed as issue #7: the PR body must say "Closes #7" and the issue gets a heads-up comment
    linked = {**_DELIVERED, "source": {**_DELIVERED["source"], "issue_number": 7}}

    async def rc(argv, cwd):
        if argv[:2] == ["git", "rev-parse"]:
            return "improve/fix-x\n"
        return ""
    rm = FakeRM()
    res = await open_fix_pr(rm, _REPO, linked, run_command=rc)
    assert res["ok"] is True
    assert "Closes #7" in rm.pr_body                      # merging auto-closes the issue
    assert rm.comments == [("acme/app", 7, "Opened a PR for this: https://gh/pr/1")]


@pytest.mark.asyncio
async def test_open_fix_pr_no_issue_link_no_comment():
    async def rc(argv, cwd):
        if argv[:2] == ["git", "rev-parse"]:
            return "improve/fix-x\n"
        return ""
    rm = FakeRM()
    await open_fix_pr(rm, _REPO, _DELIVERED, run_command=rc)
    assert "Closes #" not in rm.pr_body and rm.comments == []


# --- the PR says what the gate actually did, and is labelled like the issues are ------------------

_GATED = {**_DELIVERED,
          "category": "build", "area": "src/a.ts",
          "planned_change": "Resolve it without changing unrelated behavior.",
          "source": {**_DELIVERED["source"], "tool": "build", "rule_id": "npm build",
                     "file": "src/a.ts", "line": 14, "severity": "high",
                     "last_gate": {"reason": "the project builds again",
                                   "checks": {"suite": True, "build": True},
                                   "scoped_diff": False, "diff_stat": " package.json | 2 +-"}}}
_REPO_URL = {**_REPO, "url": "https://github.com/acme/app"}


async def _open(repo, proposal):
    async def rc(argv, cwd):
        if argv[:2] == ["git", "rev-parse"]:
            return "improve/fix-x\n"
        return ""
    rm = FakeRM()
    res = await open_fix_pr(rm, repo, proposal, run_command=rc)
    assert res["ok"] is True
    return rm


@pytest.mark.asyncio
async def test_the_pr_body_reports_the_real_gate_not_a_fixed_sentence():
    rm = await _open(_REPO_URL, _GATED)
    assert "### Verification" in rm.pr_body
    assert "✅ suite" in rm.pr_body and "✅ build" in rm.pr_body
    assert "regression" not in rm.pr_body.lower()      # this gate ran none — must not be implied


@pytest.mark.asyncio
async def test_the_pr_links_to_the_exact_line_when_the_repo_url_is_known():
    rm = await _open(_REPO_URL, _GATED)
    assert "https://github.com/acme/app/blob/main/src/a.ts#L14" in rm.pr_body


@pytest.mark.asyncio
async def test_the_pr_still_opens_without_a_repo_url():
    rm = await _open(_REPO, _GATED)                     # no "url" key
    assert "`src/a.ts:14`" in rm.pr_body                # degrades to plain code formatting


@pytest.mark.asyncio
async def test_labels_are_ensured_before_they_are_applied():
    """`gh` fails the whole create when a label does not exist on the repo — the same reason
    label_issue ensures first."""
    rm = await _open(_REPO_URL, _GATED)
    assert rm.pr_labels == ["glyph", "glyph:build", "severity:high"]
    assert rm.ensured == ["glyph", "glyph:build", "severity:high"]


@pytest.mark.asyncio
async def test_a_label_that_cannot_be_created_does_not_sink_the_pr():
    """Opening the PR is the point; labels are decoration. A repo where the bot cannot manage labels
    must still get its PR."""
    class NoLabels(FakeRM):
        async def ensure_label(self, slug, name, color="ededed", description=""):
            raise RuntimeError("no permission")

    async def rc(argv, cwd):
        if argv[:2] == ["git", "rev-parse"]:
            return "improve/fix-x\n"
        return ""
    rm = NoLabels()
    res = await open_fix_pr(rm, _REPO_URL, _GATED, run_command=rc)
    assert res["ok"] is True
    assert rm.pr_labels in (None, [])                   # dropped, not fatal


@pytest.mark.asyncio
async def test_the_pr_names_its_head_branch_explicitly(tmp_path):
    """`gh pr create` infers the head branch from the current branch's UPSTREAM when it is not told
    one. Glyph pushes a fix branch by naming the HTTPS URL for that one invocation — so the user's
    own SSH remote is left alone — which means the branch gets no tracking ref, and `gh` then had
    nothing to infer from: "branch pushed but PR failed".

    The branch name is right here, so say it. `push_and_open_pr` already passed `head`; this path
    was the one that did not."""
    mgr = FakeRM()
    repo = {"slug": "acme__api", "local_path": str(tmp_path), "default_branch": "main",
            "url": "https://github.com/acme/api"}
    proposal = {"status": "delivered", "title": "fix it", "category": "dependencies",
                "rationale": "r", "planned_change": "c", "area": "a",
                "source": {"orig_branch": "main", "fix_branch": "improve/fix-abc"}}

    async def run_command(argv, cwd):
        if argv[:2] == ["git", "status"]:
            return ""
        if argv[:2] == ["git", "rev-parse"]:
            return "improve/fix-abc\n"
        return ""

    res = await open_fix_pr(mgr, repo, proposal, run_command=run_command)
    assert res["ok"] is True, res
    assert mgr.pr_head == "improve/fix-abc", "the PR must name the branch it was pushed from"


# ---- the working line -----------------------------------------------------
# A project can nominate a branch autopilot works on — a release line like `beta` — so a shift's
# fixes accumulate somewhere testable instead of landing on the default branch one at a time. The
# fix still lives on its own improve/fix-* branch and still arrives as a reviewable PR; only the
# PR's base moves. That is how a person works on a release line, and it is the whole change here.

@pytest.mark.asyncio
async def test_the_pr_targets_the_projects_working_line():
    async def rc(argv, cwd):
        if argv[:2] == ["git", "ls-remote"]:
            return "abc123\trefs/heads/beta\n"
        return "improve/fix-x\n" if argv[:2] == ["git", "rev-parse"] else ""
    rm = FakeRM()
    res = await open_fix_pr(rm, _REPO, _DELIVERED, run_command=rc, base_branch="beta")
    assert res["ok"] is True
    assert rm.pr[2] == "beta"


@pytest.mark.asyncio
async def test_without_a_working_line_the_pr_still_targets_the_default_branch():
    async def rc(argv, cwd):
        return "improve/fix-x\n" if argv[:2] == ["git", "rev-parse"] else ""
    rm = FakeRM()
    await open_fix_pr(rm, _REPO, _DELIVERED, run_command=rc, base_branch="")
    assert rm.pr[2] == "main"


@pytest.mark.asyncio
async def test_a_working_line_that_never_reached_the_remote_is_refused_with_the_reason():
    """`gh` answers this with "Base sha can't be blank … Base ref must be a branch", which says
    nothing about what to do. The branch was created in the clone and never pushed."""
    async def rc(argv, cwd):
        if argv[:2] == ["git", "rev-parse"]:
            return "improve/fix-x\n"
        if argv[:2] == ["git", "ls-remote"]:
            return ""                                    # origin has no such branch
        return ""
    rm = FakeRM()
    res = await open_fix_pr(rm, _REPO, _DELIVERED, run_command=rc, base_branch="beta")
    assert res["ok"] is False
    assert "beta" in res["error"] and "push" in res["error"].lower()
    assert rm.pr is None                                 # never asked GitHub for the impossible
