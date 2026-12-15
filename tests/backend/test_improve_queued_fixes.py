"""Queueing several fixes must not make them trample each other.

Pressing Fix on four issues in 18 seconds produced four `git checkout`s in 18 seconds — because
dispatch did its git work at BUTTON-PRESS time — while the runs themselves executed one at a time
over the next 2h46m. So every run after the first executed in a checkout that had been moved out from
under it, and `finalize_fix` (which learned the branch by reading HEAD) recorded the wrong one: all
four proposals ended up pointing at the FIRST one's branch, three lost `orig_branch` entirely, and
the repo was left parked on a fix branch. Pressing "Open PR" then tried to publish another
proposal's work.

Three rules come out of that: dispatch prepares, the RUN checks out; the branch is derived from the
proposal id, never sniffed from the working tree; and a dispatch writes only its own proposal."""
import asyncio
import json

import pytest

from glyph.knowledge.improve import Proposal, ProposalStore
from glyph.agent.locks import RepoLocks


class _Engine:
    def __init__(self):
        self.repo_locks = RepoLocks()
        self.enqueued = []

    async def enqueue(self, session_id, project_id, text, **kw):
        self.enqueued.append(session_id)


class _DB:
    def __init__(self, root):
        self._root = root

    async def list_parts(self, project_id):

        return []          # these doubles model a single-repository project


    async def get_project(self, pid):
        return {"id": pid, "root_dir": self._root}

    async def list_sessions(self, pid):
        return []

    async def get_session(self, sid):
        return {"id": sid, "project_id": "p1", "status": "done"}

    async def get_session_proposal(self, sid):
        return self._proposal_for.get(sid)

    async def create_session(self, sid, pid, title, **kw):
        self._proposal_for = getattr(self, "_proposal_for", {})
        self._proposal_for[sid] = kw.get("proposal_id")

    async def set_session_working_dir(self, *a, **kw):
        pass


def _seed(pdir, ids, **extra):
    ProposalStore(pdir).save([
        Proposal(id=i, category="dependencies", area="", title=f"t{i}", rationale="r",
                 planned_change="c", tier="verifiable",
                 source={"tool": "pnpm-audit", "rule_id": i, "file": "", **extra},
                 est_risk="high", status="proposed")
        for i in ids])


@pytest.fixture
def repo(tmp_path, monkeypatch):
    import glyph.improve.dispatch as d
    root = tmp_path / "repo"; root.mkdir()
    (root / "package.json").write_text('{"scripts": {"build": "b"}}')
    pdir = tmp_path / "app"; pdir.mkdir()
    monkeypatch.setattr(d, "project_dir", lambda pid: str(pdir))

    async def ok(wd):
        return {"passed": True, "output": "ok"}
    monkeypatch.setattr(d, "baseline_build_state", ok)

    async def no_scan(wd, cats, rc, **kw):
        return []
    monkeypatch.setattr(d, "run_scanners", no_scan)
    return root, pdir


def _git(state):
    async def rc(argv, cwd):
        a = argv[1:]
        state.setdefault("calls", []).append(a)
        if a[:1] == ["checkout"]:
            state["branch"] = a[1]
            return ""
        if a[:2] == ["rev-parse", "--abbrev-ref"]:
            return state.get("branch", "main") + "\n"
        if a[:1] == ["symbolic-ref"]:
            return "origin/main\n"
        return ""
    return rc


async def test_dispatch_does_not_move_the_working_tree(repo):
    """The run happens later — sometimes hours later. Moving the checkout now only means moving it
    away from whatever is running right now."""
    from glyph.improve.dispatch import dispatch_fix_run
    root, pdir = repo
    _seed(str(pdir), ["aaa"])
    state = {"branch": "main"}
    res = await dispatch_fix_run(_DB(str(root)), _Engine(), "p1", "aaa", run_command=_git(state))
    assert res["ok"] is True
    assert state["branch"] == "main"                          # untouched
    assert any(c[:2] == ["branch", "-f"] for c in state["calls"])   # the branch IS created


async def test_queueing_four_fixes_leaves_every_proposal_with_its_own_branch(repo):
    from glyph.improve.dispatch import dispatch_fix_run
    root, pdir = repo
    ids = ["aaa", "bbb", "ccc", "ddd"]
    _seed(str(pdir), ids)
    state = {"branch": "main"}
    db, eng = _DB(str(root)), _Engine()
    for i in ids:
        assert (await dispatch_fix_run(db, eng, "p1", i, run_command=_git(state)))["ok"] is True

    loaded = {p.id: p for p in ProposalStore(str(pdir)).load()}
    for i in ids:
        # each keeps its OWN branch and its OWN way back — this is what got trampled
        assert loaded[i].source["fix_branch"] == f"improve/fix-{i}", i
        assert loaded[i].source["orig_branch"] == "main", i
        assert loaded[i].status == "in_progress", i
    assert state["branch"] == "main"


