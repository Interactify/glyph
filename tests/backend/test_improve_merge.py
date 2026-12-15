import pytest

from glyph.improve.merge import (diff_fix, merge_fix, deliver_to_branch,
                                 autopilot_branch_diff, merge_autopilot_branch, delete_branch)

_DELIVERED = {"id": "p1", "status": "delivered", "title": "fix a thing",
              "source": {"base_ref": "base123", "orig_branch": "main", "fix_branch": "improve/fix-x"}}


class _FakeGit:
    """A stateful fake git: tracks the current branch, whether the target branch exists, and whether the
    merge conflicts. Records argv so tests can assert branch creation + restore."""
    def __init__(self, *, exists=False, conflict=False):
        self.branch = "main"
        self._exists = exists
        self._conflict = conflict
        self.calls = []

    async def rc(self, argv, cwd):
        self.calls.append(argv)
        a = argv[1:]
        if a[:1] == ["status"]:
            return ""
        if a[:2] == ["rev-parse", "--verify"]:
            return "sha" if self._exists else ""
        if a[:1] == ["branch"]:
            self._exists = True
            return ""
        if a[:1] == ["checkout"]:
            self.branch = a[1]
            return ""
        if a[:2] == ["rev-parse", "--abbrev-ref"]:
            return self.branch
        if a[:2] == ["diff", "--name-only"]:
            return "conflicted.py" if self._conflict else ""
        if a[:2] == ["rev-list", "--count"]:
            return "0"
        return ""


@pytest.mark.asyncio
async def test_deliver_to_branch_creates_branch_and_restores():
    g = _FakeGit(exists=False)
    res = await deliver_to_branch("/root", _DELIVERED, run_command=g.rc)
    assert res["ok"] is True
    assert g.branch == "main"                                    # user's branch restored
    assert ["git", "branch", "improve/autopilot", "base123"] in g.calls   # created from the baseline


@pytest.mark.asyncio
async def test_deliver_to_branch_aborts_and_restores_on_conflict():
    g = _FakeGit(exists=True, conflict=True)
    res = await deliver_to_branch("/root", _DELIVERED, run_command=g.rc)
    assert res["ok"] is False and "conflict" in res["reason"]
    assert ["git", "merge", "--abort"] in g.calls
    assert g.branch == "main"                                    # restored even after an abort


@pytest.mark.asyncio
async def test_deliver_to_branch_refuses_non_delivered():
    g = _FakeGit()
    res = await deliver_to_branch("/root", {**_DELIVERED, "status": "proposed"}, run_command=g.rc)
    assert res["ok"] is False


@pytest.mark.asyncio
async def test_autopilot_branch_diff_empty_when_branch_missing():
    async def rc(argv, cwd):
        if argv[1:3] == ["rev-parse", "--verify"]:
            return ""                                   # branch doesn't exist
        return "should not be reached"
    assert await autopilot_branch_diff("/root", run_command=rc) == ""


@pytest.mark.asyncio
async def test_merge_autopilot_branch_happy_path():
    state = {"merged": False}
    calls = []
    async def rc(argv, cwd):
        calls.append(argv)
        a = argv[1:]
        if a[:1] == ["status"]:
            return ""
        if a[:2] == ["rev-parse", "--verify"]:
            return "sha"
        if a[:2] == ["rev-parse", "--abbrev-ref"]:
            return "main"
        if a[:1] == ["merge"] and "--abort" not in a:
            state["merged"] = True
            return ""
        if a[:2] == ["rev-list", "--count"]:
            return "0" if state["merged"] else "2"      # 2 to merge before, 0 (applied) after
        if a[:2] == ["diff", "--name-only"]:
            return ""                                   # no conflict
        return ""
    res = await merge_autopilot_branch("/root", run_command=rc)
    assert res["ok"] is True and "main" in res["reason"]
    assert any(c[:3] == ["git", "merge", "--no-ff"] for c in calls)


@pytest.mark.asyncio
async def test_merge_autopilot_branch_refuses_a_tree_it_cannot_set_aside():
    """A dirty tree no longer refuses on its own — the work is set aside and given back. What still
    refuses is a tree that cannot be MADE clean: here the stash silently does nothing (a hook, a git
    too old for the pathspec), so merging would run straight over the user's changes. That is the
    old guard's reason, unchanged, and the message has to name the uncommitted work rather than
    talking about a tree the user cannot see."""
    async def rc(argv, cwd):
        if argv[1:2] == ["status"]:
            return " M file.py\n"
        return ""                                  # stash push does nothing; stash list stays empty
    res = await merge_autopilot_branch("/root", run_command=rc)
    assert res["ok"] is False and "uncommitted work" in res["reason"]


@pytest.mark.asyncio
async def test_deliver_to_branch_halts_when_restore_fails():
    # simulate a checkout-back that never lands on the user's branch → must halt, not run on.
    class _NoRestore(_FakeGit):
        async def rc(self, argv, cwd):
            if argv[1:3] == ["checkout", "main"]:
                self.calls.append(argv)
                return ""                          # pretend it failed: HEAD stays on the autopilot branch
            return await super().rc(argv, cwd)
    g = _NoRestore(exists=True)
    res = await deliver_to_branch("/root", _DELIVERED, run_command=g.rc)
    assert res["ok"] is False and res.get("halt") is True


