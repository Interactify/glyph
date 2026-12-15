import asyncio
import pytest

from glyph.knowledge.improve import Proposal, ProposalStore
from glyph.improve.dispatch import dispatch_fix_run, dispatch_initiative_build
from glyph.agent.locks import RepoLocks


class FakeEngine:
    def __init__(self):
        self.enqueued = []
        self.repo_locks = RepoLocks()

    async def enqueue(self, session_id, project_id, text, **kw):
        self.enqueued.append({"session_id": session_id, "text": text, "force_skill": kw.get("force_skill")})


def _stacking_git(branch="main"):
    """A run_command that tracks the checked-out branch so dispatch's stacking checkout verifies.
    `git checkout X` switches; `rev-parse --abbrev-ref HEAD` returns the current branch."""
    state = {"branch": branch}

    async def rc(argv, cwd):
        a = argv[1:]
        if a[:1] == ["checkout"]:
            state["branch"] = a[1]
            return ""
        if a[:2] == ["rev-parse", "--abbrev-ref"]:
            return state["branch"] + "\n"
        if a[:2] == ["rev-parse", "--verify"]:
            return ""                       # improve/autopilot doesn't exist yet → first fix, base = HEAD
        return ""
    return rc


class FakeDB:
    def __init__(self, root, session=None, delivery="branch", autonomy="auto"):
        self._root = root
        self.sessions = {}
        self._session = session
        self._delivery = delivery
        self._autonomy = autonomy

    async def get_autopilot(self, project_id):
        return {"state": "off", "delivery": self._delivery}

    async def list_github_repos(self):
        # Ship mode only skips stacking where the repository has actually been opted in — the real
        # `RepoManager` row shape, `autonomy_level` included.
        return [{"slug": "acme__x", "local_path": self._root, "project_id": "p1",
                 "autonomy_level": self._autonomy}]

    async def get_session(self, sid):
        return self._session

    async def list_parts(self, project_id):

        return []          # these doubles model a single-repository project


    async def get_project(self, pid):
        return {"id": pid, "root_dir": self._root}

    async def list_sessions(self, pid):
        return []

    async def create_session(self, sid, pid, title, **kw):
        self.sessions[sid] = {"proposal_id": kw.get("proposal_id"), "project_id": pid}

    async def set_session_working_dir(self, sid, wd):
        self.sessions[sid]["working_dir"] = wd


def _seed(project_dir, status="proposed"):
    ProposalStore(project_dir).save([Proposal(
        id="p1", category="bugfix", area="a.py", title="[F401] x", rationale="r",
        planned_change="c", tier="verifiable",
        source={"tool": "ruff", "rule_id": "F401", "file": "a.py", "line": 1, "severity": "low"},
        est_risk="low", status=status)])


@pytest.mark.asyncio
async def test_dispatch_no_verification_marks_needs_manual(tmp_path, monkeypatch):
    code = tmp_path / "code"; code.mkdir()          # bare dir: no tests, no build script, no preview URL
    pdir = tmp_path / "app"; pdir.mkdir()
    _seed(str(pdir))
    import glyph.improve.dispatch as d
    monkeypatch.setattr(d, "project_dir", lambda pid: str(pdir))

    async def rc(argv, cwd):
        return ""
    res = await dispatch_fix_run(FakeDB(str(code)), FakeEngine(), "p1", "p1", run_command=rc)
    assert res["ok"] is False and res["status"] == "needs_manual"
    assert ProposalStore(str(pdir)).load()[0].status == "needs_manual"


@pytest.mark.asyncio
async def test_dispatch_proceeds_on_build_only_project_without_tests(tmp_path, monkeypatch):
    # a Next.js-style app: package.json has a `build`/`lint` script but NO `test` script. The gate can
    # still verify via build + boot smoke, so autopilot must NOT refuse it as "no tests".
    code = tmp_path / "code"; code.mkdir()
    (code / "package.json").write_text('{"scripts": {"build": "next build", "lint": "next lint"}}')
    pdir = tmp_path / "app"; pdir.mkdir()
    _seed(str(pdir))
    import glyph.improve.dispatch as d
    monkeypatch.setattr(d, "project_dir", lambda pid: str(pdir))
    eng = FakeEngine()

    res = await dispatch_fix_run(FakeDB(str(code)), eng, "p1", "p1", run_command=_stacking_git())
    assert res["ok"] is True and res["status"] == "in_progress"     # dispatched, not needs_manual
    assert eng.enqueued


@pytest.mark.asyncio
async def test_dispatch_enqueues_fix_with_harden_skill(tmp_path, monkeypatch):
    code = tmp_path / "code"; code.mkdir()
    pdir = tmp_path / "app"; pdir.mkdir()
    _seed(str(pdir))
    import glyph.improve.dispatch as d
    monkeypatch.setattr(d, "project_dir", lambda pid: str(pdir))
    monkeypatch.setattr(d, "has_verification", lambda wd, preview_url="": True)
    eng = FakeEngine()

    res = await dispatch_fix_run(FakeDB(str(code)), eng, "p1", "p1", run_command=_stacking_git())
    assert res["ok"] is True and res["status"] == "in_progress" and res["session_id"]
    assert eng.enqueued and eng.enqueued[0]["force_skill"] == "harden"
    loaded = ProposalStore(str(pdir)).load()[0]
    assert loaded.status == "in_progress"
    assert loaded.source.get("base_ref") and "orig_branch" in loaded.source   # baseline captured
    assert loaded.source.get("fix_branch") == "improve/fix-p1"                # stacked on its own branch
    assert loaded.source.get("fix_session_id") == res["session_id"]           # session linked for the log


