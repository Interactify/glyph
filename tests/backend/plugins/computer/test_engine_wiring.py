"""The engine's side: the stop and end-of-run listeners, and how a run binds the tool."""
from __future__ import annotations

import asyncio

import pytest

from glyph.agent.engine import Engine
from glyph.tools.base import ToolRegistry
from tests.backend.plugins.computer.harness import Rig, settled


def _bare_engine(rig: Rig | None = None) -> Engine:
    eng = Engine.__new__(Engine)
    eng._stop_sessions = set()
    eng.approvals = rig.approvals if rig else None
    eng.stop_listeners = []
    eng.end_listeners = []
    return eng


async def test_end_of_run_releases_the_lease_before_any_other_teardown(monkeypatch):
    rig = Rig()
    try:
        eng = _bare_engine(rig)
        eng.end_listeners.append(rig.controller.release)
        seen_at_browser_close: list = []

        async def close_browsers(self):
            seen_at_browser_close.append((list(rig.controller.operating()),
                                          [e["app"] for e in rig.of("computer_status")]))
        monkeypatch.setattr(Engine, "_close_run_browsers", close_browsers)
        tool = rig.tool("s1")
        assert (await rig.open(tool, "Calculator"))["ok"]
        await Engine._end_of_run(eng, "s1")
        assert seen_at_browser_close == [([], ["Calculator", ""])]
        assert rig.controller.operating() == []
        assert ("start_session", {}) in rig.state.calls    # the connection's implicit session
    finally:
        await rig.close()


async def test_an_end_listener_that_raises_does_not_stop_the_teardown(monkeypatch):
    eng = _bare_engine()
    closed = []

    async def boom(sid):
        raise RuntimeError("listener broke")

    async def close_browsers(self):
        closed.append(True)
    monkeypatch.setattr(Engine, "_close_run_browsers", close_browsers)
    eng.end_listeners.append(boom)
    await Engine._end_of_run(eng, "s1")
    assert closed == [True]


def test_request_stop_calls_every_listener_even_when_one_raises():
    eng = _bare_engine()
    called = []

    def boom(sid):
        raise RuntimeError("x")
    eng.stop_listeners += [boom, lambda sid: called.append(sid)]
    eng.request_stop("s9")
    assert called == ["s9"]
    assert "s9" in eng._stop_sessions


def test_a_real_engine_has_the_listener_lists():
    from glyph.knowledge.store import KnowledgeStore
    eng = Engine(db=None, llm_factory=lambda m=None: None, registry_factory=lambda **k: None,
                 store_factory=lambda pid: None, broadcast=lambda e: None)
    assert eng.stop_listeners == [] and eng.end_listeners == []


@pytest.mark.parametrize("unattended, auto, kind, expect_card", [
    (False, False, "normal", True),
    (False, True, "normal", True),      # D7: auto-approve does not grant app access
    (True, False, "normal", False),
    (False, False, "scheduled", False),
])
async def test_the_run_binds_the_tool_from_the_engines_own_state(unattended, auto, kind, expect_card):
    from glyph.plugins.computer.tool import ComputerTool
    rig = Rig()
    try:
        eng = _bare_engine(rig)
        eng._unattended = {"s1"} if unattended else set()
        eng._auto_approve = {"s1"} if auto else set()
        eng._llm_settings = {"browser_vision": True}
        tool = ComputerTool(rig.controller)
        reg = ToolRegistry([tool])
        eng._wire_computer(reg, session_id="s1", kind=kind, emit=rig.emit_for("s1"))
        task = asyncio.create_task(rig.call(tool, action="open", app="Calculator"))
        await settled(rig, task)
        assert bool(rig.of("app_access_requested")) is expect_card
        if expect_card:
            assert not task.done()
            rig.approvals.deny_session("s1")
        else:
            assert rig.of("notice")[0]["message"].startswith("⛔ refused to operate an app")
        assert (await task)["ok"] is False
    finally:
        await rig.close()


async def test_the_bound_tool_reads_vision_from_the_live_settings():
    from glyph.plugins.computer.tool import ComputerTool
    rig = Rig()
    try:
        eng = _bare_engine(rig)
        eng._unattended, eng._auto_approve = set(), set()
        settings = {"browser_vision": False}
        eng._llm_settings = settings
        tool = ComputerTool(rig.controller)
        eng._wire_computer(ToolRegistry([tool]), session_id="s1", kind="normal",
                           emit=rig.emit_for("s1"))
        assert (await rig.open(tool, "Calculator"))["ok"]
        assert "preview_b64" in await rig.call(tool, action="look")
        settings["browser_vision"] = True
        assert "screenshot_b64" in await rig.call(tool, action="look")
    finally:
        await rig.close()


def test_a_registry_without_the_tool_is_left_alone():
    eng = _bare_engine()
    eng._wire_computer(ToolRegistry([]), session_id="s1", kind="normal", emit=lambda e: None)
