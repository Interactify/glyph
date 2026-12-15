"""A dirty working tree must no longer stop a fix — the work is set aside and given back.

"Det kan jo godt være at man ønsker at arbejde videre — så man skal ikke låses ved at der skal
committes." Improve refused to dispatch anything while the user had uncommitted changes, and the
refusal's reason was real: uncommitted work travels across `git checkout`, and `finalize_fix` commits
whatever is left in the tree onto the fix branch, so a person's half-finished work went out in
someone else's PR. The remedy — make them leave the app and commit work they were not done with —
was the wrong one.

These tests drive real git wherever the answer is a git fact (what a branch contains, what a pop
does on a genuine conflict), because a fake `run_command` that models stash semantics would only be
testing my model of git.
"""
import asyncio
import subprocess

import pytest

from glyph.improve.dispatch import dispatch_fix_run
from glyph.knowledge.improve import Proposal, ProposalStore
from glyph.agent.locks import RepoLocks


class FakeEngine:
    def __init__(self):
        self.enqueued = []
        self.repo_locks = RepoLocks()

    async def enqueue(self, session_id, project_id, text, **kw):
        self.enqueued.append({"session_id": session_id, "text": text})


def _git(code):
    def g(*a):
        subprocess.run(["git", *a], cwd=code, check=True, capture_output=True)
    return g


def _repo(tmp_path, work_branch_content=None):
    """A repo on `main` with a committed a.py, plus an optional divergent `beta` line."""
    code = tmp_path / "code"; code.mkdir()
    g = _git(code)
    g("init", "-q", "-b", "main"); g("config", "user.email", "t@t"); g("config", "user.name", "t")
    (code / "a.py").write_text("line1\nline2\n")
    (code / "package.json").write_text('{"scripts":{"build":"true"}}')
    g("add", "-A"); g("commit", "-qm", "base")
    if work_branch_content is not None:
        g("checkout", "-q", "-b", "beta")
        (code / "a.py").write_text(work_branch_content)
        g("add", "-A"); g("commit", "-qm", "beta moves on")
        g("checkout", "-q", "main")
    return code


def _seed(project_dir, status="proposed"):
    ProposalStore(project_dir).save([Proposal(
        id="p1", category="bugfix", area="a.py", title="[F401] x", rationale="r",
        planned_change="c", tier="verifiable",
        source={"tool": "ruff", "rule_id": "F401", "file": "a.py", "line": 1, "severity": "low"},
        est_risk="low", status=status)])


class DB:
    """A single-repo project, optionally with a nominated working line."""

    def __init__(self, root, work_branch=""):
        self._root = root
        self._line = work_branch
        self.sessions = {}

    async def get_autopilot(self, project_id):
        return {"state": "off", "delivery": "branch", "work_branch": self._line}

    async def list_github_repos(self):
        return [{"slug": "acme__x", "local_path": self._root, "project_id": "p1",
                 "autonomy_level": "propose"}]

    async def get_session(self, sid):
        return None

    async def list_parts(self, project_id):
        return []

    async def get_project(self, pid):
        return {"id": pid, "root_dir": self._root}

    async def list_sessions(self, pid):
        return []

    async def create_session(self, sid, pid, title, **kw):
        self.sessions[sid] = {"proposal_id": kw.get("proposal_id"), "project_id": pid}

    async def set_session_working_dir(self, sid, wd):
        self.sessions[sid]["working_dir"] = wd


@pytest.fixture
def dispatchable(monkeypatch, tmp_path):
    """Everything dispatch needs that isn't the point of these tests: a proposal ledger, a verifiable
    project, and baselines that don't shell out to a package manager."""
    pdir = tmp_path / "app"; pdir.mkdir()
    _seed(str(pdir))
    import glyph.improve.dispatch as d
    monkeypatch.setattr(d, "project_dir", lambda pid: str(pdir))
    monkeypatch.setattr(d, "has_verification", lambda wd, preview_url="": True)

    async def _green(*a, **kw):
        return {"passed": True, "output": ""}
    monkeypatch.setattr(d, "baseline_build_state", _green)
    monkeypatch.setattr(d, "baseline_suite_state", _green)
    return pdir


async def _rc(argv, cwd):
    return subprocess.run(argv, cwd=cwd, capture_output=True, text=True).stdout


def _dirty(code):
    """The user, mid-edit: one tracked file changed and one brand-new file not yet added."""
    (code / "a.py").write_text("line1\nUSER WAS HERE\n")
    (code / "scratch.txt").write_text("half a thought\n")


@pytest.mark.asyncio
async def test_a_dirty_tree_no_longer_refuses_a_fix(tmp_path, dispatchable):
    code = _repo(tmp_path)
    _dirty(code)
    eng = FakeEngine()

    res = await dispatch_fix_run(DB(str(code)), eng, "p1", "p1", run_command=_rc)

    assert res["ok"] is True, res.get("error")
    assert res["status"] == "in_progress"
    assert eng.enqueued, "the fix must actually be dispatched, not merely reported as dispatched"


