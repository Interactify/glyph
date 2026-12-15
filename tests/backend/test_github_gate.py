import pytest_asyncio

from glyph.persistence.db import Database


@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    try:
        yield d
    finally:
        await d.close()


class Recorder:
    def __init__(self, result=False):
        self.reqs = []
        self.result = result
    async def request(self, aid, timeout=300.0):
        self.reqs.append(aid)
        return self.result


async def test_auto_level_allows_without_approval(db):
    """autonomy_level=auto -> outward action allowed silently, no prompt."""
    from glyph.agent.github_gate import make_github_approver
    await db.add_github_repo("a__p", "https://github.com/a/p", "/x", "main", autonomy_level="auto")
    rec = Recorder()
    approver = make_github_approver(db=db, approvals=rec, emit=lambda e: None,
                                    is_auto_approved=lambda: False)
    assert await approver("a__p", "create_issue", "x") is True
    assert rec.reqs == []


async def test_gated_level_prompts_and_covers_issue_writes(db):
    """autonomy_level=propose -> emits ApprovalRequested and awaits the owner (here: approved)."""
    from glyph.agent.github_gate import make_github_approver
    await db.add_github_repo("g__p", "https://github.com/g/p", "/x", "main", autonomy_level="propose")
    emitted = []
    rec = Recorder(result=True)
    approver = make_github_approver(db=db, approvals=rec, emit=emitted.append,
                                    is_auto_approved=lambda: False)
    assert await approver("g__p", "comment_issue", "#4") is True
    assert len(rec.reqs) == 1
    assert any(getattr(e, "type", "") == "approval_requested" for e in emitted)