@pytest.mark.asyncio
async def test_retry_of_rejected_proposal_feeds_the_failure_back(tmp_path, monkeypatch):
    # A gate-REJECTED proposal carrying last_gate: retrying it must feed the reason back (route-back)
    # and refresh the self-repair budget, so the retry is informed instead of repeating the failure.
    code = tmp_path / "code"; code.mkdir()
    pdir = tmp_path / "app"; pdir.mkdir()
    ProposalStore(str(pdir)).save([Proposal(
        id="p1", category="bugfix", area="a.py", title="[F401] x", rationale="r", planned_change="c",
        tier="verifiable", est_risk="low", status="failed",
        source={"tool": "ruff", "rule_id": "F401", "file": "a.py", "line": 1, "severity": "low",
                "attempts": 2, "last_gate": {"reason": "gate failed: build",
                                             "checks": {"suite": True, "build": False},
                                             "failures": {"build": "tsc error TS2322 on a.py"}}})])
    import glyph.improve.dispatch as d
    monkeypatch.setattr(d, "project_dir", lambda pid: str(pdir))
    monkeypatch.setattr(d, "has_verification", lambda wd, preview_url="": True)
    eng = FakeEngine()

    res = await dispatch_fix_run(FakeDB(str(code)), eng, "p1", "p1", run_command=_stacking_git())
    assert res["ok"] is True
    # the directive the agent receives carries the recorded failure
    assert "REJECTED" in eng.enqueued[0]["text"] and "tsc error TS2322" in eng.enqueued[0]["text"]
    loaded = ProposalStore(str(pdir)).load()[0]
    assert "last_gate" not in loaded.source              # consumed → not stale on the next round
    assert loaded.source.get("attempts") == 1            # self-repair budget refreshed


@pytest.mark.asyncio
async def test_dispatch_subjective_uses_improve_code_skill(tmp_path, monkeypatch):
    code = tmp_path / "code"; code.mkdir()
    pdir = tmp_path / "app"; pdir.mkdir()
    ProposalStore(str(pdir)).save([Proposal(
        id="s1", category="ux", area="pkg", title="t", rationale="r", planned_change="c",
        tier="subjective", source={"area": "pkg"}, est_risk="med", status="proposed")])
    import glyph.improve.dispatch as d
    monkeypatch.setattr(d, "project_dir", lambda pid: str(pdir))
    monkeypatch.setattr(d, "has_verification", lambda wd, preview_url="": True)
    eng = FakeEngine()

    res = await dispatch_fix_run(FakeDB(str(code)), eng, "p1", "s1", run_command=_stacking_git())
    assert res["ok"] is True and eng.enqueued[0]["force_skill"] == "improve-code"


@pytest.mark.asyncio
async def test_dispatch_subjective_empty_area_is_pointed_to_plan(tmp_path, monkeypatch):
    code = tmp_path / "code"; code.mkdir()
    pdir = tmp_path / "app"; pdir.mkdir()
    ProposalStore(str(pdir)).save([Proposal(
        id="s1", category="ux", area="", title="t", rationale="r", planned_change="c",
        tier="subjective", source={"area": ""}, est_risk="med", status="proposed")])
    import glyph.improve.dispatch as d
    monkeypatch.setattr(d, "project_dir", lambda pid: str(pdir))
    monkeypatch.setattr(d, "has_verification", lambda wd, preview_url="": True)
    eng = FakeEngine()

    async def rc(argv, cwd):
        return ""
    res = await dispatch_fix_run(FakeDB(str(code)), eng, "p1", "s1", run_command=rc)
    # A whole-project subjective change has no scope gate, so it is too large for one pull request:
    # refused with a pointer to Plan (test_plan_large_findings.py), and the card is left as it was.
    assert res["status"] == "needs_plan" and not eng.enqueued
    assert ProposalStore(str(pdir)).load()[0].status == "proposed"


@pytest.mark.asyncio
async def test_dispatch_rejects_when_already_in_progress(tmp_path, monkeypatch):
    # "in_progress" alone is no longer proof a run is going — a stopped or deleted session used to
    # leave the lease held forever. It has to be backed by a LIVE session, which is what this asserts.
    # The stale-lease side is covered in test_improve_stale_lease.py.
    code = tmp_path / "code"; code.mkdir()
    pdir = tmp_path / "app"; pdir.mkdir()
    ProposalStore(str(pdir)).save([Proposal(
        id="p1", category="bugfix", area="a.py", title="[F401] x", rationale="r",
        planned_change="c", tier="verifiable",
        source={"tool": "ruff", "rule_id": "F401", "file": "a.py", "line": 1, "severity": "low",
                "fix_session_id": "live-1"},
        est_risk="low", status="in_progress")])
    import glyph.improve.dispatch as d
    monkeypatch.setattr(d, "project_dir", lambda pid: str(pdir))
    monkeypatch.setattr(d, "has_verification", lambda wd, preview_url="": True)
    eng = FakeEngine()

    async def rc(argv, cwd):
        return ""
    db = FakeDB(str(code), session={"id": "live-1", "status": "running"})
    res = await dispatch_fix_run(db, eng, "p1", "p1", run_command=rc)
    assert res["ok"] is False and res["status"] == "in_progress"
    assert eng.enqueued == []
    assert not eng.enqueued                                   # nothing dispatched


