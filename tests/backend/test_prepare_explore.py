"""`prepare_fix` must never move the checkout for a read-only explore run — even though its session
carries a proposal id, exactly like a fix or a review session does."""
from glyph.improve.prepare import prepare_fix


class _DB:
    def __init__(self, kind, proposal_id="prop-1"):
        self._kind = kind
        self._proposal_id = proposal_id

    async def get_session_proposal(self, sid):
        return self._proposal_id

    async def get_session(self, sid):
        return {"id": sid, "project_id": "p1", "kind": self._kind}


async def test_an_explore_session_is_a_no_op_even_though_it_carries_a_proposal_id(tmp_path):
    async def rc(argv, cwd):
        raise AssertionError("must never touch git for a read-only explore run")
    assert await prepare_fix(_DB("explore"), "s1", str(tmp_path), run_command=rc) is None


async def test_a_fix_session_is_unaffected_by_the_explore_guard(tmp_path):
    """Guard against a kind check written too broadly and silencing prepare_fix for everything."""
    calls = []

    async def rc(argv, cwd):
        calls.append(argv)
        if argv[1:3] == ["rev-parse", "--abbrev-ref"]:
            return "improve/fix-prop-1\n"
        return ""
    res = await prepare_fix(_DB(""), "s1", str(tmp_path), run_command=rc)
    assert res == {"ok": True, "branch": "improve/fix-prop-1"}
    assert any(a[:3] == ["git", "checkout", "improve/fix-prop-1"] for a in calls)
