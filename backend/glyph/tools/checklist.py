"""Checklist tool — the agent's own to-do list for the task in front of it.

The agent calls `checklist(steps=[...])` to lay out what it is about to do, then ticks one step off
at a time with `checklist(done=i)`. The UI renders the list from this tool's result, highlighting
the active step. (Doing one step at a time keeps a local model focused — sub-agents use it on almost
every task.)

It used to be called `plan`, beside a `propose_plan` tool and the task tree — three things a model
could reach for when asked to plan, and the two small ones won when the task tree was what was
meant. It is not a plan: nothing is stored, checked or resumed. Planning work is the task tree.
"""
from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field, field_validator

from glyph.tools.base import Tool


def _coerce_steps(v):
    """Models often send steps as a list of DICTS ({'step': '…'} / {'text': '…'}) instead of a
    list of strings — accept that and flatten each item to a readable string instead of failing."""
    if not isinstance(v, list):
        return v
    out = []
    for item in v:
        if isinstance(item, str):
            out.append(item)
        elif isinstance(item, dict):
            picked = next((item[k] for k in ("step", "text", "description", "title", "name", "value")
                           if isinstance(item.get(k), str)), None)
            if picked is None:
                strs = [str(x) for x in item.values() if isinstance(x, (str, int, float))]
                picked = " — ".join(strs) if strs else str(item)
            out.append(picked)
        else:
            out.append(str(item))
    return out


class ChecklistArgs(BaseModel):
    steps: Optional[list[str]] = Field(
        default=None, description="Set/replace your checklist with this ordered list of steps."
    )
    done: Optional[int] = Field(
        default=None, description="Tick off the step at this index (advances the active step)."
    )

    @field_validator("steps", mode="before")
    @classmethod
    def _coerce(cls, v):
        return _coerce_steps(v)


class ChecklistTool(Tool):
    name = "checklist"
    description = (
        "Your own to-do list for the task you are doing right now. Pass 'steps' to write it, or "
        "'done' with a step index when you finish one. Work through it ONE step at a time. This is "
        "not a plan: it is not saved, checked or resumed. To plan work for later or across several "
        "tasks, write a task tree with task_write."
    )
    args_model = ChecklistArgs

    def __init__(self):
        self.steps: list[dict] = []

    def _activate_next(self) -> None:
        for s in self.steps:
            if s["status"] == "pending":
                s["status"] = "active"
                return

    async def run(self, args: ChecklistArgs) -> dict:
        if args.steps is not None:
            self.steps = [{"text": t, "status": "pending"} for t in args.steps]
            if self.steps:
                self.steps[0]["status"] = "active"
        if args.done is not None and 0 <= args.done < len(self.steps):
            self.steps[args.done]["status"] = "done"
            if not any(s["status"] == "active" for s in self.steps):
                self._activate_next()
        active = next((i for i, s in enumerate(self.steps) if s["status"] == "active"), None)
        done_n = sum(1 for s in self.steps if s["status"] == "done")
        return {
            "ok": True,
            # A copy of each step, as it is NOW. The live dicts change with every later call, and a
            # result is written to the database at a later flush: 142 of 229 saved checklist rows
            # showed ticks from calls made after them.
            "steps": [dict(s) for s in self.steps],
            "active": active,
            "summary": f"{done_n}/{len(self.steps)} steps",
        }
