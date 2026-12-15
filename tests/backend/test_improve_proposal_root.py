"""A Glyph project can be several repositories (its *parts*). takeover_proposal, proposal_diff,
merge_proposal, open_proposal_pr, merge_proposal_pr and file_proposal_as_issue all act on a
proposal's repository — branching, diffing,
committing, merging or opening a PR — and must do it in the repository the proposal is actually
about, not just the project's default root_dir. Guards the fix for that hazard: on a multi-part
project, a proposal that doesn't name its part must be REFUSED rather than guessed at."""
import asyncio

import pytest

from glyph.persistence.db import Database
from glyph.knowledge.improve import Proposal, ProposalStore
from glyph.agent.locks import RepoLocks


def _prop(pid, part="", status="proposed", source=None):
    return Proposal(id=pid, category="bugfix", area="a.py", title="t", rationale="r",
                    planned_change="c", tier="verifiable",
                    source=source or {"tool": "ruff", "rule_id": "F401", "file": "a.py",
                                      "line": 1, "severity": "low"},
                    est_risk="low", status=status, part=part)


async def _multi_part_project(tmp_path, monkeypatch, server):
    """A two-repo project ('api' and 'web'), each with its own checkout — and no project-level
    root_dir of its own, since a real multi-repo project has none."""
    pdir = tmp_path / "app" / "p1"; pdir.mkdir(parents=True)
    api_root = tmp_path / "api"; api_root.mkdir()
    web_root = tmp_path / "web"; web_root.mkdir()
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P")
    await db.create_part("p1", "api", str(api_root))
    await db.create_part("p1", "web", str(web_root))
    # Through monkeypatch, not a bare assignment: `app.state` is process-global, so a direct
    # `server.app.state.db = db` outlives this test and hands the NEXT module a database that is
    # already closed. It also let tests here pass on state another module happened to leave.
    monkeypatch.setattr(server.app.state, "db", db, raising=False)
    monkeypatch.setattr(server, "project_dir", lambda pid: str(pdir))
    return db, str(pdir), str(api_root), str(web_root)


# --- proposal_diff -------------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_diff_uses_the_named_parts_directory(tmp_path, monkeypatch):
    from glyph import server
    db, pdir, api_root, web_root = await _multi_part_project(tmp_path, monkeypatch, server)
    ProposalStore(pdir).save([_prop("1", part="web", status="delivered",
        source={"base_ref": "b", "orig_branch": "main", "fix_branch": "improve/x"})])

    seen_cwd = []

    async def fake_rc(argv, cwd):
        seen_cwd.append(cwd)
        return "diff text +fixed"
    monkeypatch.setattr(server, "_run_command", fake_rc)

    res = await server.proposal_diff("p1", "1")
    assert res["ok"] is True and "fixed" in res["diff"]
    assert seen_cwd == [web_root]      # ran in web's checkout, not api's


@pytest.mark.asyncio
async def test_diff_refuses_a_proposal_that_does_not_name_a_part(tmp_path, monkeypatch):
    from glyph import server
    db, pdir, api_root, web_root = await _multi_part_project(tmp_path, monkeypatch, server)
    ProposalStore(pdir).save([_prop("1", part="", status="delivered",
        source={"base_ref": "b", "orig_branch": "main", "fix_branch": "improve/x"})])

    async def fake_rc(argv, cwd):
        raise AssertionError("must not touch any checkout when the part is unknown")
    monkeypatch.setattr(server, "_run_command", fake_rc)

    res = await server.proposal_diff("p1", "1")
    assert res["ok"] is False
    assert "repository" in res["error"] and "scan" in res["error"]


# --- merge_proposal -------------------------------------------------------------------------------

def _merge_rc(seen_cwd):
    async def fake_rc(argv, cwd):
        seen_cwd.append(cwd)
        if argv[:2] == ["git", "rev-parse"]:
            return "main\n"
        if argv[:3] == ["git", "rev-list", "--count"]:
            return "0\n"
        return ""
    return fake_rc


