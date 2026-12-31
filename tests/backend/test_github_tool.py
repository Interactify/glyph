from glyph.tools.github import GithubTool, GithubArgs


class FakeManager:
    def __init__(self):
        self.pushed = None
        self.pr = None
    async def status(self, slug):
        return {"ok": True, "slug": slug, "branch": "main", "dirty": False}
    async def push(self, slug, branch=None):
        self.pushed = (slug, branch); return {"ok": True, "slug": slug, "branch": branch or "wip"}
    async def open_pr(self, slug, title, body, base=None):
        self.pr = (slug, title); return {"ok": True, "pr_url": "https://github.com/a/b/pull/1"}
    async def pr_merged_around(self, slug, branch=None):
        return None                                   # no open PR is bypassed by these pushes


async def test_push_requires_approval_and_aborts_on_deny():
    t = GithubTool(); t.manager = FakeManager()
    t.approver = lambda slug, action, detail: _false()
    out = await t.run(GithubArgs(action="push", slug="a__b", branch="wip"))
    assert out["ok"] is False and "not approved" in out["error"]
    assert t.manager.pushed is None                 # never pushed


async def test_push_proceeds_on_approve():
    t = GithubTool(); t.manager = FakeManager()
    t.approver = lambda slug, action, detail: _true()
    out = await t.run(GithubArgs(action="push", slug="a__b", branch="wip"))
    assert out["ok"] is True and t.manager.pushed == ("a__b", "wip")


async def test_push_fails_closed_when_approver_is_unwired():
    """Security: manager set but approver None (a wiring bug) must NOT auto-approve a push."""
    t = GithubTool(); t.manager = FakeManager()
    assert t.approver is None
    out = await t.run(GithubArgs(action="push", slug="a__b", branch="wip"))
    assert out["ok"] is False
    assert t.manager.pushed is None                 # never pushed


async def test_push_rejects_an_option_like_branch_before_approval():
    t = GithubTool(); t.manager = FakeManager()
    approver = RecordingApprover(True); t.approver = approver

    out = await t.run(GithubArgs(action="push", slug="a__b", branch="--mirror"))

    assert out["ok"] is False and "invalid" in out["error"].lower()
    assert t.manager.pushed is None
    assert approver.calls == []


async def test_status_is_not_gated():
    t = GithubTool(); t.manager = FakeManager()
    t.approver = lambda slug, action, detail: _false()
    out = await t.run(GithubArgs(action="status", slug="a__b"))
    assert out["ok"] is True and out["branch"] == "main"


async def _true():
    return True
async def _false():
    return False


# --- issue surface (Slice 1) ---
class FakeIssueManager(FakeManager):
    def __init__(self):
        super().__init__()
        self.calls = []
    async def list_issues(self, slug, state="open"):
        self.calls.append(("list_issues", slug)); return {"ok": True, "issues": []}
    async def read_issue(self, slug, number):
        self.calls.append(("read_issue", slug, number)); return {"ok": True, "issue": {}}
    async def comment_issue(self, slug, number, body):
        self.calls.append(("comment_issue", slug, number)); return {"ok": True}
    async def create_issue(self, slug, title, body, labels=None):
        self.calls.append(("create_issue", slug, title)); return {"ok": True, "issue_url": "u"}


class RecordingApprover:
    def __init__(self, result): self.result = result; self.calls = []
    def __call__(self, slug, action, detail):
        self.calls.append((slug, action, detail))
        return self._r()
    async def _r(self): return self.result


async def test_read_issue_actions_run_ungated():
    t = GithubTool(); t.manager = FakeIssueManager()
    approver = RecordingApprover(True); t.approver = approver
    await t.run(GithubArgs(action="list_issues", slug="o__r"))
    await t.run(GithubArgs(action="read_issue", slug="o__r", number=4))
    assert approver.calls == []  # reads are never gated
    assert ("list_issues", "o__r") in t.manager.calls
    assert ("read_issue", "o__r", 4) in t.manager.calls


async def test_comment_issue_is_gated_and_aborts_on_deny():
    t = GithubTool(); t.manager = FakeIssueManager()
    t.approver = RecordingApprover(False)
    res = await t.run(GithubArgs(action="comment_issue", slug="o__r", number=4, body="hi"))
    assert res["ok"] is False and "not approved" in res["error"]
    assert all(c[0] != "comment_issue" for c in t.manager.calls)  # never posted


async def test_create_issue_gated_and_runs_when_approved():
    t = GithubTool(); t.manager = FakeIssueManager()
    t.approver = RecordingApprover(True)
    res = await t.run(GithubArgs(action="create_issue", slug="o__r", title="Bug", body="x"))
    assert res["ok"] is True and res["issue_url"] == "u"
    assert ("create_issue", "o__r", "Bug") in t.manager.calls


async def test_create_issue_fails_closed_when_approver_unwired():
    t = GithubTool(); t.manager = FakeIssueManager()
    assert t.approver is None
    res = await t.run(GithubArgs(action="create_issue", slug="o__r", title="Bug"))
    assert res["ok"] is False
    assert all(c[0] != "create_issue" for c in t.manager.calls)


