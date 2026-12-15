"""C2 final fix, rounds 2 and 3 — the engine's half: the session undo refuses what Glyph did not do
(N3), the busy wording, the card names the branch it lands on (m7), and a landed branch's row and
event are written whatever cancels (m3).

The worktree half (the integration worktree, the fast-forward, the sweep) is in
test_landing_integration.py. Real git under tmp_path; the engine built as in test_parallel_writing.
"""
import asyncio
import subprocess
from pathlib import Path

from glyph.agent import engine as engine_mod
from glyph.agent.approval import ApprovalManager
from glyph.agent.engine import Engine
from glyph.agent.locks import RepoLocks
from tests.backend.test_parallel_writing import (
    _branches,
    _delegate,
    _engine_run,
    _git,
    _repo,
    _results,
    _Writers,
)


def _sh(*a, cwd):
    return subprocess.run(["git", *a], cwd=str(cwd), check=True, capture_output=True,
                          text=True).stdout.strip()


def _bare_engine():
    e = Engine.__new__(Engine)
    e._checkpoints = {}
    e.repo_locks = RepoLocks()
    return e


# ── N3: the session undo refuses what Glyph did not do ───────────────────────────────────────
#
# The session undo (master) is `reset --hard <checkpoint head>` + `clean -fd`. The previous fix round
# offered it whenever HEAD had moved, so it rewound commits the person made and moved branches the
# person switched to. It now refuses, changing nothing, unless the checkout is on the branch the task
# ran on and every commit since the checkpoint is one a landing of this session fast-forwarded in.

def _snap(repo: Path) -> dict:
    return {"status": _sh("status", "--porcelain=v2", "--branch", "--untracked-files=all",
                          "--ignored=matching", cwd=repo),
            "refs": _sh("for-each-ref", "--format=%(refname) %(objectname)", cwd=repo),
            "head": _sh("rev-parse", "HEAD", cwd=repo),
            "sym": _sh("symbolic-ref", "-q", "HEAD", cwd=repo),
            "index": (repo / ".git" / "index").read_bytes(),
            "files": {str(f.relative_to(repo)): f.read_bytes() for f in sorted(repo.rglob("*"))
                      if f.is_file() and ".git" not in f.relative_to(repo).parts}}


async def test_n3_undo_refuses_over_a_commit_the_person_made_during_the_run(tmp_path):
    """Probe U1: Undo reset the person's own commit off their branch."""
    repo = _repo(tmp_path / "r")
    e = _bare_engine()
    await e._capture_checkpoint("s", str(repo))
    (repo / "task.txt").write_text("the task's uncommitted change\n")
    (repo / "mine.txt").write_text("person's work\n")
    _sh("add", "mine.txt", cwd=repo)
    _sh("commit", "-qm", "person's own commit", cwd=repo)
    got = []
    await e._emit_change_summary("s", str(repo), got.append)
    assert got and got[0].can_undo is False            # not offered …
    before = _snap(repo)
    out = await e.undo_changes("s")                    # … and refused if asked anyway
    assert out == {"ok": False,
                   "error": "Undo would remove commits made after this task started that Glyph "
                            "did not land — nothing was changed."}
    assert _snap(repo) == before


async def test_n3_undo_refuses_on_another_branch(tmp_path):
    """Probe U2: Undo moved the branch the person had switched to."""
    repo = _repo(tmp_path / "r")
    _sh("checkout", "-q", "-b", "feature", cwd=repo)
    (repo / "f.txt").write_text("f\n")
    _sh("add", "-A", cwd=repo)
    _sh("commit", "-qm", "F", cwd=repo)
    _sh("checkout", "-q", "master", cwd=repo)
    e = _bare_engine()
    await e._capture_checkpoint("s", str(repo))
    _sh("checkout", "-q", "feature", cwd=repo)
    got = []
    await e._emit_change_summary("s", str(repo), got.append)
    assert got == []                                   # feature's commit is not the task's change
    before = _snap(repo)
    out = await e.undo_changes("s")
    assert out["ok"] is False and "feature" in out["error"] and "master" in out["error"]
    assert "nothing was changed" in out["error"]
    assert _snap(repo) == before