@pytest.mark.asyncio
async def test_dispatch_refuses_a_dirty_tree_it_cannot_set_aside(tmp_path, monkeypatch):
    """A dirty tree is no longer refused on sight — it is set aside and given back
    (test_dispatch_dirty_tree.py). But the reason the refusal existed has not gone away: a fix cut
    from a tree still holding the user's work carries it onto the fix branch and into the PR. So
    when the stash does NOT take (an old git, a repository mid-merge, a hook) the dispatch still
    refuses — this fake's `git stash push` returns success and does nothing, which is exactly how
    that failure presents, since run_command drops exit codes."""
    code = tmp_path / "code"; code.mkdir()
    pdir = tmp_path / "app"; pdir.mkdir()
    _seed(str(pdir))
    import glyph.improve.dispatch as d
    monkeypatch.setattr(d, "project_dir", lambda pid: str(pdir))
    monkeypatch.setattr(d, "has_verification", lambda wd, preview_url="": True)
    eng = FakeEngine()

    async def rc(argv, cwd):
        if argv[:2] == ["git", "status"]:
            return " M some_file.py\n"                        # dirty working tree, and stays dirty
        return ""
    res = await dispatch_fix_run(FakeDB(str(code)), eng, "p1", "p1", run_command=rc)
    assert res["ok"] is False and res["status"] == "dirty"
    assert not eng.enqueued
    assert ProposalStore(str(pdir)).load()[0].status == "proposed"   # untouched


def _seed_initiative(project_dir):
    ProposalStore(project_dir).save([Proposal(
        id="i1", category="initiative", area="", title="Add a contact form", rationale="serves leads",
        planned_change="add /contact", tier="subjective", source={"effort": "medium"}, est_risk="med",
        status="proposed")])


@pytest.mark.asyncio
async def test_dispatch_initiative_build_creates_session_on_named_branch(tmp_path, monkeypatch):
    code = tmp_path / "code"; code.mkdir()
    pdir = tmp_path / "app"; pdir.mkdir()
    _seed_initiative(str(pdir))
    import glyph.improve.dispatch as d
    monkeypatch.setattr(d, "project_dir", lambda pid: str(pdir))
    monkeypatch.setattr(d, "has_verification", lambda wd, preview_url="": True)
    eng = FakeEngine()

    async def rc(argv, cwd):
        if argv[:2] == ["git", "rev-parse"] and "--abbrev-ref" in argv:
            return "main\n"
        return ""
    res = await dispatch_initiative_build(FakeDB(str(code)), eng, "p1", "i1", run_command=rc)
    assert res["ok"] is True and res["status"] == "in_progress" and res["session_id"]
    p = ProposalStore(str(pdir)).load()[0]
    assert p.status == "in_progress"
    assert p.source["initiative_branch"] == "initiative/i1"
    assert p.source["orig_branch"] == "main" and p.source.get("base_ref")
    assert p.source["fix_session_id"] == res["session_id"]
    # the build directive names the branch and says don't merge/push (human reviews)
    assert "initiative/i1" in eng.enqueued[0]["text"] and "do not merge" in eng.enqueued[0]["text"].lower()


@pytest.mark.asyncio
async def test_dispatch_initiative_rejects_non_initiative(tmp_path, monkeypatch):
    pdir = tmp_path / "app"; pdir.mkdir()
    _seed(str(pdir))                                          # a plain bugfix proposal, not an initiative
    import glyph.improve.dispatch as d
    monkeypatch.setattr(d, "project_dir", lambda pid: str(pdir))
    res = await dispatch_initiative_build(FakeDB(str(tmp_path)), FakeEngine(), "p1", "p1", run_command=None)
    assert res["ok"] is False and res["status"] == "invalid"


