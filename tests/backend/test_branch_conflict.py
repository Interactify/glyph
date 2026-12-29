"""A landing conflict becomes a question the person can answer (plan C2, Task 3).

A writing sub-agent whose branch conflicts with work that landed before it keeps its branch, and the
engine raises a `branch_conflict` card: Keep the branch (recommended), Try landing it again, or
Discard it. The card is not awaited — the run carries on, and the model already has the line (in
the sub-agent's report) — and it re-shows on a refresh like every other card. Real git under `tmp_path`, the engine built as in
test_parallel_writing.
"""
import asyncio

import pytest

from glyph.agent import worktrees as _worktrees
from glyph.agent.approval import ApprovalManager
from glyph.agent.engine import _PROMPT_EVENT_TYPES
from tests.backend.test_parallel_writing import (
    _branches,
    _completed,
    _delegate,
    _engine_run,
    _git,
    _repo,
    _said,
    _worktree_dirs,
    _Writers,
)


async def _conflicted(tmp_path, approvals=None):
    """Two writers of the same file: the first lands, the second conflicts and gets a card."""
    repo = _repo(tmp_path / "repo")
    box = {}
    calls = [_delegate("c1", "write a.txt=first\n"), _delegate("c2", "write a.txt=second\n")]
    d, events, _ = await _engine_run(_Writers(calls, parallel=3, barrier=2), repo, box=box,
                                     approvals=approvals)
    cards = [e for e in events if e.get("type") == "branch_conflict"]
    return repo, box["e"], d, events, cards


def _resolved(events):
    return [e for e in events if e.get("type") == "branch_conflict_resolved"]


async def test_a_conflict_raises_a_card_naming_its_files_and_the_run_carries_on(tmp_path):
    repo, eng, d, events, cards = await _conflicted(tmp_path)
    assert len(cards) == 1
    card = cards[0]
    kept = _branches(repo)
    assert card["files"] == ["a.txt"] and card["branch"] == kept[0]
    assert card["session_id"] == "s1" and card["id"]
    second = next(r for r in await d.list_delegations("s1") if r["task"] == "write a.txt=second\n")
    assert card["delegation_id"] == second["id"]
    assert card["task"] == "write a.txt=second"
    # not awaited: the orchestrator had its next turn, and the model has the line
    assert any(e.get("type") == "assistant_message_complete" and e.get("content") == "Done."
               and not e.get("delegation_id") for e in events)
    said = _said(eng.llm_factory("m0"))              # the scripted model: it heard every report
    assert said["write a.txt=second"]["status"] == "finished"
    assert "Did not land — it conflicts with earlier work in a.txt" in said["write a.txt=second"]["text"]


def test_the_card_is_a_prompt_that_re_shows():
    assert "branch_conflict" in _PROMPT_EVENT_TYPES


async def test_a_refresh_re_shows_the_card_and_a_stop_does_not_take_it_away(tmp_path):
    approvals = ApprovalManager()
    repo, eng, _, _, cards = await _conflicted(tmp_path, approvals)
    pending = [p for p in approvals.pending("s1") if p.get("type") == "branch_conflict"]
    assert [p["id"] for p in pending] == [cards[0]["id"]]
    assert pending[0]["files"] == ["a.txt"] and pending[0]["branch"] == _branches(repo)[0]
    # nothing waits on it, so a Stop has nothing to deny: the branch is still there to decide about
    eng.request_stop("s1")
    assert [p["id"] for p in approvals.pending("s1")] == [cards[0]["id"]]


