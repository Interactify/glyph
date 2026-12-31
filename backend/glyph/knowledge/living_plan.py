"""The Living Plan — a simple, rolling-wave milestone plan on disk.

Designed for Architect + Parallel Builders (e.g. GLM on Node 1 orchestrating parallel Qwen
workers on Node 2 via `delegate` in git worktrees):
- A short goal + out_of_scope
- 3–5 high-level milestones, each with a concrete verification check
- Concrete tasks ONLY for the active milestone (future milestones are broken down once earlier
  milestones land and real code exists on disk), editable at any time as reality unfolds.

Zero 28-field blueprint graphs, zero separate state-machine executors: the orchestrator reads and
updates this plan directly through the single `plan` tool, and the UI displays it live.
"""
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

TaskStatus = Literal["todo", "in_progress", "done", "skipped"]
MilestoneStatus = Literal["todo", "in_progress", "done"]

_VALID_TASK_STATUSES = frozenset({"todo", "in_progress", "done", "skipped"})
_VALID_MILESTONE_STATUSES = frozenset({"todo", "in_progress", "done"})


def _slug(text: str, fallback: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return (s[:40] if s else fallback) or fallback


def _unique_id(wanted: str, taken: set[str], fallback: str) -> str:
    base = _slug(wanted, fallback)
    if base not in taken:
        taken.add(base)
        return base
    i = 2
    while f"{base}-{i}" in taken:
        i += 1
    out = f"{base}-{i}"
    taken.add(out)
    return out


@dataclass
class PlanTask:
    id: str
    title: str
    status: TaskStatus = "todo"
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class PlanMilestone:
    id: str
    title: str
    verify: str = ""
    status: MilestoneStatus = "todo"
    tasks: list[PlanTask] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "verify": self.verify,
            "status": self.status,
            "tasks": [t.to_dict() for t in self.tasks],
        }


@dataclass
class LivingPlan:
    goal: str = ""
    out_of_scope: list[str] = field(default_factory=list)
    milestones: list[PlanMilestone] = field(default_factory=list)
    approved: bool = False
    pause_between_milestones: bool = False
    updated_at: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "goal": self.goal,
            "out_of_scope": list(self.out_of_scope),
            "milestones": [m.to_dict() for m in self.milestones],
            "approved": bool(self.approved),
            "pause_between_milestones": bool(self.pause_between_milestones),
            "updated_at": self.updated_at,
            "stats": plan_stats(self),
        }


def _clean_task_status(v: Any) -> TaskStatus:
    s = str(v or "todo").strip().lower().replace(" ", "_")
    return s if s in _VALID_TASK_STATUSES else "todo"  # type: ignore[return-value]


def _clean_milestone_status(v: Any) -> MilestoneStatus:
    s = str(v or "todo").strip().lower().replace(" ", "_")
    return s if s in _VALID_MILESTONE_STATUSES else "todo"  # type: ignore[return-value]


def _parse_tasks(raw_tasks: Any) -> list[PlanTask]:
    out: list[PlanTask] = []
    taken: set[str] = set()
    for i, item in enumerate(raw_tasks or [], 1):
        if isinstance(item, str):
            title = item.strip()
            if not title:
                continue
            tid = _unique_id(title, taken, f"t{i}")
            out.append(PlanTask(id=tid, title=title))
            continue
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        tid = _unique_id(str(item.get("id") or title), taken, f"t{i}")
        out.append(PlanTask(
            id=tid,
            title=title,
            status=_clean_task_status(item.get("status")),
            notes=str(item.get("notes") or "").strip(),
        ))
    return out


def sanitize_plan(
    goal: str,
    milestones: list[Any],
    out_of_scope: list[str] | None = None,
    *,
    approved: bool = False,
    pause_between_milestones: bool = False,
) -> LivingPlan:
    ms_out: list[PlanMilestone] = []
    taken: set[str] = set()
    for i, raw in enumerate(milestones or [], 1):
        if isinstance(raw, str):
            title = raw.strip()
            if not title:
                continue
            mid = _unique_id(f"m{i}", taken, f"m{i}")
            ms_out.append(PlanMilestone(id=mid, title=title))
            continue
        if not isinstance(raw, dict):
            continue
        title = str(raw.get("title") or "").strip()
        if not title:
            continue
        mid = _unique_id(str(raw.get("id") or f"m{i}"), taken, f"m{i}")
        tasks = _parse_tasks(raw.get("tasks"))
        status = _clean_milestone_status(raw.get("status"))
        if status == "todo" and any(t.status in ("in_progress", "done") for t in tasks):
            status = "in_progress"
        ms_out.append(PlanMilestone(
            id=mid,
            title=title,
            verify=str(raw.get("verify") or "").strip(),
            status=status,
            tasks=tasks,
        ))
    oos = [str(x).strip() for x in (out_of_scope or []) if str(x).strip()]
    return LivingPlan(
        goal=(goal or "").strip(),
        out_of_scope=oos,
        milestones=ms_out,
        approved=bool(approved),
        pause_between_milestones=bool(pause_between_milestones),
        updated_at=time.time(),
    )


