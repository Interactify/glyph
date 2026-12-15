"""Dispatching an independent review of a delivered fix."""
import json
from pathlib import Path

import pytest

from glyph.improve.dispatch import dispatch_review_run


class FakeEngine:
    def __init__(self):
        self.enqueued = []

    async def enqueue(self, session_id, project_id, text, **kw):
        self.enqueued.append({"session_id": session_id, "project_id": project_id,
                              "text": text, "kw": kw})


def _write_proposal(tmp_path, monkeypatch, **overrides):
    """Put one delivered proposal on disk and point project_dir at it."""
    proposal = {"id": "prop-1", "category": "security", "area": "backend", "title": "Bump lodash",
                "rationale": "known advisory", "planned_change": "bump to 4.17.21",
                "tier": "verifiable", "est_risk": "low", "status": "delivered",
                "source": {"base_ref": "abc123", "fix_branch": "improve/fix-prop-1"}}
    proposal["source"].update(overrides.pop("source", {}))
    proposal.update(overrides)
    pdir = tmp_path / "pdata"
    (pdir / "improve").mkdir(parents=True)
    (pdir / "improve" / "proposals.json").write_text(json.dumps({"proposals": [proposal]}),
                                                      encoding="utf-8")
    import glyph.improve.dispatch as dispatch_mod
    monkeypatch.setattr(dispatch_mod, "project_dir", lambda pid: str(pdir))
    return pdir


async def test_review_dispatch_creates_a_review_session_and_enqueues_it(db, tmp_path, monkeypatch):
    _write_proposal(tmp_path, monkeypatch)
    await db.create_project("p1", "P", root_dir=str(tmp_path))

    async def run_command(args, cwd):
        if args[1:] == ["status", "--porcelain"]:
            return ""                                  # a clean tree
        return "diff --git a/package.json b/package.json\n-lodash 4.17.20\n+lodash 4.17.21"

    engine = FakeEngine()
    result = await dispatch_review_run(db, engine, "p1", "prop-1", run_command=run_command)

    assert result["ok"] is True
    session = await db.get_session(result["session_id"])
    assert session["kind"] == "review", "the read-only gate keys on kind='review'"
    assert await db.get_session_proposal(result["session_id"]) == "prop-1"
    assert len(engine.enqueued) == 1, "the review must go through the queue, never a bare llm.complete"


async def test_the_directive_carries_the_diff_and_the_proposal_intent(db, tmp_path, monkeypatch):
    """The reviewer cannot run git, so everything it judges must be in the directive."""
    _write_proposal(tmp_path, monkeypatch)
    await db.create_project("p1", "P", root_dir=str(tmp_path))

    async def run_command(args, cwd):
        if args[1:] == ["status", "--porcelain"]:
            return ""                                  # a clean tree
        return "diff --git a/package.json b/package.json"

    engine = FakeEngine()
    await dispatch_review_run(db, engine, "p1", "prop-1", run_command=run_command)

    text = engine.enqueued[0]["text"]
    assert "diff --git a/package.json" in text
    assert "Bump lodash" in text
    assert "bump to 4.17.21" in text, "the reviewer must know what was INTENDED, not just what changed"
    assert "FINDINGS" in text, "the output contract must be in the directive"


async def test_a_proposal_that_was_never_delivered_is_refused(db, tmp_path, monkeypatch):
    _write_proposal(tmp_path, monkeypatch, status="proposed")
    await db.create_project("p1", "P", root_dir=str(tmp_path))

    async def run_command(args, cwd):
        return ""

    engine = FakeEngine()
    result = await dispatch_review_run(db, engine, "p1", "prop-1", run_command=run_command)
    assert result["ok"] is False
    assert not engine.enqueued


async def test_the_branch_to_return_to_is_recorded_before_the_run(db, tmp_path, monkeypatch):
    """The engine checks out the fix branch for EVERY run with a proposal — a review included, because
    the reviewer must read the post-fix source. Nothing else records where the user was, and
    `finalize_fix`'s restore never runs for a review, so the way back has to be captured here. It gets
    its OWN key: `orig_branch` belongs to the fix flow, and overwriting it would corrupt that."""
    pdir = _write_proposal(tmp_path, monkeypatch, source={"orig_branch": "feature/theirs"})
    await db.create_project("p1", "P", root_dir=str(tmp_path))

    async def run_command(args, cwd):
        if args[1:] == ["status", "--porcelain"]:
            return ""
        if args[1:3] == ["rev-parse", "--abbrev-ref"]:
            return "my-work\n"
        return "diff --git a/x b/x"

    result = await dispatch_review_run(db, FakeEngine(), "p1", "prop-1", run_command=run_command)

    assert result["ok"] is True
    from glyph.knowledge.improve import ProposalStore
    src = next(p for p in ProposalStore(str(pdir)).load() if p.id == "prop-1").source
    assert src["review_orig_branch"] == "my-work"
    assert src["orig_branch"] == "feature/theirs", "the fix flow's own key must not be touched"


