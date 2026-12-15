"""The window that actually matters: from the moment a fix run takes the checkout until it hands it
back.

Dispatch only creates a branch ref — the run starts later, and `prepare_fix` is what moves the
working tree onto the fix branch. Anything uncommitted at THAT moment travels with the checkout, and
`finalize_fix`'s leftover-capture (`git add -A` then commit) then puts it on the fix branch, from
where it goes out in the PR. So the set-aside has to bracket the run, not the button press.

Real git throughout: what a branch contains after a checkout-commit-checkout dance is a git fact, and
a fake that modelled it would only be testing the model.
"""
import subprocess

import pytest

from glyph.improve.finalize import finalize_fix
from glyph.improve.prepare import prepare_fix
from glyph.improve.setaside import give_back, set_aside
from glyph.knowledge.improve import Proposal, ProposalStore


def _g(code):
    def g(*a):
        subprocess.run(["git", *a], cwd=code, check=True, capture_output=True)
    return g


def _sh(code, *argv):
    return subprocess.run(argv, cwd=code, capture_output=True, text=True).stdout


async def _rc(argv, cwd):
    return subprocess.run(argv, cwd=cwd, capture_output=True, text=True).stdout


class DB:
    def __init__(self, pid="p1", prop="p1", kind=""):
        self._pid, self._prop, self._kind = pid, prop, kind
        self.notifications = []

    async def get_session(self, sid):
        return {"id": sid, "project_id": self._pid, "kind": self._kind}

    async def get_session_proposal(self, sid):
        return self._prop

    async def get_project(self, pid):
        return {"id": pid, "preview_url": ""}

    async def add_notification(self, nid, pid, kind, title, body, session_id=None, area_id=None,
                               source=""):
        self.notifications.append({"kind": kind, "title": title, "body": body})


def _repo(tmp_path):
    code = tmp_path / "code"; code.mkdir()
    g = _g(code)
    g("init", "-q", "-b", "main"); g("config", "user.email", "t@t"); g("config", "user.name", "t")
    (code / "a.py").write_text("line1\nline2\n")
    g("add", "-A"); g("commit", "-qm", "base")
    g("branch", "improve/fix-p1")
    return code


def _seed(pdir, code, **extra):
    ProposalStore(str(pdir)).save([Proposal(
        id="p1", category="bugfix", area="b.py", title="t", rationale="r", planned_change="c",
        tier="verifiable",
        source={"tool": "ruff", "rule_id": "F401", "file": "b.py", "line": 1, "severity": "low",
                "base_ref": _sh(code, "git", "rev-parse", "HEAD").strip(),
                "orig_branch": "main", **extra},
        est_risk="low", status="in_progress")])


@pytest.fixture
def wired(tmp_path, monkeypatch):
    pdir = tmp_path / "app"; pdir.mkdir()
    import glyph.improve.prepare as p
    import glyph.improve.finalize as f
    monkeypatch.setattr(p, "project_dir", lambda pid: str(pdir))
    monkeypatch.setattr(f, "project_dir", lambda pid: str(pdir))

    async def passing_gate(wd, prop, **kw):
        return {"passed": True, "reason": "accepted", "checks": {}, "diff_stat": ""}
    monkeypatch.setattr(f, "evaluate_fix", passing_gate)
    return pdir


def _mid_edit(code):
    (code / "a.py").write_text("line1\nUSER WAS HERE\n")
    (code / "scratch.txt").write_text("half a thought\n")


@pytest.mark.asyncio
async def test_prepare_sets_the_work_aside_before_taking_the_branch(tmp_path, wired):
    code = _repo(tmp_path)
    _seed(wired, code)
    _mid_edit(code)

    res = await prepare_fix(DB(), "s1", str(code), run_command=_rc)

    assert res == {"ok": True, "branch": "improve/fix-p1"}
    assert _sh(code, "git", "status", "--porcelain").strip() == "", (
        "the run must start on a clean tree — that is what the old refusal was protecting")
    assert not (code / "scratch.txt").exists()
    assert "glyph-set-aside" in _sh(code, "git", "stash", "list")
    assert ProposalStore(str(wired)).load()[0].source["set_aside"]["stashed"] is True, (
        "the set-aside has to be recorded on the proposal, or finalize has nothing to give back")


