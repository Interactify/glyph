"""Shared GitHub issue-run dispatch (used by the action endpoints + the autonomous poller)."""
from glyph.github.dispatch import issue_directive, dispatch_issue_run


def test_directive_triage_mentions_read_and_comment_no_code():
    d = issue_directive("o__r", 4, "triage", "/ws/repos/o__r")
    assert "read_issue" in d and "comment_issue" in d
    assert "not change code" in d.lower() or "do not change" in d.lower()


def test_directive_fix_mentions_pr_and_reference():
    d = issue_directive("o__r", 4, "fix", "/ws/repos/o__r")
    assert "open_pr" in d and "#4" in d


def test_directive_watch_defers_to_autonomy_level():
    d = issue_directive("o__r", 7, "watch", "/ws/repos/o__r")
    assert "autonomy level" in d.lower()


class FakeDB:
    def __init__(self, repo):
        self._repo = repo
        self.sessions = []
        self.workdirs = {}
        self.created_projects = []   # (id, name)
        self.project_roots = {}      # id -> root_dir
        self.repo_project = {}       # slug -> project_id (persisted)
        self.github_links = {}       # sid -> {issue, action, pr_number, pr_url}
        self.parts = {}              # project_id -> [part rows]; a repo-project has none
    async def list_parts(self, project_id):
        return self.parts.get(project_id, [])
    async def get_github_repo(self, slug):
        return self._repo if (self._repo and self._repo["slug"] == slug) else None
    async def create_session(self, sid, project_id, title, kind="normal"):
        self.sessions.append((sid, project_id, title, kind))
    async def set_session_github(self, sid, *, issue=None, action=None, pr_number=None, pr_url=None):
        cur = self.github_links.setdefault(sid, {})
        for k, v in (("issue", issue), ("action", action), ("pr_number", pr_number), ("pr_url", pr_url)):
            if v is not None:
                cur[k] = v
    async def set_session_working_dir(self, sid, wd):
        self.workdirs[sid] = wd
    async def create_project(self, id, name, role="", root_dir=""):
        self.created_projects.append((id, name))
        if root_dir:
            self.project_roots.setdefault(id, root_dir)
    async def set_project_root_dir(self, id, root_dir):
        self.project_roots[id] = root_dir
    async def set_github_repo_project(self, slug, project_id):
        self.repo_project[slug] = project_id


class FakeEngine:
    def __init__(self):
        self.enqueued = []
        self.auto_approved = []
    async def enqueue(self, sid, project_id, text, **kw):
        self.enqueued.append((sid, project_id, text))
    async def set_auto_approve(self, sid, enabled):
        self.auto_approved.append((sid, enabled))


async def test_dispatch_creates_github_session_and_enqueues():
    repo = {"slug": "o__r", "project_id": "p1", "local_path": "/ws/repos/o__r"}
    db, eng = FakeDB(repo), FakeEngine()
    sid = await dispatch_issue_run(db, eng, "o__r", 4, "fix")
    assert sid is not None
    assert db.sessions[0][1] == "p1" and db.sessions[0][3] == "github"  # kind=github, repo's project
    assert db.workdirs[sid] == "/ws/repos/o__r"
    assert eng.enqueued[0][0] == sid and "#4" in eng.enqueued[0][2]
    # The run is linked to its issue so the board can show its state.
    assert db.github_links[sid] == {"issue": 4, "action": "fix"}


async def test_dispatch_unknown_repo_returns_none():
    db, eng = FakeDB(None), FakeEngine()
    assert await dispatch_issue_run(db, eng, "no__repo", 1, "triage") is None
    assert eng.enqueued == []


async def test_dispatch_auto_repo_marks_session_fully_auto_approved():
    # 'auto' = fully autonomous: no approval prompts for outward actions OR risky shell/files.
    repo = {"slug": "o__r", "project_id": "p1", "local_path": "/ws", "autonomy_level": "auto"}
    db, eng = FakeDB(repo), FakeEngine()
    sid = await dispatch_issue_run(db, eng, "o__r", 4, "fix")
    assert (sid, True) in eng.auto_approved


async def test_dispatch_propose_repo_stays_gated():
    repo = {"slug": "o__r", "project_id": "p1", "local_path": "/ws", "autonomy_level": "propose"}
    db, eng = FakeDB(repo), FakeEngine()
    await dispatch_issue_run(db, eng, "o__r", 4, "fix")
    assert eng.auto_approved == []  # propose still asks


async def test_ensure_repo_project_points_root_at_the_clone():
    # On repo-add: the repo gets a project pointed at the clone, so it shows in the project list and
    # Improve/Atlas resolve the code. Idempotent + always (re)sets root_dir.
    from glyph.github.dispatch import ensure_repo_project
    repo = {"slug": "Owner__app", "project_id": "", "local_path": "/ws/repos/Owner__app"}
    db = FakeDB(repo)
    pid = await ensure_repo_project(db, repo)
    assert pid == "github__Owner__app"
    assert db.project_roots["github__Owner__app"] == "/ws/repos/Owner__app"   # Improve/Atlas can find it
    assert db.repo_project["Owner__app"] == "github__Owner__app"
    # calling again (already bound) still ensures root_dir, doesn't rebind
    await ensure_repo_project(db, {**repo, "project_id": "github__Owner__app"})
    assert db.project_roots["github__Owner__app"] == "/ws/repos/Owner__app"