async def test_a_checkout_already_parked_on_the_fix_branch_prefers_the_previous_record(db, tmp_path,
                                                                                       monkeypatch):
    """A review that died mid-flight leaves the tree ON the fix branch (the accepted limit of D1's
    restore). Recording THAT as the branch to return to makes the restore a permanent no-op, and the
    next dispatch for another proposal inherits it as its way back. Same reasoning, and the same
    order of preference, as `dispatch_fix_run`'s guard: what a previous good record held, first."""
    pdir = _write_proposal(tmp_path, monkeypatch, source={"orig_branch": "my-work"})
    await db.create_project("p1", "P", root_dir=str(tmp_path))

    async def run_command(args, cwd):
        if args[1:] == ["status", "--porcelain"]:
            return ""
        if args[1:3] == ["rev-parse", "--abbrev-ref"]:
            return "improve/fix-prop-1\n"
        return "diff --git a/x b/x"

    result = await dispatch_review_run(db, FakeEngine(), "p1", "prop-1", run_command=run_command)

    assert result["ok"] is True
    from glyph.knowledge.improve import ProposalStore
    src = next(p for p in ProposalStore(str(pdir)).load() if p.id == "prop-1").source
    assert src["review_orig_branch"] == "my-work"


async def test_a_parked_checkout_falls_back_to_the_repo_default_branch(db, tmp_path, monkeypatch):
    _write_proposal(tmp_path, monkeypatch)                       # no orig_branch recorded
    await db.create_project("p1", "P", root_dir=str(tmp_path))

    async def run_command(args, cwd):
        if args[1:] == ["status", "--porcelain"]:
            return ""
        if args[1:3] == ["rev-parse", "--abbrev-ref"]:
            return "improve/fix-prop-1\n"
        if args[1:2] == ["symbolic-ref"]:
            return "origin/main\n"
        return "diff --git a/x b/x"

    await dispatch_review_run(db, FakeEngine(), "p1", "prop-1", run_command=run_command)

    from glyph.knowledge.improve import ProposalStore
    src = next(p for p in ProposalStore(str(tmp_path / "pdata")).load() if p.id == "prop-1").source
    assert src["review_orig_branch"] == "main"


async def test_a_parked_checkout_with_no_way_back_is_refused_rather_than_guessed(db, tmp_path,
                                                                                 monkeypatch):
    """Guessing wrong strands the checkout on a fix branch permanently — refuse and say so.

    "No way back" means genuinely none: no origin/HEAD AND no main/master. A repository that has
    one of those is not stranded, it is merely sitting somewhere odd — see the sibling test."""
    _write_proposal(tmp_path, monkeypatch)
    await db.create_project("p1", "P", root_dir=str(tmp_path))

    async def run_command(args, cwd):
        if args[1:] == ["status", "--porcelain"]:
            return ""
        if args[1:3] == ["rev-parse", "--abbrev-ref"]:
            return "improve/fix-prop-1\n"
        if args[1:2] == ["symbolic-ref"]:
            return ""                                            # no origin/HEAD to fall back on
        if args[1:3] == ["rev-parse", "--verify"]:
            return ""                                            # …and no main/master either
        return "diff --git a/x b/x"

    engine = FakeEngine()
    result = await dispatch_review_run(db, engine, "p1", "prop-1", run_command=run_command)

    assert result["ok"] is False
    assert "improve/fix-prop-1" in (result["error"] or "")
    assert not engine.enqueued


async def test_a_detached_head_is_recorded_as_the_commit_it_is_on(db, tmp_path, monkeypatch):
    """`rev-parse --abbrev-ref HEAD` answers the literal string "HEAD" on a detached checkout, and
    checking THAT back out later would leave the user on whatever the review moved them to."""
    pdir = _write_proposal(tmp_path, monkeypatch)
    await db.create_project("p1", "P", root_dir=str(tmp_path))

    async def run_command(args, cwd):
        if args[1:] == ["status", "--porcelain"]:
            return ""
        if args[1:3] == ["rev-parse", "--abbrev-ref"]:
            return "HEAD\n"
        if args[1:2] == ["rev-parse"]:
            return "deadbee123\n"
        return "diff --git a/x b/x"

    await dispatch_review_run(db, FakeEngine(), "p1", "prop-1", run_command=run_command)

    from glyph.knowledge.improve import ProposalStore
    src = next(p for p in ProposalStore(str(pdir)).load() if p.id == "prop-1").source
    assert src["review_orig_branch"] == "deadbee123"