@pytest.mark.asyncio
async def test_dispatch_stacks_fix_on_the_autopilot_tip(tmp_path, monkeypatch):
    """The conflict cure: when improve/autopilot exists, a new fix is BUILT FROM its tip (not the user's
    HEAD), so it sees prior fixes and delivers without conflict. Proven against real git."""
    import subprocess
    code = tmp_path / "code"; code.mkdir()

    def g(*a):
        subprocess.run(["git", *a], cwd=code, check=True, capture_output=True)
    g("init", "-q"); g("config", "user.email", "t@t"); g("config", "user.name", "t")
    (code / "package.json").write_text('{"deps":{"a":"1"}}')
    g("add", "-A"); g("commit", "-qm", "base")
    home = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=code,
                          capture_output=True, text=True).stdout.strip()
    # an integration branch that already carries one fix (bumped a → 2)
    g("checkout", "-q", "-b", "improve/autopilot")
    (code / "package.json").write_text('{"deps":{"a":"2"}}')
    g("add", "-A"); g("commit", "-qm", "fix1")
    g("checkout", "-q", home)                                 # user's branch is still at base (a:1)

    pdir = tmp_path / "app"; pdir.mkdir()
    _seed(str(pdir))
    import glyph.improve.dispatch as d
    monkeypatch.setattr(d, "project_dir", lambda pid: str(pdir))
    monkeypatch.setattr(d, "has_verification", lambda wd, preview_url="": True)

    async def rc(argv, cwd):
        return subprocess.run(argv, cwd=cwd, capture_output=True, text=True).stdout

    res = await dispatch_fix_run(FakeDB(str(code)), FakeEngine(), "p1", "p1", run_command=rc)
    assert res["ok"] is True
    # The BRANCH carries the integration branch's content (fix1: a→2) — that is what stacking means.
    # The working tree is deliberately left alone: dispatch no longer checks out, because the run can
    # be hours away and the tree belongs to whatever is running now (test_improve_queued_fixes.py).
    on_branch = subprocess.run(["git", "show", "improve/fix-p1:package.json"], cwd=code,
                               capture_output=True, text=True).stdout
    assert '"a":"2"' in on_branch
    assert '"a":"1"' in (code / "package.json").read_text()
    # and improve/fix-p1 has improve/autopilot as an ancestor → delivering it back is conflict-free
    anc = subprocess.run(["git", "merge-base", "--is-ancestor", "improve/autopilot", "improve/fix-p1"],
                         cwd=code)
    assert anc.returncode == 0
    assert ProposalStore(str(pdir)).load()[0].source["base_ref"]   # the autopilot tip sha


def _repo_with_a_delivered_fix(tmp_path):
    """A repo where improve/fix-p1 carries a DELIVERED commit that the user's branch does not — the
    ordinary manual path: the fix was merged nowhere, improve/autopilot does not exist."""
    import subprocess
    code = tmp_path / "code"; code.mkdir()

    def g(*a):
        subprocess.run(["git", *a], cwd=code, check=True, capture_output=True)
    g("init", "-q"); g("config", "user.email", "t@t"); g("config", "user.name", "t")
    (code / "a.py").write_text("x = 1\n")
    (code / "package.json").write_text('{"scripts":{"build":"true"}}')
    g("add", "-A"); g("commit", "-qm", "base")
    home = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=code,
                          capture_output=True, text=True).stdout.strip()
    g("checkout", "-q", "-b", "improve/fix-p1")
    (code / "a.py").write_text("x = 2   # the delivered fix\n")
    g("add", "-A"); g("commit", "-qm", "the delivered fix")
    delivered = subprocess.run(["git", "rev-parse", "HEAD"], cwd=code,
                               capture_output=True, text=True).stdout.strip()
    g("checkout", "-q", home)
    return code, home, delivered


@pytest.mark.asyncio
async def test_a_fix_branch_holding_committed_work_is_never_reset(tmp_path, monkeypatch):
    """`git branch -f` on a DELIVERED proposal's branch throws the delivered commits away — reachable
    only through the reflog. The new "Fix findings" button is the first caller that can reach this
    state, and the right answer is to CONTINUE the delivered work, not restart from before it."""
    import subprocess
    code, home, delivered = _repo_with_a_delivered_fix(tmp_path)
    pdir = tmp_path / "app"; pdir.mkdir()
    _seed(str(pdir), status="delivered")
    import glyph.improve.dispatch as d
    monkeypatch.setattr(d, "project_dir", lambda pid: str(pdir))
    monkeypatch.setattr(d, "has_verification", lambda wd, preview_url="": True)

    async def rc(argv, cwd):
        return subprocess.run(argv, cwd=cwd, capture_output=True, text=True).stdout

    res = await dispatch_fix_run(FakeDB(str(code)), FakeEngine(), "p1", "p1", run_command=rc)

    assert res["ok"] is True
    kept = subprocess.run(["git", "merge-base", "--is-ancestor", delivered, "improve/fix-p1"], cwd=code)
    assert kept.returncode == 0, "the delivered commit was orphaned by branch -f"
    assert "x = 2" in subprocess.run(["git", "show", "improve/fix-p1:a.py"], cwd=code,
                                     capture_output=True, text=True).stdout
    base_ref = ProposalStore(str(pdir)).load()[0].source["base_ref"]
    assert base_ref == delivered, "the new work must build ON the delivered change, so the gate " \
                                  "diffs only what this run adds"


