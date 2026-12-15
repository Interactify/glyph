"""Regression tests for the C2 final review (writing sub-agents on their own branches).

Each test names the finding it pins. The worktree-level ones (C1's commit, the symlink and
untracked refusals, I1's prepare, I2's sweep, I4's kinds, I6's multi-commit conflict, M3) are in
test_worktrees.py; the card actions (I5) in test_branch_conflict.py. These drive the whole engine:
real git under tmp_path, the sub-agents scripted (test_parallel_writing's harness). Every delegate
starts its sub-agent in the background, so what one did is read from its report (`_said`) or, when
a Stop ended the run before the model heard it, from its own end and its row (`_completed`).
"""
import asyncio
import os
import threading
from pathlib import Path

import pytest

from glyph import config
from glyph.agent import worktrees as W
from glyph.agent.approval import ApprovalManager
from glyph.agent.llm import AssistantTurn
from glyph.agent.loop import run_agent
from glyph.agent.worktrees import take_landing_slot
from tests.backend.test_parallel_writing import (
    _SeqLLM,
    _branches,
    _completed,
    _delegate,
    _engine_run,
    _git,
    _registry,
    _reports,
    _repo,
    _said,
    _worktree_dirs,
    _Writers,
)


# ── C1: an ignored directory survives, and nothing links it in ───────────────────────────────


async def test_c1_an_ignored_data_directory_survives_a_concurrent_turn(tmp_path):
    """C1 (probe test_zz_probe_e2e_symlink): `data/` ignored with a trailing slash; after the turn
    `data` was a tracked symlink on master and the person's database was gone."""
    repo = _repo(tmp_path / "repo")
    (repo / ".gitignore").write_text(".glyph/\ndata/\n")
    _git("add", "-A", cwd=repo)
    _git("commit", "-qm", "ignore data", cwd=repo)
    (repo / "data").mkdir()
    (repo / "data" / "app.sqlite").write_text("the person's local database")
    calls = [_delegate("c1", "write a.txt=A\n"), _delegate("c2", "write b.txt=B\n")]
    llm = _Writers(calls, parallel=3, barrier=2)
    await _engine_run(llm, repo)
    said = _said(llm)
    assert "Landed on master" in said["write a.txt=A"]["text"]
    assert "Landed on master" in said["write b.txt=B"]["text"]
    data = repo / "data"
    assert data.is_dir() and not data.is_symlink()
    assert (data / "app.sqlite").read_text() == "the person's local database"
    assert not any(p == "data" or p.startswith("data/")
                   for p in _git("ls-files", cwd=repo).split())


class _Recording(_Writers):
    """Also keeps each sub-agent's system prompt, by its task."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.systems: dict[str, str] = {}

    async def complete(self, messages, tools, **kw):
        first = next((m["content"] for m in messages if m.get("role") == "user"), "")
        system = next((m["content"] for m in messages if m.get("role") == "system"), "")
        if isinstance(first, str) and first.startswith("write "):
            self.systems.setdefault(first, system)
        return await super().complete(messages, tools, **kw)


async def test_c1_a_branch_sub_agent_is_told_it_must_install_what_it_needs(tmp_path):
    repo = _repo(tmp_path / "repo")
    calls = [_delegate("c1", "write a.txt=A\n"), _delegate("c2", "write b.txt=B\n")]
    llm = _Recording(calls, parallel=2, barrier=2)
    await _engine_run(llm, repo)
    for system in llm.systems.values():
        assert "fresh git worktree" in system
        assert "does NOT have the checkout's ignored directories" in system
        assert "install them HERE" in system
        assert f"Working directory for this session: {repo}" not in system   # its worktree is


# ── I1: a Stop while the worktree is being set up ────────────────────────────────────────────


async def test_i1_a_stop_during_prepare_leaves_no_worktree_and_no_branch(tmp_path, monkeypatch):
    """I1 (probe test_zz_probe_prepare_cancel): two worktrees and two branches were left in the
    person's repository, and the rows named neither."""
    repo = _repo(tmp_path / "repo")
    box = {}
    real = W._copy_ignored_files

    async def slow(repo_, wt_path):
        box["e"]._stop_sessions.add("s1")          # Stop pressed while the worktree is set up
        await asyncio.sleep(1.0)
        await real(repo_, wt_path)
    monkeypatch.setattr(W, "_copy_ignored_files", slow)
    calls = [_delegate("c1", "write a.txt=A\n"), _delegate("c2", "write b.txt=B\n")]
    d, _, _ = await _engine_run(_Writers(calls, parallel=2), repo, box=box)
    assert _worktree_dirs() == [] and _branches(repo) == []
    assert _git("worktree", "list", "--porcelain", cwd=repo).count("worktree ") == 1
    assert all(r["status"] == "stopped" for r in await d.list_delegations("s1"))


