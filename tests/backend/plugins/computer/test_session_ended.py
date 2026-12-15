"""The driver ends a connection's implicit session after it sits idle (its idle TTL). 22/10: a long
stretch of shell and review work, then `open Safari` answered "session 'mcp-…' has ended; tool call
'list_apps' was rejected" — and so did every call after it, because Glyph kept the dead connection.
A rejected call never ran, so the controller reconnects once and sends it again."""
from __future__ import annotations

import pytest

from tests.backend.plugins.computer.fake_cua import ACTION_TOOLS
from tests.backend.plugins.computer.harness import Rig


@pytest.fixture
async def rig():
    r = Rig()
    try:
        yield r
    finally:
        await r.close()


def _clicks(rig):
    return [c for c in rig.state.calls if c[0] == "click"]


async def test_an_ended_session_is_replaced_and_the_call_goes_through(rig):
    tool = rig.tool("s1")
    assert (await rig.open(tool, "Calculator"))["ok"]
    assert (await rig.call(tool, action="look"))["ok"]
    rig.state.end_session()
    res = await rig.call(tool, action="look")
    assert res["ok"], res
    assert len(rig.managers) == 2                  # a new connection, a new implicit session


async def test_open_after_the_session_ended_works(rig):
    tool = rig.tool("s1")
    assert (await rig.open(tool, "Calculator"))["ok"]
    rig.state.end_session()
    res = await rig.call(tool, action="open", app="Calculator")
    assert res["ok"], res


async def test_the_action_is_sent_once(rig):
    tool = rig.tool("s1")
    assert (await rig.open(tool, "Calculator"))["ok"]
    assert (await rig.call(tool, action="look"))["ok"]
    rig.state.end_session()
    res = await rig.call(tool, action="click", element=3)
    # the look's snapshot belonged to the old session; whatever the driver says, it says once
    assert len(_clicks(rig)) <= 1, res


async def test_a_session_that_ends_again_is_reported_not_retried_forever(rig):
    tool = rig.tool("s1")
    assert (await rig.open(tool, "Calculator"))["ok"]
    rig.state.every_session_ends = True
    rig.state.end_session()
    res = await rig.call(tool, action="look")
    assert res["ok"] is False and "has ended" in res["error"]
    assert len(rig.managers) == 2                  # one reconnect, then the truth
    assert [c for c in rig.state.calls if c[0] in ACTION_TOOLS and c[0] != "launch_app"] == []