async def test_keep_resolves_the_card_and_changes_nothing(tmp_path):
    approvals = ApprovalManager()
    repo, eng, _, events, cards = await _conflicted(tmp_path, approvals)
    head, kept = _git("rev-parse", "HEAD", cwd=repo), _branches(repo)
    out = await eng.resolve_branch_conflict(cards[0]["id"], "keep")
    assert out["ok"] and out["resolved"]
    assert kept[0] in out["note"]
    assert _git("rev-parse", "HEAD", cwd=repo) == head and _branches(repo) == kept
    assert _git("status", "--porcelain", cwd=repo) == ""
    assert approvals.pending("s1") == []
    assert [e["id"] for e in _resolved(events)] == [cards[0]["id"]]
    # answered is answered
    again = await eng.resolve_branch_conflict(cards[0]["id"], "keep")
    assert again["ok"] is False


async def test_try_again_stays_while_it_conflicts_and_lands_once_the_conflict_is_reverted(tmp_path):
    approvals = ApprovalManager()
    repo, eng, _, events, cards = await _conflicted(tmp_path, approvals)
    cid, branch = cards[0]["id"], cards[0]["branch"]
    head = _git("rev-parse", "HEAD", cwd=repo)

    still = await eng.resolve_branch_conflict(cid, "retry")
    assert still["ok"] and not still["resolved"] and still["files"] == ["a.txt"]
    assert _git("rev-parse", "HEAD", cwd=repo) == head and _git("status", "--porcelain", cwd=repo) == ""
    assert [p["id"] for p in approvals.pending("s1")] == [cid]           # the card stands
    assert _resolved(events) == []

    _git("revert", "--no-edit", "HEAD", cwd=repo)
    reverted = _git("rev-parse", "HEAD", cwd=repo)
    out = await eng.resolve_branch_conflict(cid, "retry")
    assert out["ok"] and out["resolved"], out
    new = _git("rev-list", f"{reverted}..HEAD", cwd=repo).split()
    assert len(new) == 1 and out["note"] == f"Landed on master: 1 commit(s) {new[0][:8]}"
    assert (repo / "a.txt").read_text() == "second\n"
    assert _git("symbolic-ref", "--short", "HEAD", cwd=repo) == "master"
    assert branch not in _branches(repo)                  # landed cleanly: the branch is done
    assert approvals.pending("s1") == []
    assert [e["id"] for e in _resolved(events)] == [cid]


async def test_try_again_refuses_a_checkout_with_uncommitted_changes_and_keeps_the_card(tmp_path):
    approvals = ApprovalManager()
    repo, eng, _, _, cards = await _conflicted(tmp_path, approvals)
    _git("revert", "--no-edit", "HEAD", cwd=repo)
    (repo / "README").write_text("my edit\n")
    out = await eng.resolve_branch_conflict(cards[0]["id"], "retry")
    assert out["ok"] and not out["resolved"] and out["kind"] == "dirty" and out["files"] == ["README"]
    assert "uncommitted changes in README" in out["reason"]
    assert (repo / "README").read_text() == "my edit\n"
    assert [p["id"] for p in approvals.pending("s1")] == [cards[0]["id"]]


async def test_discard_deletes_the_branch(tmp_path):
    approvals = ApprovalManager()
    repo, eng, _, events, cards = await _conflicted(tmp_path, approvals)
    head = _git("rev-parse", "HEAD", cwd=repo)
    out = await eng.resolve_branch_conflict(cards[0]["id"], "discard")
    assert out["ok"] and out["resolved"]
    assert _branches(repo) == [] and _git("rev-parse", "HEAD", cwd=repo) == head
    assert approvals.pending("s1") == []
    assert [e["id"] for e in _resolved(events)] == [cards[0]["id"]]


class _Holder:
    """A repository's lock held by ANOTHER task, as the queue worker holds it for a whole run. (Held by the
    test's own task it would be re-entered, not waited for.)"""

    def __init__(self, lock):
        self.lock, self.held, self.release = lock, asyncio.Event(), asyncio.Event()

    async def __aenter__(self):
        async def hold():
            async with self.lock:
                self.held.set()
                await self.release.wait()
        self.task = asyncio.create_task(hold())
        await self.held.wait()
        return self

    async def __aexit__(self, *exc):
        self.release.set()
        await self.task


