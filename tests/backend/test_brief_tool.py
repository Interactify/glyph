import os
import pytest_asyncio
from glyph.persistence.db import Database
from glyph.builtin.tools import BriefTool, BriefArgs


@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    try:
        yield d
    finally:
        await d.close()


async def test_set_session_brief_roundtrips(db):
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    await db.set_session_brief("s1", "Mina Barbershop, Holte.")
    assert (await db.get_session("s1"))["brief"] == "Mina Barbershop, Holte."


async def test_brief_tool_persists_to_the_session(db):
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    tool = BriefTool()
    tool.db = db
    tool.session_id = "s1"
    res = await tool.run(BriefArgs(text="Frisør i Holte: Øverødvej 9A."))
    assert res["ok"] is True
    assert (await db.get_session("s1"))["brief"] == "Frisør i Holte: Øverødvej 9A."


async def test_brief_tool_project_dir_creates_dir_and_updates_cwd(db, tmp_path):
    """project_dir path: dir is created, session working_dir is set, shell.cwd and files.base_dir
    are updated — and 'import os' is at module level (no redundant in-function import)."""
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")

    project_dir = str(tmp_path / "myproject")

    # Lightweight stand-ins for shell and files objects
    class FakeShell:
        cwd = ""

    class FakeFiles:
        base_dir = ""

    shell = FakeShell()
    files = FakeFiles()

    tool = BriefTool()
    tool.db = db
    tool.session_id = "s1"
    tool.shell = shell
    tool.files = files

    res = await tool.run(BriefArgs(text="Test brief.", project_dir=project_dir))

    # Directory was created
    import os
    assert os.path.isdir(project_dir), "project_dir should have been created"

    # Return value includes project_dir
    assert res["ok"] is True
    assert res["project_dir"] == project_dir

    # session working_dir was persisted to DB
    sess = await db.get_session("s1")
    assert sess["working_dir"] == project_dir

    # shell.cwd and files.base_dir were updated in-process
    assert shell.cwd == project_dir
    assert files.base_dir == project_dir


async def test_brief_tool_does_not_clobber_an_existing_working_dir(db, tmp_path):
    """The picker already set an ABSOLUTE working_dir (e.g. /abs/llmtest/gta2phaser). A later
    brief(project_dir="gta2phaser") — a bare basename the model paraphrased — must NOT overwrite
    it with something that resolves somewhere else entirely (this corrupted the real project dir
    and confused the files-tool confinement gate)."""
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    real_project_dir = str(tmp_path / "llmtest" / "gta2phaser")
    os.makedirs(real_project_dir, exist_ok=True)
    await db.set_session_working_dir("s1", real_project_dir)

    class FakeShell:
        cwd = ""

    class FakeFiles:
        base_dir = ""

    shell = FakeShell()
    files = FakeFiles()

    tool = BriefTool()
    tool.db = db
    tool.session_id = "s1"
    tool.shell = shell
    tool.files = files

    res = await tool.run(BriefArgs(text="Test brief.", project_dir="gta2phaser"))

    assert res["ok"] is True
    # working_dir in the DB is UNCHANGED — still the real absolute picker-chosen path
    sess = await db.get_session("s1")
    assert sess["working_dir"] == real_project_dir
    # shell.cwd / files.base_dir were never clobbered with the bare basename either
    assert shell.cwd == ""
    assert files.base_dir == ""
    # no phantom relative dir was created next to the backend's cwd
    assert not os.path.isdir("gta2phaser")


async def test_brief_tool_project_dir_expands_tilde_absolute_when_unset(db, tmp_path, monkeypatch):
    """When no working_dir is set yet, a '~'-relative project_dir must be stored ABSOLUTE
    (expanded), never as the literal '~/...' string."""
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    monkeypatch.setenv("HOME", str(tmp_path))

    tool = BriefTool()
    tool.db = db
    tool.session_id = "s1"

    res = await tool.run(BriefArgs(text="Test brief.", project_dir="~/foo/bar"))

    assert res["ok"] is True
    expected = os.path.join(str(tmp_path), "foo", "bar")
    assert res["project_dir"] == expected
    assert os.path.isdir(expected)
    sess = await db.get_session("s1")
    assert sess["working_dir"] == expected
    assert "~" not in sess["working_dir"]