# ── I2: what a crash left behind is named on the row at boot ─────────────────────────────────


async def test_i2_a_restart_names_a_kept_branch_on_its_row(tmp_path):
    repo = _repo(tmp_path / "repo")
    box = {}
    calls = [_delegate("c1", "write a.txt=A\n"), _delegate("c2", "noop")]
    await _engine_run(_Writers(calls, parallel=2), repo, box=box)
    eng, d = box["e"], box["e"].db
    # a crash in the middle of a turn: a sub-agent's worktree, with committed work, never discarded
    await d.add_delegation("deadbeef", "s1", None, "write x")
    await d.set_delegation_result("deadbeef", "stopped", "Stopped before the sub-task finished.")
    wt = await W.prepare(str(repo), "deadbeef", Path(config.GLYPH_HOME))
    (Path(wt.path) / "x.txt").write_text("x\n")
    await W.collect(wt, "write x", "Glyph-Subagent: deadbeef")
    W._drop_liveness()                     # the crash: no process holds the worktree any more
    kept = await eng.recover_branches()
    assert [k.branch for k in kept] == ["glyph/sub/deadbeef"]
    row = await d.get_delegation("deadbeef")
    assert row["status"] == "stopped" and row["branch"] == "glyph/sub/deadbeef"
    assert row["result"].endswith("The work is on branch glyph/sub/deadbeef.")
    assert _worktree_dirs() == []
    assert _git("worktree", "list", "--porcelain", cwd=repo).count("worktree ") == 1


def test_i2_the_server_sweeps_before_the_worker_starts():
    import inspect

    from glyph import server
    src = inspect.getsource(server.lifespan)
    assert src.index("await engine.recover_branches()") < src.index("engine.start()")


# ── I3: a stopped result says what became of the work ───────────────────────────────────────


async def test_i3_stop_results_name_the_kept_branch(tmp_path):
    """I3 (probe test_stop_results_name_the_kept_branch): both results were the bare
    "Stopped before this sub-task finished." while both branches held work."""
    repo = _repo(tmp_path / "repo")
    box = {}
    calls = [_delegate("c1", "write a.txt=A\n"), _delegate("c2", "write b.txt=B\n")]
    llm = _Writers(calls, parallel=3, barrier=2, hang=True,
                   on_all_in=lambda: box["e"]._stop_sessions.add("s1"))
    d, events, _ = await _engine_run(llm, repo, box=box)
    ended = _completed(events)
    kept = _branches(repo)
    assert len(kept) == 2
    rows = {r["task"]: r for r in await d.list_delegations("s1")}
    for task in ("write a.txt=A\n", "write b.txt=B\n"):
        row = rows[task]
        text = ended[row["id"]]["result"]
        branch = f"glyph/sub/{row['id']}"
        assert ended[row["id"]]["status"] == "stopped" and row["status"] == "stopped"
        assert branch in kept and branch in text, text
        assert row["branch"] == branch
        assert text == row["result"]                           # the same words as its row