@pytest.mark.asyncio
async def test_the_users_work_is_not_on_the_fix_branch(tmp_path, dispatchable):
    """The hazard the old refusal existed for. The fix is cut from the checkout the user is standing
    in, so the branch must be rooted at a commit that knows nothing about their edit."""
    code = _repo(tmp_path)
    _dirty(code)

    await dispatch_fix_run(DB(str(code)), FakeEngine(), "p1", "p1", run_command=_rc)

    on_branch = subprocess.run(["git", "show", "improve/fix-p1:a.py"], cwd=code,
                               capture_output=True, text=True).stdout
    assert on_branch == "line1\nline2\n", "the user's uncommitted edit reached the fix branch"
    listed = subprocess.run(["git", "ls-tree", "-r", "--name-only", "improve/fix-p1"], cwd=code,
                            capture_output=True, text=True).stdout
    assert "scratch.txt" not in listed, "the user's new file reached the fix branch"


@pytest.mark.asyncio
async def test_the_work_is_back_when_dispatch_returns(tmp_path, dispatchable):
    code = _repo(tmp_path)
    _dirty(code)

    res = await dispatch_fix_run(DB(str(code)), FakeEngine(), "p1", "p1", run_command=_rc)

    assert res["ok"] is True
    assert (code / "a.py").read_text() == "line1\nUSER WAS HERE\n", "the tracked edit was not given back"
    assert (code / "scratch.txt").exists(), (
        "the untracked file was not given back — `git stash push` without --include-untracked "
        "leaves brand-new files behind, and a brand-new file is the most common shape of WIP")
    assert subprocess.run(["git", "stash", "list"], cwd=code, capture_output=True,
                          text=True).stdout.strip() == "", "the stash entry was left behind"


@pytest.mark.asyncio
async def test_the_work_is_back_before_the_run_is_handed_the_tree(tmp_path, dispatchable):
    """`enqueue` notifies the queue worker, which is a separate task and can start the run on the
    very next await. Restoring only in dispatch's `finally` — after the enqueue — leaves a window
    where `prepare_fix` takes the fix branch on a tree that looks clean and the user's changes land
    on that branch milliseconds later, where finalize commits them into the PR. So the work has to be
    back BEFORE anything else can be given the checkout."""
    code = _repo(tmp_path)
    _dirty(code)
    seen = {}

    class WatchingEngine(FakeEngine):
        async def enqueue(self, session_id, project_id, text, **kw):
            seen["restored"] = (code / "a.py").read_text()
            seen["untracked"] = (code / "scratch.txt").exists()
            seen["stash"] = subprocess.run(["git", "stash", "list"], cwd=code, capture_output=True,
                                           text=True).stdout.strip()
            await super().enqueue(session_id, project_id, text, **kw)

    res = await dispatch_fix_run(DB(str(code)), WatchingEngine(), "p1", "p1", run_command=_rc)

    assert res["ok"] is True
    assert seen["restored"] == "line1\nUSER WAS HERE\n"
    assert seen["untracked"] is True
    assert seen["stash"] == ""


@pytest.mark.asyncio
async def test_an_atlas_only_dirty_tree_is_set_aside_and_given_back(tmp_path, dispatchable):
    """`docs/atlas/` was Glyph's generated output and a tree dirty with nothing but it counted as
    clean, so nothing was set aside and the fix was cut on top of the person's edit. Nothing
    generates it now: it is their file, set aside and given back like `a.py`.

    The stash is observed WHILE the dispatch runs. `git stash list` at the end is empty whether the
    work was stashed and popped or never stashed at all, so an assertion on the end state alone
    cannot fail — which is exactly what the previous version of this test did."""
    code = _repo(tmp_path)
    g = _git(code)
    (code / "docs" / "atlas").mkdir(parents=True)
    (code / "docs" / "atlas" / "manifest.json").write_text("{}\n")
    g("add", "-A"); g("commit", "-qm", "atlas")
    (code / "docs" / "atlas" / "manifest.json").write_text('{"mine": true}\n')   # their edit

    def _stash_list():
        return subprocess.run(["git", "stash", "list"], cwd=code, capture_output=True,
                              text=True).stdout.strip()

    held = []

    async def watching_rc(argv, cwd):
        out = await _rc(argv, cwd)
        held.append(_stash_list())
        return out

    res = await dispatch_fix_run(DB(str(code)), FakeEngine(), "p1", "p1",
                                 run_command=watching_rc)

    assert res["ok"] is True
    assert any(held), "the person's edit was never set aside — the fix was cut on top of it"
    assert (code / "docs" / "atlas" / "manifest.json").read_text() == '{"mine": true}\n', (
        "the edit under docs/atlas/ was not given back")
    assert _stash_list() == "", "the stash entry was left behind"


