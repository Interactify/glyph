"""Stop halts computer use at once (decision D13): the call in flight is cancelled, the driver
connection is closed, every later call in the run is refused, and the status line clears. Driven
through the REAL `Engine.request_stop`, whose stop listeners hold the controller's `halt`."""
from __future__ import annotations

import asyncio
import time

from glyph.agent.engine import Engine
from tests.backend.plugins.computer.fake_cua import ACTION_TOOLS
from tests.backend.plugins.computer.harness import Rig


def _engine(rig: Rig) -> Engine:
    eng = Engine.__new__(Engine)          # only what request_stop reads
    eng._stop_sessions = set()
    eng.approvals = rig.approvals
    eng.stop_listeners = [rig.controller.halt]
    return eng


async def test_stop_cancels_the_click_in_flight_and_closes_the_driver():
    rig = Rig()
    try:
        eng = _engine(rig)
        tool = rig.tool("s1")
        assert (await rig.open(tool, "Calculator"))["ok"]
        await rig.call(tool, action="look")
        rig.state.click_delay = 10
        mgr = rig.managers[-1]
        task = asyncio.create_task(rig.call(tool, action="click", element=3))
        await asyncio.sleep(0.1)
        t0 = time.monotonic()
        eng.request_stop("s1")
        async with asyncio.timeout(1):
            res = await task
        assert time.monotonic() - t0 < 1
        assert res["ok"] is False and "Stopped" in res["error"]
        assert rig.of("computer_status")[-1]["app"] == ""
        async with asyncio.timeout(5):
            while any(s["state"] == "connected" for s in mgr.status()):
                await asyncio.sleep(0.01)
        n = len([c for c in rig.state.calls if c[0] in ACTION_TOOLS])
        res = await rig.call(tool, action="look")
        assert res["ok"] is False and "Stopped" in res["error"]
        assert len([c for c in rig.state.calls if c[0] in ACTION_TOOLS]) == n
        assert rig.controller.operating() == []
    finally:
        await rig.close()


async def test_stop_while_the_card_waits_resolves_it_no_and_launches_nothing():
    rig = Rig()
    try:
        for a in rig.state.apps:
            if a.name == "Calculator":
                a.running = False
        eng = _engine(rig)
        tool = rig.tool("s1")
        task = asyncio.create_task(rig.call(tool, action="open", app="Calculator"))
        async with asyncio.timeout(5):
            while not rig.of("app_access_requested"):
                await asyncio.sleep(0.01)
        eng.request_stop("s1")
        async with asyncio.timeout(1):
            res = await task
        assert res["ok"] is False
        assert "did not allow" in res["error"] or "Stopped" in res["error"]
        assert not any(c[0] == "launch_app" for c in rig.state.calls)
    finally:
        await rig.close()


async def test_a_new_run_of_the_session_is_not_left_halted():
    """A Stop pressed on an idle session must not refuse the NEXT run's calls: binding a new run
    clears it, as the end of a run does."""
    rig = Rig()
    try:
        rig.controller.halt("s1")
        tool = rig.tool("s1")                  # a new run binds the tool
        res = await rig.open(tool, "Calculator")
        assert res["ok"], res
    finally:
        await rig.close()