def plan_from_dict(data: Any) -> LivingPlan | None:
    if not isinstance(data, dict):
        return None
    plan = sanitize_plan(
        goal=str(data.get("goal") or ""),
        milestones=data.get("milestones") or [],
        out_of_scope=data.get("out_of_scope") or [],
        approved=bool(data.get("approved", False)),
        pause_between_milestones=bool(data.get("pause_between_milestones", False)),
    )
    if data.get("updated_at"):
        try:
            plan.updated_at = float(data["updated_at"])
        except (TypeError, ValueError):
            pass
    return plan if (plan.goal or plan.milestones) else None


def plan_stats(plan: LivingPlan | None) -> dict[str, Any]:
    if plan is None or not plan.milestones:
        return {
            "milestones_total": 0,
            "milestones_done": 0,
            "tasks_total": 0,
            "tasks_done": 0,
            "active_milestone_id": None,
            "active_milestone_title": None,
            "all_done": False,
        }
    m_total = len(plan.milestones)
    m_done = sum(1 for m in plan.milestones if m.status == "done")
    active = next((m for m in plan.milestones if m.status == "in_progress"), None)
    if active is None:
        active = next((m for m in plan.milestones if m.status != "done"), None)
    # Count tasks across all planned milestones
    t_total = sum(len(m.tasks) for m in plan.milestones)
    t_done = sum(1 for m in plan.milestones for t in m.tasks if t.status in ("done", "skipped"))
    return {
        "milestones_total": m_total,
        "milestones_done": m_done,
        "tasks_total": t_total,
        "tasks_done": t_done,
        "active_milestone_id": active.id if active else None,
        "active_milestone_title": active.title if active else None,
        "all_done": m_total > 0 and m_done == m_total,
    }


def apply_task_update(
    plan: LivingPlan,
    milestone_id: str,
    task_id: str,
    *,
    status: str | None = None,
    title: str | None = None,
    notes: str | None = None,
) -> tuple[LivingPlan, str]:
    """Update a task inside `milestone_id`, or append it as a newly discovered task if absent."""
    ms = next((m for m in plan.milestones if m.id == milestone_id), None)
    if ms is None:
        return plan, f"unknown milestone '{milestone_id}'"
    task = next((t for t in ms.tasks if t.id == task_id), None)
    if task is None:
        new_title = (title or "").strip() or task_id
        taken = {t.id for t in ms.tasks}
        tid = _unique_id(task_id or new_title, taken, f"t{len(ms.tasks) + 1}")
        task = PlanTask(
            id=tid,
            title=new_title,
            status=_clean_task_status(status or "todo"),
            notes=(notes or "").strip(),
        )
        ms.tasks.append(task)
        msg = f"Added task '{task.id}' to milestone '{ms.id}'"
    else:
        if status is not None:
            task.status = _clean_task_status(status)
        if title is not None and title.strip():
            task.title = title.strip()
        if notes is not None:
            task.notes = notes.strip()
        msg = f"Updated task '{task.id}' → {task.status}"

    # Keep milestone status coherent when tasks start moving or unfinished
    # work is added to (or moved back into) a completed milestone.
    if ms.status == "done" and any(t.status in ("todo", "in_progress") for t in ms.tasks):
        ms.status = "in_progress"
    elif task.status in ("in_progress", "done") and ms.status == "todo":
        ms.status = "in_progress"
    plan.updated_at = time.time()
    return plan, msg


