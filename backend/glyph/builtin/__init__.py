"""Built-in skills (bundled markdown) and tools (factories + metadata).

Built-ins ship in the repo, cannot be deleted, and are enabled by default —
each can be disabled per project via the feature_toggle table.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from glyph.knowledge.models import Skill
from glyph.knowledge.store import _parse_frontmatter

_SKILLS_DIR = Path(__file__).parent / "skills"


def builtin_skills() -> list[Skill]:
    # Glyph's own skills and those a plugin package ships (glyph/plugins/<name>/skills/), in ONE
    # order: by the skill's folder name, which is what sorting one directory's glob always gave.
    from glyph.plugins import packages
    found = list(_SKILLS_DIR.glob("*/SKILL.md"))
    for d in packages.skill_dirs():
        found += d.glob("*/SKILL.md")
    skills: list[Skill] = []
    for md in sorted(found, key=lambda p: (p.parent.name, str(p))):
        meta, body = _parse_frontmatter(md.read_text(encoding="utf-8"))
        skills.append(Skill(
            name=meta.get("name", md.parent.name),
            description=meta.get("description", ""),
            body=body.strip(),
            tier="builtin",
            origin="builtin",
        ))
    return skills


@dataclass
class BuiltinMeta:
    name: str
    description: str
    category: str
    dangerous: bool = False


def builtin_tools() -> list[tuple["BuiltinMeta", "callable"]]:
    from glyph.builtin.tools import (FilesTool, PythonTool, ClarifyTool, VisionTool,
                                     DelegateTool, EscalateTool, SkillsTool, RecallTool,
                                     DelegationReadTool,
                                     CodeSearchTool, BriefTool,
                                     ScopeSetTool, ScopeSkipTool, ScopeStatusTool,
                                     TaskWriteTool, TaskNextTool, TaskStatusTool, TaskDecomposeTool,
                                     ComponentStatusTool, ComponentWriteTool)
    from glyph.builtin.requirements_tools import (
        AskAreaTool, ReqAddTool, ReqUpdateTool, ReqDropTool, AreaSettleTool,
        LedgerStatusTool, ScopeConfirmTool, ScopeSkipRestTool)
    from glyph.builtin.plan_chat_tools import (PlanProjectTool, PlanRunTool, SetPhaseStopsTool,
                                               PlanFromHereTool, KeepJourneyTool)
    from glyph.builtin.plan_tool import PlanTool
    from glyph.builtin.rhythm_tools import SetRhythmTool
    from glyph.plugins.godot.tool import GodotTool
    return [
        (BuiltinMeta("files", "Read/write/edit files on disk.", "local"), FilesTool),
        (BuiltinMeta("godot", "Drive the Godot game engine from the command line: check/run/script/export/info/render (export is the one Fennara cannot do).", "local"), GodotTool),
        (BuiltinMeta("code_search", "Fast keyword/regex search across the project's files (ripgrep).", "local"), CodeSearchTool),
        (BuiltinMeta("python", "Run a Python snippet and capture its output.", "local", dangerous=True), PythonTool),
        (BuiltinMeta("clarify", "Ask the user a question mid-task and wait.", "local"), ClarifyTool),
        (BuiltinMeta("vision", "Analyse a local image file with the vision model.", "local"), VisionTool),
        (BuiltinMeta("delegate", "Hand a subtask to a fresh sub-agent.", "local"), DelegateTool),
        (BuiltinMeta("skills", "Find and load reusable skill procedures on demand.", "local"), SkillsTool),
        (BuiltinMeta("recall", "Fetch the full content of an older, trimmed tool result by id.", "local"), RecallTool),
        (BuiltinMeta("delegation_read", "Read the full result of an earlier delegation by id.", "local"), DelegationReadTool),
        (BuiltinMeta("escalate", "Raise an important message to the user's inbox.", "local"), EscalateTool),
        (BuiltinMeta("plan", "Read or update this session's Living Plan (milestones and active tasks).", "local"), PlanTool),
        (BuiltinMeta("brief", "Record the authoritative project brief for this task.", "local"), BriefTool),
        (BuiltinMeta("scope_set", "Record the user's answer for one project-scope dimension.", "local"), ScopeSetTool),
        (BuiltinMeta("scope_skip", "Mark a project-scope dimension as not applicable (skipped).", "local"), ScopeSkipTool),
        (BuiltinMeta("scope_status", "Return the current project-scope, including each dimension's recorded value.", "local"), ScopeStatusTool),
        (BuiltinMeta("task_write", "Create or replace a task node in the durable task tree.", "local"), TaskWriteTool),
        (BuiltinMeta("task_next", "Return the next actionable leaf task to execute.", "local"), TaskNextTool),
        (BuiltinMeta("task_status", "Update a task's status (todo/in_progress/done/blocked).", "local"), TaskStatusTool),
        (BuiltinMeta("task_decompose", "Split a task into smaller subtasks under it.", "local"), TaskDecomposeTool),
        (BuiltinMeta("component_status", "List the project's components and whether the boundaries are drawn.", "local"), ComponentStatusTool),
        (BuiltinMeta("component_write", "Create or replace one component boundary (purpose, owned paths, allowed dependencies).", "local"), ComponentWriteTool),
        (BuiltinMeta("ask_area", "Ask one project area's questions together, with recommendations.", "local"), AskAreaTool),
        (BuiltinMeta("req_add", "Add requirements to the project's requirements ledger.", "local"), ReqAddTool),
        (BuiltinMeta("req_update", "Change one requirement in the ledger.", "local"), ReqUpdateTool),
        (BuiltinMeta("req_drop", "Drop a requirement from the ledger (kept on record).", "local"), ReqDropTool),
        (BuiltinMeta("area_settle", "Mark a project area settled.", "local"), AreaSettleTool),
        (BuiltinMeta("ledger_status", "Read the requirements ledger.", "local"), LedgerStatusTool),
        (BuiltinMeta("scope_confirm", "Confirm the requirements with the person.", "local"), ScopeConfirmTool),
        (BuiltinMeta("scope_skip_rest", "Stop the interview; take recommended defaults.", "local"), ScopeSkipRestTool),
        (BuiltinMeta("plan_project", "When the person asks for a plan of a project, a milestone or the rest of one, start the planning flow (interview → requirements → task tree).", "local"), PlanProjectTool),
        (BuiltinMeta("plan_run", "Run the task tree (or continue it after a phase stop) when the person asks to.", "local"), PlanRunTool),
        (BuiltinMeta("set_phase_stops", "Turn the stop after each plan phase on or off for this session, when the person asks.", "local"), SetPhaseStopsTool),
        (BuiltinMeta("plan_from_here", "Turn what this conversation agreed into a task tree, without building anything yet.", "local"), PlanFromHereTool),
        (BuiltinMeta("set_rhythm", "Put something on a schedule the person says in words (every Monday morning), parsed in code.", "local"), SetRhythmTool),
        (BuiltinMeta("keep_journey", "Save the browser steps this session just took as a repeatable journey, in the project's own .glyph/journeys/.", "local"), KeepJourneyTool),
    ]