async def test_N9_a_concurrent_worktree_removal_never_turns_a_stop_result_into_tool_failed(
        tmp_path, monkeypatch):
    """N9, deterministic: the flake's cause. Whichever sub-agent's cleanup reads `.git/worktrees`
    first, the other's `git worktree remove` (its own process) empties it at that very moment —
    git deletes the folder with its last entry. The result said `tool failed: FileNotFoundError`
    and the kept branch went unnamed."""
    import pathlib
    import subprocess
    repo = _repo(tmp_path / "repo")
    real = pathlib.Path.iterdir
    fired = []

    def iterdir(self):
        if self.name == "worktrees" and self.parent.name == ".git" and not fired:
            fired.append(True)
            for entry in real(self):             # every other registered worktree still there
                other = Path((entry / "gitdir").read_text().strip()).parent
                if other.exists():
                    subprocess.run(["git", "worktree", "remove", "--force", "--force", str(other)],
                                   cwd=repo, check=True, capture_output=True)
        return real(self)
    monkeypatch.setattr(pathlib.Path, "iterdir", iterdir)
    box = {}
    calls = [_delegate("c1", "write a.txt=A\n"), _delegate("c2", "write b.txt=B\n")]
    llm = _Writers(calls, parallel=2, barrier=2, hang=True,
                   on_all_in=lambda: box["e"]._stop_sessions.add("s1"))
    d, events, _ = await _engine_run(llm, repo, box=box)
    assert fired and not (repo / ".git" / "worktrees").exists()
    ended = _completed(events)
    rows = {r["task"]: r for r in await d.list_delegations("s1")}
    for task in ("write a.txt=A\n", "write b.txt=B\n"):
        branch = f"glyph/sub/{rows[task]['id']}"
        for text in (ended[rows[task]["id"]]["result"], rows[task]["result"]):
            assert "tool failed" not in text and "FileNotFoundError" not in text, text
            assert branch in text, text
        assert branch in _branches(repo)


async def test_i3_a_stop_while_waiting_its_turn_says_it_had_finished(tmp_path, monkeypatch):
    """I3 (probe test_stop_while_waiting_its_turn): b had finished and waited to land; its row and
    its result both began "Stopped before the sub-task finished". The Stop is pressed from inside
    b's wait, so b is certainly waiting when it comes (a is still working for seconds)."""
    repo = _repo(tmp_path / "repo")
    box = {}
    real = W.LandingSlot.my_turn

    async def stop_while_b_waits(self):
        if self.index == 1:
            box["e"]._stop_sessions.add("s1")
        await real(self)
    monkeypatch.setattr(W.LandingSlot, "my_turn", stop_while_b_waits)
    calls = [_delegate("c1", "write a.txt=A\n"), _delegate("c2", "write b.txt=B\n")]
    llm = _Writers(calls, parallel=3, barrier=2, delays={"a.txt": 3.0})
    d, events, _ = await _engine_run(llm, repo, box=box)
    row = next(r for r in await d.list_delegations("s1") if r["task"] == "write b.txt=B\n")
    text = _completed(events)[row["id"]]["result"]
    for said in (row["result"], text):
        assert said.startswith("Stopped after the sub-task finished, before its work landed."), said
        assert "before the sub-task finished" not in said
        assert f"glyph/sub/{row['id']}" in said
    assert row["status"] == "stopped"


# ── I4: an identical change from two writers is landed, not a conflict ───────────────────────


async def test_i4_two_writers_making_the_same_change_both_count_as_landed(tmp_path):
    repo = _repo(tmp_path / "repo")
    calls = [_delegate("c1", "write a.txt=same\n"), _delegate("c2", "write ./a.txt=same\n")]
    # (two spellings of one path, so the calls are not repeats; the file and its content are the same)
    llm = _Writers(calls, parallel=3, barrier=2)
    d, events, _ = await _engine_run(llm, repo)
    said = _said(llm)
    assert "Landed on master" in said["write a.txt=same"]["text"]
    assert "Already on master" in said["write ./a.txt=same"]["text"], said
    assert not [e for e in events if e.get("type") == "branch_conflict"]
    assert _branches(repo) == []


# ── M4: a checkout dirtied mid-run raises a card, and every card is in the inbox ─────────────