async def test_n3_undo_refuses_after_the_person_reset_the_branch(tmp_path):
    repo = _repo(tmp_path / "r")
    (repo / "b.txt").write_text("b\n")
    _sh("add", "-A", cwd=repo)
    _sh("commit", "-qm", "second", cwd=repo)
    e = _bare_engine()
    await e._capture_checkpoint("s", str(repo))
    _sh("reset", "-q", "--hard", "HEAD~1", cwd=repo)          # the person rewinds it themselves
    before = _snap(repo)
    out = await e.undo_changes("s")
    assert out["ok"] is False and _snap(repo) == before


async def test_n3_undo_takes_off_only_what_this_sessions_landings_made(tmp_path):
    """Glyph's landed commits plus uncommitted changes: undo works as on master."""
    repo = _repo(tmp_path / "repo")
    box = {}
    calls = [_delegate("c1", "write a.txt=A\n"), _delegate("c2", "write b.txt=B\n")]
    _, events, _ = await _engine_run(_Writers(calls, parallel=3, barrier=2), repo, box=box)
    eng = box["e"]
    start = eng._checkpoints["s1"]["head"]
    assert len(_sh("rev-list", f"{start}..HEAD", cwd=repo).split()) == 2
    summary = [e for e in events if e.get("type") == "change_summary"]
    assert summary and summary[0]["can_undo"] is True
    (repo / "README").write_text("an uncommitted edit on top\n")
    (repo / "new.txt").write_text("untracked\n")
    assert await eng.undo_changes("s1") == {"ok": True}
    assert _sh("rev-parse", "HEAD", cwd=repo) == start
    assert _sh("status", "--porcelain", cwd=repo) == ""
    assert not (repo / "a.txt").exists() and not (repo / "new.txt").exists()


async def test_n3_a_landed_turn_plus_a_person_commit_is_refused(tmp_path):
    repo = _repo(tmp_path / "repo")
    box = {}
    calls = [_delegate("c1", "write a.txt=A\n"), _delegate("c2", "write b.txt=B\n")]
    await _engine_run(_Writers(calls, parallel=2, barrier=2), repo, box=box)
    (repo / "mine.txt").write_text("mine\n")
    _sh("add", "-A", cwd=repo)
    _sh("commit", "-qm", "person on top", cwd=repo)
    before = _snap(repo)
    out = await box["e"].undo_changes("s1")
    assert out["ok"] is False and "Glyph did not land" in out["error"]
    assert _snap(repo) == before


async def test_n3_landings_of_another_session_do_not_count(tmp_path):
    repo = _repo(tmp_path / "r")
    e = _bare_engine()
    await e._capture_checkpoint("s", str(repo))
    (repo / "x.txt").write_text("x\n")
    _sh("add", "-A", cwd=repo)
    _sh("commit", "-qm", "landed by another session", cwd=repo)
    e._landed_commits = {"other": {_sh("rev-parse", "HEAD", cwd=repo)}}
    assert (await e.undo_changes("s"))["ok"] is False


async def test_a_turn_whose_writers_landed_still_shows_what_changed(tmp_path):
    """M7 stays fixed."""
    repo = _repo(tmp_path / "repo")
    calls = [_delegate("c1", "write a.txt=A\n"), _delegate("c2", "write b.txt=B\n")]
    _, events, _ = await _engine_run(_Writers(calls, parallel=3, barrier=2), repo)
    summary = [e for e in events if e.get("type") == "change_summary"]
    assert len(summary) == 1
    assert {f["path"] for f in summary[0]["files"]} == {"a.txt", "b.txt"}
    assert "+A" in summary[0]["diff"]


# ── the busy wording ──────────────────────────────────────────────────────────────────────────

def test_the_busy_wording_says_this_repository_now_that_the_lock_is_per_repository():
    """It used to name no repository because the lock was engine-wide: a run in ANY project made it
    busy. The lock is per repository now (C4), so "busy" means something works in this one."""
    assert engine_mod.GIT_BUSY == ("Git is busy with another run in this repository — try again "
                                   "when it finishes.")


