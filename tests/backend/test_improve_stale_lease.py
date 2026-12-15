"""Stopping a fix run must not wedge the proposal forever.

A dispatched fix marks its proposal `in_progress`, and that lease is only released by the engine's
run tail. Stop the run — or delete the session — and nothing releases it: the board keeps saying
"Fixing…", the Fix button stays hidden, and `dispatch_fix_run` refuses with "a fix is already running
for this proposal" while pointing at a session that no longer exists. Dismiss (throwing the work item
away) was the only way out.

The interrupted run also leaves the checkout parked on the fix branch, and the next dispatch read HEAD
to learn "the user's branch" — recording the FIX branch as the branch to return to, destroying the way
back for good."""
import pytest

from glyph.improve.dispatch import dispatch_fix_run
from glyph.knowledge.improve import Proposal, ProposalStore
from glyph.agent.locks import RepoLocks


class _Engine:
    def __init__(self):
        import asyncio
        self.repo_locks = RepoLocks()
        self.enqueued = []

    async def enqueue(self, session_id, project_id, text, **kw):
        self.enqueued.append(session_id)


class _DB:
    def __init__(self, root, session=None):
        self._root, self._session = root, session

    async def list_parts(self, project_id):

        return []          # these doubles model a single-repository project


    async def get_project(self, pid):
        return {"id": pid, "root_dir": self._root}

    async def list_sessions(self, pid):
        return []

    async def get_session(self, sid):
        return self._session

    async def create_session(self, *a, **kw):
        pass

    async def set_session_working_dir(self, *a, **kw):
        pass


def _git(branch="main", default="origin/main"):
    state = {"branch": branch}

    async def rc(argv, cwd):
        a = argv[1:]
        if a[:1] == ["checkout"]:
            state["branch"] = a[1]
            return ""
        if a[:2] == ["rev-parse", "--abbrev-ref"]:
            return state["branch"] + "\n"
        if a[:1] == ["symbolic-ref"]:
            return default + "\n"
        return ""
    return rc


def _seed(pdir, source, status="in_progress"):
    ProposalStore(pdir).save([Proposal(
        id="p1", category="dependencies", area="", title="t", rationale="r", planned_change="c",
        tier="verifiable", source=source, est_risk="high", status=status)])


async def _dispatch(tmp_path, monkeypatch, *, source, session, branch="main"):
    import glyph.improve.dispatch as d
    root = tmp_path / "repo"; root.mkdir()
    (root / "package.json").write_text('{"scripts": {"build": "b"}}')
    pdir = tmp_path / "app"; pdir.mkdir()
    _seed(str(pdir), source)
    monkeypatch.setattr(d, "project_dir", lambda pid: str(pdir))

    async def no_build(wd):
        return {"passed": True, "output": "ok"}
    monkeypatch.setattr(d, "baseline_build_state", no_build)
    eng = _Engine()
    res = await dispatch_fix_run(_DB(str(root), session), eng, "p1", "p1", run_command=_git(branch))
    return res, ProposalStore(str(pdir)).load()[0], eng


_LEASE = {"tool": "pnpm-audit", "rule_id": "tar-fs", "fix_session_id": "s1",
          "orig_branch": "main", "fix_branch": "improve/fix-p1"}


@pytest.mark.parametrize("status", ["running", "queued"])
async def test_a_live_fix_still_holds_the_lease(tmp_path, monkeypatch, status):
    res, _, eng = await _dispatch(tmp_path, monkeypatch, source=_LEASE,
                                  session={"id": "s1", "status": status})
    assert res["ok"] is False and "already running" in res["error"]
    assert eng.enqueued == []


@pytest.mark.parametrize("session", [
    None,                                       # the session was deleted
    {"id": "s1", "status": "error"},            # it died / the server restarted under it
    {"id": "s1", "status": "done"},             # it finished without releasing the lease
])
async def test_a_lease_with_no_live_run_behind_it_is_reclaimed(tmp_path, monkeypatch, session):
    res, p, eng = await _dispatch(tmp_path, monkeypatch, source=_LEASE, session=session)
    assert res["ok"] is True
    assert p.status == "in_progress" and eng.enqueued        # a fresh run took it over


async def test_a_lease_that_never_recorded_a_session_is_reclaimed(tmp_path, monkeypatch):
    res, _, _ = await _dispatch(tmp_path, monkeypatch,
                                source={k: v for k, v in _LEASE.items() if k != "fix_session_id"},
                                session={"id": "s1", "status": "running"})
    assert res["ok"] is True


# --- the branch the run must return to -----------------------------------------------------------

async def test_the_fix_branch_is_never_recorded_as_the_branch_to_return_to(tmp_path, monkeypatch):
    """Re-dispatching while parked on the fix branch used to record it as `orig_branch`, so finalize
    would "restore" the user onto the branch it was supposed to take them off."""
    res, p, _ = await _dispatch(tmp_path, monkeypatch, source=_LEASE, session=None,
                                branch="improve/fix-p1")
    assert res["ok"] is True
    assert p.source["orig_branch"] == "main"          # from the previous, good lease


async def test_a_poisoned_orig_branch_falls_back_to_the_repos_default(tmp_path, monkeypatch):
    poisoned = {**_LEASE, "orig_branch": "improve/fix-p1"}
    res, p, _ = await _dispatch(tmp_path, monkeypatch, source=poisoned, session=None,
                                branch="improve/fix-p1")
    assert res["ok"] is True
    assert p.source["orig_branch"] == "main"          # via origin/HEAD


async def test_it_refuses_rather_than_guess_when_there_is_no_way_back(tmp_path, monkeypatch):
    """Guessing wrong strands the user on a fix branch permanently. Say so instead."""
    import glyph.improve.dispatch as d
    root = tmp_path / "repo"; root.mkdir()
    (root / "package.json").write_text('{"scripts": {"build": "b"}}')
    pdir = tmp_path / "app"; pdir.mkdir()
    _seed(str(pdir), {**_LEASE, "orig_branch": "improve/fix-p1"})
    monkeypatch.setattr(d, "project_dir", lambda pid: str(pdir))

    async def no_build(wd):
        return {"passed": True, "output": "ok"}
    monkeypatch.setattr(d, "baseline_build_state", no_build)
    res = await dispatch_fix_run(_DB(str(root), None), _Engine(), "p1", "p1",
                                 run_command=_git("improve/fix-p1", default=""))
    assert res["ok"] is False and "branch" in res["error"]
