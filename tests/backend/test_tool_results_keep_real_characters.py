"""A tool result reaches the model with the characters the file holds, not their JSON escapes.

The incident (24/10): DeepSeek-V4.1-Flash read REMEDIATION_PLAN.md through the native tool path,
where `json.dumps(result)` turned "tændte" into `t\\u00e6ndte` and 🟡 into `\\ud83d\\udfe1`. That was
the only form it ever saw the file in, so it copied it: a grep for `p\\u00e5` that could never match,
then a Python edit whose `\\ud83d\\udfe1` became two lone surrogates — `write()` raised after
`open(p, 'w')` had already emptied the file, which sat in no repository."""
from __future__ import annotations

import json

from glyph.agent.llm import AssistantTurn, ToolCall
from glyph.agent.loop import run_agent
from glyph.builtin.tools import RecallArgs, RecallTool
from glyph.tools.base import Tool, ToolRegistry
from pydantic import BaseModel

TEXT = "Er de altid tændte? | 🟡 DELVIST | Åbent"


class _Args(BaseModel):
    pass


class _Cat(Tool):
    name = "cat"
    description = "print the plan"
    args_model = _Args

    async def run(self, args):
        return {"ok": True, "stdout": TEXT}


class _Plays:
    def __init__(self, turns):
        self.turns = list(turns)

    async def complete(self, messages, tools, **kw):
        return self.turns.pop(0) if self.turns else AssistantTurn(content="Done.", tool_calls=[])


async def test_a_native_tool_result_carries_the_real_characters():
    llm = _Plays([AssistantTurn(content="", tool_calls=[ToolCall("c1", "cat", "{}")])])
    messages = await run_agent("read it", llm, ToolRegistry([_Cat()]), lambda e: None,
                               verify_before_done=False)
    [body] = [m["content"] for m in messages if m.get("role") == "tool"]
    assert TEXT in body, body
    assert "\\u00e6" not in body and "\\ud83d" not in body
    assert json.loads(body)["stdout"] == TEXT


class _Db:
    def __init__(self, row):
        self.row = row

    async def get_tool_event(self, rid):
        return self.row


async def test_recall_from_an_earlier_run_shows_the_real_characters():
    # tool_events.result_json was written with json.dumps' default: every non-ASCII escaped.
    stored = json.dumps({"ok": True, "stdout": TEXT})
    assert "\\u00e6" in stored
    t = RecallTool()
    t.db, t.session_id = _Db({"session_id": "s1", "result_json": stored}), "s1"
    out = await t.run(RecallArgs(id="e1"))
    assert out["ok"] is True
    assert TEXT in out["content"] and "\\u00e6" not in out["content"]
