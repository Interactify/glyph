"""The project brief is the goal every task is measured against, and it lived in a database row.

Measured on a real six-day run: 6,472 characters of it — PROJECT, GOAL, CONTROLS — injected into
every one of 95 sub-agents, and invisible. The user could not read it, could not correct it, and
could not tell whether it was being followed. The content was never the problem. It was not a file.

The database stays the store. The file is the face: written whenever the brief is set, and read
back in preference to the row — because if a human edited it, the human is right."""
import pytest

from glyph.knowledge.brief import BRIEF_FILENAME, read_brief, write_brief


DB_TEXT = "PROJECT: uogame\nGOAL: a playable vertical slice."
EDITED = "PROJECT: uogame\nGOAL: a playable vertical slice.\nNOTE: point-and-click only, no WASD."


def test_setting_the_brief_puts_it_where_a_human_can_read_it(tmp_path):
    write_brief(str(tmp_path), DB_TEXT)
    f = tmp_path / BRIEF_FILENAME
    assert f.exists(), "it has to be somewhere you can open"
    assert DB_TEXT in f.read_text()


def test_a_human_edit_wins_over_the_stored_copy(tmp_path):
    """The whole point. Editing the file is how you correct the goal mid-project, and a brief that
    silently reverted to the row would be worse than no file at all."""
    write_brief(str(tmp_path), DB_TEXT)
    (tmp_path / BRIEF_FILENAME).write_text(EDITED)

    assert read_brief(str(tmp_path), DB_TEXT) == EDITED


def test_without_the_file_the_stored_copy_is_used(tmp_path):
    assert read_brief(str(tmp_path), DB_TEXT) == DB_TEXT


def test_a_session_with_no_working_directory_still_works(tmp_path):
    """Not every session has a folder — the brief must not become a requirement for running."""
    assert read_brief("", DB_TEXT) == DB_TEXT
    assert read_brief(None, DB_TEXT) == DB_TEXT
    write_brief("", DB_TEXT)          # must not raise
    write_brief(None, DB_TEXT)


def test_an_empty_file_does_not_erase_the_goal(tmp_path):
    """A half-saved or emptied file is not an instruction to forget the project."""
    write_brief(str(tmp_path), DB_TEXT)
    (tmp_path / BRIEF_FILENAME).write_text("   \n\n")
    assert read_brief(str(tmp_path), DB_TEXT) == DB_TEXT


def test_writing_an_empty_brief_leaves_an_existing_file_alone(tmp_path):
    write_brief(str(tmp_path), DB_TEXT)
    write_brief(str(tmp_path), "")
    assert DB_TEXT in (tmp_path / BRIEF_FILENAME).read_text()


def test_a_directory_that_cannot_be_written_is_not_fatal(tmp_path):
    """Writing the face must never break the run that has the goal."""
    write_brief(str(tmp_path / "does" / "not" / "exist"), DB_TEXT)   # must not raise


def test_the_file_says_what_it_is(tmp_path):
    """Someone finding this in their repo should know who wrote it and that editing it works."""
    write_brief(str(tmp_path), DB_TEXT)
    head = (tmp_path / BRIEF_FILENAME).read_text()[:400].lower()
    assert "glyph" in head and "edit" in head


# ── the wiring, which is where this would otherwise die ──────────────────────────────────────────

async def test_the_brief_tool_writes_the_file(tmp_path):
    """`write_brief` on its own is a function nobody calls. This is the seam that makes it real."""
    from glyph.builtin.tools import BriefTool, BriefArgs

    class _Db:
        saved = None

        async def set_session_brief(self, sid, text):
            _Db.saved = text

        async def get_session(self, sid):
            return {"working_dir": str(tmp_path)}

    t = BriefTool()
    t.db, t.session_id = _Db(), "s1"
    t.files = type("F", (), {"base_dir": str(tmp_path)})()

    out = await t.run(BriefArgs(text=DB_TEXT))

    assert out["ok"] is True
    assert _Db.saved == DB_TEXT, "the store still stores"
    assert DB_TEXT in (tmp_path / BRIEF_FILENAME).read_text(), "and the face is written"


def test_a_run_reads_the_edited_file_not_the_stored_row(tmp_path):
    """The engine helper that decides which one a task is actually built against."""
    from glyph.agent.engine import _brief_in_force

    write_brief(str(tmp_path), DB_TEXT)
    (tmp_path / BRIEF_FILENAME).write_text(EDITED)

    assert _brief_in_force(str(tmp_path), DB_TEXT) == EDITED
    assert _brief_in_force(None, DB_TEXT) == DB_TEXT


async def test_the_file_lands_in_the_project_not_the_neutral_workspace(tmp_path):
    """The write happened BEFORE `project_dir` established the working directory, so on a fresh
    session — exactly the flow a new project takes — BRIEF.md was written wherever the tools were
    pointed first: the neutral workspace. Verified on the live install, which held
    ~/.glyph/workspace/BRIEF.md saying "Build a bakery site for Bagerhuset, Aarhus" from a probe.

    That is worse than the file being missing. `read_brief` prefers a file over the stored row, so
    any later session whose working directory is that folder would be built against someone else's
    goal."""
    from glyph.builtin.tools import BriefTool, BriefArgs

    neutral = tmp_path / "neutral"
    neutral.mkdir()
    project = tmp_path / "the-project"

    class _Db:
        async def set_session_brief(self, sid, text):
            pass

        async def get_session(self, sid):
            return {"working_dir": ""}          # fresh session: brief establishes the directory

        async def set_session_working_dir(self, sid, wd):
            pass

    t = BriefTool()
    t.db, t.session_id = _Db(), "s1"
    t.files = type("F", (), {"base_dir": str(neutral)})()

    await t.run(BriefArgs(text=DB_TEXT, project_dir=str(project)))

    assert (project / BRIEF_FILENAME).exists(), "the brief belongs to the project it describes"
    assert not (neutral / BRIEF_FILENAME).exists(), (
        "and must not be left in the neutral workspace, where it would outrank a later brief")
