"""`learn` tool — lets the employee save a reusable procedure it just worked out.

The in-the-moment counterpart to `remember`: where `remember` stores a durable
*rule* the user gave you, `learn` stores a *skill* (a step-by-step how-to) you
discovered while working a task — so you can reuse it next time and improve over
time. Saved skills live in the knowledge store and are injected into future tasks
(via KnowledgeStore.render_context).
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from glyph.knowledge.models import Skill
from glyph.tools.base import Tool


class LearnArgs(BaseModel):
    name: str = Field(..., description="Short skill name, e.g. 'find-train-times'.")
    instructions: str = Field(
        ...,
        description="The step-by-step procedure to follow next time (the skill body).",
    )
    when: str = Field(
        default="",
        description="Optional one-line description of when this skill applies.",
    )
    scope: Literal["project", "global"] = Field(
        default="project",
        description="'project' = this project; 'global' = all projects.",
    )


class LearnTool(Tool):
    name = "learn"
    description = (
        "Save a reusable procedure you just worked out as a skill, so you can reuse it "
        "next time and get better over time. Call this WHEN YOU DISCOVER a repeatable "
        "how-to worth keeping (e.g. the exact steps to look up train times, deploy a "
        "site, or query an API). Distinct from `remember`, which is for durable rules the "
        "USER gave you — `learn` is for procedures YOU figured out."
    )
    args_model = LearnArgs

    def __init__(self, store=None):
        self.store = store

    async def run(self, args: LearnArgs) -> dict:
        if self.store is None:
            return {"ok": False, "error": "no knowledge store available"}
        skill = Skill(
            name=args.name,
            description=(args.when or args.name),
            body=args.instructions,
            tier=args.scope,
            origin="agent",
        )
        self.store.save_skill(skill)
        return {"ok": True, "learned": args.name, "scope": args.scope}
