"""`remember` tool — lets the user give the employee a standing rule/preference.

When the user says "remember to…", "always…", "fra nu af…", the model calls this
to save the rule. Saved rules live in the knowledge store's memory and are injected
into every future task (via KnowledgeStore.render_context), so the employee follows
them next time — no automatic reflection needed.
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from glyph.tools.base import Tool


class RememberArgs(BaseModel):
    rule: str = Field(..., description="The rule, in the person's words.")
    scope: Literal["project", "global"] = Field(default="project", description="global = all projects.")


class RememberTool(Tool):
    name = "remember"
    # Shown in every plain chat (the top-level core), so it pays for itself in every prompt: the
    # trigger and nothing else.
    description = ("Save a rule every future task follows. Use it when the person tells you to "
                   "remember something, or always/never to do something.")
    args_model = RememberArgs

    def __init__(self, store=None):
        self.store = store

    async def run(self, args: RememberArgs) -> dict:
        if self.store is None:
            return {"ok": False, "error": "no memory store available"}
        if not self.store.append_memory(args.rule, args.scope):
            # Never read as saved: the model would tell the person "I'll remember that".
            return {"ok": False, "error": "project memory is off for this project — nothing was saved. "
                                          "Tell the person; do not save it with scope=global instead "
                                          "unless they asked for it to apply to every project."}
        return {"ok": True, "remembered": args.rule, "scope": args.scope}