@pytest.mark.asyncio
async def test_a_rejected_attempt_still_resets_its_branch_on_retry(tmp_path, monkeypatch):
    """The other side of the boundary, and the dangerous one. `finalize_fix` commits leftover working
    changes onto the fix branch on EVERY run, pass or fail, so a gate-REJECTED attempt also leaves
    commits ahead of base_ref. Preserving those and basing the retry on them would make the gate diff
    against a base that already contains the rejected work: the out-of-scope files disappear from
    `changed`, `scoped_diff` flips to True, and the retry delivers exactly what the gate just refused.
    A retry starts from the base, as it always has."""
    import subprocess
    code, home, rejected = _repo_with_a_delivered_fix(tmp_path)      # same shape; different status
    base = subprocess.run(["git", "rev-parse", home], cwd=code, capture_output=True,
                          text=True).stdout.strip()
    pdir = tmp_path / "app"; pdir.mkdir()
    _seed(str(pdir), status="failed")                                # gate rejected it
    import glyph.improve.dispatch as d
    monkeypatch.setattr(d, "project_dir", lambda pid: str(pdir))
    monkeypatch.setattr(d, "has_verification", lambda wd, preview_url="": True)

    async def rc(argv, cwd):
        return subprocess.run(argv, cwd=cwd, capture_output=True, text=True).stdout

    res = await dispatch_fix_run(FakeDB(str(code)), FakeEngine(), "p1", "p1", run_command=rc)

    assert res["ok"] is True
    tip = subprocess.run(["git", "rev-parse", "improve/fix-p1"], cwd=code, capture_output=True,
                         text=True).stdout.strip()
    assert tip == base != rejected, "a rejected attempt's commits must not become the retry's base"
    assert ProposalStore(str(pdir)).load()[0].source["base_ref"] == base, (
        "the gate must keep diffing against the pre-fix base, or it stops being a gate")


@pytest.mark.asyncio
async def test_a_fix_branch_already_contained_in_the_base_is_still_reset(tmp_path, monkeypatch):
    """The no-op half: when the branch holds nothing the base does not, forcing it loses nothing —
    and that is what every existing caller (a re-dispatch of a rejected fix) hits."""
    import subprocess
    code = tmp_path / "code"; code.mkdir()

    def g(*a):
        subprocess.run(["git", *a], cwd=code, check=True, capture_output=True)
    g("init", "-q"); g("config", "user.email", "t@t"); g("config", "user.name", "t")
    (code / "package.json").write_text('{"scripts":{"build":"true"}}')
    g("add", "-A"); g("commit", "-qm", "base")
    stale = subprocess.run(["git", "rev-parse", "HEAD"], cwd=code, capture_output=True,
                           text=True).stdout.strip()
    g("branch", "improve/fix-p1")                     # an old, empty fix branch at the base
    (code / "package.json").write_text('{"scripts":{"build":"true"},"v":2}')
    g("add", "-A"); g("commit", "-qm", "later work on the user's branch")
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=code, capture_output=True,
                          text=True).stdout.strip()

    pdir = tmp_path / "app"; pdir.mkdir()
    _seed(str(pdir))
    import glyph.improve.dispatch as d
    monkeypatch.setattr(d, "project_dir", lambda pid: str(pdir))
    monkeypatch.setattr(d, "has_verification", lambda wd, preview_url="": True)

    async def rc(argv, cwd):
        return subprocess.run(argv, cwd=cwd, capture_output=True, text=True).stdout

    res = await dispatch_fix_run(FakeDB(str(code)), FakeEngine(), "p1", "p1", run_command=rc)

    assert res["ok"] is True
    tip = subprocess.run(["git", "rev-parse", "improve/fix-p1"], cwd=code, capture_output=True,
                         text=True).stdout.strip()
    assert tip == head != stale, "an ancestor branch must still be moved onto the current base"
    assert ProposalStore(str(pdir)).load()[0].source["base_ref"] == head


# --- whose attempt is this? ----------------------------------------------------------------------

def _seed_attempts(pdir, attempts, **extra):
    ProposalStore(pdir).save([Proposal(
        id="p1", category="bugfix", area="a.py", title="t", rationale="r", planned_change="c",
        tier="verifiable", est_risk="low", status="failed",
        source={"tool": "ruff", "rule_id": "F401", "file": "a.py", "line": 1, "severity": "low",
                "attempts": attempts, **extra})])


async def _dispatch(tmp_path, monkeypatch, attempts, *, self_repair=False, **extra):
    code = tmp_path / "code"; code.mkdir()
    pdir = tmp_path / "app"; pdir.mkdir()
    _seed_attempts(str(pdir), attempts, **extra)
    import glyph.improve.dispatch as d
    monkeypatch.setattr(d, "project_dir", lambda pid: str(pdir))
    monkeypatch.setattr(d, "has_verification", lambda wd, preview_url="": True)
    eng = FakeEngine()
    res = await dispatch_fix_run(FakeDB(str(code)), eng, "p1", "p1",
                                 run_command=_stacking_git(), self_repair=self_repair)
    assert res["ok"] is True
    return ProposalStore(str(pdir)).load()[0], eng


@pytest.mark.asyncio
async def test_pressing_fix_again_starts_with_a_full_self_repair_budget(tmp_path, monkeypatch):
    """A human pressing Fix is a deliberate NEW attempt. The budget was only refreshed when a
    `last_gate` happened to be sitting there to feed back — so after a self-repair chain had already
    converted its history into `repair_feedback`, the next manual run inherited an exhausted budget
    and one rejection ended it terminally."""
    p, _ = await _dispatch(tmp_path, monkeypatch, 2, repair_feedback="the build was red")
    assert p.source["attempts"] == 1


