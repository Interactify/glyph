"""Single clean `plan` tool for reading and updating a session's Living Plan."""
from __future__ import annotations

from typing import Any, Callable, Literal

from pydantic import BaseModel, Field

from glyph.knowledge.living_plan import (
    LivingPlan,
    LivingPlanStore,
    apply_milestone_update,
    apply_task_update,
    render_markdown,
    sanitize_plan,
)
from glyph.tools.base import Tool


class PlanTaskInput(BaseModel):
    id: str = Field("", description="Short slug id (e.g. 'm1-scaffold'). Auto-generated if omitted.")
    title: str = Field(..., description="Short imperative title of the task.")
    status: Literal["todo", "in_progress", "done", "skipped"] = "todo"
    notes: str = Field("", description="Optional brief details, file targets, or outcome.")


class PlanMilestoneInput(BaseModel):
    id: str = Field("", description="Short id (e.g. 'm1', 'm2'). Auto-generated if omitted.")
    title: str = Field(..., description="Vertical-slice milestone goal in one line.")
    verify: str = Field(
        "",
        description="Concrete verification check (both working behavior AND visible/UX craft where applicable — never settle for placeholders).",
    )
    status: Literal["todo", "in_progress", "done"] = "todo"
    tasks: list[PlanTaskInput] = Field(
        default_factory=list,
        description="2–5 cohesive tasks grouped by real ownership — populate ONLY for the active milestone; leave empty for future milestones.",
    )


class PlanArgs(BaseModel):
    action: Literal["read", "set", "update_milestone", "update_task"] = Field(
        ...,
        description=(
            "'read' to inspect the current plan; "
            "'set' to create/replace the plan (goal + vertical-slice milestones + M1 tasks); "
            "'update_milestone' to break down the next milestone's tasks from real code or mark a milestone done; "
            "'update_task' to update a task's status/notes honestly or add a newly discovered task."
        ),
    )
    goal: str | None = Field(
        None,
        description="For 'set': 2–4 sentence goal, key technical choices, and visual/craft standard (art direction, rendering/asset approach, quality bar).",
    )
    out_of_scope: list[str] | None = Field(
        None,
        description="For 'set': explicit non-goals (never put visual craft or user-requested assets here).",
    )
    milestones: list[PlanMilestoneInput] | None = Field(None, description="For 'set': 3–5 vertical-slice milestones.")
    milestone_id: str | None = Field(None, description="For 'update_milestone' or 'update_task'.")
    task_id: str | None = Field(None, description="For 'update_task': existing task id or new slug to add.")
    title: str | None = Field(None, description="Optional title for 'update_milestone' or 'update_task'.")
    verify: str | None = Field(None, description="Optional verification check for 'update_milestone'.")
    status: str | None = Field(None, description="Status for 'update_milestone' (todo|in_progress|done) or 'update_task' (todo|in_progress|done|skipped).")
    notes: str | None = Field(None, description="Optional notes/outcome for 'update_task'.")
    tasks: list[PlanTaskInput] | None = Field(None, description="For 'update_milestone': tasks for this milestone.")


class PlanTool(Tool):
    name = "plan"
    description = (
        "Read or update this session's Living Plan (goal + visual/craft bar, 3–5 vertical-slice "
        "milestones, and 2–5 cohesive tasks for the active milestone). Use 'set' in Plan mode to "
        "draft the rolling-wave plan (real craft from Milestone 1, never placeholder-first; tasks "
        "ONLY for Milestone 1). During build, use 'update_task' honestly (never mark a placeholder "
        "fallback or skipped deliverable 'done') and 'update_milestone' to mark verified milestones "
        "done and break down the next milestone from real code on disk."
    )
    args_model = PlanArgs

    def __init__(self) -> None:
        self.session_id: str = ""
        self.plan_base: str = ""
        self.work_dir: str = ""
        self.in_plan_mode: bool = False
        self.on_change: Callable[[LivingPlan], None] | None = None

    def _store(self) -> LivingPlanStore:
        return LivingPlanStore(self.plan_base)

    def _notify(self, plan: LivingPlan) -> None:
        if self.on_change is not None:
            try:
                self.on_change(plan)
            except Exception:  # noqa: BLE001
                pass

    async def run(self, args: PlanArgs) -> dict[str, Any]:
        if not self.session_id or not self.plan_base:
            return {"ok": False, "error": "plan tool is not configured for this session"}
        store = self._store()

        if args.action == "read":
            cur = store.load(self.session_id)
            if cur is None:
                return {"ok": True, "exists": False, "markdown": "(no plan yet)"}
            return {"ok": True, "exists": True, "plan": cur.to_dict(), "markdown": render_markdown(cur)}

        if args.action == "set":
            if not args.milestones:
                return {"ok": False, "error": "'set' requires at least one milestone in `milestones`"}
            prev = store.load(self.session_id)
            approved = False if self.in_plan_mode else (prev.approved if prev else False)
            pause = prev.pause_between_milestones if prev else False
            raw_ms = [m.model_dump() for m in args.milestones]
            plan = sanitize_plan(
                goal=args.goal if args.goal is not None else (prev.goal if prev else ""),
                milestones=raw_ms,
                out_of_scope=args.out_of_scope if args.out_of_scope is not None else (prev.out_of_scope if prev else []),
                approved=approved,
                pause_between_milestones=pause,
            )
            store.save(self.session_id, plan, work_dir=self.work_dir)
            self._notify(plan)
            return {
                "ok": True,
                "message": f"Plan saved ({len(plan.milestones)} milestones, {plan.to_dict()['stats']['tasks_total']} tasks).",
                "plan": plan.to_dict(),
                "markdown": render_markdown(plan),
            }

        cur = store.load(self.session_id)
        if cur is None:
            return {"ok": False, "error": "No plan exists yet — call plan(action='set', ...) first."}

        if args.action == "update_milestone":
            if not args.milestone_id:
                return {"ok": False, "error": "'update_milestone' requires `milestone_id`"}
            raw_tasks = [t.model_dump() for t in args.tasks] if args.tasks is not None else None
            plan, msg = apply_milestone_update(
                cur,
                args.milestone_id,
                title=args.title,
                verify=args.verify,
                status=args.status,
                tasks=raw_tasks,
            )
            store.save(self.session_id, plan, work_dir=self.work_dir)
            self._notify(plan)
            return {"ok": True, "message": msg, "plan": plan.to_dict(), "markdown": render_markdown(plan)}

        if args.action == "update_task":
            if not args.milestone_id or not args.task_id:
                return {"ok": False, "error": "'update_task' requires `milestone_id` and `task_id`"}
            plan, msg = apply_task_update(
                cur,
                args.milestone_id,
                args.task_id,
                status=args.status,
                title=args.title,
                notes=args.notes,
            )
            store.save(self.session_id, plan, work_dir=self.work_dir)
            self._notify(plan)
            return {"ok": True, "message": msg, "plan": plan.to_dict(), "markdown": render_markdown(plan)}

        return {"ok": False, "error": f"unknown action: {args.action}"}
