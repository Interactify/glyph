# tests/backend/test_scope_tools.py
import pytest
from glyph.knowledge.scope import SCOPE_DIMENSIONS
from glyph.builtin.tools import (ScopeSetTool, ScopeSetArgs, ScopeSkipTool, ScopeSkipArgs,
                                 ScopeStatusTool, ScopeStatusArgs)


class _FakeDB:
    def __init__(self, working_dir=""): self._wd = working_dir
    async def get_session(self, sid): return {"id": sid, "working_dir": self._wd}


def _wire(tool, fallback_dir, working_dir=""):
    tool.db = _FakeDB(working_dir)
    tool.session_id = "s1"
    tool.fallback_dir = fallback_dir
    return tool


async def test_scope_set_then_status(tmp_path):
    set_t = _wire(ScopeSetTool(), str(tmp_path / "g"))
    await set_t.run(ScopeSetArgs(dimension="purpose", value="build a site"))
    res = await _wire(ScopeStatusTool(), str(tmp_path / "g")).run(ScopeStatusArgs())
    assert any(c["key"] == "purpose" and c["value"] == "build a site" for c in res["covered"])
    assert res["complete"] is False


async def test_scope_complete_after_all(tmp_path):
    for k, _ in SCOPE_DIMENSIONS:
        await _wire(ScopeSetTool(), str(tmp_path / "g")).run(ScopeSetArgs(dimension=k, value="x"))
    res = await _wire(ScopeStatusTool(), str(tmp_path / "g")).run(ScopeStatusArgs())
    assert res["complete"] is True


async def test_scope_skip_counts_as_covered(tmp_path):
    """scope_skip with a reason counts the dimension as covered."""
    for k, _ in SCOPE_DIMENSIONS:
        await _wire(ScopeSetTool(), str(tmp_path / "g")).run(ScopeSetArgs(dimension=k, value="x"))
    # Override design with a skip
    res = await _wire(ScopeSkipTool(), str(tmp_path / "g")).run(
        ScopeSkipArgs(dimension="design", reason="ikke relevant"))
    assert res["ok"] is True
    status = await _wire(ScopeStatusTool(), str(tmp_path / "g")).run(ScopeStatusArgs())
    assert status["complete"] is True


async def test_scope_set_rejects_unknown_dimension(tmp_path):
    res = await _wire(ScopeSetTool(), str(tmp_path / "g")).run(
        ScopeSetArgs(dimension="ukendt_dimension", value="x"))
    assert res["ok"] is False and "unknown dimension" in res["error"]


async def test_scope_skip_rejects_unknown_dimension(tmp_path):
    res = await _wire(ScopeSkipTool(), str(tmp_path / "g")).run(
        ScopeSkipArgs(dimension="ukendt", reason="n/a"))
    assert res["ok"] is False


async def test_scope_status_returns_ok_true(tmp_path):
    res = await _wire(ScopeStatusTool(), str(tmp_path / "g")).run(ScopeStatusArgs())
    assert res["ok"] is True
    assert "covered" in res and "missing" in res and "complete" in res


async def test_scope_set_no_store_returns_error():
    """Without db/session_id the tool returns an error, not an exception."""
    t = ScopeSetTool()
    res = await t.run(ScopeSetArgs(dimension="purpose", value="x"))
    assert res["ok"] is False


async def test_scope_set_emits_scope_updated(tmp_path):
    from glyph.builtin.tools import ScopeSetTool, ScopeSetArgs
    tool = _wire(ScopeSetTool(), str(tmp_path / "g"))
    emitted = []
    tool.emit = lambda e: emitted.append(e.type)
    await tool.run(ScopeSetArgs(dimension="purpose", value="x"))
    assert emitted == ["scope_updated"]


async def test_scope_skip_emits_scope_updated(tmp_path):
    from glyph.builtin.tools import ScopeSkipTool, ScopeSkipArgs
    tool = _wire(ScopeSkipTool(), str(tmp_path / "g"))
    emitted = []
    tool.emit = lambda e: emitted.append(e.type)
    await tool.run(ScopeSkipArgs(dimension="design", reason="ikke relevant"))
    assert emitted == ["scope_updated"]