@pytest.mark.asyncio
async def test_merge_uses_the_named_parts_directory(tmp_path, monkeypatch):
    from glyph import server
    # 'api' is the first (and so default) part — if the endpoint fell back to the project's mirrored
    # root_dir instead of resolving the NAMED part, this would pass for the wrong reason. Use 'web'
    # (the non-default part) so a pass actually proves part-aware resolution.
    db, pdir, api_root, web_root = await _multi_part_project(tmp_path, monkeypatch, server)
    ProposalStore(pdir).save([_prop("1", part="web", status="delivered",
        source={"base_ref": "b", "orig_branch": "main", "fix_branch": "improve/x"})])

    seen_cwd = []
    monkeypatch.setattr(server, "_run_command", _merge_rc(seen_cwd))
    # merge_proposal takes `app.state.engine.repo_locks`. This test used to pass only because some
    # earlier module had left an engine on the global app.state — run it alone and it failed.
    monkeypatch.setattr(server.app.state, "engine",
                        type("E", (), {"repo_locks": RepoLocks()})(), raising=False)

    res = await server.merge_proposal("p1", "1")
    assert res["ok"] is True and res["status"] == "merged"
    assert ProposalStore(pdir).load()[0].status == "merged"
    assert seen_cwd and all(c == web_root for c in seen_cwd)      # every git call ran in web's checkout


@pytest.mark.asyncio
async def test_merge_refuses_a_proposal_that_does_not_name_a_part(tmp_path, monkeypatch):
    from glyph import server
    db, pdir, api_root, web_root = await _multi_part_project(tmp_path, monkeypatch, server)
    ProposalStore(pdir).save([_prop("1", part="", status="delivered",
        source={"base_ref": "b", "orig_branch": "main", "fix_branch": "improve/x"})])

    async def fake_rc(argv, cwd):
        raise AssertionError("must not touch any checkout when the part is unknown")
    monkeypatch.setattr(server, "_run_command", fake_rc)

    res = await server.merge_proposal("p1", "1")
    assert res["ok"] is False
    assert "repository" in res["error"] and "scan" in res["error"]
    assert ProposalStore(pdir).load()[0].status == "delivered"    # unchanged


@pytest.mark.asyncio
async def test_merge_on_a_genuinely_rootless_project_keeps_the_old_wording(tmp_path, monkeypatch):
    """No parts, no root_dir, no session working_dir anywhere: this is the OTHER refusal — the project
    has no directory at all, which is a different problem than a proposal not naming its part, and
    must not collapse into the same message."""
    from glyph import server
    pdir = tmp_path / "app" / "p1"; pdir.mkdir(parents=True)
    ProposalStore(str(pdir)).save([_prop("1", status="delivered",
        source={"base_ref": "b", "orig_branch": "main", "fix_branch": "improve/x"})])
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P")                 # no root_dir, no parts
    server.app.state.db = db
    monkeypatch.setattr(server, "project_dir", lambda pid: str(pdir))

    res = await server.merge_proposal("p1", "1")
    assert res["ok"] is False and res["error"] == "no project directory"


# --- takeover_proposal -----------------------------------------------------------------------------

class _FakeEngine:
    def __init__(self):
        self.enqueued = []

    async def enqueue(self, session_id, project_id, text, **kw):
        self.enqueued.append((session_id, project_id, text))


@pytest.mark.asyncio
async def test_takeover_opens_the_session_in_the_named_parts_directory(tmp_path, monkeypatch):
    from glyph import server
    db, pdir, api_root, web_root = await _multi_part_project(tmp_path, monkeypatch, server)
    ProposalStore(pdir).save([_prop("1", part="web", status="failed")])
    server.app.state.engine = _FakeEngine()

    res = await server.takeover_proposal("p1", "1")
    assert res["ok"] is True and res["session_id"]
    session = await db.get_session(res["session_id"])
    assert session["working_dir"] == web_root


@pytest.mark.asyncio
async def test_takeover_refuses_a_proposal_that_does_not_name_a_part(tmp_path, monkeypatch):
    from glyph import server
    db, pdir, api_root, web_root = await _multi_part_project(tmp_path, monkeypatch, server)
    ProposalStore(pdir).save([_prop("1", part="", status="failed")])
    server.app.state.engine = _FakeEngine()

    res = await server.takeover_proposal("p1", "1")
    assert res["ok"] is False
    assert "repository" in res["error"] and "scan" in res["error"]
    assert server.app.state.engine.enqueued == []      # no session work was started


