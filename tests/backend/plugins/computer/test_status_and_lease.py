"""`● operating <App>` is true only while a driver session for that app is live in that
conversation; one conversation operates at a time (decision D8)."""
from __future__ import annotations

import pytest

from tests.backend.plugins.computer.harness import Rig


@pytest.fixture
async def rig():
    r = Rig()
    try:
        yield r
    finally:
        await r.close()


async def test_the_status_follows_open_and_done(rig):
    tool = rig.tool("s1")
    assert rig.of("computer_status") == []
    assert (await rig.open(tool, "Calculator"))["ok"]
    assert [e["app"] for e in rig.of("computer_status")] == ["Calculator"]
    assert rig.controller.operating() == [{"session_id": "s1", "app": "Calculator"}]
    res = await rig.call(tool, action="done")
    assert res["ok"]
    assert [e["app"] for e in rig.of("computer_status")] == ["Calculator", ""]
    assert rig.controller.operating() == []
    # the grant stays: acting again takes the lease back and says so, with no new card
    assert (await rig.call(tool, action="look"))["ok"]
    assert [e["app"] for e in rig.of("computer_status")] == ["Calculator", "", "Calculator"]
    assert len(rig.of("app_access_requested")) == 1


async def test_another_conversation_is_refused_while_one_operates(rig):
    a = rig.tool("A")
    assert (await rig.open(a, "Calculator"))["ok"]
    b = rig.tool("B")
    res = await rig.call(b, action="open", app="Notes")
    assert res["ok"] is False
    assert res["error"] == "Glyph is operating Calculator in another conversation"
    assert rig.of("app_access_requested", "B") == []          # no card for B while A operates
    await rig.controller.release("A")
    assert rig.of("computer_status", "A")[-1]["app"] == ""
    assert (await rig.open(b, "Notes"))["ok"]                  # its own card
    assert len(rig.of("app_access_requested", "B")) == 1
    assert rig.of("computer_status", "B")[-1]["app"] == "Notes"


async def test_release_of_a_session_that_never_operated_says_nothing(rig):
    await rig.controller.release("nobody")
    assert rig.events == []
