"""Handing a card back to the autonomous queue.

Autopilot picks only `proposed` items. A fix that was cut short — Glyph closed mid-shift, the
machine restarted — used to be recorded `failed`, which is outside that set: the item silently left
the queue and could only come back by a human pressing Retry and then waiting for that foreground
run to finish before starting a shift. Requeue is the other half: put it back and let the next shift
take it, without running it now.

It is deliberately NOT a general "set the status to anything". Status is derived from real state —
branches, sessions, issue leases — so moving a delivered fix back to `proposed` would lie about a
branch that exists and invite `reclaim` to deliver it twice.
"""
import pytest

from glyph.persistence.db import Database
from glyph.knowledge.improve import Proposal, ProposalStore


def _prop(pid, status, **src):
    return Proposal(id=pid, category="dependencies", area="", title=pid, rationale="r",
                    planned_change="c", tier="verifiable",
                    source={"tool": "npm-audit", "rule_id": pid, **src},
                    est_risk="low", status=status)


@pytest.fixture
async def board(tmp_path, monkeypatch):
    from glyph import server
    code = tmp_path / "code"; code.mkdir()
    pdir = tmp_path / "app" / "p1"; pdir.mkdir(parents=True)
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P", root_dir=str(code))
    server.app.state.db = db
    # A registered repository, because a `pr_open` card's requeue has to resolve the PR's repo.
    await db.add_github_repo("o__r", "https://github.com/o/r", str(code), "main", project_id="p1")
    monkeypatch.setattr(server, "project_dir", lambda pid: str(tmp_path / "app" / pid))
    return server, ProposalStore(str(pdir))


async def test_a_rejected_fix_can_be_handed_back_to_the_queue(board):
    server, store = board
    store.save([_prop("a", "failed"), _prop("b", "needs_manual")])
    for pid in ("a", "b"):
        assert (await server.requeue_proposal("p1", pid))["ok"] is True
    assert {p.id: p.status for p in store.load()} == {"a": "proposed", "b": "proposed"}


async def test_the_reason_it_failed_is_kept_so_the_retry_learns_from_it(board):
    server, store = board
    store.save([_prop("a", "failed", last_gate={"reason": "gate failed: build"})])
    await server.requeue_proposal("p1", "a")
    assert store.load()[0].source["last_gate"]["reason"] == "gate failed: build"


async def test_a_stuck_card_is_released_only_when_nothing_is_running(board, monkeypatch):
    server, store = board
    store.save([_prop("a", "in_progress")])

    async def live(db, p):
        return True
    monkeypatch.setattr("glyph.improve.dispatch._lease_is_live", live)
    res = await server.requeue_proposal("p1", "a")
    assert res["ok"] is False and "running" in res["error"]
    assert store.load()[0].status == "in_progress"

    async def dead(db, p):
        return False
    monkeypatch.setattr("glyph.improve.dispatch._lease_is_live", dead)
    assert (await server.requeue_proposal("p1", "a"))["ok"] is True
    back = store.load()[0]
    assert back.status == "proposed" and back.source.get("interrupted") is True


async def test_finished_work_is_not_requeued(board):
    """`merged` is in someone's history and `proposed` is already in the queue. (`delivered` used to
    be refused here too — it is gate-passed work on a branch nobody has published, so redoing it is
    the user's call; see the delivered tests below.)"""
    server, store = board
    store.save([_prop("b", "merged"), _prop("c", "proposed"), _prop("d", "review")])
    for pid in ("b", "c", "d"):
        res = await server.requeue_proposal("p1", pid)
        assert res["ok"] is False, pid
    assert {p.id: p.status for p in store.load()} == {"b": "merged", "c": "proposed",
                                                      "d": "review"}


# A card whose PR the user has CLOSED on GitHub. `pr_open` was refused outright on the grounds that
# the work exists as a PR — true when the status was written, and no longer true afterwards. Closing
# a conflicting PR is the ordinary way out of a dependency fix that was cut before its neighbour
# landed on the line, and it left the card with nothing to press but Dismiss. So the refusal now
# turns on the PR's real state, not on the status that claims it — the same rule the `in_progress`
# check already follows.

class FakeRM:
    def __init__(self, state="CLOSED", merged=False, fail=False):
        self.state, self.merged, self.fail = state, merged, fail

    async def pr_state(self, slug, number):
        if self.fail:
            return {"ok": False, "error": "gh is not available"}
        return {"ok": True, "state": self.state, "merged": self.merged}


def _pr_card(pid="a", **src):
    return _prop(pid, "pr_open", pr_url=f"https://github.com/o/r/pull/61", **src)


async def test_a_card_whose_pr_was_closed_goes_back_in_the_queue(board, monkeypatch):
    server, store = board
    store.save([_pr_card()])
    monkeypatch.setattr(server, "_repo_manager", lambda: FakeRM(state="CLOSED"))
    res = await server.requeue_proposal("p1", "a")
    assert res["ok"] is True
    back = store.load()[0]
    assert back.status == "proposed"
    assert not back.source.get("pr_url"), "a dead PR link must not ride along to the next attempt"


async def test_a_card_whose_pr_is_still_open_is_refused_with_the_number(board, monkeypatch):
    server, store = board
    store.save([_pr_card()])
    monkeypatch.setattr(server, "_repo_manager", lambda: FakeRM(state="OPEN"))
    res = await server.requeue_proposal("p1", "a")
    assert res["ok"] is False and "61" in res["error"]
    assert store.load()[0].status == "pr_open"


async def test_a_merged_pr_is_not_redone(board, monkeypatch):
    server, store = board
    store.save([_pr_card()])
    monkeypatch.setattr(server, "_repo_manager", lambda: FakeRM(state="MERGED", merged=True))
    res = await server.requeue_proposal("p1", "a")
    assert res["ok"] is False and "merged" in res["error"].lower()
    assert store.load()[0].status == "pr_open"


async def test_a_pr_state_that_cannot_be_read_is_not_guessed_at(board, monkeypatch):
    """Absence is not proof, here as everywhere else in the loop: requeueing a card whose PR might
    still be open would leave a live PR nobody points at."""
    server, store = board
    store.save([_pr_card()])
    monkeypatch.setattr(server, "_repo_manager", lambda: FakeRM(fail=True))
    res = await server.requeue_proposal("p1", "a")
    assert res["ok"] is False and "gh is not available" in res["error"]


# `delivered` means the fix passed the gate and sits on its own branch — nothing is published yet.
# Refusing it was over-broad in the same way `pr_open` was: it protected an artifact rather than
# asking whether one exists. A sibling dependency fix cut from the same base as one that has already
# landed on the line will conflict too, and "throw it away and redo it from the current line" is the
# ordinary remedy — dispatch resets the fix branch by itself once the card is no longer delivered.

async def test_a_delivered_fix_nobody_has_published_can_be_redone(board):
    server, store = board
    store.save([_prop("a", "delivered", fix_branch="improve/fix-a")])
    res = await server.requeue_proposal("p1", "a")
    assert res["ok"] is True
    assert store.load()[0].status == "proposed"


async def test_a_delivered_fix_that_already_has_a_pr_goes_through_the_pr_check(board, monkeypatch):
    """The artifact decides, not the status: a card carrying a PR is asked about its PR whatever
    its status says."""
    server, store = board
    store.save([_prop("a", "delivered", pr_url="https://github.com/o/r/pull/61")])
    monkeypatch.setattr(server, "_repo_manager", lambda: FakeRM(state="OPEN"))
    res = await server.requeue_proposal("p1", "a")
    assert res["ok"] is False and "61" in res["error"]
