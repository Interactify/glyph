import asyncio

import pytest

from glyph.agent.approval import ApprovalManager
from glyph.tools.shell import ShellTool, ShellArgs, is_risky


@pytest.mark.parametrize("cmd,risky", [
    ("ls -la", False),
    ("echo hello", False),
    ("rm -rf /tmp/x", True),
    ("sudo apt install foo", True),
    ("cat file | sudo bash", True),
    ("git push origin main --force", True),
    ("cp a b", False),
    # History that cannot be got back (2026-10-14: a run asked only to untrack keys ran
    # filter-branch, expired the reflog and gc'd — every old commit gone, nothing asked).
    ("git push -f origin main", True),
    ("git push --force-with-lease", True),
    ("git filter-branch -f --index-filter 'git rm --cached .env' -- --all", True),
    ("git filter-repo --path .env --invert-paths", True),
    ("git reflog expire --expire=now --all", True),
    ("git gc --prune=now --aggressive", True),
    ("git update-ref -d refs/original/refs/heads/master", True),
    ("git push origin feature-x", False),
    ("git rm --cached .env && git commit -m 'untrack'", False),
    ("git gc", False),
    # `dd` the disk tool, not Laravel's dd() helper: a review grepping for leftover dd() calls
    # was put to the person four times in one run (2026-10-14).
    ("dd if=/dev/zero of=/dev/disk2 bs=1m", True),
    ("sudo dd of=/dev/sda", True),
    ('grep -rn "dd(" app/Http/Controllers | head -10', False),
    ('grep -n "dd(\\|var_dump" app/*.php', False),
    ("echo dd", False),
])
def test_is_risky(cmd, risky):
    assert is_risky(cmd) is risky


async def test_shell_denied_does_not_execute(tmp_path):
    marker = tmp_path / "should_not_exist.txt"

    async def deny(_cmd):
        return False

    tool = ShellTool()
    tool.require_approval = True
    tool.approver = deny

    result = await tool.run(ShellArgs(command=f"rm -rf {tmp_path} && touch {marker}"))
    assert result["ok"] is False
    assert result.get("denied") is True
    assert not marker.exists()  # command never ran


async def test_shell_approved_runs(tmp_path):
    async def approve(_cmd):
        return True

    tool = ShellTool()
    tool.require_approval = True
    tool.approver = approve
    result = await tool.run(ShellArgs(command="echo ok"))
    assert result["ok"] is True
    assert "ok" in result["stdout"]


async def test_approval_manager_resolve():
    mgr = ApprovalManager()

    async def asker():
        return await mgr.request("a1", timeout=5)

    task = asyncio.create_task(asker())
    await asyncio.sleep(0.01)
    mgr.resolve("a1", True)
    assert await task is True


async def test_approval_manager_timeout_denies():
    mgr = ApprovalManager()
    assert await mgr.request("a2", timeout=0.05) is False


async def test_resolve_can_carry_a_text_answer():
    from glyph.agent.approval import ApprovalManager
    import asyncio
    mgr = ApprovalManager()
    async def resolver():
        await asyncio.sleep(0.01)
        mgr.resolve("c1", "large")
    asyncio.ensure_future(resolver())
    answer = await mgr.request("c1", timeout=2)
    assert answer == "large"


async def test_approval_manager_tracks_pending_prompts_for_rehydration():
    """Pending prompts (clarify/blocked/approval/…) are remembered per id+session so a refreshed
    frontend can re-show them, and cleared once resolved or timed out."""
    m = ApprovalManager()
    m.note_prompt({"id": "a1", "type": "clarify_requested", "session_id": "s1", "question": "?"})
    m.note_prompt({"id": "a2", "type": "approval_requested", "session_id": "s2", "command": "rm"})
    assert {p["id"] for p in m.pending("s1")} == {"a1"}      # filtered by session
    assert {p["id"] for p in m.pending()} == {"a1", "a2"}     # all
    m.resolve("a1")
    assert m.pending("s1") == []                              # resolved → no longer pending
    # a timed-out request also clears its prompt
    m.note_prompt({"id": "a3", "type": "approval_requested", "session_id": "s1"})
    res = await m.request("a3", timeout=0.01)
    assert res is False and m.pending("s1") == []


async def test_request_without_timeout_waits_until_resolved():
    """No timeout arg → the approval waits indefinitely for the user (no churn/retry-on-timeout)."""
    m = ApprovalManager()
    async def resolver():
        await asyncio.sleep(0.02)
        m.resolve("a1", True)
    asyncio.ensure_future(resolver())
    assert await m.request("a1") is True


async def test_deny_session_unblocks_pending_approvals():
    """Stopping a session must break out of a no-timeout approval (deny all its pending prompts)."""
    m = ApprovalManager()
    m.note_prompt({"id": "a1", "type": "approval_requested", "session_id": "s1"})
    async def stopper():
        await asyncio.sleep(0.02)
        m.deny_session("s1")
    asyncio.ensure_future(stopper())
    assert await m.request("a1") is False
    assert m.pending("s1") == []
