"""A rhythm is set by TALKING to Glyph ("look for ideas every Monday morning") — no form to fill in.

`set_rhythm` carries the person's own words, checked in code against what they actually wrote in
this conversation, and parses them in code (knowledge/rhythm.py): a model never invents a schedule.
Words that name no frequency come back with what is missing, for the model to ask in the person's
words. Wired only on the main chat registry; in a sub-agent it is unavailable.
"""
from __future__ import annotations

import time
import uuid
from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, Field

from glyph.knowledge.requirements import quote_in
from glyph.tools.base import Tool

_NA = {"ok": False, "error": "setting a rhythm is not available in this context"}


class SetRhythmArgs(BaseModel):
    quote: str = Field(..., description="The person's exact words that set (or remove) the rhythm, "
                                        "e.g. 'look for ideas every Monday morning'.")
    work: str = Field(default="task", description="What the rhythm runs: 'task' (the task_text).")
    task_text: str = Field(default="", description="The task to run each time, self-contained.")
    action: Literal["set", "remove"] = Field(default="set")
    id: str = Field(default="", description="action=remove: the rhythm's id.")


class SetRhythmTool(Tool):
    name = "set_rhythm"
    description = ("When the person asks for something to happen on a schedule in their own words "
                   "(\"every Monday morning\", \"hver fredag kl. 16\"), call this with their words. "
                   "Glyph parses the schedule itself; if the words do not say how often, it tells you "
                   "what to ask. Also removes a rhythm when the person asks.")
    args_model = SetRhythmArgs

    def __init__(self):
        self.db = None
        self.session_id = ""
        self.project_id = ""
        self.messages_provider = None     # async () -> the person's own messages in this session
        self.tz = None                    # () -> IANA zone; default knowledge.rhythm.local_tz

    async def _said(self, quote: str) -> bool:
        if self.messages_provider is None:
            return False
        return quote_in(quote, await self.messages_provider())

    async def run(self, args: SetRhythmArgs) -> dict:
        if self.db is None or not self.session_id or not self.project_id:
            return _NA
        quote = (args.quote or "").strip()
        if not quote or not await self._said(quote):
            return {"ok": False, "error": "quote the person's words that set the rhythm — exactly as "
                                          "they wrote them in this conversation"}
        if args.action == "remove":
            return await self._remove(args.id)
        from glyph.agent.scheduler import WORK_RUNS
        from glyph.knowledge.rhythm import (Unparsed, local_time, local_tz, next_fire, next_fires,
                                            parse_rhythm)
        work = (args.work or "task").strip()
        if work not in WORK_RUNS:
            return {"ok": False, "error": f"work must be one of: {', '.join(WORK_RUNS)}"}
        task_text = (args.task_text or "").strip()
        if work == "task" and not task_text:
            return {"ok": False, "error": "say what task to run each time (task_text)"}
        tz = (self.tz or local_tz)()
        r = parse_rhythm(quote, tz=tz)
        if isinstance(r, Unparsed):
            return {"ok": False, "missing": r.missing,
                    "note": f"ask the person {r.missing}, in their words; never invent a schedule"}
        now = time.time()
        cid = uuid.uuid4().hex
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        await self.db.create_cron(cid, self.project_id, task_text, r.every_seconds, next_fire(r, now),
                                  words=quote, schedule_json=r.to_json(), work=work,
                                  source=f"said in {self.session_id} on {today}")
        return {"ok": True, "id": cid, "describe": r.describe(),
                "next_runs": [local_time(t, r.tz) for t in next_fires(r, now)],
                "assumed": list(r.assumed)}

    async def _remove(self, cid: str) -> dict:
        cron = await self.db.get_cron((cid or "").strip()) if cid else None
        if cron is None or cron["project_id"] != self.project_id:
            rows = await self.db.list_crons(self.project_id)
            listed = [{"id": c["id"], "words": c.get("words") or "", "task": c["task_text"]} for c in rows]
            return {"ok": False, "error": "no such rhythm in this project; pass one of these ids",
                    "rhythms": listed}
        await self.db.delete_cron(cron["id"])
        return {"ok": True, "removed": cron["id"], "words": cron.get("words") or ""}
