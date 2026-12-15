import subprocess

from glyph.agent.engine import Engine
from glyph.agent.verification import VERIFICATION_PLAYBOOK, parse_verdict


def test_playbook_tolerates_missing_tooling_and_reports_gaps():
    # Missing build/lint/git must NOT be an automatic REJECTED; the verifier checks what it can
    # and lists what it couldn't, so the user is informed (and the skill can offer to set it up).
    pb = VERIFICATION_PLAYBOOK
    assert "a reason for REJECTED" in pb        # missing tooling is explicitly not a rejection
    assert "Could not verify" in pb             # gaps are reported back to the user


def test_parse_verdict_accepts_approved_at_the_end_in_markdown():
    # The model naturally concludes with the verdict, often bolded — this approved work was
    # being read as rejected because only the FIRST line was checked.
    out = ("I reviewed the project thoroughly.\n\n## Result\nbuild + lint green\n\n"
           "**APPROVED**\n\nSide-effects observed: none.")
    approved, _ = parse_verdict(out)
    assert approved is True


def test_parse_verdict_first_line_approved_still_works():
    approved, _ = parse_verdict("APPROVED\nSide-effects observed: none")
    assert approved is True


def test_parse_verdict_rejected_at_the_end_is_not_approved():
    approved, _ = parse_verdict("Review…\n\nMissing: build fails\n\nREJECTED")
    assert approved is False


def test_parse_verdict_word_in_prose_does_not_approve():
    # the word appears mid-sentence, not as a verdict line → fail-safe stays unapproved
    approved, _ = parse_verdict("It is not APPROVED yet, because the build fails.")
    assert approved is False


def test_parse_verdict_ambiguous_is_not_approved():
    approved, _ = parse_verdict("I glanced at it, looks fine.")
    assert approved is False


def test_parse_verdict_quoted_approved_does_not_approve():
    # 'APPROVED' inside quotes is someone talking ABOUT the token, not writing it as the verdict
    # line — the leading-noise strip only eats markdown/bullet/quote punctuation, not a word
    # wrapped entirely in quotes with trailing prose.
    approved, _ = parse_verdict("The report is not what I'd call 'APPROVED material'.")
    assert approved is False


def test_parse_verdict_mixed_old_and_new_last_line_wins():
    # An old GODKENDT verdict line earlier in the report followed by a REJECTED conclusion — the
    # LAST verdict line is the one that counts, regardless of which spelling either line uses.
    approved, _ = parse_verdict("GODKENDT\n\nOn reflection, after digging further:\n\nREJECTED")
    assert approved is False


def test_parse_verdict_still_accepts_old_danish_tokens():
    # Records verified before the rename, and an older model's habit, must keep parsing.
    approved, _ = parse_verdict("Alt kører fint.\n\nGODKENDT")
    assert approved is True
    approved, _ = parse_verdict("Build fejler på linje 4.\n\nAFVIST")
    assert approved is False