@pytest.mark.asyncio
async def test_a_conflicting_restore_keeps_the_stash_and_reports_it(tmp_path, dispatchable):
    """A genuine overlap: the project works on `beta`, which has moved the same line the user was
    editing. Dispatch moves the checkout onto the line, so the pop lands on different content and
    git refuses to complete it. That is unavoidable — what must never happen is a silent drop."""
    code = _repo(tmp_path, work_branch_content="line1\nBETA MOVED ON\n")
    _dirty(code)

    res = await dispatch_fix_run(DB(str(code), work_branch="beta"), FakeEngine(), "p1", "p1",
                                 run_command=_rc)

    stash = subprocess.run(["git", "stash", "list"], cwd=code, capture_output=True,
                           text=True).stdout.strip()
    assert "glyph-set-aside" in stash, "a conflicting pop must LEAVE the work in the stash"
    assert res.get("set_aside_kept"), "the result must name the stash the user has to recover"
    assert res["set_aside_kept"] in stash
    assert "stash" in (res.get("error") or "").lower(), (
        "a kept stash is the one thing the user must be told about")


@pytest.mark.asyncio
async def test_an_exception_mid_dispatch_still_gives_the_work_back(tmp_path, dispatchable,
                                                                   monkeypatch):
    """Dispatch has a dozen exits and can also blow up between them. None of them may keep the
    user's work."""
    code = _repo(tmp_path)
    _dirty(code)
    import glyph.improve.dispatch as d

    async def boom(*a, **kw):
        raise RuntimeError("the build baseline exploded")
    monkeypatch.setattr(d, "baseline_build_state", boom)

    with pytest.raises(RuntimeError):
        await dispatch_fix_run(DB(str(code)), FakeEngine(), "p1", "p1", run_command=_rc)

    assert (code / "a.py").read_text() == "line1\nUSER WAS HERE\n"
    assert (code / "scratch.txt").exists()
    assert subprocess.run(["git", "stash", "list"], cwd=code, capture_output=True,
                          text=True).stdout.strip() == ""


@pytest.mark.asyncio
async def test_an_early_refusal_still_gives_the_work_back(tmp_path, dispatchable):
    """The `needs_manual` exit: a nominated working line this repository does not have. It returns
    from the middle of the dispatch, long after the work was set aside."""
    code = _repo(tmp_path)                       # no `beta` branch here
    _dirty(code)

    res = await dispatch_fix_run(DB(str(code), work_branch="beta"), FakeEngine(), "p1", "p1",
                                 run_command=_rc)

    assert res["ok"] is False and res["status"] == "needs_manual"
    assert (code / "a.py").read_text() == "line1\nUSER WAS HERE\n"
    assert (code / "scratch.txt").exists()


@pytest.mark.asyncio
async def test_work_that_cannot_be_set_aside_still_refuses(tmp_path, dispatchable):
    """The old refusal's reason has not gone away — it has only stopped being the first answer. If
    the tree cannot be made clean, cutting a fix from it would still carry the user's work into the
    PR, so the dispatch must refuse and say what is wrong."""
    code = _repo(tmp_path)
    _dirty(code)
    eng = FakeEngine()

    async def rc(argv, cwd):
        if argv[:2] == ["git", "stash"] and argv[2:3] == ["push"]:
            return ""                     # the stash silently does nothing (a hook, an old git…)
        return subprocess.run(argv, cwd=cwd, capture_output=True, text=True).stdout

    res = await dispatch_fix_run(DB(str(code)), eng, "p1", "p1", run_command=rc)

    assert res["ok"] is False and res["status"] == "dirty"
    assert not eng.enqueued
    assert ProposalStore(str(dispatchable)).load()[0].status == "proposed"   # untouched


@pytest.mark.asyncio
async def test_a_half_taken_stash_is_given_back_before_the_refusal(tmp_path, dispatchable):
    """The nastiest shape of the failure above: the stash DID take something but the tree is still
    dirty. Refusing is right — but walking away from the entry would make the refusal the one path
    that keeps a person's work, which is the outcome this whole feature exists to make impossible."""
    code = _repo(tmp_path)
    stashes = []

    async def rc(argv, cwd):
        a = argv[1:]
        if a[:2] == ["status", "--porcelain"]:
            return " M half_of_it.py\n"                # still dirty however much was stashed
        if a[:2] == ["stash", "push"]:
            stashes.append(a[a.index("-m") + 1])
            return ""
        if a[:2] == ["stash", "list"]:
            return "".join(f"stash@{{{i}}}: On main: {m}\n" for i, m in enumerate(stashes))
        if a[:2] == ["stash", "pop"]:
            del stashes[int(a[2].split("{")[1].rstrip("}"))]
            return ""
        return subprocess.run(argv, cwd=cwd, capture_output=True, text=True).stdout

    res = await dispatch_fix_run(DB(str(code)), FakeEngine(), "p1", "p1", run_command=rc)

    assert res["ok"] is False and res["status"] == "dirty"
    assert stashes == [], "the refusal walked away holding the user's work"
