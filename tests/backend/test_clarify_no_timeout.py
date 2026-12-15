"""A question for the user must not expire.

Every tool call is bounded by TOOL_TIMEOUT (180s) so a hung subprocess can't stall a run. But `clarify`
blocks on a PERSON, and 180 seconds is nothing when they're in a meeting. Timing it out doesn't rescue
anything either: the answer is still missing, so the model carries on with a guess — the worst of both
outcomes. Reported by the user: "den skal bruge mit svar, men når jeg er optaget så kan jeg ikke svare.
Men jeg svarer jo så snart jeg har tid."
"""
import asyncio

import pytest
from pydantic import BaseModel

from glyph import config as _config
from glyph.agent.loop import _dispatch
from glyph.tools.base import Tool, ToolRegistry


class _Args(BaseModel):
    pass


class _Slow(Tool):
    name = "slow"
    description = "a slow machine tool"
    args_model = _Args

    async def run(self, args):
        await asyncio.sleep(0.2)
        return {"ok": True}


class _SlowHuman(_Slow):
    name = "slow_human"
    description = "a tool that waits for a person"
    waits_for_human = True


class _Call:
    def __init__(self, name):
        self.name, self.arguments, self.id = name, "{}", "c1"


@pytest.fixture
def tiny_timeout(monkeypatch):
    monkeypatch.setattr(_config, "TOOL_TIMEOUT", 0.05)


async def test_an_ordinary_tool_still_times_out(tiny_timeout):
    """The guard against a hung subprocess must stay in place for normal tools."""
    res = await _dispatch(ToolRegistry([_Slow()]), _Call("slow"))
    assert res["ok"] is False and "timed out" in res["error"]


async def test_a_tool_waiting_on_a_person_does_not(tiny_timeout):
    res = await _dispatch(ToolRegistry([_SlowHuman()]), _Call("slow_human"))
    assert res == {"ok": True}                    # waited past the timeout and returned the answer


def test_clarify_declares_that_it_waits_for_a_human():
    from glyph.builtin.tools import ClarifyTool
    assert ClarifyTool.waits_for_human is True


def test_tools_are_bounded_by_default():
    """Opt-in only — a new tool doesn't accidentally become unkillable."""
    assert Tool.waits_for_human is False
    from glyph.builtin.tools import EscalateTool
    assert EscalateTool.waits_for_human is False   # escalate notifies and returns; it doesn't block