# ── m7: the card names the branch it lands on; Keep on a branch that is gone says so ──────────

async def _conflicted(tmp_path, approvals=None):
    repo = _repo(tmp_path / "repo")
    box = {}
    calls = [_delegate("c1", "write a.txt=first\n"), _delegate("c2", "write a.txt=second\n")]
    d, events, _ = await _engine_run(_Writers(calls, parallel=3, barrier=2), repo, box=box,
                                     approvals=approvals)
    cards = [e for e in events if e.get("type") == "branch_conflict"]
    return repo, box["e"], events, cards


async def test_m7_the_card_names_the_branch_it_would_land_on(tmp_path):
    repo, eng, events, cards = await _conflicted(tmp_path)
    assert cards[0]["onto"] == "master"


async def test_m7_retry_on_another_branch_is_refused_and_the_card_stays(tmp_path):
    approvals = ApprovalManager()
    repo, eng, events, cards = await _conflicted(tmp_path, approvals)
    _git("revert", "--no-edit", "HEAD", cwd=repo)
    _git("switch", "-q", "-c", "release", cwd=repo)
    head = _git("rev-parse", "HEAD", cwd=repo)
    out = await eng.resolve_branch_conflict(cards[0]["id"], "retry")
    assert out["ok"] and out["resolved"] is False and out["kind"] == "switched"
    assert "master" in out["reason"] and "release" in out["reason"]
    assert _git("rev-parse", "HEAD", cwd=repo) == head
    assert [p["id"] for p in approvals.pending("s1")] == [cards[0]["id"]]
    _git("switch", "-q", "master", cwd=repo)
    assert (await eng.resolve_branch_conflict(cards[0]["id"], "retry"))["resolved"] is True


async def test_m7_keep_on_a_branch_that_is_gone_says_it_is_gone(tmp_path):
    repo, eng, events, cards = await _conflicted(tmp_path)
    _git("branch", "-D", cards[0]["branch"], cwd=repo)
    out = await eng.resolve_branch_conflict(cards[0]["id"], "keep")
    assert out["resolved"] and "no longer exists" in out["note"]
    assert "Kept on branch" not in out["note"]


# ── m3: a landed branch's row and event are written whatever cancels ──────────────────────────

async def test_m3_a_stop_during_the_rows_write_still_writes_it_and_says_so(tmp_path, monkeypatch):
    """m3: the row and the event of a landed branch were written unshielded; a Stop that came
    during the write lost both, and the live line said `running` until a reload."""
    from glyph.persistence.db import Database
    repo = _repo(tmp_path / "repo")
    box = {}
    stopped = asyncio.Event()
    real = Database.set_delegation_result

    async def slow_write(self, did, status, text):
        if status == "done" and "Landed on" in (text or "") and not stopped.is_set():
            stopped.set()
            box["e"]._stop_sessions.add("s1")
            await asyncio.sleep(0.8)              # the loop's Stop reaches the branch here
        return await real(self, did, status, text)
    monkeypatch.setattr(Database, "set_delegation_result", slow_write)

    calls = [_delegate("c1", "write a.txt=A\n"), _delegate("c2", "write b.txt=B\n")]
    d, events, _ = await _engine_run(_Writers(calls, parallel=2, barrier=2), repo, box=box)
    assert stopped.is_set()
    landed = [e for e in events if e.get("type") == "delegation_complete"
              and "Landed on" in (e.get("result") or "")]
    assert len(landed) == 1, [e for e in events if e.get("type") == "delegation_complete"]
    row = await d.get_delegation(landed[0]["id"])
    assert row["status"] != "running" and "Landed on" in row["result"]


