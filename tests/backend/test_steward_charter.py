import pytest
from glyph.steward.charter import extract_charter, maybe_save_charter, CHARTER_START, CHARTER_END


def test_extract_charter_between_delimiters():
    text = f"Here you go:\n{CHARTER_START}\n# Charter\nProduct: X\n{CHARTER_END}\nHope that helps."
    assert extract_charter(text) == "# Charter\nProduct: X"


def test_extract_charter_absent_on_an_interview_question():
    assert extract_charter("What is your north-star metric?") == ""
    assert extract_charter("") == ""


class FakeDB:
    def __init__(self, kind, project_id="p1"):
        self._session = {"id": "s1", "kind": kind, "project_id": project_id}
        self.steward = {}
        self.goal = None

    async def get_session(self, sid):
        return self._session

    async def set_steward(self, project_id, **fields):
        self.steward.setdefault(project_id, {}).update(fields)

    async def set_project_goal(self, project_id, goal):
        self.goal = goal


@pytest.mark.asyncio
async def test_maybe_save_charter_persists_a_finished_charter():
    db = FakeDB("charter")
    transcript = [
        {"role": "user", "content": "define the charter"},
        {"role": "assistant", "content": f"{CHARTER_START}\n# North star: more demo bookings\nProduct: SaaS\n{CHARTER_END}"},
    ]
    assert await maybe_save_charter(db, "s1", transcript) is True
    assert "demo bookings" in db.steward["p1"]["charter"]
    assert db.goal == "North star: more demo bookings"      # one-line goal summary from the first heading


@pytest.mark.asyncio
async def test_maybe_save_charter_ignores_non_charter_sessions():
    db = FakeDB("normal")
    t = [{"role": "assistant", "content": f"{CHARTER_START}\nx\n{CHARTER_END}"}]
    assert await maybe_save_charter(db, "s1", t) is False and db.steward == {}


@pytest.mark.asyncio
async def test_maybe_save_charter_skips_mid_interview():
    db = FakeDB("charter")
    t = [{"role": "assistant", "content": "Which metric matters most — bookings or sign-ups?"}]
    assert await maybe_save_charter(db, "s1", t) is False and db.steward == {}


def test_goal_summary_is_the_first_real_sentence_not_the_title():
    """The project's `goal` IS the charter's one-liner and the project panel shows it. A charter opens
    with a title and a section heading, so taking the first LINE showed "Acme — Project Charter" as the
    project's goal, which says nothing about what the project is for."""
    from glyph.steward.charter import goal_summary
    charter = ("# Acme Studio — Project Charter\n\n## Product & Audience\n\n"
               "Acme Studio is a digital product studio that builds custom software.")
    assert goal_summary(charter) == "Acme Studio is a digital product studio that builds custom software."


def test_goal_summary_skips_bullets_and_rules():
    from glyph.steward.charter import goal_summary
    assert goal_summary("# T\n\n---\n- a bullet\n\nThe actual prose.") == "The actual prose."


def test_a_heading_that_states_the_goal_IS_the_goal():
    """Headings aren't skipped wholesale — only the ones that label a section instead of saying
    something. '# North star: more demo bookings' is exactly the one-liner we want."""
    from glyph.steward.charter import goal_summary
    assert goal_summary("# North star: more demo bookings\nProduct: SaaS") == "North star: more demo bookings"


def test_section_labels_and_titles_are_skipped():
    from glyph.steward.charter import goal_summary
    charter = "# Acme — Project Charter\n\n## Product & Audience\n\nAcme sells payroll to dentists."
    assert goal_summary(charter) == "Acme sells payroll to dentists."


def test_goal_summary_falls_back_rather_than_returning_nothing():
    """A charter of nothing but headings should still yield something, not an empty goal that makes the
    project panel claim there is no charter."""
    from glyph.steward.charter import goal_summary
    assert goal_summary("# Only A Title") == "Only A Title"


def test_goal_summary_bounds_length_and_handles_empty():
    from glyph.steward.charter import goal_summary
    assert len(goal_summary("x" * 900)) <= 240
    assert goal_summary("") == ""


# --- robustness: the charter must survive a transcript that doesn't end on it ----------------------
# Observed for real (4th report): a finished, correctly delimited charter that never saved. The old
# code inspected only the LAST assistant message of whatever transcript it was handed — and the
# transcript is REASSIGNED when a run ends on a nudge, so the turn carrying the charter can be absent.

from glyph.steward.charter import find_charter


def test_find_charter_scans_back_past_a_later_turn():
    msgs = [
        {"role": "assistant", "content": f"{CHARTER_START}\n# The real charter\n{CHARTER_END}"},
        {"role": "user", "content": "thanks"},
        {"role": "assistant", "content": "Anything else you'd like me to adjust?"},   # a wrap-up turn
    ]
    assert find_charter(msgs) == "# The real charter"


def test_find_charter_prefers_the_most_recent_one():
    msgs = [
        {"role": "assistant", "content": f"{CHARTER_START}\n# Draft one\n{CHARTER_END}"},
        {"role": "assistant", "content": f"{CHARTER_START}\n# Revised\n{CHARTER_END}"},
    ]
    assert find_charter(msgs) == "# Revised"


def test_find_charter_empty_when_still_interviewing():
    assert find_charter([{"role": "assistant", "content": "Question 3 of 5: who is the customer?"}]) == ""
    assert find_charter([]) == ""


@pytest.mark.asyncio
async def test_it_falls_back_to_the_sessions_stored_messages():
    """The transcript handed in belongs to the LAST run; the charter may be in an earlier one."""
    db = FakeDB("charter")
    db.messages = [{"role": "assistant",
                    "content": f"{CHARTER_START}\n# From an earlier run\n{CHARTER_END}"}]

    async def get_messages(sid):
        return db.messages
    db.get_messages = get_messages

    nudge_only = [{"role": "user", "content": "continue"},
                  {"role": "assistant", "content": "All done."}]
    assert await maybe_save_charter(db, "s1", nudge_only) is True
    assert "From an earlier run" in db.steward["p1"]["charter"]


@pytest.mark.asyncio
async def test_a_missing_get_messages_cannot_crash_the_save():
    db = FakeDB("charter")          # FakeDB has no get_messages at all
    assert await maybe_save_charter(db, "s1", [{"role": "assistant", "content": "no charter"}]) is False