# --- open_proposal_pr -------------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_open_pr_compares_against_the_named_parts_directory(tmp_path, monkeypatch):
    """The comparison this endpoint makes (working dir == the managed clone) must use the PART's
    root, not the project's — a part's fix branch lives in the part's checkout, and the PR is pushed
    from wherever the managed clone for that repo actually is."""
    from glyph import server
    import glyph.improve.pr as prmod
    db, pdir, api_root, web_root = await _multi_part_project(tmp_path, monkeypatch, server)
    ProposalStore(pdir).save([_prop("1", part="web", status="delivered",
        source={"base_ref": "b", "orig_branch": "main", "fix_branch": "improve/x"})])

    async def fake_repo(pid, root=""):
        return {"slug": "acme/web", "local_path": web_root, "default_branch": "main"}
    server.app.state.engine = type("E", (), {"repo_locks": RepoLocks()})()
    monkeypatch.setattr(server, "_github_repo_for_project", fake_repo)
    monkeypatch.setattr(server, "_repo_manager", lambda: object())

    async def fake_pr(rm, repo, prop, *, run_command, base_branch=""):
        return {"ok": True, "pr_url": "https://gh/pr/9"}
    monkeypatch.setattr(prmod, "open_fix_pr", fake_pr)

    res = await server.open_proposal_pr("p1", "1")
    assert res["ok"] is True and res["pr_url"] == "https://gh/pr/9"
    assert ProposalStore(pdir).load()[0].status == "pr_open"


@pytest.mark.asyncio
async def test_open_pr_refuses_a_proposal_that_does_not_name_a_part(tmp_path, monkeypatch):
    from glyph import server
    db, pdir, api_root, web_root = await _multi_part_project(tmp_path, monkeypatch, server)
    ProposalStore(pdir).save([_prop("1", part="", status="delivered",
        source={"base_ref": "b", "orig_branch": "main", "fix_branch": "improve/x"})])

    async def fake_repo(pid, root=""):
        return {"slug": "acme/web", "local_path": web_root, "default_branch": "main"}
    monkeypatch.setattr(server, "_github_repo_for_project", fake_repo)

    res = await server.open_proposal_pr("p1", "1")
    assert res["ok"] is False
    assert "repository" in res["error"] and "scan" in res["error"]
    assert ProposalStore(pdir).load()[0].status == "delivered"    # unchanged


async def test_the_repo_for_a_project_is_the_one_holding_that_directory(db, monkeypatch):
    """`_github_repo_for_project` returned the FIRST row matching the project id. That was right
    while a project meant one repository — adopting the parts of a multi-repo solution attaches
    four rows to the same project, and the answer became whichever the database listed first.

    `open_proposal_pr` uses it to check that the tree it is about to push from is the repo's clone.
    Given an arbitrary one of four, that check compares against the wrong repository: it either
    refuses a correct push or approves one from a tree that does not hold the branch.

    A directory identifies its repository exactly. Asked with one, answer with the row that owns
    it; asked without, keep the old behaviour for the single-repo case."""
    from glyph import server as srv

    srv.app.state.db = db
    await db.add_github_repo("acme__api", "https://github.com/acme/api", "/w/api", "main",
                             "gated_pr", "solution")
    await db.add_github_repo("acme__render", "https://github.com/acme/render", "/w/render", "main",
                             "gated_pr", "solution")

    by_dir = await srv._github_repo_for_project("solution", "/w/render")
    assert by_dir["slug"] == "acme__render"
    # A subdirectory of a repo still identifies it — a fix runs somewhere inside the tree.
    deeper = await srv._github_repo_for_project("solution", "/w/render/src/listeners")
    assert deeper["slug"] == "acme__render"
    # A directory belonging to no linked repo resolves to nothing rather than to an arbitrary one.
    assert await srv._github_repo_for_project("solution", "/w/elsewhere") is None
    # Asked without a directory, the old answer stands.
    assert (await srv._github_repo_for_project("solution"))["project_id"] == "solution"


