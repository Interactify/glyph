"""Delivering a gate-passed fix must not become the new lock.

`b9d2270` stopped dispatch refusing on a dirty tree — a fix is now cut, run and gated while the user
keeps editing. But `open_fix_pr` and every entry point in `merge.py` still answered "working tree not
clean", so the change removed one lock and installed another further down the pipe: the work is
done, judged and undeliverable, and the only way out is still to leave the app and commit work you
were not finished with.

Each of these does `git checkout` right after the check, so each carries the identical hazard
dispatch had and takes the identical remedy: set the work aside, deliver on a clean tree, give it
back on every exit — including the ones that raise.

Real git throughout. A fake `run_command` that models stash and merge semantics would only be
testing my model of git, and the answers here (what a pop does on a genuine overlap, what a merge
leaves behind) are git facts.
"""
import subprocess

import pytest

from glyph.improve.merge import deliver_to_branch, merge_autopilot_branch, merge_fix
from glyph.improve.pr import open_fix_pr
from glyph.agent.locks import RepoLocks


async def _rc(argv, cwd):
    return subprocess.run(argv, cwd=cwd, capture_output=True, text=True).stdout


def _git(code):
    def g(*a):
        subprocess.run(["git", *a], cwd=code, check=True, capture_output=True)
    return g


def _out(code, *a):
    return subprocess.run(["git", *a], cwd=code, capture_output=True, text=True).stdout.strip()


def _repo(tmp_path, *, fix_file="b.py"):
    """A repo on `main` with a gate-passed fix waiting on `improve/fix-p1`.

    `fix_file` is what the fix changed — point it at `a.py` (the file the user is editing) to get a
    genuine overlap, at `b.py` to get a fix that has nothing to do with the user's work."""
    code = tmp_path / "code"; code.mkdir()
    g = _git(code)
    g("init", "-q", "-b", "main"); g("config", "user.email", "t@t"); g("config", "user.name", "t")
    (code / "a.py").write_text("line1\nline2\n")
    (code / "b.py").write_text("b1\n")
    g("add", "-A"); g("commit", "-qm", "base")
    base = _out(code, "rev-parse", "HEAD")
    g("checkout", "-q", "-b", "improve/fix-p1")
    (code / fix_file).write_text("THE FIX\n")
    g("add", "-A"); g("commit", "-qm", "the fix")
    g("checkout", "-q", "main")
    return code, base


def _delivered(base):
    return {"id": "p1", "title": "a fix", "category": "bugfix", "status": "delivered",
            "source": {"orig_branch": "main", "fix_branch": "improve/fix-p1", "base_ref": base,
                       "severity": "low"}}


def _dirty(code):
    """The user, mid-edit: one tracked file changed and one brand-new file not yet added."""
    (code / "a.py").write_text("line1\nUSER WAS HERE\n")
    (code / "scratch.txt").write_text("half a thought\n")


def _assert_work_is_back(code):
    assert (code / "a.py").read_text() == "line1\nUSER WAS HERE\n", "the tracked edit was not given back"
    assert (code / "scratch.txt").exists(), (
        "the untracked file was not given back — a brand-new file is the commonest shape of WIP")
    assert _out(code, "stash", "list") == "", "the stash entry was left behind"


class FakeRepoManager:
    """Enough of the GitHub manager for `open_fix_pr`; records what it was asked to do."""

    def __init__(self, *, push_ok=True, push_raises=False):
        self.push_ok, self.push_raises = push_ok, push_raises
        self.opened = []

    async def push(self, slug, branch):
        if self.push_raises:
            raise RuntimeError("the network fell over mid-push")
        return {"ok": self.push_ok, "error": "" if self.push_ok else "push failed"}

    async def ensure_label(self, slug, label):
        return {"ok": True}

    async def open_pr(self, slug, title, body, base=None, head=None, labels=None):
        self.opened.append({"base": base, "head": head})
        return {"ok": True, "pr_url": "https://github.com/acme/x/pull/7"}

    async def find_pr_for_branch(self, slug, branch):
        return {"ok": True, "pulls": []}

    async def comment_issue(self, slug, number, body):
        return {"ok": True}


