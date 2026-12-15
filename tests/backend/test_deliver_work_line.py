"""Session delivery must not mistake the working line for undelivered chat work.

`part_status` reads "there is work to deliver here" off disk as "the checkout is not on the default
branch AND is ahead of it". That was a safe reading when the only branch a repository idled on was
its default. A project that nominates a line idles on it by design, and the moment the line carries
one commit main does not — which is the whole point of nominating one — the answer is permanently
yes: an undismissable "undelivered work" card per repository, whose Deliver button offers to open a
beta→main PR titled after a chat session. A production release behind a button that means "share
what we just did".
"""
import pytest

from glyph.improve.deliver import part_status

REPO = {"slug": "o__r", "local_path": "/repo", "default_branch": "main",
        "url": "https://github.com/o/r"}


def _git(branch, ahead="3"):
    async def rc(argv, cwd):
        if argv[:3] == ["git", "rev-parse", "--abbrev-ref"]:
            return branch + "\n"
        if argv[:3] == ["git", "rev-list", "--count"]:
            return ahead + "\n"
        if argv[:3] == ["git", "status", "--porcelain"]:
            return ""
        return ""
    return rc


async def test_idling_on_the_working_line_is_not_undelivered_work():
    st = await part_status("/repo", REPO, run_command=_git("beta"), work_branch="beta")
    assert st["deliverable"] is False
    assert "beta" in (st["reason"] or "")


async def test_a_real_session_branch_is_still_deliverable_with_a_line_set():
    st = await part_status("/repo", REPO, run_command=_git("feature/chat-work"), work_branch="beta")
    assert st["deliverable"] is True


async def test_without_a_line_the_old_reading_is_unchanged():
    st = await part_status("/repo", REPO, run_command=_git("beta"))
    assert st["deliverable"] is True