def apply_milestone_update(
    plan: LivingPlan,
    milestone_id: str,
    *,
    title: str | None = None,
    verify: str | None = None,
    status: str | None = None,
    tasks: list[Any] | None = None,
) -> tuple[LivingPlan, str]:
    """Update an existing milestone (e.g. break down tasks when starting M2) or add a new one."""
    ms = next((m for m in plan.milestones if m.id == milestone_id), None)
    if ms is None:
        new_title = (title or "").strip() or milestone_id
        taken = {m.id for m in plan.milestones}
        mid = _unique_id(milestone_id or new_title, taken, f"m{len(plan.milestones) + 1}")
        ms = PlanMilestone(
            id=mid,
            title=new_title,
            verify=(verify or "").strip(),
            status=_clean_milestone_status(status or "todo"),
            tasks=_parse_tasks(tasks) if tasks is not None else [],
        )
        plan.milestones.append(ms)
        msg = f"Added milestone '{ms.id}'"
    else:
        if title is not None and title.strip():
            ms.title = title.strip()
        if verify is not None:
            ms.verify = verify.strip()
        if status is not None:
            ms.status = _clean_milestone_status(status)
        if tasks is not None:
            ms.tasks = _parse_tasks(tasks)
            if ms.status == "todo" and any(t.status in ("in_progress", "done") for t in ms.tasks):
                ms.status = "in_progress"
        msg = f"Updated milestone '{ms.id}' ({ms.status}, {len(ms.tasks)} tasks)"
    plan.updated_at = time.time()
    return plan, msg


_BOX = {"todo": "[ ]", "in_progress": "[~]", "done": "[x]", "skipped": "[-]"}


def render_markdown(plan: LivingPlan) -> str:
    """Compact human- and LLM-readable Markdown rendering of the living plan."""
    lines: list[str] = ["# Plan"]
    if plan.goal:
        lines.append(f"\n**Goal:** {plan.goal}")
    if plan.out_of_scope:
        lines.append("\n**Out of scope:** " + "; ".join(plan.out_of_scope))
    st = plan_stats(plan)
    status_word = "Approved" if plan.approved else "Draft (awaiting approval)"
    pause_word = " · Pause between milestones: ON" if plan.pause_between_milestones else ""
    lines.append(
        f"\n**Status:** {status_word} · Milestones {st['milestones_done']}/{st['milestones_total']}"
        f"{pause_word}"
    )
    for m in plan.milestones:
        lines.append(f"\n## {_BOX.get(m.status, '[ ]')} {m.id}: {m.title}")
        if m.verify:
            lines.append(f"_Verify:_ {m.verify}")
        if m.tasks:
            for t in m.tasks:
                note = f" — {t.notes}" if t.notes else ""
                lines.append(f"- {_BOX.get(t.status, '[ ]')} `{t.id}` {t.title}{note}")
        elif m.status != "done":
            lines.append("_(Tasks will be planned from real code once the previous milestone lands.)_")
    return "\n".join(lines).strip() + "\n"


def resolve_plan_base(work_dir: str, project_dir: str) -> str:
    """Store plans in `<work_dir>/.glyph` when a working dir exists, else in `project_dir`."""
    wd = (work_dir or "").strip()
    if wd and os.path.isdir(wd):
        return os.path.join(wd, ".glyph")
    return project_dir


class LivingPlanStore:
    """Atomic JSON persistence per session + optional `<work_dir>/.glyph/PLAN.md` mirror."""

    def __init__(self, base_dir: str):
        self.base = Path(base_dir) / "plans"

    def _path(self, session_id: str) -> Path:
        safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", session_id or "default")
        return self.base / f"{safe}.json"

    def exists(self, session_id: str) -> bool:
        return self._path(session_id).is_file()

    def load(self, session_id: str) -> LivingPlan | None:
        p = self._path(session_id)
        if not p.is_file():
            return None
        try:
            return plan_from_dict(json.loads(p.read_text(encoding="utf-8")))
        except Exception:  # noqa: BLE001
            return None

    def save(self, session_id: str, plan: LivingPlan, *, work_dir: str = "") -> LivingPlan:
        plan.updated_at = time.time()
        self.base.mkdir(parents=True, exist_ok=True)
        p = self._path(session_id)
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(plan.to_dict(), indent=2), encoding="utf-8")
        os.replace(tmp, p)
        if work_dir and os.path.isdir(work_dir):
            try:
                md_dir = Path(work_dir) / ".glyph"
                md_dir.mkdir(parents=True, exist_ok=True)
                (md_dir / "PLAN.md").write_text(render_markdown(plan), encoding="utf-8")
            except OSError:
                pass
        return plan

    def delete(self, session_id: str, *, work_dir: str = "") -> bool:
        p = self._path(session_id)
        existed = p.is_file()
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass
        if work_dir:
            try:
                (Path(work_dir) / ".glyph" / "PLAN.md").unlink(missing_ok=True)
            except OSError:
                pass
        return existed