@pytest.mark.asyncio
async def test_the_reason_the_last_attempt_failed_still_rides_along(tmp_path, monkeypatch):
    """Refreshing the budget must not throw away WHY it failed — that route-back is the point."""
    p, eng = await _dispatch(tmp_path, monkeypatch, 2, repair_feedback="the build was red")
    assert "the build was red" in eng.enqueued[0]["text"]


@pytest.mark.asyncio
async def test_a_self_repair_redispatch_keeps_the_budget_it_was_given(tmp_path, monkeypatch):
    """finalize_fix counts the attempt UP and then re-dispatches; resetting here would make the loop
    retry forever."""
    p, _ = await _dispatch(tmp_path, monkeypatch, 2, self_repair=True)
    assert p.source["attempts"] == 2


@pytest.mark.asyncio
async def test_ship_mode_does_not_stack_a_fix_on_the_integration_branch(tmp_path, monkeypatch):
    """Stacking exists so independent fixes deliver onto ONE branch without conflicting. Ship mode
    has no such branch — each fix becomes its own PR, merged on its own. Basing on the integration
    tip there would put every earlier unmerged fix inside this fix's PR, which is exactly what
    taking work one item at a time is meant to prevent. A repo carrying that branch from an earlier
    branch-mode shift is the ordinary case, since branch mode is the default."""
    import subprocess
    code = tmp_path / "code"; code.mkdir()

    def g(*a):
        subprocess.run(["git", *a], cwd=code, check=True, capture_output=True)
    g("init", "-q"); g("config", "user.email", "t@t"); g("config", "user.name", "t")
    (code / "package.json").write_text('{"deps":{"a":"1"}}')
    g("add", "-A"); g("commit", "-qm", "base")
    home = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=code,
                          capture_output=True, text=True).stdout.strip()
    g("checkout", "-q", "-b", "improve/autopilot")            # left over from a branch-mode shift
    (code / "package.json").write_text('{"deps":{"a":"2"}}')
    g("add", "-A"); g("commit", "-qm", "an earlier fix nobody merged")
    g("checkout", "-q", home)

    pdir = tmp_path / "app"; pdir.mkdir()
    _seed(str(pdir))
    import glyph.improve.dispatch as d
    monkeypatch.setattr(d, "project_dir", lambda pid: str(pdir))
    monkeypatch.setattr(d, "has_verification", lambda wd, preview_url="": True)

    async def rc(argv, cwd):
        return subprocess.run(argv, cwd=cwd, capture_output=True, text=True).stdout

    res = await dispatch_fix_run(FakeDB(str(code), delivery="ship"), FakeEngine(), "p1", "p1",
                                 run_command=rc)
    assert res["ok"] is True
    on_branch = subprocess.run(["git", "show", "improve/fix-p1:package.json"], cwd=code,
                               capture_output=True, text=True).stdout
    assert '"a":"1"' in on_branch          # based on HEAD, NOT on the stale integration branch
    ancestor = subprocess.run(["git", "merge-base", "--is-ancestor", "improve/autopilot",
                               "improve/fix-p1"], cwd=code, capture_output=True)
    assert ancestor.returncode != 0        # the earlier unmerged fix is not inside this PR


@pytest.mark.asyncio
async def test_a_dispatch_lands_on_another_fixs_branch_and_refuses(tmp_path, monkeypatch):
    """The engine parks the checkout on `improve/fix-X` for the whole of X's run, and the tree is
    clean for long stretches of it — right after the checkout, and again from the agent's last
    commit through the gate's build and full suite. A second dispatch in that window passed the
    clean-tree guard and recorded `improve/fix-X` as ITS way back; every restore afterwards took the
    checkout there and the user's own branch was abandoned silently."""
    import subprocess
    code = tmp_path / "code"; code.mkdir()

    def g(*a):
        subprocess.run(["git", *a], cwd=code, check=True, capture_output=True)
    g("init", "-q"); g("config", "user.email", "t@t"); g("config", "user.name", "t")
    (code / "package.json").write_text("{}")
    g("add", "-A"); g("commit", "-qm", "base")
    g("checkout", "-q", "-b", "improve/fix-someone-else")     # another run owns the checkout

    pdir = tmp_path / "app"; pdir.mkdir()
    _seed(str(pdir))
    import glyph.improve.dispatch as d
    monkeypatch.setattr(d, "project_dir", lambda pid: str(pdir))
    monkeypatch.setattr(d, "has_verification", lambda wd, preview_url="": True)

    async def rc(argv, cwd):
        return subprocess.run(argv, cwd=cwd, capture_output=True, text=True).stdout

    # A fix that is genuinely running: an `in_progress` proposal whose session is live. Status
    # alone is not enough — a proposal killed mid-run keeps it forever, which is the whole reason
    # `_lease_is_live` exists and why a LEFTOVER branch must not read as a running fix.
    props = ProposalStore(str(pdir)).load()
    props.append(Proposal(id="running", category="bugfix", area="a.py", title="t", rationale="r",
                          planned_change="c", tier="verifiable",
                          source={"fix_session_id": "s-live"}, est_risk="low",
                          status="in_progress"))
    ProposalStore(str(pdir)).save(props)
    db = FakeDB(str(code), session={"status": "running"})

    res = await dispatch_fix_run(db, FakeEngine(), "p1", "p1", run_command=rc)
    assert res["ok"] is False and res["status"] == "busy"
    assert "improve/fix-someone-else" in res["error"]
    # …and nothing was recorded against the wrong branch
    saved = ProposalStore(str(pdir)).load()[0]
    assert (saved.source or {}).get("orig_branch") is None