async def test_dispatch_creates_a_repo_project_when_repo_has_none():
    # A repo with no bound project → its github sessions get their own project named after the repo,
    # so they're easy to find (not dumped into the default project).
    repo = {"slug": "Owner__app", "project_id": "", "local_path": "/ws/repos/Owner__app"}
    db, eng = FakeDB(repo), FakeEngine()
    await dispatch_review_run(db, eng, "Owner__app")
    assert db.sessions[0][1] == "github__Owner__app"                 # session lands in the repo project
    assert ("github__Owner__app", "Owner/app") in db.created_projects  # named after the repo
    assert db.repo_project["Owner__app"] == "github__Owner__app"      # persisted onto the repo row


# --- PR + proactive-review dispatch (Slices 3/4) ---
from glyph.github.dispatch import pr_directive, review_directive, dispatch_pr_run, dispatch_review_run


def test_pr_directive_review_mentions_read_and_review():
    d = pr_directive("o__r", 7, "review", "/ws/repos/o__r")
    assert "read_pr" in d and "review_pr" in d and "#7" in d


def test_pr_directive_comment_uses_comment_pr():
    d = pr_directive("o__r", 7, "comment", "/ws/repos/o__r")
    assert "comment_pr" in d


def test_review_directive_opens_issues():
    d = review_directive("o__r", "/ws/repos/o__r")
    assert "create_issue" in d and "review" in d.lower()


async def test_dispatch_pr_run_enqueues():
    repo = {"slug": "o__r", "project_id": "p1", "local_path": "/ws/repos/o__r"}
    db, eng = FakeDB(repo), FakeEngine()
    sid = await dispatch_pr_run(db, eng, "o__r", 7, "review")
    assert sid is not None and db.sessions[0][3] == "github"
    assert "#7" in eng.enqueued[0][2]


async def test_dispatch_review_run_enqueues_repo_level():
    repo = {"slug": "o__r", "project_id": "p1", "local_path": "/ws/repos/o__r"}
    db, eng = FakeDB(repo), FakeEngine()
    sid = await dispatch_review_run(db, eng, "o__r")
    assert sid is not None and db.sessions[0][3] == "github"
    assert "create_issue" in eng.enqueued[0][2]


async def test_a_repo_that_is_one_part_of_a_project_never_repoints_that_project(db):
    """`ensure_repo_project` exists to give a standalone repo its own project so its Improve and
    Atlas tabs find the clone. It assumes one repo per project, and always (re)points root_dir at
    that clone.

    Adopting the parts of a multi-repo project attaches each part's repo to the SHARED project. That
    turned this into a rewriter: whichever part was touched last became the whole project's root, so
    a four-repo solution had its Atlas built over whichever repo happened to go through here — in
    the observed case the marketing site, while the default part was the API.

    A project that has parts already knows its root: it mirrors the default part. There is nothing
    to create and nothing to repoint, so this returns the project and touches nothing."""
    from glyph.github.dispatch import ensure_repo_project

    await db.create_project("solution", "Acme", root_dir="/w/api")
    await db.create_part("solution", "api", "/w/api")
    await db.create_part("solution", "site", "/w/site")
    before = (await db.get_project("solution"))["root_dir"]

    pid = await ensure_repo_project(db, {"slug": "acme__site", "project_id": "solution",
                                         "local_path": "/w/site"})
    assert pid == "solution"
    assert (await db.get_project("solution"))["root_dir"] == before

    # A standalone repo — no parts — still gets its own project pointed at the clone, unchanged.
    pid2 = await ensure_repo_project(db, {"slug": "acme__solo", "local_path": "/w/solo"})
    assert (await db.get_project(pid2))["root_dir"] == "/w/solo"


async def test_a_fix_runs_in_the_repository_its_proposal_is_about(db):
    """`dispatch_fix_run` branches and commits in a working directory. It used the project's single
    root, so on a four-repo solution a proposal about the render node was worked on in the API's
    checkout — Glyph editing one repository while hunting for code that lives in another.

    A proposal that names its part resolves to THAT part. One that names none, in a project that
    has parts, resolves to nothing at all: guessing is what caused the damage, and refusing is
    visible while a wrong guess is not. A project with no parts is unchanged."""
    from glyph.improve.dispatch import _root_for
    from glyph.knowledge.improve import Proposal

    def prop(part=""):
        return Proposal(id="p", category="integration", area="http", title="t", rationale="r",
                        planned_change="c", tier="advisory", source={}, est_risk="low", part=part)

    await db.create_project("solution", "Acme", root_dir="")
    await db.create_part("solution", "acme-api", "/w/api")
    await db.create_part("solution", "acme-render-v2", "/w/render")

    assert await _root_for(db, "solution", prop("acme-render-v2")) == "/w/render"
    assert await _root_for(db, "solution", prop("acme-api")) == "/w/api"
    # No part recorded, but the project has several: refuse rather than pick one.
    assert await _root_for(db, "solution", prop("")) is None
    # A part name that no longer exists is equally not a licence to guess.
    assert await _root_for(db, "solution", prop("deleted-part")) is None

    # A single-repository project keeps working exactly as before, with or without a proposal.
    await db.create_project("solo", "Solo", root_dir="/w/solo")
    assert await _root_for(db, "solo", prop("")) == "/w/solo"
    assert await _root_for(db, "solo", None) == "/w/solo"