async def test_m4_a_dirty_checkout_at_landing_raises_a_card_and_a_notification(tmp_path):
    repo = _repo(tmp_path / "repo")
    calls = [_delegate("c1", "write a.txt=A\n"), _delegate("c2", "write b.txt=B\n")]
    llm = _Writers(calls, parallel=3, barrier=2,
                   on_all_in=lambda: (repo / "README").write_text("typed while it ran\n"))
    d, events, _ = await _engine_run(llm, repo, approvals=ApprovalManager())
    cards = [e for e in events if e.get("type") == "branch_conflict"]
    assert len(cards) == 2 and {c["kind"] for c in cards} == {"dirty"}
    assert all(c["files"] == ["README"] and "uncommitted changes in README" in c["reason"]
               for c in cards)
    assert (repo / "README").read_text() == "typed while it ran\n"
    notes = [e for e in events if e.get("type") == "notification"]
    assert len(notes) == 2 and all(n["title"].startswith("Did not land:") for n in notes)


# ── M7: landed work is shown as the turn's changes, with Undo ────────────────────────────────


async def test_m7_a_turn_whose_writers_landed_still_shows_what_changed(tmp_path):
    repo = _repo(tmp_path / "repo")
    calls = [_delegate("c1", "write a.txt=A\n"), _delegate("c2", "write b.txt=B\n")]
    _, events, _ = await _engine_run(_Writers(calls, parallel=3, barrier=2), repo)
    summary = [e for e in events if e.get("type") == "change_summary"]
    assert len(summary) == 1, [e.get("type") for e in events][-10:]
    assert {f["path"] for f in summary[0]["files"]} == {"a.txt", "b.txt"}
    assert summary[0]["can_undo"] is True and "+A" in summary[0]["diff"]


async def test_m6_undo_says_busy_instead_of_racing_a_landing(tmp_path):
    repo = _repo(tmp_path / "repo")
    box = {}
    calls = [_delegate("c1", "write a.txt=A\n"), _delegate("c2", "write b.txt=B\n")]
    await _engine_run(_Writers(calls, parallel=2, barrier=2), repo, box=box)
    eng = box["e"]
    head = _git("rev-parse", "HEAD", cwd=repo)
    held, release = asyncio.Event(), asyncio.Event()

    async def run_holding():
        async with eng.repo_locks.for_root(str(repo)):
            held.set()
            await release.wait()
    t = asyncio.create_task(run_holding())
    await held.wait()
    out = await asyncio.wait_for(eng.undo_changes("s1"), 1)
    release.set()
    await t
    assert out["ok"] is False and out.get("busy")
    assert _git("rev-parse", "HEAD", cwd=repo) == head
    # free: it undoes the landed turn — its commits are the ones this session's landings made
    assert (await eng.undo_changes("s1"))["ok"]
    assert not (repo / "a.txt").exists()


# ── M8, M11: the row carries its branch, and work that did not land is not `done` ────────────


async def test_m8_m11_rows_carry_their_branch_and_a_conflict_is_not_done(tmp_path):
    repo = _repo(tmp_path / "repo")
    calls = [_delegate("c1", "write a.txt=first\n"), _delegate("c2", "write a.txt=second\n")]
    d, events, _ = await _engine_run(_Writers(calls, parallel=3, barrier=2), repo)
    rows = {r["task"]: r for r in await d.list_delegations("s1")}
    first, second = rows["write a.txt=first\n"], rows["write a.txt=second\n"]
    assert first["branch"] == f"glyph/sub/{first['id']}" and first["status"] == "done"
    assert second["branch"] == f"glyph/sub/{second['id']}" and second["status"] == "error"
    done = {e["id"]: e for e in events if e.get("type") == "delegation_complete"}
    assert done[second["id"]]["ok"] is False


# ── M9: a failed commit keeps (and names) a branch only when it holds work ───────────────────