@pytest.mark.asyncio
async def test_a_repo_that_ships_nothing_still_stacks_its_fixes(tmp_path, monkeypatch):
    """Ship mode is a project switch; whether a fix actually ships is a per-repository decision. On
    a repo still set to 'propose', `_ship_one` falls back to branch delivery — so if stacking had
    already been skipped, two fixes touching the same file collide at `git merge --no-ff` and the
    second is handed to a human. That is the DEFAULT state of every repository."""
    import subprocess
    code = tmp_path / "code"; code.mkdir()

    def g(*a):
        subprocess.run(["git", *a], cwd=code, check=True, capture_output=True)
    g("init", "-q"); g("config", "user.email", "t@t"); g("config", "user.name", "t")
    (code / "package.json").write_text('{"deps":{"a":"1"}}')
    g("add", "-A"); g("commit", "-qm", "base")
    home = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=code,
                          capture_output=True, text=True).stdout.strip()
    g("checkout", "-q", "-b", "improve/autopilot")
    (code / "package.json").write_text('{"deps":{"a":"2"}}')
    g("add", "-A"); g("commit", "-qm", "an earlier fix on the integration branch")
    g("checkout", "-q", home)

    pdir = tmp_path / "app"; pdir.mkdir()
    _seed(str(pdir))
    import glyph.improve.dispatch as d
    monkeypatch.setattr(d, "project_dir", lambda pid: str(pdir))
    monkeypatch.setattr(d, "has_verification", lambda wd, preview_url="": True)

    async def rc(argv, cwd):
        return subprocess.run(argv, cwd=cwd, capture_output=True, text=True).stdout

    res = await dispatch_fix_run(FakeDB(str(code), delivery="ship", autonomy="propose"),
                                 FakeEngine(), "p1", "p1", run_command=rc)
    assert res["ok"] is True
    on_branch = subprocess.run(["git", "show", "improve/fix-p1:package.json"], cwd=code,
                               capture_output=True, text=True).stdout
    assert '"a":"2"' in on_branch          # stacked, because this repo delivers to the branch


@pytest.mark.asyncio
async def test_a_leftover_fix_branch_is_not_mistaken_for_a_running_fix(tmp_path, monkeypatch):
    """A real checkout sat on the previous day's `improve/fix-…` with nothing running. Refusing
    there told the user "another fix is using this repository right now" — untrue, and with no
    remedy on the screen — for every one of that repository's 25 cards."""
    import subprocess
    code = tmp_path / "code"; code.mkdir()

    def g(*a):
        subprocess.run(["git", *a], cwd=code, check=True, capture_output=True)
    g("init", "-q"); g("config", "user.email", "t@t"); g("config", "user.name", "t")
    (code / "package.json").write_text("{}")
    g("add", "-A"); g("commit", "-qm", "base")
    g("branch", "-M", "main")
    g("checkout", "-q", "-b", "improve/fix-from-yesterday")

    pdir = tmp_path / "app"; pdir.mkdir()
    _seed(str(pdir))
    import glyph.improve.dispatch as d
    monkeypatch.setattr(d, "project_dir", lambda pid: str(pdir))
    monkeypatch.setattr(d, "has_verification", lambda wd, preview_url="": True)

    async def rc(argv, cwd):
        return subprocess.run(argv, cwd=cwd, capture_output=True, text=True).stdout

    res = await dispatch_fix_run(FakeDB(str(code)), FakeEngine(), "p1", "p1", run_command=rc)
    assert res["ok"] is True
    saved = ProposalStore(str(pdir)).load()[0]
    assert saved.source["orig_branch"] == "main"     # the way back is the default, not the leftover


# ---- the working line -----------------------------------------------------
# A project can nominate a branch autopilot works on — a release line like `beta`. The fix must be
# CUT from it, not merely merged into it: a fix verified against main and then landed on beta was
# never tested against the code it ends up in, and the gate's green says less than it looks.

async def _calls_for(work_branch, *, head="main", exists=True):
    from glyph.improve.dispatch import ensure_on_work_branch
    calls = []

    async def rc(argv, cwd):
        calls.append(argv)
        if argv[:2] == ["git", "rev-parse"] and "--abbrev-ref" in argv:
            return (work_branch if ["git", "checkout", work_branch] in calls else head) + "\n"
        if argv[:2] == ["git", "rev-parse"] and "--verify" in argv:
            return "abc123\n" if exists else ""
        return ""
    res = await ensure_on_work_branch(rc, "/repo", work_branch)
    return res, calls


async def test_no_working_line_leaves_the_checkout_alone():
    res, calls = await _calls_for("")
    assert res["ok"] is True and calls == []