async def test_pop_verify_stash_restores_a_leftover_stash(tmp_path):
    repo = tmp_path
    for cmd in (["git", "init", "-q"], ["git", "config", "user.email", "t@t"],
                ["git", "config", "user.name", "t"]):
        subprocess.run(cmd, cwd=repo, check=True)
    (repo / "f.txt").write_text("base\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=repo, check=True)
    (repo / "f.txt").write_text("changed\n")
    subprocess.run(["git", "stash", "push", "-u", "-m", "glyph-verify-before"], cwd=repo, check=True)
    assert (repo / "f.txt").read_text() == "base\n"  # change is stashed away

    eng = Engine.__new__(Engine)  # no __init__ — _pop_verify_stash only needs git + the path
    await eng._pop_verify_stash(str(repo))

    assert (repo / "f.txt").read_text() == "changed\n"  # change restored
    listing = subprocess.run(["git", "stash", "list"], cwd=repo, capture_output=True, text=True)
    assert "glyph-verify-before" not in listing.stdout  # stash popped


def test_parse_verdict_approved():
    ok, fb = parse_verdict("APPROVED\nBuild green, 12 tests passed, looks right.")
    assert ok is True
    assert "12 tests" in fb

def test_parse_verdict_rejected():
    ok, fb = parse_verdict("REJECTED: the button does not work; build fails on line 4.")
    assert ok is False
    assert "button" in fb

def test_parse_verdict_defaults_to_rejected_when_unclear():
    ok, fb = parse_verdict("I glanced at it.")
    assert ok is False

def test_parse_verdict_empty_is_rejected():
    ok, fb = parse_verdict("")
    assert ok is False

def test_playbook_mentions_the_checks():
    low = VERIFICATION_PLAYBOOK.lower()
    # "preview" where this used to say "browser": looking at the running app is one call now. It
    # was six steps through the browser, and across 67 real verification runs the verifier did it
    # zero times — while taking 48 screenshots in Godot, where the same look costs one call.
    for word in ("lint", "build", "test", "preview", "screenshot", "approved", "rejected"):
        assert word in low


# ---------------------------------------------------------------------------
# The playbook assumes uncommitted work. An improvement fix commits and hands over.
# ---------------------------------------------------------------------------

def test_the_verifier_is_told_where_a_committed_change_is():
    """Observed on a real run: the agent delivered a dependency pin, a lock update and a regression
    test on `improve/fix-…`, and the verification read as "no changes were made" — because
    `git status` is clean and `git diff` empty once the work is committed, and the playbook's own
    rule turns a missing deliverable into REJECTED."""
    from glyph.agent.verification import committed_work_note
    note = committed_work_note("abc1234", "improve/fix-p1")
    assert "improve/fix-p1" in note
    assert "git diff abc1234..HEAD" in note
    assert "EXPECTED" in note and "NOT evidence" in note


def test_it_replaces_the_stash_baseline_which_has_nothing_to_stash():
    """Step 3 gives up when there is nothing to stash, losing the before/after comparison that
    catches a regression. A worktree at the base commit restores it."""
    from glyph.agent.verification import committed_work_note
    note = committed_work_note("abc1234")
    assert "git worktree add" in note and "abc1234" in note
    assert "git worktree remove --force" in note


def test_an_ordinary_run_gets_no_note_at_all():
    """A chat task really does leave its work uncommitted — the playbook is right for it, and an
    extra paragraph about commits would be noise at best."""
    from glyph.agent.verification import committed_work_note
    assert committed_work_note("") == ""
    assert committed_work_note("", "improve/fix-p1") == ""


def test_work_landed_only_in_another_repository_is_pointed_at_there_never_at_the_session():
    """A landing that moved only a sibling repository: the session's range would be empty, and an
    empty diff reads as "nothing was changed". The note names the sibling's own range instead."""
    from glyph.agent.verification import committed_work_note
    note = committed_work_note("", elsewhere=[("render", "/p/render", [("aaa", "bbb")])])
    assert "git -C /p/render diff aaa..bbb" in note
    assert "The change is `git diff" not in note and "git diff aaa..HEAD" not in note
    assert "EXPECTED" in note and "NOT evidence" in note
    assert "git -C <its path> worktree remove --force" in note


def test_a_range_never_observed_is_not_pointed_at():
    """A repository whose before or after was not read says nothing: no pointer is better than one
    to a diff nobody saw."""
    from glyph.agent.verification import committed_work_note
    assert committed_work_note("", elsewhere=[("render", "/p/render", [("", "bbb")])]) == ""
    both = committed_work_note("abc", elsewhere=[("render", "/p/render", [("aaa", "bbb")])])
    assert "In the session's repository, the change is `git diff abc..HEAD`" in both
    assert "git -C /p/render diff aaa..bbb" in both


def test_each_landing_is_its_own_range_never_one_spanning_them():
    """Two landings of one task, with something else between them: two ranges, never `aaa..ddd`,
    which would call the commits between them this task's change."""
    from glyph.agent.verification import committed_work_note
    note = committed_work_note("", elsewhere=[("render", "/p/render", [("aaa", "bbb"), ("ccc", "ddd")])])
    assert "git -C /p/render diff aaa..bbb" in note and "git -C /p/render diff ccc..ddd" in note
    assert "aaa..ddd" not in note
    assert "one landing of this task" in note


def test_a_repository_path_with_a_space_is_quoted_in_the_command():
    import shlex
    from glyph.agent.verification import committed_work_note
    note = committed_work_note("", elsewhere=[("render", "/p/my render", [("aaa", "bbb")])])
    assert f"git -C {shlex.quote('/p/my render')} diff aaa..bbb" in note
    assert "git -C /p/my render" not in note


# ---- 26/9: an approval said "Could not verify: the launch", and the answer said "proven" ---------

def test_an_untestable_promise_is_not_approved_on_reading_the_code():
    from glyph.agent.verification import VERIFICATION_PLAYBOOK as pb
    assert "promised behaviour itself is what you could not run" in pb
    assert "REJECTED" in pb.split("promised behaviour itself")[1][:400]
    assert "how to make it runnable" in pb


def test_the_gaps_an_approval_named_are_read_out_of_its_report():
    from glyph.agent.verification import unverified
    report = ("## What I verified\nBuild green.\n\n"
              "Could not verify: an actual end-to-end Steam game launch (needs a real window).\n"
              "no automated tests exist.\n\n"
              "Side-effects observed: none\n\nAPPROVED")
    assert unverified(report) == ("an actual end-to-end Steam game launch (needs a real window).\n"
                                  "no automated tests exist.")
    assert unverified("**Could not verify:** the GUI\n\nAPPROVED") == "the GUI"
    assert unverified("All checked.\n\nAPPROVED") == ""


async def _run_verifier(tmp_path, monkeypatch, verdict_text):
    from glyph.agent import events as ev
    from glyph.agent.engine import Engine
    from glyph.persistence.db import Database
    from glyph.tools.base import ToolRegistry
    db = await Database.connect(":memory:")
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    eng = Engine.__new__(Engine)
    eng.db = db
    eng._llm_settings = {}
    eng._stop_sessions = set()
    eng.registry_factory = lambda store, disabled: ToolRegistry([])
    eng.llm_factory = lambda model: object()
    eng.embedder = None
    collected: list = []

    async def fake_run_agent(task, llm, registry, emit_fn, **kwargs):
        emit_fn(ev.AssistantMessageComplete(content=verdict_text))
    monkeypatch.setattr("glyph.agent.loop.run_agent", fake_run_agent)
    verifier = eng._make_verifier("p1", "s1", None, "", set(), 100_000, 5, collected.append,
                                  work_dir="", current_delegation={"id": None, "actor": None})
    ok, _ = await verifier([{"role": "user", "content": "fix the launch"}])
    return ok, [e.message for e in collected if getattr(e, "type", None) == "notice"]


async def test_an_approval_with_gaps_says_them_beside_the_answer(tmp_path, monkeypatch):
    ok, notes = await _run_verifier(tmp_path, monkeypatch,
                                    "Build green.\n\nCould not verify: the Steam launch end to end.\n\nAPPROVED")
    assert ok is True
    assert notes == ["🔍 Approved, but verification could not check:\nthe Steam launch end to end."]


async def test_an_approval_without_gaps_adds_nothing(tmp_path, monkeypatch):
    ok, notes = await _run_verifier(tmp_path, monkeypatch, "Ran it; it works.\n\nAPPROVED")
    assert ok is True and notes == []