@pytest.mark.asyncio
async def test_the_work_comes_back_and_never_reaches_the_fix_branch(tmp_path, wired):
    """The whole point, end to end. `finalize_fix` commits leftover working changes onto the fix
    branch on every run — so without the set-aside the user's half-finished edit is committed there
    under the fix's name and goes out in the PR."""
    code = _repo(tmp_path)
    _seed(wired, code)
    _mid_edit(code)

    await prepare_fix(DB(), "s1", str(code), run_command=_rc)
    # the agent's run: a real commit, plus an uncommitted leftover (a regenerated lock file)
    (code / "b.py").write_text("the fix\n")
    _g(code)("add", "-A"); _g(code)("commit", "-qm", "fix")
    (code / "lock.txt").write_text("regenerated\n")

    res = await finalize_fix(DB(), "s1", str(code), run_command=_rc)

    assert res["passed"] is True
    assert _sh(code, "git", "rev-parse", "--abbrev-ref", "HEAD").strip() == "main"
    assert (code / "a.py").read_text() == "line1\nUSER WAS HERE\n", "the tracked edit was not given back"
    assert (code / "scratch.txt").exists(), "the untracked file was not given back"
    assert _sh(code, "git", "stash", "list").strip() == ""

    on_branch = _sh(code, "git", "ls-tree", "-r", "--name-only", "improve/fix-p1")
    assert "b.py" in on_branch and "lock.txt" in on_branch      # the fix and its leftover: expected
    assert "scratch.txt" not in on_branch, "the user's new file was committed onto the fix branch"
    assert _sh(code, "git", "show", "improve/fix-p1:a.py") == "line1\nline2\n", (
        "the user's uncommitted edit was committed onto the fix branch")
    assert "set_aside" not in ProposalStore(str(wired)).load()[0].source, (
        "a restored set-aside must be consumed, or the next run replays a stash that is gone")


@pytest.mark.asyncio
async def test_a_conflicting_restore_keeps_the_stash_and_tells_the_user(tmp_path, wired):
    """The branch the work came off moved while the run was going — a pull, another terminal, a
    delivery onto the line — and it moved the same line the user was editing. git cannot merge that
    for us; what it must never do is drop the entry and pretend."""
    code = _repo(tmp_path)
    _seed(wired, code)
    _mid_edit(code)

    await prepare_fix(DB(), "s1", str(code), run_command=_rc)
    g = _g(code)
    g("checkout", "-q", "main")
    (code / "a.py").write_text("line1\nSOMEONE ELSE MOVED THIS LINE\n")
    g("add", "-A"); g("commit", "-qm", "main moves on")
    g("checkout", "-q", "improve/fix-p1")
    (code / "b.py").write_text("the fix\n")
    g("add", "-A"); g("commit", "-qm", "fix")

    db = DB()
    await finalize_fix(db, "s1", str(code), run_command=_rc)

    stash = _sh(code, "git", "stash", "list")
    assert "glyph-set-aside" in stash, "a conflicting pop must LEAVE the work in the stash"
    src = ProposalStore(str(wired)).load()[0].source
    assert src["set_aside"]["stashed"] is True                  # the record survives for recovery
    assert "stash" in src.get("set_aside_error", "").lower()
    assert db.notifications and "stash" in db.notifications[0]["body"].lower(), (
        "a kept stash the user does not know about is a stash they will never recover")


@pytest.mark.asyncio
async def test_the_no_baseline_exit_still_gives_the_work_back(tmp_path, wired):
    """finalize's earliest exit: no recorded baseline, so the fix is handed to a person un-judged. It
    returns before the branch restore ever ran — and handing someone a card to read while their edit
    sits in a stash nobody named is the failure this feature exists to make impossible."""
    code = _repo(tmp_path)
    ProposalStore(str(wired)).save([Proposal(
        id="p1", category="bugfix", area="b.py", title="t", rationale="r", planned_change="c",
        tier="verifiable",
        source={"tool": "ruff", "rule_id": "F401", "file": "b.py", "line": 1, "severity": "low",
                "orig_branch": "main"},                       # no base_ref
        est_risk="low", status="in_progress")])
    _mid_edit(code)

    await prepare_fix(DB(), "s1", str(code), run_command=_rc)
    res = await finalize_fix(DB(), "s1", str(code), run_command=_rc)

    assert res["needs_manual"] is True
    assert _sh(code, "git", "rev-parse", "--abbrev-ref", "HEAD").strip() == "main"
    assert (code / "a.py").read_text() == "line1\nUSER WAS HERE\n"
    assert (code / "scratch.txt").exists()
    assert _sh(code, "git", "stash", "list").strip() == ""


@pytest.mark.asyncio
async def test_a_run_that_crashed_still_gives_the_work_back(tmp_path, wired):
    """An exception inside the run skips the whole improve-finalize tail — the engine's worker
    catches it and marks the session errored. The work must still come back."""
    from glyph.improve.setaside import restore_after_crash
    code = _repo(tmp_path)
    _seed(wired, code)
    _mid_edit(code)

    await prepare_fix(DB(), "s1", str(code), run_command=_rc)
    assert not (code / "scratch.txt").exists()                  # the run has the tree

    out = await restore_after_crash(DB(), "s1", str(code), run_command=_rc)

    assert out["restored"] is True
    assert (code / "a.py").read_text() == "line1\nUSER WAS HERE\n"
    assert (code / "scratch.txt").exists()
    assert "set_aside" not in ProposalStore(str(wired)).load()[0].source


