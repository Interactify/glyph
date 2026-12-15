"""Tests for FilesTool.read_only flag (plan-mode guard)."""
import pytest
from glyph.builtin.tools import FilesTool, FilesArgs


@pytest.mark.asyncio
async def test_read_only_blocks_writes(tmp_path):
    t = FilesTool(); t.base_dir = str(tmp_path); t.read_only = True
    (tmp_path / "x.txt").write_text("hi")
    assert (await t.run(FilesArgs(action="read", path="x.txt")))["ok"] is True
    for a in ("write", "append", "edit"):
        r = await t.run(FilesArgs(action=a, path="x.txt", content="z", **({"find": "hi", "replace": "z"} if a == "edit" else {})))
        assert r["ok"] is False and "plan-mode" in r["error"]