async def test_i5_keep_answers_at_once_while_a_run_holds_the_git_lock(tmp_path):
    """I5: the card is raised by the run that holds the repository's lock for its whole length; Keep, which
    needs no git, waited for all of it."""
    approvals = ApprovalManager()
    repo, eng, _, _, cards = await _conflicted(tmp_path, approvals)
    async with _Holder(eng.repo_locks.for_root(repo)):
        out = await asyncio.wait_for(eng.resolve_branch_conflict(cards[0]["id"], "keep"), 1)
    assert out["ok"] and out["resolved"] and approvals.pending("s1") == []


@pytest.mark.parametrize("action", ["retry", "discard"])
async def test_i5_retry_and_discard_say_busy_instead_of_queueing_behind_a_run(tmp_path, action):
    """I5: queued behind the run, the click was carried out unseen whenever it ended."""
    approvals = ApprovalManager()
    repo, eng, _, _, cards = await _conflicted(tmp_path, approvals)
    _git("revert", "--no-edit", "HEAD", cwd=repo)
    head, kept = _git("rev-parse", "HEAD", cwd=repo), _branches(repo)
    async with _Holder(eng.repo_locks.for_root(repo)):
        out = await asyncio.wait_for(eng.resolve_branch_conflict(cards[0]["id"], action), 1)
    assert out["ok"] is False and out["busy"] and out["kept"]
    assert out["error"] == "Git is busy with another run in this repository — try again when it finishes."
    await asyncio.sleep(0.1)                 # nothing was queued to run once the lock is free
    assert _git("rev-parse", "HEAD", cwd=repo) == head and _branches(repo) == kept
    assert [p["id"] for p in approvals.pending("s1")] == [cards[0]["id"]]
    # and once it is free, the same click works
    assert (await eng.resolve_branch_conflict(cards[0]["id"], action))["resolved"]


async def test_i5_the_route_answers_409_when_busy(tmp_path, monkeypatch):
    from glyph import server
    repo, eng, _, _, cards = await _conflicted(tmp_path)
    monkeypatch.setattr(server, "engine", eng)
    async with _Holder(eng.repo_locks.for_root(repo)):
        resp = await server.resolve_branch_conflict(
            cards[0]["id"], server.BranchConflictResolve(action="discard"))
    assert resp.status_code == 409
    assert _branches(repo) != []


async def test_an_unknown_card_is_refused(tmp_path):
    repo, eng, _, _, _ = await _conflicted(tmp_path)
    out = await eng.resolve_branch_conflict("nope", "keep")
    assert out["ok"] is False and out["error"]


async def test_an_unknown_action_is_refused_and_the_card_stands(tmp_path):
    approvals = ApprovalManager()
    repo, eng, _, _, cards = await _conflicted(tmp_path, approvals)
    out = await eng.resolve_branch_conflict(cards[0]["id"], "merge")
    assert out["ok"] is False and out.get("kept")
    assert [p["id"] for p in approvals.pending("s1")] == [cards[0]["id"]]


# ── a Stop that arrives while a landing is in progress ────────────────────────────────────────