def _repo_row(code):
    return {"slug": "acme__x", "local_path": str(code), "url": "https://github.com/acme/x",
            "default_branch": "main"}


# ---------------------------------------------------------------- the fix can be delivered at all


@pytest.mark.asyncio
async def test_a_local_merge_no_longer_refuses_while_the_user_is_editing(tmp_path):
    code, base = _repo(tmp_path)
    _dirty(code)

    res = await merge_fix(str(code), _delivered(base), run_command=_rc)

    assert res["ok"] is True, res.get("reason")
    assert (code / "b.py").read_text() == "THE FIX\n", "the fix was reported merged but is not here"
    assert _out(code, "rev-list", "--count", "improve/fix-p1", "^HEAD") == "0"
    _assert_work_is_back(code)


@pytest.mark.asyncio
async def test_open_pr_no_longer_refuses_while_the_user_is_editing(tmp_path):
    code, base = _repo(tmp_path)
    _dirty(code)
    rm = FakeRepoManager()

    res = await open_fix_pr(rm, _repo_row(code), _delivered(base), run_command=_rc)

    assert res["ok"] is True, res.get("error")
    assert rm.opened and rm.opened[0]["head"] == "improve/fix-p1"
    assert _out(code, "rev-parse", "--abbrev-ref", "HEAD") == "main", "left on the fix branch"
    _assert_work_is_back(code)


@pytest.mark.asyncio
async def test_autopilot_delivery_no_longer_refuses_while_the_user_is_editing(tmp_path):
    code, base = _repo(tmp_path)
    _dirty(code)

    res = await deliver_to_branch(str(code), _delivered(base), run_command=_rc)

    assert res["ok"] is True, res.get("reason")
    assert _out(code, "rev-list", "--count", "improve/fix-p1", "^improve/autopilot") == "0"
    assert _out(code, "rev-parse", "--abbrev-ref", "HEAD") == "main"
    _assert_work_is_back(code)


@pytest.mark.asyncio
async def test_accepting_everything_autopilot_did_no_longer_refuses_while_editing(tmp_path):
    code, base = _repo(tmp_path)
    await deliver_to_branch(str(code), _delivered(base), run_command=_rc)   # clean tree, as autopilot
    _dirty(code)

    res = await merge_autopilot_branch(str(code), run_command=_rc)

    assert res["ok"] is True, res.get("reason")
    assert (code / "b.py").read_text() == "THE FIX\n"
    _assert_work_is_back(code)


# ------------------------------------------------------------------- the work is never lost anyway


@pytest.mark.asyncio
async def test_a_merge_that_overlaps_the_users_edit_keeps_the_stash_and_names_it(tmp_path):
    """A genuine overlap: the fix rewrote the very file the user was editing, so the pop lands on
    different content and git refuses to complete it. That is unavoidable. What must never happen is
    a silent drop — nor a silent KEEP, which is the same harm one step later."""
    code, base = _repo(tmp_path, fix_file="a.py")
    _dirty(code)

    res = await merge_fix(str(code), _delivered(base), run_command=_rc)

    stash = _out(code, "stash", "list")
    assert "glyph-set-aside" in stash, "a conflicting pop must LEAVE the work in the stash"
    assert res.get("set_aside_kept"), "the result must name the entry the user has to recover"
    assert res["set_aside_kept"] in stash
    assert "stash" in (res.get("reason") or "").lower(), (
        "a kept stash is the one thing the user must be told about, and `reason` is the field this "
        "result is rendered from")


@pytest.mark.asyncio
async def test_a_pr_that_blows_up_mid_delivery_still_gives_the_work_back(tmp_path):
    """`open_fix_pr` has a dozen exits and can raise between them — a push that dies on the network
    is not exotic. None of them may walk away holding a person's uncommitted work, and the user must
    end up back on their own branch either way."""
    code, base = _repo(tmp_path)
    _dirty(code)

    with pytest.raises(RuntimeError):
        await open_fix_pr(FakeRepoManager(push_raises=True), _repo_row(code), _delivered(base),
                          run_command=_rc)

    assert _out(code, "rev-parse", "--abbrev-ref", "HEAD") == "main"
    _assert_work_is_back(code)


