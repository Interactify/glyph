"""Recording a finished review onto the proposal and the inbox."""
import json

from glyph.improve.finalize import finalize_review
from glyph.knowledge.improve import ProposalStore


def _write_proposal(tmp_path, monkeypatch, **source):
    proposal = {"id": "prop-1", "category": "security", "area": "backend", "title": "Bump lodash",
                "rationale": "r", "planned_change": "c", "tier": "verifiable", "est_risk": "low",
                "status": "delivered", "source": {"base_ref": "abc123", **source}}
    pdir = tmp_path / "pdata"
    (pdir / "improve").mkdir(parents=True)
    (pdir / "improve" / "proposals.json").write_text(json.dumps({"proposals": [proposal]}), encoding="utf-8")
    import glyph.improve.finalize as finalize_mod
    monkeypatch.setattr(finalize_mod, "project_dir", lambda pid: str(pdir))
    return pdir


async def _review_session(db, text):
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "Review", kind="review", proposal_id="prop-1")
    await db.add_message("m1", "s1", "assistant", text)
    return "s1"


async def test_findings_land_on_the_proposal_and_raise_one_notification(db, tmp_path, monkeypatch):
    pdir = _write_proposal(tmp_path, monkeypatch)
    await _review_session(db, 'FINDINGS\n[{"severity":"critical","file":"b.py","line":9,'
                              '"what":"unawaited coroutine","why":"silent no-op"}]')

    out = await finalize_review(db, "s1")

    assert out["status"] == "findings"
    proposal = next(p for p in ProposalStore(str(pdir)).load() if p.id == "prop-1")
    assert proposal.source["review"]["status"] == "findings"
    assert proposal.source["review"]["findings"][0]["file"] == "b.py"
    assert proposal.status == "delivered", "a review reports; it does not change the fix's status"

    notes = await db.list_notifications()
    mine = [n for n in notes if "Bump lodash" in n["title"]]
    assert len(mine) == 1, "exactly one notification per review"
    assert "critical" in mine[0]["title"]


async def test_a_clean_review_is_recorded_and_says_so(db, tmp_path, monkeypatch):
    """Nothing to report is a real outcome, not an absence of one."""
    pdir = _write_proposal(tmp_path, monkeypatch)
    await _review_session(db, "I read it all and it is sound.\nFINDINGS\n[]")

    out = await finalize_review(db, "s1")

    assert out["status"] == "clean"
    proposal = next(p for p in ProposalStore(str(pdir)).load() if p.id == "prop-1")
    assert proposal.source["review"]["status"] == "clean"
    assert proposal.source["review"]["findings"] == []
    notes = await db.list_notifications()
    assert any("clean" in n["title"].lower() for n in notes)


async def test_an_unreadable_review_is_never_recorded_as_clean(db, tmp_path, monkeypatch):
    pdir = _write_proposal(tmp_path, monkeypatch)
    await _review_session(db, "Yeah that looks alright to me.")

    out = await finalize_review(db, "s1")

    assert out["status"] == "unparseable"
    proposal = next(p for p in ProposalStore(str(pdir)).load() if p.id == "prop-1")
    assert proposal.source["review"]["status"] == "unparseable"


async def test_a_non_review_session_is_ignored(db, tmp_path, monkeypatch):
    _write_proposal(tmp_path, monkeypatch)
    await db.create_project("p1", "P")
    await db.create_session("s2", "p1", "Fix", proposal_id="prop-1")
    assert await finalize_review(db, "s2") is None


def _repo_on_the_fix_branch(tmp_path):
    """A real repo whose checkout the engine has already parked on the fix branch, exactly as
    `prepare_fix` leaves it at the start of every run that carries a proposal id."""
    import subprocess
    code = tmp_path / "code"
    code.mkdir()

    def g(*a):
        subprocess.run(["git", *a], cwd=code, check=True, capture_output=True)
    g("init", "-q"); g("config", "user.email", "t@t"); g("config", "user.name", "t")
    (code / "a.py").write_text("x = 1\n")
    g("add", "-A"); g("commit", "-qm", "base")
    home = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=code,
                          capture_output=True, text=True).stdout.strip()
    g("checkout", "-q", "-b", "improve/fix-prop-1")
    return code, home


async def _real_git(argv, cwd):
    import subprocess
    return subprocess.run(argv, cwd=cwd, capture_output=True, text=True).stdout


def _current_branch(code):
    import subprocess
    return subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=code,
                          capture_output=True, text=True).stdout.strip()