async def test_a_stop_during_the_cherry_pick_says_it_landed(tmp_path, monkeypatch):
    """The cherry-pick runs to its end whatever cancels it. When Stop comes in the middle, the
    run cancels its background sub-agents; what that sub-agent says it did (its end, its row) must
    say where the work went — "Landed on …" — not the generic stop."""
    repo = _repo(tmp_path / "repo")
    base = _git("rev-parse", "HEAD", cwd=repo)
    box = {}
    real_land = _worktrees.land
    calls_seen = []

    async def land_then_stop(wt, lock, *a, **k):
        calls_seen.append(wt.branch)
        out = await real_land(wt, lock, *a, **k)
        box["e"]._stop_sessions.add("s1")
        await asyncio.sleep(0.8)          # inside the shielded step: the loop's Stop lands here
        return out
    monkeypatch.setattr(_worktrees, "land", land_then_stop)

    calls = [_delegate("c1", "write a.txt=A\n"), _delegate("c2", "write b.txt=B\n")]
    d, events, _ = await _engine_run(_Writers(calls, parallel=3, barrier=2), repo, box=box)

    new = _git("rev-list", f"{base}..HEAD", cwd=repo).split()
    assert len(new) == 1 and len(calls_seen) == 1            # the first landed; nothing after Stop
    rows = {r["task"]: r for r in await d.list_delegations("s1")}
    ended = _completed(events)
    assert set(ended) == {r["id"] for r in rows.values()}    # each said its end; none outlived the run
    row = rows["write a.txt=A\n"]
    for text in (ended[row["id"]]["result"], row["result"]):
        assert f"Landed on master: 1 commit(s) {new[0][:8]}" in text, text
        assert "Stopped before this sub-task finished" not in text
        assert "before the sub-task finished" not in text
    # the second never landed and says so
    second = rows["write b.txt=B\n"]
    assert "Landed" not in ended[second["id"]]["result"] and "Landed" not in second["result"]
    assert _worktree_dirs() == []


# ── the route ─────────────────────────────────────────────────────────────────────────────────


async def test_the_route_answers_the_card_through_the_engine(tmp_path, monkeypatch):
    from glyph import server
    repo, eng, _, _, cards = await _conflicted(tmp_path)
    monkeypatch.setattr(server, "engine", eng)
    out = await server.resolve_branch_conflict(cards[0]["id"],
                                               server.BranchConflictResolve(action="discard"))
    assert out["ok"] and out["resolved"] and _branches(repo) == []


# ── deferred conflict settlement & auto-cleanup ───────────────────────────────────────────────


async def test_settle_branch_handles_merged_cherry_picked_and_unmerged(tmp_path):
    repo = _repo(tmp_path / "repo")
    base = _git("rev-parse", "HEAD", cwd=repo)

    # 1. Real merge into HEAD → merged + temporary glyph/sub/* branch deleted
    _git("checkout", "-b", "glyph/sub/merged1", cwd=repo)
    (repo / "m.txt").write_text("merged\n")
    _git("add", "m.txt", cwd=repo)
    _git("commit", "-m", "add m", cwd=repo)
    _git("checkout", "master", cwd=repo)
    _git("merge", "--no-ff", "-m", "merge sub", "glyph/sub/merged1", cwd=repo)
    assert await _worktrees.settle_branch(str(repo), "glyph/sub/merged1", base) == "merged"
    assert "glyph/sub/merged1" not in _branches(repo)
    assert await _worktrees.settle_branch(str(repo), "glyph/sub/merged1", base) == "gone"

    # 2. Cherry-picked into HEAD → merged + deleted
    _git("checkout", "-b", "glyph/sub/picked1", base, cwd=repo)
    (repo / "p.txt").write_text("picked\n")
    _git("add", "p.txt", cwd=repo)
    _git("commit", "-m", "add p", cwd=repo)
    pick_sha = _git("rev-parse", "HEAD", cwd=repo)
    _git("checkout", "master", cwd=repo)
    _git("cherry-pick", pick_sha, cwd=repo)
    assert await _worktrees.settle_branch(str(repo), "glyph/sub/picked1", base) == "merged"
    assert "glyph/sub/picked1" not in _branches(repo)

    # 3. Genuinely unmerged → kept as unmerged
    _git("checkout", "-b", "glyph/sub/unmerged1", base, cwd=repo)
    (repo / "u.txt").write_text("unmerged\n")
    _git("add", "u.txt", cwd=repo)
    _git("commit", "-m", "add u", cwd=repo)
    _git("checkout", "master", cwd=repo)
    assert await _worktrees.settle_branch(str(repo), "glyph/sub/unmerged1", base) == "unmerged"
    assert "glyph/sub/unmerged1" in _branches(repo)