@pytest.mark.asyncio
async def test_a_refused_push_still_gives_the_work_back(tmp_path):
    """The ordinary early return, long after the work was set aside."""
    code, base = _repo(tmp_path)
    _dirty(code)

    res = await open_fix_pr(FakeRepoManager(push_ok=False), _repo_row(code), _delivered(base),
                            run_command=_rc)

    assert res["ok"] is False
    _assert_work_is_back(code)


@pytest.mark.asyncio
async def test_work_that_cannot_be_set_aside_still_refuses_to_deliver(tmp_path):
    """The old refusal's reason has not gone away — it has only stopped being the first answer. A
    merge into the user's branch on a tree that cannot be made clean is exactly the state the guard
    existed for, so it must still refuse and say what is wrong."""
    code, base = _repo(tmp_path)
    _dirty(code)

    async def rc(argv, cwd):
        if argv[:3] == ["git", "stash", "push"]:
            return ""                      # the stash silently does nothing (a hook, an old git…)
        return await _rc(argv, cwd)

    res = await merge_fix(str(code), _delivered(base), run_command=rc)

    assert res["ok"] is False
    assert _out(code, "rev-list", "--count", "improve/fix-p1", "^main") != "0", "it merged anyway"
    assert (code / "a.py").read_text() == "line1\nUSER WAS HERE\n"

    pr = await open_fix_pr(FakeRepoManager(), _repo_row(code), _delivered(base), run_command=rc)
    assert pr["ok"] is False


@pytest.mark.asyncio
async def test_the_merge_endpoint_still_tells_the_user_about_a_kept_stash(tmp_path, monkeypatch):
    """The board's Merge button rendered `error` only when the merge FAILED — `None if res["ok"]`.
    A merge that succeeded and could not give the work back is exactly the case that must be spoken
    aloud, and it is the one this filter dropped on the floor. Reporting it does not make the merge
    a failure: it happened, and offering a retry for it would be a lie in the other direction."""
    import asyncio

    from glyph import server
    from glyph.knowledge.improve import Proposal, ProposalStore
    from glyph.persistence.db import Database

    code = tmp_path / "code"; code.mkdir()
    pdir = tmp_path / "app" / "p1"; pdir.mkdir(parents=True)
    ProposalStore(str(pdir)).save([Proposal(
        id="p1", category="bugfix", area="a.py", title="t", rationale="r", planned_change="c",
        tier="verifiable", source={"orig_branch": "main", "fix_branch": "improve/fix-p1"},
        est_risk="low", status="delivered")])
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P", root_dir=str(code))
    server.app.state.db = db

    class Engine:
        repo_locks = RepoLocks()
    server.app.state.engine = Engine()
    monkeypatch.setattr(server, "project_dir", lambda pid: str(tmp_path / "app" / pid))
    monkeypatch.setattr(server, "_record_outcome", lambda *a, **k: None)

    async def _no_issue(*a, **k):
        return None
    monkeypatch.setattr(server, "_close_work_issue", _no_issue)

    import glyph.improve.merge as m

    async def kept(working_dir, proposal, *, run_command):
        return {"ok": True, "merged": True,
                "reason": "merged — your uncommitted work could not be put back … stash@{0}",
                "set_aside_kept": "stash@{0}",
                "set_aside_error": "your uncommitted work could not be put back — it conflicts with "
                                   "the change in a.py. Nothing is lost: it is still in "
                                   "`git stash list` as stash@{0}."}
    monkeypatch.setattr(m, "merge_fix", kept)

    res = await server.merge_proposal("p1", "p1")

    assert res["ok"] is True and res["status"] == "merged", "the merge really did happen"
    assert "stash" in (res.get("error") or ""), (
        "the merge succeeded and the user's work is stuck in a stash — saying nothing is how a kept "
        "stash becomes a lost one")
    await db.close()