async def test_the_review_puts_the_checkout_back_where_it_found_it(db, tmp_path, monkeypatch):
    """`prepare_fix` moves the tree onto the fix branch for a review too (the reviewer must read the
    post-fix source), and `finalize_fix` — the only place that restores — returns early for a review.
    Left unfixed the user is silently parked on the fix branch, and the NEXT dispatch records that
    branch as the one to return them to."""
    code, home = _repo_on_the_fix_branch(tmp_path)
    _write_proposal(tmp_path, monkeypatch, review_orig_branch=home)
    await _review_session(db, "FINDINGS\n[]")

    await finalize_review(db, "s1", str(code), run_command=_real_git)

    assert _current_branch(code) == home, "the review must not leave the checkout on the fix branch"


async def test_the_checkout_comes_back_even_when_the_answer_was_unreadable(db, tmp_path, monkeypatch):
    """What the model said has nothing to do with whose branch the user is standing on."""
    code, home = _repo_on_the_fix_branch(tmp_path)
    _write_proposal(tmp_path, monkeypatch, review_orig_branch=home)
    await _review_session(db, "no verdict here at all")

    out = await finalize_review(db, "s1", str(code), run_command=_real_git)

    assert out["status"] == "unparseable"
    assert _current_branch(code) == home


async def test_the_consumed_restore_key_does_not_linger(db, tmp_path, monkeypatch):
    """It is used exactly once. Leaving it behind invites a later run to restore a stale branch."""
    code, home = _repo_on_the_fix_branch(tmp_path)
    pdir = _write_proposal(tmp_path, monkeypatch, review_orig_branch=home)
    await _review_session(db, "FINDINGS\n[]")

    await finalize_review(db, "s1", str(code), run_command=_real_git)

    proposal = next(p for p in ProposalStore(str(pdir)).load() if p.id == "prop-1")
    assert "review_orig_branch" not in proposal.source


async def test_the_checkout_comes_back_even_if_the_proposal_was_dismissed_mid_review(db, tmp_path,
                                                                                     monkeypatch):
    """The branch to return to is recorded ON the proposal, so dismissing it while its review runs
    leaves nothing to read — and the tree stays parked on the fix branch, which is the very failure
    the restore exists to prevent. Narrow window, same consequence: fall back to the repo's default
    branch rather than silently doing nothing."""
    import subprocess
    code, home = _repo_on_the_fix_branch(tmp_path)
    # give the repo an origin/HEAD, which is what _default_branch reads
    base = subprocess.run(["git", "rev-parse", home], cwd=code, capture_output=True,
                          text=True).stdout.strip()
    subprocess.run(["git", "update-ref", f"refs/remotes/origin/{home}", base], cwd=code, check=True)
    subprocess.run(["git", "symbolic-ref", "refs/remotes/origin/HEAD",
                    f"refs/remotes/origin/{home}"], cwd=code, check=True)

    pdir = tmp_path / "pdata"                       # an EMPTY ledger: the proposal is gone
    (pdir / "improve").mkdir(parents=True)
    (pdir / "improve" / "proposals.json").write_text(json.dumps({"proposals": []}), encoding="utf-8")
    import glyph.improve.finalize as finalize_mod
    monkeypatch.setattr(finalize_mod, "project_dir", lambda pid: str(pdir))
    await _review_session(db, "FINDINGS\n[]")

    assert await finalize_review(db, "s1", str(code), run_command=_real_git) is None
    assert _current_branch(code) == home


async def test_a_truncated_review_never_titles_itself_a_plain_all_clear(db, tmp_path, monkeypatch):
    """The defect can sit in the part of the diff that was cut. "Review clean" would be a false
    all-clear — the one outcome the spec forbids."""
    pdir = _write_proposal(tmp_path, monkeypatch, review_diff_truncated=True)
    await _review_session(db, "FINDINGS\n[]")

    out = await finalize_review(db, "s1")

    assert out["status"] == "clean"
    proposal = next(p for p in ProposalStore(str(pdir)).load() if p.id == "prop-1")
    assert proposal.source["review"]["truncated"] is True, "the board must be able to say so too"
    notes = await db.list_notifications()
    title = next(n["title"] for n in notes if "Bump lodash" in n["title"])
    assert "partial" in title.lower(), f"a truncated review must not read as a full pass: {title}"


async def test_findings_come_from_the_last_assistant_message_not_a_later_row(db, tmp_path, monkeypatch):
    """This table also holds UI-only rows (thought/note/learned) alongside a session's real
    messages. If finalize_review ever took "the last row" instead of "the last assistant row",
    a stray thought logged after the verdict would silently swallow real findings."""
    pdir = _write_proposal(tmp_path, monkeypatch)
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "Review", kind="review", proposal_id="prop-1")
    await db.add_message("m1", "s1", "assistant",
                         'FINDINGS\n[{"severity":"critical","file":"b.py","line":9,'
                         '"what":"unawaited coroutine","why":"silent no-op"}]')
    await db.add_message("m2", "s1", "thought", "reconsidering the verdict, no output here")

    out = await finalize_review(db, "s1")

    assert out["status"] == "findings"
    assert out["findings"][0]["file"] == "b.py"