async def test_a_dirty_tree_no_longer_stops_a_review(db, tmp_path, monkeypatch):
    """This used to refuse: the run checks out the fix branch (the reviewer has to read the post-fix
    source) and that checkout fails on a dirty tree, so the run died with "refusing to run the FIX on
    the wrong branch" — a message about a fix, shown to someone who pressed Review.

    Refusing HERE was the wrong remedy twice over. It made someone mid-edit commit work they were not
    finished with, and it guarded the wrong moment: dispatch touches nothing, and the tree can be
    dirtied at any point in the hours before the run starts. `prepare_fix` sets the work aside at the
    checkout it actually protects, and `finalize_review` gives it back."""
    _write_proposal(tmp_path, monkeypatch)
    await db.create_project("p1", "P", root_dir=str(tmp_path))

    async def run_command(args, cwd):
        if args[1:] == ["status", "--porcelain"]:
            return " M backend/glyph/server.py\n"
        return "diff --git a/x b/x"

    engine = FakeEngine()
    result = await dispatch_review_run(db, engine, "p1", "prop-1", run_command=run_command)

    assert result["ok"] is True, result.get("error")
    assert engine.enqueued


async def test_a_truncated_diff_is_recorded_not_only_told_to_the_model(db, tmp_path, monkeypatch):
    """A cut diff can hide the defect in its tail. If only the model is told, a review of the first
    60k characters comes back titled "clean" — the false all-clear the spec forbids."""
    pdir = _write_proposal(tmp_path, monkeypatch)
    await db.create_project("p1", "P", root_dir=str(tmp_path))

    async def run_command(args, cwd):
        if args[1:] == ["status", "--porcelain"]:
            return ""
        return "diff --git a/x b/x\n" + ("+ a line of change\n" * 5000)

    await dispatch_review_run(db, FakeEngine(), "p1", "prop-1", run_command=run_command)

    from glyph.knowledge.improve import ProposalStore
    src = next(p for p in ProposalStore(str(pdir)).load() if p.id == "prop-1").source
    assert src["review_diff_truncated"] is True


async def test_a_whole_diff_records_that_nothing_was_cut(db, tmp_path, monkeypatch):
    pdir = _write_proposal(tmp_path, monkeypatch)
    await db.create_project("p1", "P", root_dir=str(tmp_path))

    async def run_command(args, cwd):
        if args[1:] == ["status", "--porcelain"]:
            return ""
        return "diff --git a/x b/x"

    await dispatch_review_run(db, FakeEngine(), "p1", "prop-1", run_command=run_command)

    from glyph.knowledge.improve import ProposalStore
    src = next(p for p in ProposalStore(str(pdir)).load() if p.id == "prop-1").source
    assert src["review_diff_truncated"] is False


async def test_an_empty_diff_is_refused_rather_than_reviewed(db, tmp_path, monkeypatch):
    """Reviewing nothing produces confident nonsense. Say so instead."""
    _write_proposal(tmp_path, monkeypatch)
    await db.create_project("p1", "P", root_dir=str(tmp_path))

    async def run_command(args, cwd):
        return "   \n  "

    engine = FakeEngine()
    result = await dispatch_review_run(db, engine, "p1", "prop-1", run_command=run_command)
    assert result["ok"] is False
    assert "diff" in (result["error"] or "").lower()
    assert not engine.enqueued


async def test_a_parked_checkout_with_a_default_branch_resolves_to_it(db, tmp_path, monkeypatch):
    """The way back is observable here, so refusing would be refusing over nothing. A real
    repository sat on the previous day's fix branch with `main` right there."""
    _write_proposal(tmp_path, monkeypatch)
    await db.create_project("p1", "P", root_dir=str(tmp_path))

    async def run_command(args, cwd):
        if args[1:] == ["status", "--porcelain"]:
            return ""
        if args[1:3] == ["rev-parse", "--abbrev-ref"]:
            return "improve/fix-prop-1\n"
        if args[1:2] == ["symbolic-ref"]:
            return ""
        if args[1:3] == ["rev-parse", "--verify"]:
            return "abc123\n" if args[-1] == "main" else ""
        return "diff --git a/x b/x"

    result = await dispatch_review_run(db, FakeEngine(), "p1", "prop-1", run_command=run_command)
    assert result["ok"] is True
