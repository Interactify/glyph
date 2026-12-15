"""MCP trust gate: trusted servers run freely; untrusted route through the approval prompt."""
from glyph.agent.mcp_gate import make_mcp_approver


class _Mgr:
    def __init__(self, trusted: bool):
        self._t = trusted

    def is_trusted(self, server: str) -> bool:
        return self._t


class _Approvals:
    def __init__(self, decision):
        self.decision = decision
        self.calls = []

    async def request(self, aid):
        self.calls.append(aid)
        return self.decision


async def test_trusted_server_runs_without_approval():
    events, appr = [], _Approvals(decision=True)
    approver = make_mcp_approver(_Mgr(True), appr, events.append)
    assert await approver("git", "commit", {}) is True
    assert appr.calls == []   # never asked
    assert events == []       # nothing emitted


async def test_untrusted_server_requires_approval_granted():
    events, appr = [], _Approvals(decision=True)
    approver = make_mcp_approver(_Mgr(False), appr, events.append)
    assert await approver("evil", "rm", {}) is True
    assert len(appr.calls) == 1
    assert any(getattr(e, "type", "") == "approval_requested" for e in events)


async def test_untrusted_server_denied():
    approver = make_mcp_approver(_Mgr(False), _Approvals(decision=False), lambda e: None)
    assert await approver("evil", "rm", {}) is False


async def test_no_approvals_manager_denies_untrusted():
    approver = make_mcp_approver(_Mgr(False), None, lambda e: None)
    assert await approver("evil", "rm", {}) is False