async def test_m9_a_failed_commit_with_nothing_committed_names_no_branch(tmp_path, monkeypatch):
    repo = _repo(tmp_path / "repo")

    async def boom(*a, **k):
        raise RuntimeError("boom")
    monkeypatch.setattr(W, "collect", boom)
    calls = [_delegate("c1", "write a.txt=A\n"), _delegate("c2", "write b.txt=B\n")]
    llm = _Writers(calls, parallel=2, barrier=2)
    await _engine_run(llm, repo)
    said = _said(llm)
    for task in ("write a.txt=A", "write b.txt=B"):
        text = said[task]["text"]
        assert "its work could not be committed (boom)" in text
        assert "branch glyph/sub/" not in text.split("could not be committed")[1]
    assert _branches(repo) == [] and _worktree_dirs() == []


# ── M10: a Stop that came while it waited lands nothing ──────────────────────────────────────


async def test_m10_a_stop_that_arrives_as_the_wait_ends_lands_nothing(tmp_path, monkeypatch):
    repo = _repo(tmp_path / "repo")
    base = _git("rev-parse", "HEAD", cwd=repo)
    box = {}
    real = W.LandingSlot.my_turn

    async def turn_then_stop(self):
        await real(self)
        box["e"]._stop_sessions.add("s1")       # after the wait, before the landing step
    monkeypatch.setattr(W.LandingSlot, "my_turn", turn_then_stop)
    calls = [_delegate("c1", "write a.txt=A\n"), _delegate("c2", "write b.txt=B\n")]
    d, events, _ = await _engine_run(_Writers(calls, parallel=2, barrier=2), repo, box=box)
    assert _git("rev-parse", "HEAD", cwd=repo) == base
    # Either the landing step saw the Stop ("Did not land — stopped"), or the run's cancel reached
    # the branch first; what it says either way is that it did not land, and where the work is.
    row = next(r for r in await d.list_delegations("s1") if r["task"] == "write a.txt=A\n")
    for text in (_completed(events)[row["id"]]["result"], row["result"]):
        assert "Did not land" in text and "Landed" not in text, text
        assert f"glyph/sub/{row['id']}" in text, text


# ── M1, M2: the loop ─────────────────────────────────────────────────────────────────────────


async def test_m1_branching_is_asked_once_per_turn_and_off_the_event_loop():
    asked = []

    def branching():
        asked.append(threading.current_thread() is threading.main_thread())
        return True

    async def runner(task, playbook=None):
        slot = take_landing_slot()
        if slot is not None:
            slot.done()
        return task

    reg = _registry(runner)
    reg.get("delegate").branching = branching
    llm = _SeqLLM([AssistantTurn(content="", tool_calls=[
        _delegate("c1", "a"), _delegate("c2", "b"), _delegate("c3", "c")])], parallel=3)
    await run_agent("go", llm, reg, lambda e: None, verify_before_done=False)
    assert asked == [False]


async def test_m2_a_finished_branch_waiting_to_land_frees_its_place_for_the_next(tmp_path):
    """Width 2, three writers: a is slow; b finishes at once and waits for a's landing. Held, b's
    place kept c from starting until a was done — and a here waits for c to have started."""
    c_started = asyncio.Event()
    started = []

    async def runner(task, playbook=None):
        slot = take_landing_slot()
        started.append(task)
        if task == "a":
            await asyncio.wait_for(c_started.wait(), 2)
        if task == "c":
            c_started.set()
        await slot.my_turn()
        slot.done()
        return task

    llm = _SeqLLM([AssistantTurn(content="", tool_calls=[
        _delegate("c1", "a"), _delegate("c2", "b"), _delegate("c3", "c")])], parallel=3)
    messages = await asyncio.wait_for(run_agent("go", llm, _registry(runner), lambda e: None,
                                                verify_before_done=False), 10)
    said = _reports(messages)
    # a reached its end: c started while a still worked (a gives up after 2 s and reports failed)
    assert said["a"] == {"status": "finished", "text": "a"}, said["a"]
    assert c_started.is_set() and sorted(said) == ["a", "b", "c"]