# --- PR review surface (Slice 3) ---
class FakePrManager(FakeIssueManager):
    async def list_prs(self, slug, state="open"):
        self.calls.append(("list_prs", slug)); return {"ok": True, "pulls": []}
    async def read_pr(self, slug, number):
        self.calls.append(("read_pr", slug, number)); return {"ok": True, "pr": {}}
    async def comment_pr(self, slug, number, body):
        self.calls.append(("comment_pr", slug, number)); return {"ok": True}
    async def review_pr(self, slug, number, event, body=""):
        self.calls.append(("review_pr", slug, number, event)); return {"ok": True}


async def test_pr_reads_ungated():
    t = GithubTool(); t.manager = FakePrManager()
    approver = RecordingApprover(True); t.approver = approver
    await t.run(GithubArgs(action="list_prs", slug="o__r"))
    await t.run(GithubArgs(action="read_pr", slug="o__r", number=7))
    assert approver.calls == []
    assert ("list_prs", "o__r") in t.manager.calls and ("read_pr", "o__r", 7) in t.manager.calls


async def test_comment_pr_gated():
    t = GithubTool(); t.manager = FakePrManager()
    t.approver = RecordingApprover(False)
    res = await t.run(GithubArgs(action="comment_pr", slug="o__r", number=7, body="hi"))
    assert res["ok"] is False and "not approved" in res["error"]
    assert all(c[0] != "comment_pr" for c in t.manager.calls)


async def test_review_pr_gated_and_runs_when_approved():
    t = GithubTool(); t.manager = FakePrManager()
    t.approver = RecordingApprover(True)
    res = await t.run(GithubArgs(action="review_pr", slug="o__r", number=7, event="approve", body="LGTM"))
    assert res["ok"] is True
    assert ("review_pr", "o__r", 7, "approve") in t.manager.calls


# --- create_issue title robustness (weak models omit the title, dump into body) ---
def test_derive_title_skips_generic_heading():
    from glyph.tools.github import _derive_title
    body = "## Problem\n\nThe CSP header in next.config.ts includes unsafe-inline and unsafe-eval."
    t = _derive_title(body)
    assert t.startswith("The CSP header") and len(t) <= 81


async def test_create_issue_derives_title_from_body_when_missing():
    t = GithubTool(); t.manager = FakeIssueManager()
    t.approver = RecordingApprover(True)
    res = await t.run(GithubArgs(action="create_issue", slug="o__r",
                                 body="## Problem\n\nThe CSP header allows unsafe-inline scripts everywhere."))
    assert res["ok"] is True
    call = next(c for c in t.manager.calls if c[0] == "create_issue")
    assert call[2] and "CSP header" in call[2]   # derived, non-empty title passed to the manager


async def test_create_issue_errors_only_with_neither_title_nor_body():
    t = GithubTool(); t.manager = FakeIssueManager()
    t.approver = RecordingApprover(True)
    res = await t.run(GithubArgs(action="create_issue", slug="o__r"))
    assert res["ok"] is False
    assert all(c[0] != "create_issue" for c in t.manager.calls)


async def test_the_slug_defaults_to_the_repository_the_session_is_working_in(db, tmp_path):
    """A session on a multi-repo project is scoped to ONE part, and that part is a repository. The
    model had to name a slug on every call anyway — `owner__name`, which it can only get by listing
    repos first — so the obvious call in the obvious place failed with "needs a slug".

    Now an omitted slug means "the repository I am working in". The working directory is a fact the
    run already has; nothing is guessed, and a directory that is not in a registered repository
    still says so plainly."""
    from glyph.tools.github import GithubTool, GithubArgs
    from glyph.github.manager import RepoManager

    api = tmp_path / "acme-api"
    (api / "src").mkdir(parents=True)
    await db.add_github_repo("example__acme-api",
                             "https://github.com/example/acme-api",
                             str(api), "main")

    tool = GithubTool()
    tool.manager = RepoManager(db, token_getter=lambda: "t", workspace=str(tmp_path / "ws"),
                               runner=_ok_runner())

    # A subdirectory of the repo counts: work happens in src/, not at the root.
    tool.base_dir = str(api / "src")
    assert await tool.resolve_slug(None) == "example__acme-api"

    # An explicit slug always wins over the inferred one.
    assert await tool.resolve_slug("someone__else") == "someone__else"

    # Outside any registered repository, there is nothing to infer and it says nothing.
    tool.base_dir = str(tmp_path / "elsewhere")
    assert await tool.resolve_slug(None) is None

    # A sibling directory whose path merely starts with the same characters is NOT inside it.
    tool.base_dir = str(tmp_path / "acme-api-old")
    assert await tool.resolve_slug(None) is None


def _ok_runner():
    async def run(program, args, cwd, env):
        return (0, "", "")
    return run