async def test_an_area_names_the_repository_it_lives_in(db, tmp_path, monkeypatch):
    """`improve_review`, `improve_research` and `improve_usertest` read an AREA's code and summary.
    They resolved it against the project's single root, so on a multi-repo solution an area in the
    render node was looked up inside the API — reading nothing, or worse, reading a same-named
    directory that belongs to a different repository.

    A project-level area is `<part>/<path>`, so it already says which repository it is in. An area
    naming no known part is refused rather than resolved against an arbitrary one: that is the same
    rule the proposal endpoints follow, for the same reason."""
    from glyph import server as srv

    srv.app.state.db = db
    await db.create_project("solution", "V", root_dir="")
    for name in ("api", "render"):
        (tmp_path / name).mkdir()
        await db.create_part("solution", name, str(tmp_path / name))
    monkeypatch.setattr(srv, "project_dir", lambda pid: str(tmp_path / "app" / pid))

    root, inner, err = await srv._area_root("solution", "render/src/listeners")
    assert err is None
    assert root == str(tmp_path / "render") and inner == "src/listeners"

    root, inner, err = await srv._area_root("solution", "api/routes")
    assert err is None and root == str(tmp_path / "api") and inner == "routes"

    # An area naming no part of this project is refused, not resolved somewhere arbitrary.
    _r, _i, err = await srv._area_root("solution", "nonsense/x")
    assert err is not None and "repository" in err["error"]

    # No area at all — a whole-project question — resolves to the first part rather than failing.
    root, inner, err = await srv._area_root("solution", "")
    assert err is None and inner == "" and root


def test_a_fix_interrupted_by_a_restart_can_be_retried(tmp_path):
    """A proposal is `in_progress` while its fix runs. Interrupt it — stop the run, restart the
    server — and nothing clears it. The card reads "Fixing…" forever, and `canFix` does not include
    `in_progress`, so the only action left is Dismiss: throw the work away rather than retry it.
    The code says as much itself, calling Dismiss "an escape hatch for a stuck in_progress card".

    Worse, it is not one card. Both `merge_proposal` and `open_proposal_pr` refuse while ANY
    proposal is `in_progress`, so one stuck item blocks delivery for the whole board.

    At startup nothing is running by definition — the same reasoning that already clears orphaned
    processes and sessions. `failed` is the honest status and it is in `canFix`, so Retry comes
    back."""
    from glyph.improve.recover import release_stuck_fixes
    from glyph.knowledge.improve import Proposal, ProposalStore

    def prop(pid, status):
        return Proposal(id=pid, category="dependencies", area="a", title=pid, rationale="r",
                        planned_change="c", tier="verifiable", source={}, est_risk="low",
                        status=status, part="api")

    store = ProposalStore(str(tmp_path))
    store.save([prop("stuck", "in_progress"), prop("done", "merged"),
                prop("fresh", "proposed"), prop("gone", "dismissed")])

    assert release_stuck_fixes(str(tmp_path)) == 1
    back = {p.id: p for p in store.load()}
    # `proposed`, not `failed`. Nothing judged this fix — no gate ran — so calling it failed treats
    # "the laptop was closed" as a verdict, and `failed` is outside autopilot's pick set, which
    # quietly drops the item out of the autonomous queue. The record of what happened lives in the
    # marker instead, where it costs nothing.
    assert back["stuck"].status == "proposed", "an interrupted fix goes back in the queue"
    assert back["stuck"].source.get("interrupted") is True
    assert back["stuck"].source.get("interrupted_at")
    assert (back["done"].status == "merged" and back["fresh"].status == "proposed"
            and back["gone"].status == "dismissed")
    assert not back["fresh"].source.get("interrupted"), "an untouched proposal is not marked"

    # Idempotent: a second startup changes nothing.
    assert release_stuck_fixes(str(tmp_path)) == 0


async def test_one_deliverable_repository_is_one_task_not_one_per_session(db, tmp_path, monkeypatch):
    """The session-task list asked `part_status` once per session — but `part_status` describes a
    REPOSITORY, not a session's work. Eight sessions sharing one working directory all got the same
    answer back: the repo's current branch, and that branch's PR.

    So a single npm-audit PR the user had approved appeared on every row, and the whole list read
    "PR opened" for work he had never delivered.

    A repository on a branch with commits is ONE piece of work — one branch, one PR — however many
    sessions contributed to it. It is listed once, attributed to the most recently active session
    that was working there, and each repository is examined once rather than once per session."""
    from glyph import server as srv

    srv.app.state.db = db
    await db.create_project("p1", "P")
    api = tmp_path / "api"; api.mkdir()
    await db.create_part("p1", "api", str(api))
    for sid in ("old", "middle", "newest"):          # list_sessions returns most-recent-first
        await db.create_session(sid, "p1", f"task {sid}")
        await db.set_session_working_dir(sid, str(api))
        await db.add_message(f"t-{sid}", sid, "tool", "{}")   # it did work there

    examined = []

    async def fake_status(root, repo, *, run_command, repo_manager=None, **_kw):
        examined.append(root)
        return {"examined": True, "deliverable": True, "branch": "fix/x",
                "default_branch": "main", "ahead": 1, "dirty": False, "has_repo": True,
                "reason": "", "pr": {"exists": True, "url": "https://gh/pr/1", "number": 1}}

    monkeypatch.setattr("glyph.improve.deliver.part_status", fake_status)
    async def no_repo(pid, root=""):
        return None
    monkeypatch.setattr(srv, "_github_repo_for_project", no_repo)

    res = await srv.project_session_tasks("p1")
    assert len(res["tasks"]) == 1, "one repository, one task — not one per session"
    assert len(examined) == 1, "and the repository is examined once, not once per session"
    assert res["tasks"][0]["branch"] == "fix/x"