@pytest.mark.asyncio
async def test_delivery_waits_for_a_run_that_is_using_the_same_checkout(tmp_path, monkeypatch):
    """The dirty-tree check had a second job the comment in `pr.py` spelled out: it "catches an
    in-flight github run on this clone". Setting the work aside instead removes that guard — worse,
    it would now stash a RUNNING session's half-written files out from under it mid-run.

    The board already refuses while an improve fix is `in_progress`, but that says nothing about a
    github or chat run standing in the same tree. The engine's git lock is what this codebase already
    serialises shared-checkout git work with (autopilot delivery, initiative accept, atlas merge all
    take it); these two buttons were relying on the refusal instead."""
    import asyncio

    from glyph import server
    from glyph.knowledge.improve import Proposal, ProposalStore
    from glyph.persistence.db import Database

    code = tmp_path / "code"; code.mkdir()
    pdir = tmp_path / "app" / "p1"; pdir.mkdir(parents=True)
    ProposalStore(str(pdir)).save([Proposal(
        id="p1", category="bugfix", area="a.py", title="t", rationale="r", planned_change="c",
        tier="verifiable", source={"orig_branch": "main", "fix_branch": "improve/fix-p1"},
        est_risk="low", status="delivered")])
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P", root_dir=str(code))
    server.app.state.db = db
    monkeypatch.setattr(server, "project_dir", lambda pid: str(tmp_path / "app" / pid))
    monkeypatch.setattr(server, "_record_outcome", lambda *a, **k: None)

    async def _no_issue(*a, **k):
        return None
    monkeypatch.setattr(server, "_close_work_issue", _no_issue)

    class Engine:
        repo_locks = RepoLocks()
    server.app.state.engine = Engine()

    touched = []
    import glyph.improve.merge as m

    async def spy(working_dir, proposal, *, run_command):
        touched.append(working_dir)
        return {"ok": True, "merged": True, "reason": "merged"}
    monkeypatch.setattr(m, "merge_fix", spy)

    await Engine.repo_locks.for_root(str(code)).acquire()   # a run is standing in this checkout
    task = asyncio.create_task(server.merge_proposal("p1", "p1"))
    await asyncio.sleep(0.05)
    assert touched == [], (
        "the merge went into a checkout another run is using — it would have stashed that run's "
        "files out from under it")
    Engine.repo_locks.for_root(str(code)).release()
    res = await task

    assert res["ok"] is True and touched == [str(code)]
    await db.close()


@pytest.mark.asyncio
async def test_an_atlas_only_dirty_tree_is_set_aside_by_a_delivery_like_any_other(tmp_path):
    """`docs/atlas/` was Glyph's generated output and a tree dirty with nothing but it counted as
    clean. Nothing generates it now, so an edit there is the person's own: it is set aside for the
    delivery and given back afterwards, exactly like any other uncommitted work.

    The stash is observed WHILE the delivery runs — `git stash list` afterwards is empty whether
    the work was stashed and popped or never stashed at all, so asserting only on the end state
    cannot fail."""
    code, base = _repo(tmp_path)
    (code / "docs" / "atlas").mkdir(parents=True)
    (code / "docs" / "atlas" / "manifest.json").write_text("{}\n")
    g = _git(code)
    g("add", "-A"); g("commit", "-qm", "atlas")
    (code / "docs" / "atlas" / "manifest.json").write_text('{"mine": true}\n')   # their edit

    during = []
    real_rc = _rc

    async def watching_rc(argv, cwd):
        out = await real_rc(argv, cwd)
        during.append((tuple(argv), _out(code, "stash", "list")))
        return out

    res = await merge_fix(str(code), _delivered(base), run_command=watching_rc)

    assert res["ok"] is True, res.get("reason")
    assert any(stash for _argv, stash in during), (
        "the person's edit was never set aside — the delivery ran on top of it")
    assert (code / "docs" / "atlas" / "manifest.json").read_text() == '{"mine": true}\n', (
        "the edit under docs/atlas/ was not given back")
    assert _out(code, "stash", "list") == "", "the set-aside stash was not popped"