async def test_m_e_undo_after_the_person_reset_the_branch_says_so(tmp_path):
    """m-e: "commits you made yourself" was also said when the checkpoint was simply gone from
    the branch (a reset). Each refusal says what it is."""
    repo = _repo(tmp_path / "r")
    (repo / "b.txt").write_text("b\n")
    _sh("add", "-A", cwd=repo)
    _sh("commit", "-qm", "second", cwd=repo)
    e = _bare_engine()
    await e._capture_checkpoint("s", str(repo))
    _sh("reset", "-q", "--hard", "HEAD~1", cwd=repo)
    out = await e.undo_changes("s")
    assert out == {"ok": False, "error": Engine.UNDO_REWRITTEN}
    assert "reset or rewritten" in out["error"] and "yourself" not in out["error"]
    assert "yourself" not in Engine.UNDO_FOREIGN_COMMITS


# ── Undo after a card's Retry landed (the round-3 test gap) ───────────────────────────────────

def _second_ff(monkeypatch, then):
    """The turn's SECOND fast-forward does `then(repo, sha, real)` instead."""
    from glyph.agent import worktrees as W
    real = W._fast_forward
    calls = []

    async def ff(repo, sha):
        calls.append(sha)
        if len(calls) == 2:
            return await then(repo, sha, real)
        return await real(repo, sha)
    monkeypatch.setattr(W, "_fast_forward", ff)
    return real


async def test_undo_after_a_retry_landing_takes_the_retried_commit_off_too(tmp_path, monkeypatch):
    """The card's Retry records what it landed as this session's: Undo then takes the turn off,
    Retry's commit included. Without that record Undo refused a turn Glyph made entirely."""
    from glyph.agent import worktrees as W

    async def busy(repo, sha, real):            # git refuses before writing anything
        return 128, "fatal: Unable to create '.git/index.lock': File exists."
    real = _second_ff(monkeypatch, busy)
    approvals = ApprovalManager()
    repo = _repo(tmp_path / "repo")
    box = {}
    calls = [_delegate("c1", "write a.txt=A\n"), _delegate("c2", "write b.txt=B\n")]
    _, events, _ = await _engine_run(_Writers(calls, parallel=3, barrier=2), repo, box=box,
                                     approvals=approvals)
    monkeypatch.setattr(W, "_fast_forward", real)
    eng = box["e"]
    cards = [e for e in events if e.get("type") == "branch_conflict"]
    assert len(cards) == 1 and cards[0]["kind"] == "busy"
    start = eng._checkpoints["s1"]["head"]
    out = await eng.resolve_branch_conflict(cards[0]["id"], "retry")
    assert out["resolved"] is True and "Landed on master" in out["note"]
    assert len(_sh("rev-list", f"{start}..HEAD", cwd=repo).split()) == 2
    assert await eng.undo_changes("s1") == {"ok": True}
    assert _sh("rev-parse", "HEAD", cwd=repo) == start
    assert not (repo / "a.txt").exists() and not (repo / "b.txt").exists()


# ── a landing cut short, through the engine: explained, never repaired, keyed by its landing ─

_THEN = "# Then, to land it after all:"


def _settle(commands, where: Path, whole: bool = True) -> None:
    """The person runs the card's commands — all of them, or only the part that puts the files
    back — pasted into one shell."""
    lines = list(commands) if whole else list(commands)[: list(commands).index(_THEN)]
    subprocess.run("set -e\n" + "\n".join(lines), shell=True, cwd=where, check=True,
                   capture_output=True)