async def test_delivering_from_a_fix_session_tells_its_proposal_about_the_pr(db, tmp_path, monkeypatch):
    """Two paths open a PR now, and only one of them wrote back. `open_proposal_pr` sets the
    proposal's `status` and `source.pr_url`; the session Deliver button — added the same day —
    opened the PR and left the proposal untouched.

    So a PR really existed on GitHub while the proposal still read `delivered` with no URL, and
    `merge_proposal_pr` refused with "this proposal has no open PR to merge". The user had a PR
    Glyph itself had made and no way to merge it.

    A fix session carries the `proposal_id` it is fixing, so the link is already there — it just
    was not used."""
    from glyph import server as srv
    from glyph.knowledge.improve import Proposal, ProposalStore

    srv.app.state.db = db
    await db.create_project("p1", "P")
    root = tmp_path / "api"; root.mkdir()
    (tmp_path / "web").mkdir()
    await db.create_part("p1", "api", str(root))
    await db.create_part("p1", "web", str(tmp_path / "web"))   # 2 parts, so names are real ("" is
                                                               # the single-part convention)
    await db.create_session("s1", "p1", "Fix: something", proposal_id="prop1")
    await db.set_session_working_dir("s1", str(root))
    monkeypatch.setattr(srv, "project_dir", lambda pid: str(tmp_path / "app" / pid))
    (tmp_path / "app" / "p1").mkdir(parents=True)

    store = ProposalStore(str(tmp_path / "app" / "p1"))
    store.save([Proposal(id="prop1", category="dependencies", area="a", title="t", rationale="r",
                         planned_change="c", tier="verifiable", source={}, est_risk="low",
                         status="delivered", part="api")])

    async def fake_status(root_, repo_, *, run_command, repo_manager=None, **_kw):
        return {"examined": True, "deliverable": True, "branch": "fix/x", "default_branch": "main",
                "ahead": 1, "dirty": False, "has_repo": True, "reason": "", "pr": None}
    monkeypatch.setattr("glyph.improve.deliver.part_status", fake_status)

    async def fake_repo(pid, root_=""):
        return {"slug": "o__r", "local_path": str(root), "default_branch": "main"}
    monkeypatch.setattr(srv, "_github_repo_for_project", fake_repo)

    async def fake_deliver(*a, **k):
        return {"ok": True, "pr_url": "https://github.com/o/r/pull/6", "branch": "fix/x"}
    monkeypatch.setattr("glyph.improve.deliver.deliver_part", fake_deliver)

    res = await srv.deliver_session("s1", srv.DeliverBody(part="api"))
    assert res.get("ok") is True

    p = store.load()[0]
    assert (p.source or {}).get("pr_url") == "https://github.com/o/r/pull/6", \
        "the proposal must learn about the PR that was opened for its own fix"
    assert p.status == "pr_open"