async def test_orchestrator_merging_conflicted_branch_suppresses_card_and_cleans_branch(tmp_path):
    """When the orchestrator merges a conflicted sub-agent branch itself during the run (like
    normal integration), the user must NEVER see a 'Keep the branch' card and the temporary
    glyph/sub/* branch is automatically cleaned up at run end."""
    import re
    from glyph.agent.llm import AssistantTurn

    repo = _repo(tmp_path / "repo")
    calls = [_delegate("c1", "write a.txt=first\n"), _delegate("c2", "write a.txt=second\n")]

    class _MergingOrchestrator(_Writers):
        async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
            res = await super().complete(messages, tools, on_token=on_token,
                                         on_reasoning=on_reasoning, should_stop=should_stop)
            # On the orchestrator's synthesis turn (after reports arrive), merge any reported
            # glyph/sub/* branch right into master, just like a real Tech Lead does.
            if res.content == "Done.":
                joined = "\n".join(str(m.get("content", "")) for m in messages)
                for br in sorted(set(re.findall(r"glyph/sub/[0-9a-f]+", joined))):
                    _git("merge", "-X", "theirs", "--no-edit", br, cwd=repo)
            return res

    approvals = ApprovalManager()
    _, events, _ = await _engine_run(_MergingOrchestrator(calls, parallel=3, barrier=2),
                                     repo, approvals=approvals)
    cards = [e for e in events if e.get("type") == "branch_conflict"]
    assert cards == [], f"expected no user conflict cards after orchestrator merged, got {cards}"
    assert approvals.pending("s1") == []
    assert _branches(repo) == []
    assert (repo / "a.txt").read_text() == "second\n"


async def test_dirty_blocked_branch_auto_lands_once_orchestrator_commits_wip(tmp_path, monkeypatch):
    """If a worker hits Blocked('dirty') mid-run because the orchestrator had uncommitted edits,
    and the orchestrator commits its WIP before ending the run, Glyph auto-lands the delayed
    branch at run end without ever showing a 'Keep the branch' card."""
    repo = _repo(tmp_path / "repo")
    real_land = _worktrees.land
    land_calls = {"n": 0}

    async def land_while_dirty(wt, lock, *a, **k):
        land_calls["n"] += 1
        if land_calls["n"] == 2:
            # Simulate orchestrator having an uncommitted tracked edit when the 2nd worker lands.
            (repo / "README").write_text("orchestrator wip\n")
        return await real_land(wt, lock, *a, **k)

    monkeypatch.setattr(_worktrees, "land", land_while_dirty)

    calls = [_delegate("c1", "write first.txt=ok\n"), _delegate("c2", "write feature.txt=built\n")]

    class _CommitWipOrchestrator(_Writers):
        async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None, **kw):
            res = await super().complete(messages, tools, on_token=on_token,
                                         on_reasoning=on_reasoning, should_stop=should_stop, **kw)
            # Only commit on the post-report turn when README is actually dirty (the first turn
            # right after `delegate` runs before background sub-agents have finished).
            if res.content == "Done." and _git("status", "--porcelain", "README", cwd=repo):
                _git("add", "README", cwd=repo)
                _git("commit", "-m", "commit orchestrator wip", cwd=repo)
            return res

    approvals = ApprovalManager()
    _, events, _ = await _engine_run(_CommitWipOrchestrator(calls, parallel=3, barrier=2),
                                     repo, approvals=approvals)
    cards = [e for e in events if e.get("type") == "branch_conflict"]
    assert cards == [], f"expected auto-land at run end with no conflict card, got {cards}"
    assert approvals.pending("s1") == []
    assert _branches(repo) == []
    assert (repo / "first.txt").read_text() == "ok\n"
    assert (repo / "feature.txt").read_text() == "built\n"
    assert (repo / "README").read_text() == "orchestrator wip\n"