async def test_an_interrupted_landing_in_a_run_is_explained_never_repaired_and_retry_lands_once_settled(
        tmp_path, monkeypatch):
    from glyph import config
    from glyph.agent import worktrees as W
    lock = tmp_path / "repo" / ".git" / "refs" / "heads" / "master.lock"

    async def held(repo, sha, real):            # another git takes the branch's lock meanwhile
        lock.write_text("")
        return await real(repo, sha)
    real = _second_ff(monkeypatch, held)
    approvals = ApprovalManager()
    repo = _repo(tmp_path / "repo")
    box = {}
    calls = [_delegate("c1", "write a.txt=A\n"), _delegate("c2", "write b.txt=B\n")]
    _, events, _ = await _engine_run(_Writers(calls, parallel=3, barrier=2), repo, box=box,
                                     approvals=approvals)
    monkeypatch.setattr(W, "_fast_forward", real)
    eng = box["e"]
    [card] = [e for e in events if e.get("type") == "branch_conflict"]
    [intent] = W._read_intents(Path(config.GLYPH_HOME))
    assert card["id"] == intent["id"]                          # the card is its landing's
    assert card["kind"] == "interrupted" and card["files"] == ["b.txt"]
    assert "Glyph will not repair" in card["reason"] and "commit or stash" not in card["reason"]
    assert card["commands"][-1] == f"git merge --ff-only {intent['new']}"
    assert [p["id"] for p in approvals.pending("s1")] == [card["id"]]
    row_results = [e.get("result", "") for e in events if e.get("type") == "delegation_complete"]
    assert any("interrupted part-way" in r for r in row_results)
    # No repair exists: Finish and Leave are gone, and a Retry changes nothing while unsettled.
    before = _snap(repo)
    for gone in ("finish", "leave"):
        out = await eng.resolve_branch_conflict(card["id"], gone)
        assert out["ok"] is False and "unknown action" in out["error"]
    lock.unlink()
    out = await eng.resolve_branch_conflict(card["id"], "retry")
    assert out["resolved"] is False and out["kind"] == "interrupted"
    assert out["commands"] == card["commands"]
    assert _snap(repo) == before
    # The person puts the files back by hand; then Retry lands it.
    _settle(card["commands"], tmp_path, whole=False)
    out = await eng.resolve_branch_conflict(card["id"], "retry")
    assert out["resolved"] is True and "Landed on master" in out["note"], out
    assert (repo / "b.txt").read_text() == "B\n" and _sh("status", "--porcelain", cwd=repo) == ""
    assert _branches(repo) == [] and approvals.pending("s1") == []
    assert W._read_intents(Path(config.GLYPH_HOME)) == []


def _boot_engine(approvals):
    e = _bare_engine()
    e.approvals = approvals
    e.sent = []
    e.broadcast = e.sent.append

    class _Db:
        async def note_kept_branch(self, *a):
            return None
    e.db = _Db()
    return e


async def _crashed_mid_ff(tmp_path):
    """A landing killed part-way through its fast-forward, under this test's GLYPH_HOME."""
    from glyph import config
    from tests.backend.test_landing_interrupted import _base, _edit, _kill_during_ff
    from tests.backend.test_landing_integration import _branch as _land_branch_of
    data = Path(config.GLYPH_HOME)
    repo = _base(tmp_path / "r")
    wt, _ = await _land_branch_of(repo, data, "k1", _edit)
    _kill_during_ff(wt, data, "midcheckout")
    return repo, data, wt


def _cards(e) -> list[dict]:
    return [p for p in e.sent if p.get("type") == "branch_conflict"]


async def test_a_restart_raises_the_card_under_its_landing_id_until_the_person_settles_it(
        tmp_path):
    from glyph.agent import worktrees as W
    repo, data, wt = await _crashed_mid_ff(tmp_path)
    approvals = ApprovalManager()
    e = _boot_engine(approvals)
    await e.recover_branches(str(data))
    [card] = _cards(e)
    [intent] = W._read_intents(data)
    assert card["id"] == intent["id"] and card["kind"] == "interrupted"
    assert card["session_id"] == "s1" and card["branch"] == wt.branch and card["commands"]
    assert [p["id"] for p in approvals.pending("s1")] == [card["id"]]
    before = _snap(repo)
    out = await e.resolve_branch_conflict(card["id"], "keep")        # closes it; changes nothing
    assert out["resolved"] is True and _snap(repo) == before
    again = _boot_engine(ApprovalManager())                 # still unsettled: raised again
    await again.recover_branches(str(data))
    assert [c["id"] for c in _cards(again)] == [card["id"]] and _snap(repo) == before
    _settle(card["commands"], tmp_path)                      # the person finishes it by hand
    assert (repo / "z.txt").read_text() == "z\n" and not (repo / "gone.txt").exists()
    assert (repo / "data" / "app.sqlite").read_text() == "the person's precious data\n"
    third = _boot_engine(ApprovalManager())
    await third.recover_branches(str(data))
    assert _cards(third) == [] and W._read_intents(data) == []