@pytest.mark.asyncio
async def test_diff_fix_uses_base_and_fix_branch():
    seen = {}

    async def rc(argv, cwd):
        seen["argv"] = argv
        return "diff --git a/x b/x\n+fixed\n"
    out = await diff_fix("/repo", _DELIVERED, run_command=rc)
    assert "fixed" in out
    assert seen["argv"] == ["git", "diff", "base123", "improve/fix-x", "--"]


@pytest.mark.asyncio
async def test_merge_fix_happy_path():
    calls = []

    async def rc(argv, cwd):
        calls.append(argv)
        if argv[:2] == ["git", "status"]:
            return ""                              # clean tree
        if argv[:2] == ["git", "rev-parse"]:
            return "main\n"                        # checkout landed on orig
        if argv[:3] == ["git", "diff", "--name-only"]:
            return ""                              # no unmerged files → clean merge
        if argv[:3] == ["git", "rev-list", "--count"]:
            return "0\n"                           # fix fully reachable from HEAD
        return ""
    res = await merge_fix("/repo", _DELIVERED, run_command=rc)
    assert res["ok"] is True and res["merged"] is True
    assert ["git", "checkout", "main"] in calls
    assert any(a[:2] == ["git", "merge"] and "improve/fix-x" in a for a in calls)


@pytest.mark.asyncio
async def test_merge_fix_fails_when_checkout_did_not_land():
    async def rc(argv, cwd):
        if argv[:2] == ["git", "status"]:
            return ""
        if argv[:2] == ["git", "rev-parse"]:
            return "improve/fix-x\n"               # still on the fix branch → checkout failed
        return ""
    res = await merge_fix("/repo", _DELIVERED, run_command=rc)
    assert res["ok"] is False and "switch" in res["reason"]


@pytest.mark.asyncio
async def test_merge_fix_aborts_on_conflict():
    calls = []

    async def rc(argv, cwd):
        calls.append(argv)
        if argv[:2] == ["git", "status"]:
            return ""
        if argv[:2] == ["git", "rev-parse"]:
            return "main\n"                        # checkout ok
        if argv[:3] == ["git", "diff", "--name-only"]:
            return "src/a.py\n"                    # unmerged → conflict
        return ""
    res = await merge_fix("/repo", _DELIVERED, run_command=rc)
    assert res["ok"] is False and "conflict" in res["reason"]
    assert ["git", "merge", "--abort"] in calls    # aborted, no half-merge left


@pytest.mark.asyncio
async def test_merge_fix_rejects_non_delivered():
    async def rc(argv, cwd):
        return ""
    res = await merge_fix("/repo", {**_DELIVERED, "status": "failed"}, run_command=rc)
    assert res["ok"] is False and "delivered" in res["reason"]


@pytest.mark.asyncio
async def test_merge_fix_rejects_a_tree_it_cannot_set_aside():
    """See `test_merge_autopilot_branch_refuses_a_tree_it_cannot_set_aside` — a dirty tree is now
    set aside for the length of the merge, but a tree the stash cannot empty is still refused, and
    the merge must not have run."""
    calls = []

    async def rc(argv, cwd):
        calls.append(argv)
        if argv[:2] == ["git", "status"]:
            return " M other.py\n"
        return ""
    res = await merge_fix("/repo", _DELIVERED, run_command=rc)
    assert res["ok"] is False and "uncommitted work" in res["reason"]
    assert res["merged"] is False
    assert not any(c[:2] == ["git", "merge"] for c in calls), "it merged over the user's changes"


@pytest.mark.asyncio
async def test_delete_branch_removes_an_unmerged_branch():
    calls = []
    state = {"exists": True}

    async def rc(argv, cwd):
        calls.append(argv)
        if argv[:2] == ["git", "rev-parse"] and "--abbrev-ref" in argv:
            return "main\n"                              # not on the branch being deleted
        if argv[:2] == ["git", "rev-parse"] and "--verify" in argv:
            return "" if not state["exists"] else "abc123\n"
        if argv[:3] == ["git", "branch", "-D"]:
            state["exists"] = False                       # deletion took effect
            return ""
        return ""
    res = await delete_branch("/root", "initiative/i1", run_command=rc)
    assert res["ok"] is True and res["reason"] == "deleted"
    assert ["git", "branch", "-D", "initiative/i1"] in calls


@pytest.mark.asyncio
async def test_delete_branch_refuses_the_checked_out_branch():
    async def rc(argv, cwd):
        if argv[:2] == ["git", "rev-parse"] and "--abbrev-ref" in argv:
            return "initiative/i1\n"                       # it's currently checked out
        return ""
    res = await delete_branch("/root", "initiative/i1", run_command=rc)
    assert res["ok"] is False and "checked out" in res["reason"]
