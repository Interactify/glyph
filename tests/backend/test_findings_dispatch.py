"""Filing a chat review's findings onto the Improve board.

The session that prompted this produced eight screens of prose, a prioritised to-do list, and
"which part shall I start with?" — and nothing on the board. `propose_improvements` existed; the
agent simply never reached for it. A button beats a hope."""
import pytest_asyncio

from glyph.improve.findings import MIN_REPORT_CHARS, dispatch_findings_run, report_text
from glyph.persistence.db import Database


@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    try:
        yield d
    finally:
        await d.close()


class _Engine:
    def __init__(self):
        self.enqueued = []

    async def enqueue(self, session_id, project_id, text, **kw):
        self.enqueued.append((session_id, project_id, text, kw))


def _msg(role, content):
    return {"role": role, "content": content}


def test_only_the_assistants_own_answers_are_the_report():
    """`thought`, `note` and `learned` rows exist for rehydrating the UI. None of them ever stated
    a finding, and feeding them back would spend the window on Glyph's own narration."""
    text = report_text([
        _msg("user", "review the admin"),
        _msg("thought", "I should look at composer.json"),
        _msg("note", "Compressing older context"),
        _msg("assistant", "Laravel is ^8.0 — EOL."),
        _msg("learned", "something"),
    ])
    assert text == "Laravel is ^8.0 — EOL."


def test_the_final_answer_survives_the_cap():
    """The consolidated report is written last. Truncating from the end would drop exactly it."""
    msgs = [_msg("assistant", "early exploration " + "x" * 5000),
            _msg("assistant", "THE CONSOLIDATED REPORT")]
    text = report_text(msgs, max_chars=1000)
    assert "THE CONSOLIDATED REPORT" in text
    assert "early exploration" not in text


def test_a_report_that_fits_keeps_every_answer_in_order():
    text = report_text([_msg("assistant", "first"), _msg("assistant", "second")])
    assert text.index("first") < text.index("second")


async def test_it_dispatches_a_read_only_run_carrying_the_review(db):
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "Review the admin")
    await db.set_session_working_dir("s1", "/tmp/repo")
    await db.add_message("m1", "s1", "assistant", "Laravel is ^8.0 in composer.json. " * 40)

    eng = _Engine()
    res = await dispatch_findings_run(db, eng, "p1", "s1")
    assert res["ok"] is True

    child = await db.get_session(res["session_id"])
    assert child["kind"] == "findings"
    assert child["parent_session_id"] == "s1"
    assert child["working_dir"] == "/tmp/repo"

    _sid, _pid, directive, kw = eng.enqueued[0]
    assert "Laravel is ^8.0 in composer.json." in directive
    assert "propose_improvements" in directive
    assert kw.get("verify") is False


async def test_the_directive_tells_it_to_check_before_filing(db):
    """Transcribing the prose faithfully is the failure mode: the review being transcribed put
    three of one repo's dependencies under another repo's heading."""
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "R")
    await db.set_session_working_dir("s1", "/tmp/repo")
    await db.add_message("m1", "s1", "assistant", "x" * (MIN_REPORT_CHARS + 1))
    eng = _Engine()
    await dispatch_findings_run(db, eng, "p1", "s1")
    directive = eng.enqueued[0][2]
    assert "Do not trust the review" in directive
    assert "DROP it" in directive
    assert "evidence" in directive


async def test_a_multi_repo_project_is_told_to_name_the_part(db):
    await db.create_project("p1", "P")
    await db.create_part("p1", "api", "/tmp/api")
    await db.create_part("p1", "web", "/tmp/web")
    await db.create_session("s1", "p1", "R")
    await db.set_session_working_dir("s1", "/tmp/api")
    await db.add_message("m1", "s1", "assistant", "x" * (MIN_REPORT_CHARS + 1))
    eng = _Engine()
    await dispatch_findings_run(db, eng, "p1", "s1")
    directive = eng.enqueued[0][2]
    assert "api" in directive and "web" in directive
    assert "`part`" in directive


async def test_a_conversation_with_no_review_in_it_is_refused(db):
    """Spending a run to discover there was nothing to file is worse than saying so."""
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "Chat")
    await db.set_session_working_dir("s1", "/tmp/repo")
    await db.add_message("m1", "s1", "assistant", "Yes, that's right.")
    eng = _Engine()
    res = await dispatch_findings_run(db, eng, "p1", "s1")
    assert res["ok"] is False and eng.enqueued == []


async def test_it_refuses_to_file_the_same_conversation_twice_at_once(db):
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "R")
    await db.set_session_working_dir("s1", "/tmp/repo")
    await db.add_message("m1", "s1", "assistant", "x" * (MIN_REPORT_CHARS + 1))
    eng = _Engine()
    first = await dispatch_findings_run(db, eng, "p1", "s1")
    await db.set_session_status(first["session_id"], "running")
    second = await dispatch_findings_run(db, eng, "p1", "s1")
    assert second["ok"] is False
    assert len(eng.enqueued) == 1


async def test_a_finished_run_does_not_block_a_second_pass(db):
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "R")
    await db.set_session_working_dir("s1", "/tmp/repo")
    await db.add_message("m1", "s1", "assistant", "x" * (MIN_REPORT_CHARS + 1))
    eng = _Engine()
    first = await dispatch_findings_run(db, eng, "p1", "s1")
    await db.set_session_status(first["session_id"], "done")
    assert (await dispatch_findings_run(db, eng, "p1", "s1"))["ok"] is True


async def test_a_session_from_another_project_is_refused(db):
    await db.create_project("p1", "P")
    await db.create_project("p2", "Q")
    await db.create_session("s1", "p1", "R")
    await db.add_message("m1", "s1", "assistant", "x" * (MIN_REPORT_CHARS + 1))
    eng = _Engine()
    assert (await dispatch_findings_run(db, eng, "p2", "s1"))["ok"] is False
