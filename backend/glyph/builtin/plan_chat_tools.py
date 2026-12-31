"""Planning is started, run and paced by TALKING to Glyph — no buttons. Each call carries the
person's own words, so Glyph never starts or skips on its own initiative without a line to point to.
Wired only on the main chat registry; in a sub-agent they are unavailable."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from glyph.knowledge.requirements import LedgerStore, normalise, quote_in
from glyph.tools.base import Tool

_NA = {"ok": False, "error": "planning is not available in this context"}


class PlanProjectArgs(BaseModel):
    mode: Literal["new", "rest"] = Field(..., description="new: plan a project from scratch; rest: plan what is left of an existing one.")
    quote: str = Field(..., description="The person's exact words asking for the plan.")


class PlanProjectTool(Tool):
    name = "plan_project"
    # Triggered by the person ASKING for a plan, never by the size of the work: "fix these three
    # bugs" is work to do (delegate the pieces), and `quote` must be words the person actually said.
    description = ("When the person asks for a plan of a project, a milestone or the rest of one "
                   "(mode new/rest), call this with their words instead of planning in chat. It starts "
                   "the planning flow (curious interview → living Project Spec → complete validated "
                   "task tree) — the ONE way to plan: each task runs on its own, checked and "
                   "resumable. Once the tree exists, plan_run runs it. To turn what this "
                   "conversation already agreed into a tree, fetch `plan_from_here`.")
    args_model = PlanProjectArgs
    ends_turn_on_ok = True      # the planning run is queued behind this turn

    def __init__(self):
        self.db = self.session_id = self.fallback_dir = None
        self.start_planning = None

    async def run(self, args: PlanProjectArgs) -> dict:
        if self.start_planning is None or not self.session_id:
            return _NA
        if not (args.quote or "").strip():
            return {"ok": False, "error": "quote the person's words that asked for the plan"}
        res = await self.start_planning(args.mode)
        if res.get("ok"):
            return {"ok": True, "note": ("Planning starts as soon as this reply ends, and this reply "
                                         "ends now. Tell the person the questions come one project "
                                         "area at a time.")}
        return res


def _said(quote: str, messages: list[str]) -> bool:
    """The person's words, whatever their case and line breaks — or a whole short answer ("ja"),
    which `quote_in` leaves out because two letters are found inside almost any message."""
    def bare(text: str) -> str:
        return normalise(text).strip(" .,!?")
    return quote_in(quote, messages) or (bool(bare(quote)) and any(bare(quote) == bare(m) for m in messages))


class PlanRunArgs(BaseModel):
    quote: str = Field(..., description="The person's exact words asking to run or continue the plan.")


class PlanRunTool(Tool):
    name = "plan_run"
    description = "Run the task tree (or continue it after a phase stop) when the person asks to."
    args_model = PlanRunArgs
    ends_turn_on_ok = True      # the plan's run is queued behind this turn

    def __init__(self):
        self.db = self.session_id = self.fallback_dir = None
        self.run_plan = None
        self.messages_provider = None     # async () -> the person's own messages in this session

    async def run(self, args: PlanRunArgs) -> dict:
        if self.run_plan is None or not self.session_id:
            return _NA
        if not (args.quote or "").strip():
            return {"ok": False, "error": "quote the person's words that asked to run the plan"}
        messages = await self.messages_provider() if self.messages_provider else []
        if not _said(args.quote, messages):
            return {"ok": False, "error": "quote the person's words that asked to run the plan — "
                                          "exactly as they wrote them in this conversation"}
        res = await self.run_plan(args.quote)
        if res.get("blocked"):
            msgs = [p.get("message", "") for p in (res.get("review") or {}).get("problems", [])]
            return {"ok": False, "error": "the plan does not pass review yet: " + " | ".join(msgs)[:3000]}
        if not res.get("ok") and res.get("error"):
            return {"ok": False, "error": res["error"]}
        return {"ok": bool(res.get("ok")), **({"already_queued": True} if res.get("already_queued") else {}),
                **({"note": "The plan runs as soon as this reply ends, and this reply ends now."}
                   if res.get("ok") else {})}


PLAN_FROM_HERE_TEXT = (
    "Plan the work we have agreed in this conversation. Read back over what we settled on — "
    "including any document we wrote together in this folder — and break the FIRST milestone into "
    "a task tree. Do not build anything yet.")


class PlanFromHereArgs(BaseModel):
    quote: str = Field(..., description="The person's exact words asking for a plan of what you agreed.")


class PlanFromHereTool(Tool):
    name = "plan_from_here"
    description = ("Turn what this conversation agreed into a task tree, without building anything "
                   "yet. Use when the person asks for the work you discussed to be planned.")
    args_model = PlanFromHereArgs
    ends_turn_on_ok = True      # the plan-task run is queued behind this turn

    def __init__(self):
        self.db = self.session_id = self.fallback_dir = None
        self.start_plan_task = None

    async def run(self, args: PlanFromHereArgs) -> dict:
        if self.start_plan_task is None or not self.session_id:
            return _NA
        if not (args.quote or "").strip():
            return {"ok": False, "error": "quote the person's words that asked for the plan"}
        res = await self.start_plan_task(PLAN_FROM_HERE_TEXT, "plan-task")
        if not res.get("ok"):
            return res
        # Say where it lands. The removed button's toast did ("Writing the plan — it appears in the
        # Plan tab."), and a bare `{"ok": true}` leaves the person with no idea where to look for
        # the thing they just asked for. And say WHEN: the run is queued behind this turn. "When it
        # is ready" read as "wait for it", and 23d42 polled with `sleep` for three minutes.
        return {**res, "note": ("The plan is written as soon as this reply ends, and this reply "
                                "ends now; it appears in the Plan tab, offered to run.")}


class KeepJourneyArgs(BaseModel):
    quote: str = Field(..., description="The person's exact words agreeing to keep the journey.")


class KeepJourneyTool(Tool):
    name = "keep_journey"
    description = ("Save the browser steps this session just took as a repeatable journey, in the "
                   "project's own .glyph/journeys/ where Run journeys finds it. Use after the "
                   "person accepts the offer to keep a journey — never on your own initiative.")
    args_model = KeepJourneyArgs

    def __init__(self):
        self.db = self.session_id = self.fallback_dir = None
        self.accept_journey = None

    async def run(self, args: KeepJourneyArgs) -> dict:
        if self.accept_journey is None or not self.session_id:
            return _NA
        if not (args.quote or "").strip():
            return {"ok": False, "error": "quote the person's words that accepted the offer"}
        return await self.accept_journey()


class SetPhaseStopsArgs(BaseModel):
    on: bool
    quote: str = Field(..., description="The person's exact words.")


class SetPhaseStopsTool(Tool):
    name = "set_phase_stops"
    description = ("Turn the stop after each plan phase on or off for this session, when the person "
                   "asks. To run the rest without stops: on=false, then plan_run.")
    args_model = SetPhaseStopsArgs

    def __init__(self):
        self.db = self.session_id = self.fallback_dir = None

    async def run(self, args: SetPhaseStopsArgs) -> dict:
        if not self.fallback_dir or not self.session_id:
            return _NA
        if not (args.quote or "").strip():
            return {"ok": False, "error": "quote the person's words"}
        from glyph.knowledge.project_spec import SpecStore
        ss = SpecStore(self.fallback_dir)
        if ss.exists(self.session_id):
            spec = ss.load(self.session_id)
            spec.phase_stops = bool(args.on)
            ss.save(self.session_id, spec)
            return {"ok": True, "phase_stops": spec.phase_stops}
        ls = LedgerStore(self.fallback_dir)
        if not ls.exists(self.session_id):
            return {"ok": False, "error": "this session has no full-project plan"}
        led = ls.load(self.session_id)
        led.phase_stops = bool(args.on)
        ls.save(self.session_id, led)
        return {"ok": True, "phase_stops": led.phase_stops}