@pytest.mark.asyncio
async def test_a_review_run_gives_the_work_back_too(tmp_path, wired):
    """A review goes through the same `prepare_fix` — the reviewer has to read the post-fix source,
    so its checkout moves too. `finalize_fix` returns early for a review, so `finalize_review` is the
    only place that can hand the work back; forgetting it there strands the edit in a stash."""
    from glyph.improve.finalize import finalize_review
    code = _repo(tmp_path)
    _seed(wired, code, review_orig_branch="main")
    _mid_edit(code)

    class ReviewDB(DB):
        async def get_messages(self, sid):
            return [{"role": "assistant", "content": "REVIEW: clean\nNo findings."}]

    db = ReviewDB(kind="review")
    await prepare_fix(db, "s1", str(code), run_command=_rc)
    assert not (code / "scratch.txt").exists()          # the review has the tree

    await finalize_review(db, "s1", str(code), run_command=_rc)

    assert (code / "a.py").read_text() == "line1\nUSER WAS HERE\n"
    assert (code / "scratch.txt").exists()
    assert _sh(code, "git", "stash", "list").strip() == ""
    assert "set_aside" not in ProposalStore(str(wired)).load()[0].source


@pytest.mark.asyncio
async def test_an_edit_under_a_leftover_atlas_is_set_aside_like_any_other(tmp_path):
    """`docs/atlas/` was Glyph's generated output while the atlas existed; the atlas is deleted, so
    nothing writes there any more and an edit sitting in it can only be the person's own file. It is
    set aside and restored exactly like `a.py` — no separate pathspec exclusion for it."""
    code = _repo(tmp_path)
    g = _g(code)
    (code / "docs" / "atlas").mkdir(parents=True)
    (code / "docs" / "atlas" / "manifest.json").write_text("{}\n")
    (code / "docs" / "README.md").write_text("hand-written\n")
    g("add", "-A"); g("commit", "-qm", "atlas + docs")
    (code / "a.py").write_text("line1\nUSER WAS HERE\n")                          # theirs
    (code / "docs" / "atlas" / "manifest.json").write_text('{"stale": true}\n')   # also theirs now

    state = await set_aside(code, run_command=_rc, why="a fix run")

    assert state["stashed"] is True
    assert (code / "a.py").read_text() == "line1\nline2\n", "the user's edit was not set aside"
    assert (code / "docs" / "atlas" / "manifest.json").read_text() == "{}\n", (
        "the edit under docs/atlas/ was not set aside like the rest of the user's work")

    back = await give_back(state, code, run_command=_rc)
    assert back["restored"] is True
    assert (code / "a.py").read_text() == "line1\nUSER WAS HERE\n"
    assert (code / "docs" / "atlas" / "manifest.json").read_text() == '{"stale": true}\n', (
        "the edit under docs/atlas/ was not restored like the rest of the user's work")


@pytest.mark.asyncio
async def test_a_tree_dirty_with_only_a_leftover_atlas_is_still_protected(tmp_path):
    """The asymmetry that lost work: `uncommitted` read PAST `docs/atlas/` when deciding whether
    there was anything to protect, while the stash pathspec did not exclude it. So a tree dirty
    with nothing but a leftover atlas answered "nothing to set aside" — and then the fix ran on
    top of the person's edit. Nothing is exempt any more."""
    code = _repo(tmp_path)
    g = _g(code)
    (code / "docs" / "atlas").mkdir(parents=True)
    (code / "docs" / "atlas" / "manifest.json").write_text("{}\n")
    g("add", "-A"); g("commit", "-qm", "atlas")
    (code / "docs" / "atlas" / "manifest.json").write_text('{"mine": true}\n')   # the person's edit

    state = await set_aside(code, run_command=_rc, why="a fix run")

    assert state["stashed"] is True, "an atlas-only dirty tree read as nothing to protect"
    assert (code / "docs" / "atlas" / "manifest.json").read_text() == "{}\n"

    back = await give_back(state, code, run_command=_rc)
    assert back["restored"] is True
    assert (code / "docs" / "atlas" / "manifest.json").read_text() == '{"mine": true}\n'


@pytest.mark.asyncio
async def test_give_back_pops_its_own_stash_not_whatever_is_on_top(tmp_path):
    """A fix can sit in the queue for hours and a run takes minutes, and a person is free to stash
    their own work in the meantime — which renumbers every entry. `stash@{0}` is a position, not an
    identity, and popping someone else's stash is the loss this whole feature exists to prevent."""
    code = _repo(tmp_path)
    (code / "a.py").write_text("line1\nUSER WAS HERE\n")

    state = await set_aside(code, run_command=_rc, why="a fix run")
    assert state["stashed"] is True

    # ...and now the user stashes something of their own. It lands on top.
    (code / "theirs.txt").write_text("mine, thanks\n")
    subprocess.run(["git", "stash", "push", "--include-untracked", "-m", "my own work"], cwd=code,
                   capture_output=True)

    out = await give_back(state, code, run_command=_rc)

    assert out["restored"] is True
    assert (code / "a.py").read_text() == "line1\nUSER WAS HERE\n"
    assert not (code / "theirs.txt").exists(), "the user's own stash was popped instead of ours"
    assert "my own work" in _sh(code, "git", "stash", "list")