async def test_the_checkout_is_moved_onto_the_working_line():
    res, calls = await _calls_for("beta")
    assert res["ok"] is True
    assert ["git", "checkout", "beta"] in calls


async def test_a_checkout_already_on_the_line_is_not_switched_again():
    res, calls = await _calls_for("beta", head="beta")
    assert res["ok"] is True
    assert not any(c[:2] == ["git", "checkout"] for c in calls)


async def test_a_missing_working_line_is_refused_never_created():
    res, calls = await _calls_for("beta", exists=False)
    assert res["ok"] is False
    assert "beta" in res["error"]
    assert not any(c[:2] == ["git", "branch"] or c[:2] == ["git", "checkout"] for c in calls)


@pytest.mark.asyncio
async def test_the_working_line_is_taken_after_the_busy_guard_not_before(tmp_path, monkeypatch):
    """Checking the line out first answered 'beta' to the guards that decide busy-ness from HEAD.

    `prepare_fix` holds a running fix's checkout on `improve/fix-X`, and the tree is clean for long
    stretches of that run — so a second dispatch could pass the clean-tree guard, check out the
    line, and thereby hide the live run from the "another fix is using this repository right now"
    check. The second fix then ran as though the repo were free, and the first one's agent committed
    onto the working line: ungated work landing on the branch the user tests and merges.
    """
    code = tmp_path / "code"; code.mkdir()
    (code / "package.json").write_text('{"scripts": {"test": "vitest"}}')
    pdir = tmp_path / "app"; pdir.mkdir()
    _seed(str(pdir))
    # a SECOND proposal, in_progress with a live lease: the repository is genuinely busy
    store = ProposalStore(str(pdir))
    props = store.load()
    props.append(Proposal(id="other", category="bugfix", area="b.py", title="t", rationale="r",
                          planned_change="c", tier="verifiable",
                          source={"fix_branch": "improve/fix-other", "fix_session_id": "s-live"},
                          est_risk="low", status="in_progress"))
    store.save(props)
    import glyph.improve.dispatch as d
    monkeypatch.setattr(d, "project_dir", lambda pid: str(pdir))

    async def live(db, p):
        return True                                   # the other fix really is running
    monkeypatch.setattr(d, "_lease_is_live", live)

    calls = []

    async def rc(argv, cwd):
        calls.append(argv)
        if argv[1:3] == ["status", "--porcelain"]:
            return ""                                 # clean, as it is for most of a run
        if argv[1:3] == ["rev-parse", "--abbrev-ref"]:
            return "improve/fix-other\n"              # another fix holds this repository
        return ""

    class _DB(FakeDB):
        async def get_autopilot(self, project_id):
            return {"state": "running", "delivery": "ship", "work_branch": "beta"}

    res = await dispatch_fix_run(_DB(str(code)), FakeEngine(), "p1", "p1", run_command=rc)
    assert res["status"] == "busy", res
    assert not any(c[1:2] == ["checkout"] for c in calls), \
        "the line must not be checked out before the guards have looked at HEAD"


@pytest.mark.asyncio
async def test_a_fix_is_not_stacked_on_an_autopilot_branch_rooted_off_the_line(tmp_path, monkeypatch):
    """In branch delivery a fix is based on `improve/autopilot`'s tip. That branch is created once,
    from the first fix's base, and never re-rooted — so a project that ran any shift before
    nominating a line has one forked from `main`. Stacking there means `ensure_on_work_branch` moved
    the checkout for nothing and the gate verifies the fix against main's code, which is exactly the
    thing cutting from the line was added to prevent. Stack only when the branch descends from the
    line; otherwise the line IS the base."""
    code = tmp_path / "code"; code.mkdir()
    (code / "package.json").write_text('{"scripts": {"test": "vitest"}}')
    pdir = tmp_path / "app"; pdir.mkdir()
    _seed(str(pdir))
    import glyph.improve.dispatch as d
    monkeypatch.setattr(d, "project_dir", lambda pid: str(pdir))

    state = {"branch": "main"}
    asked = []

    async def rc(argv, cwd):
        a = argv[1:]
        if a[:1] == ["checkout"]:
            state["branch"] = a[1]; return ""
        if a[:2] == ["rev-parse", "--abbrev-ref"]:
            return state["branch"] + "\n"
        if a[:2] == ["rev-parse", "--verify"]:
            return "ap-sha\n"                       # improve/autopilot exists
        if a[:2] == ["rev-list", "--count"]:
            asked.append(tuple(a))
            return "2\n"                            # ...and does NOT descend from the line
        if a[:1] == ["rev-parse"]:
            return "head-sha\n"
        return ""

    class _DB(FakeDB):
        async def get_autopilot(self, project_id):
            return {"state": "off", "delivery": "branch", "work_branch": "beta"}

    await dispatch_fix_run(_DB(str(code)), FakeEngine(), "p1", "p1", run_command=rc)
    stored = ProposalStore(str(pdir)).load()[0].source
    assert stored["base_ref"] != "ap-sha", "must not base on an autopilot branch cut from main"
    assert any("beta" in q[-1] for q in asked), "it has to ASK whether the branch descends"