async def test_a_session_only_offers_to_deliver_the_work_it_did(db, tmp_path, monkeypatch):
    """`GET /sessions/{id}/delivery` reported every part of the PROJECT, so any repository sitting on
    a branch with commits appeared in EVERY session — including sessions that had never touched it,
    and sessions that had done nothing at all. The chat then said "The fix is on <branch> in
    <repo>" in all of them, about work that session had not done.

    A session offers to deliver the repository it worked in, and only when it is the most recently
    active session there — the same rule the Improve board uses to attribute one repository's work
    to one session. Anything else claims ownership of someone else's branch."""
    from glyph import server as srv

    srv.app.state.db = db
    await db.create_project("p1", "P")
    api = tmp_path / "api"; api.mkdir()
    web = tmp_path / "web"; web.mkdir()
    await db.create_part("p1", "api", str(api))
    await db.create_part("p1", "web", str(web))
    for sid, wd in (("older", str(api)), ("newest", str(api)), ("elsewhere", str(web))):
        await db.create_session(sid, "p1", sid)
        await db.set_session_working_dir(sid, wd)
        await db.add_message(f"t-{sid}", sid, "tool", "{}")   # it did work there

    async def fake_status(root_, repo_, *, run_command, repo_manager=None, **_kw):
        return {"examined": True, "deliverable": True, "branch": "fix/x", "default_branch": "main",
                "ahead": 1, "dirty": False, "has_repo": True, "reason": "", "pr": None}
    monkeypatch.setattr("glyph.improve.deliver.part_status", fake_status)

    async def no_repo(pid, root_=""):
        return None
    monkeypatch.setattr(srv, "_github_repo_for_project", no_repo)

    # `list_sessions` is most-recent-first, so "newest" owns api's branch.
    newest = [p for p in (await srv.session_delivery("newest"))["parts"] if p["deliverable"]]
    assert [p["part"] for p in newest] == ["api"], "its own repository, not the whole project"

    older = [p for p in (await srv.session_delivery("older"))["parts"] if p["deliverable"]]
    assert older == [], "an earlier session in the same repo does not claim the branch"

    other = [p for p in (await srv.session_delivery("elsewhere"))["parts"] if p["deliverable"]]
    assert [p["part"] for p in other] == ["web"], "and a session elsewhere sees only its own"


# --- merge_proposal_pr / file_proposal_as_issue ---------------------------------------------------
#
# Both were missing from this file's guard, and both asked for "the project's GitHub repo" with no
# directory — which returns whichever row was adopted first. Every other proposal-scoped action here
# resolves the root; these two did not, and the suite stayed green because its doubles are all
# single-repo.

class _Repos:
    def __init__(self):
        self.merged = []
        self.filed = []

    async def merge_pr(self, slug, number, strategy="squash", delete_branch=True):
        self.merged.append((slug, number))
        return {"ok": True}

    async def sync(self, slug):
        return {"ok": True}

    async def list_issues(self, slug, state):
        return {"ok": True, "issues": []}

    async def is_public(self, slug):
        return False

    async def ensure_label(self, slug, name, colour, desc):
        return {"ok": True}

    async def create_issue(self, slug, title, body, labels=None):
        self.filed.append((slug, title))
        return {"ok": True, "issue_url": f"https://github.com/x/y/issues/9"}


async def _two_repos(db, api_root, web_root):
    await db.add_github_repo("acme__api", "https://github.com/acme/api", api_root, "main",
                             "gated_pr", "p1", "propose")
    await db.add_github_repo("acme__web", "https://github.com/acme/web", web_root, "main",
                             "gated_pr", "p1", "propose")


@pytest.mark.asyncio
async def test_merging_a_pr_uses_the_proposals_own_repository(tmp_path, monkeypatch):
    """`gh pr merge <n>` takes only a number and resolves the repository from the clone it runs in.
    Handed the wrong clone it does not fail — it squash-merges whatever PR carries that number
    there, to that repo's default branch, and deletes its branch."""
    from glyph import server
    db, pdir, api_root, web_root = await _multi_part_project(tmp_path, monkeypatch, server)
    await _two_repos(db, api_root, web_root)
    ProposalStore(pdir).save([_prop("1", part="web", status="pr_open",
        source={"pr_url": "https://github.com/acme/web/pull/12"})])
    repos = _Repos()
    monkeypatch.setattr(server, "_repo_manager", lambda: repos)

    res = await server.merge_proposal_pr("p1", "1", server.MergePr())
    assert res["ok"] is True
    assert repos.merged == [("acme__web", 12)]        # web's clone, not the first-adopted api


@pytest.mark.asyncio
async def test_filing_an_issue_uses_the_proposals_own_tracker(tmp_path, monkeypatch):
    from glyph import server
    db, pdir, api_root, web_root = await _multi_part_project(tmp_path, monkeypatch, server)
    await _two_repos(db, api_root, web_root)
    ProposalStore(pdir).save([_prop("1", part="web")])
    repos = _Repos()
    monkeypatch.setattr(server, "_repo_manager", lambda: repos)

    await server.file_proposal_as_issue("p1", "1")
    assert [slug for slug, _t in repos.filed] == ["acme__web"]