async def test_a_dispatch_never_overwrites_another_proposals_record(repo):
    """dispatch loads the WHOLE ledger, then awaits for minutes (baseline build), then saves the whole
    list back. Four of those overlapping means the last save wins and the others' bookkeeping is gone
    — which is how three proposals ended up with orig_branch = None."""
    from glyph.improve.dispatch import dispatch_fix_run
    root, pdir = repo
    _seed(str(pdir), ["aaa", "bbb"])
    state = {"branch": "main"}
    db, eng = _DB(str(root)), _Engine()

    slow = asyncio.Event()

    async def slow_baseline(wd):
        await slow.wait()                    # hold "aaa" open across "bbb"'s whole dispatch
        return {"passed": True, "output": "ok"}
    import glyph.improve.dispatch as d
    d.baseline_build_state = slow_baseline

    first = asyncio.create_task(dispatch_fix_run(db, eng, "p1", "aaa", run_command=_git(state)))
    await asyncio.sleep(0)

    async def quick(wd):
        return {"passed": True, "output": "ok"}
    d.baseline_build_state = quick
    assert (await dispatch_fix_run(db, eng, "p1", "bbb", run_command=_git(state)))["ok"] is True
    d.baseline_build_state = slow_baseline
    slow.set()
    assert (await first)["ok"] is True

    loaded = {p.id: p for p in ProposalStore(str(pdir)).load()}
    assert loaded["bbb"].source.get("fix_branch") == "improve/fix-bbb"   # not clobbered by "aaa"
    assert loaded["aaa"].source.get("fix_branch") == "improve/fix-aaa"
    assert loaded["bbb"].status == "in_progress" and loaded["aaa"].status == "in_progress"


# --- the run puts itself on its own branch --------------------------------------------------------

async def test_prepare_checks_out_the_branch_named_by_the_proposal(repo):
    from glyph.improve.prepare import prepare_fix
    root, pdir = repo
    _seed(str(pdir), ["aaa"])
    ProposalStore(str(pdir)).set_status("aaa", "in_progress")
    state = {"branch": "improve/fix-somebody-else"}       # another dispatch moved the tree
    db = _DB(str(root)); db._proposal_for = {"s1": "aaa"}
    import glyph.improve.prepare as pr
    pr.project_dir = lambda pid: str(pdir)
    res = await prepare_fix(db, "s1", str(root), run_command=_git(state))
    assert res["ok"] is True
    assert state["branch"] == "improve/fix-aaa"


async def test_prepare_refuses_when_the_checkout_did_not_take(repo):
    """`run_command` swallows exit codes, so the only honest check is asking git where we ended up.
    Running the fix on the wrong branch is how another proposal's work gets committed."""
    from glyph.improve.prepare import prepare_fix
    root, pdir = repo
    _seed(str(pdir), ["aaa"])
    db = _DB(str(root)); db._proposal_for = {"s1": "aaa"}
    import glyph.improve.prepare as pr
    pr.project_dir = lambda pid: str(pdir)

    async def stuck(argv, cwd):
        if argv[1:3] == ["rev-parse", "--abbrev-ref"]:
            return "main\n"                              # checkout silently did nothing
        return ""
    res = await prepare_fix(db, "s1", str(root), run_command=stuck)
    assert res["ok"] is False and "improve/fix-aaa" in res["error"]


async def test_prepare_is_a_no_op_for_a_session_with_no_proposal(repo):
    from glyph.improve.prepare import prepare_fix
    root, pdir = repo
    db = _DB(str(root)); db._proposal_for = {}
    state = {"branch": "main"}
    assert await prepare_fix(db, "s1", str(root), run_command=_git(state)) is None
    assert state["branch"] == "main"


# --- finalize stops sniffing the branch off the working tree --------------------------------------

async def test_finalize_records_the_proposals_own_branch_not_whatever_head_says(tmp_path, monkeypatch):
    import glyph.improve.finalize as f
    from glyph.improve.finalize import finalize_fix
    pdir = tmp_path / "app"; pdir.mkdir()
    _seed(str(pdir), ["aaa"], base_ref="abc123")   # the gate refuses to judge without one
    ProposalStore(str(pdir)).set_status("aaa", "in_progress")
    monkeypatch.setattr(f, "project_dir", lambda pid: str(pdir))

    async def passed(wd, prop, **kw):
        return {"passed": True, "reason": "ok", "checks": {}, "diff_stat": ""}
    monkeypatch.setattr(f, "evaluate_fix", passed)

    async def rc(argv, cwd):
        if argv[1:3] == ["rev-parse", "--abbrev-ref"]:
            return "improve/fix-somebody-else\n"          # a later dispatch moved the tree
        return ""

    class DB:
        async def get_session_proposal(self, sid):
            return "aaa"

        async def get_session(self, sid):
            return {"id": sid, "project_id": "p1"}

        async def get_project(self, pid):
            return {"id": pid, "preview_url": ""}

        async def get_messages(self, sid):
            return []
    await finalize_fix(DB(), "s1", str(tmp_path / "code"), run_command=rc)
    assert ProposalStore(str(pdir)).load()[0].source["fix_branch"] == "improve/fix-aaa"
