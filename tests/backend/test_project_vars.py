import pytest_asyncio

from glyph.persistence.db import Database
from glyph.tools.shell import ShellTool, ShellArgs


@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    await d.create_project("p1", "P")
    try:
        yield d
    finally:
        await d.close()


async def test_project_vars_crud_and_env(db):
    await db.set_project_var("p1", "TOKEN", "abc123", secret=True)
    await db.set_project_var("p1", "BASE_URL", "http://x", secret=False)

    vars = await db.list_project_vars("p1")
    assert {v["key"] for v in vars} == {"TOKEN", "BASE_URL"}
    assert next(v for v in vars if v["key"] == "TOKEN")["secret"] == 1

    env = await db.get_project_env("p1")
    assert env == {"TOKEN": "abc123", "BASE_URL": "http://x"}

    await db.set_project_var("p1", "TOKEN", "newval", secret=True)  # upsert
    assert (await db.get_project_env("p1"))["TOKEN"] == "newval"

    await db.delete_project_var("p1", "TOKEN")
    assert "TOKEN" not in await db.get_project_env("p1")


async def test_shell_tool_uses_injected_env():
    tool = ShellTool(env={"GLYPH_SECRET_VAR": "hello-from-env"})
    res = await tool.run(ShellArgs(command="echo $GLYPH_SECRET_VAR"))
    assert "hello-from-env" in res["stdout"]