@pytest.mark.asyncio
async def test_a_proposal_that_names_no_part_is_refused_by_both(tmp_path, monkeypatch):
    from glyph import server
    db, pdir, api_root, web_root = await _multi_part_project(tmp_path, monkeypatch, server)
    await _two_repos(db, api_root, web_root)
    ProposalStore(pdir).save([_prop("1", part="", status="pr_open",
        source={"pr_url": "https://github.com/acme/web/pull/12"})])

    def explode():
        raise AssertionError("acted on a proposal that doesn't say which repository it is in")
    monkeypatch.setattr(server, "_repo_manager", explode)

    assert (await server.merge_proposal_pr("p1", "1", server.MergePr()))["ok"] is False
    assert (await server.file_proposal_as_issue("p1", "1"))["ok"] is False


# --- dispatch_review_run / dispatch_initiative_build ----------------------------------------------

@pytest.mark.asyncio
async def test_review_and_initiative_resolve_the_proposals_own_repository(tmp_path, monkeypatch):
    """Both had `proposal` in scope and passed only `project_id`, so `_root_for` took the parts
    branch with want="" and returned None: Review-a-fix and Build-an-initiative were dead on every
    multi-repo project, while the directory each wanted was named precisely."""
    from glyph.improve.dispatch import dispatch_initiative_build, dispatch_review_run
    from glyph import server
    db, pdir, api_root, web_root = await _multi_part_project(tmp_path, monkeypatch, server)
    import glyph.improve.dispatch as d
    monkeypatch.setattr(d, "project_dir", lambda pid: str(pdir))
    monkeypatch.setattr(d, "has_verification", lambda wd, preview_url="": True)

    ProposalStore(pdir).save([
        _prop("r1", part="web", status="delivered",
              source={"base_ref": "b", "orig_branch": "main", "fix_branch": "improve/x"}),
    ])
    seen = []

    async def rc(argv, cwd):
        seen.append(cwd)
        return ""

    class _Eng:
        async def enqueue(self, *a, **k):
            return None

    res = await dispatch_review_run(db, _Eng(), "p1", "r1", run_command=rc)
    assert res.get("error") != "no project directory"
    assert web_root in seen                      # the proposal's own checkout, not a refusal


@pytest.mark.asyncio
async def test_an_initiative_without_a_part_is_still_refused(tmp_path, monkeypatch):
    from glyph.improve.dispatch import dispatch_initiative_build
    from glyph import server
    from glyph.knowledge.improve import Proposal
    db, pdir, api_root, web_root = await _multi_part_project(tmp_path, monkeypatch, server)
    import glyph.improve.dispatch as d
    monkeypatch.setattr(d, "project_dir", lambda pid: str(pdir))
    ProposalStore(pdir).save([Proposal(
        id="i1", category="initiative", area="", title="t", rationale="r", planned_change="c",
        tier="subjective", source={}, est_risk="low", status="proposed", part="")])

    async def rc(argv, cwd):
        raise AssertionError("touched a checkout for an initiative that names no repository")

    res = await dispatch_initiative_build(db, object(), "p1", "i1", run_command=rc)
    assert res["ok"] is False


# --- the single-part case ------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_one_part_needs_no_naming(tmp_path, monkeypatch):
    """Refusing here was a quiet disaster. `backfill_parts` gives every pre-existing project's
    root_dir a single part row, and every proposal written before `part` existed has none — so Fix,
    Merge, PR and Review answered "no project directory" on five of six real projects. With one part
    there is nothing to guess: `resolve_parts` already draws the line the same way."""
    from glyph.improve.dispatch import _root_for
    from glyph import server
    pdir = tmp_path / "app" / "p1"; pdir.mkdir(parents=True)
    solo = tmp_path / "solo"; solo.mkdir()
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P")
    await db.create_part("p1", "Solo", str(solo))

    assert await _root_for(db, "p1", _prop("1", part="")) == str(solo)
    assert await _root_for(db, "p1", _prop("1", part="Solo")) == str(solo)


@pytest.mark.asyncio
async def test_two_parts_still_refuse_to_guess(tmp_path, monkeypatch):
    from glyph.improve.dispatch import _root_for
    from glyph import server
    db, pdir, api_root, web_root = await _multi_part_project(tmp_path, monkeypatch, server)
    assert await _root_for(db, "p1", _prop("1", part="")) is None
