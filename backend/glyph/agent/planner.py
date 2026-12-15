"""The unified Project Lead planner — 2 clean phases (`interview` -> `plan` -> `ready`).

Replaces the multi-layer scope/ledger/components/task-by-task maze with strict, code-enforced
phase boundaries:
- `interview`: read-only repo inspection + 4 focused spec/interview tools (`ask_user`, `update_spec`,
  `confirm_spec`, `skip_to_plan`). Code writing, shell, task tools, and `plan_project` are REMOVED
  from the registry so the model can never start coding or restart the interview mid-run.
- `plan`: read-only repo inspection + 1 atomic tool (`submit_plan`) that writes the hierarchical
  tree (phases -> tasks) and validates it immediately against the confirmed ProjectSpec."""
from __future__ import annotations

from typing import Literal

from glyph.agent.plan_phases import GODOT_FENNARA_VERIFICATION

PlannerPhase = Literal["interview", "plan", "ready", "stuck"]

PLANNER_TOOL_NAMES = frozenset({
    "ask_user", "update_spec", "confirm_spec", "skip_to_plan", "submit_plan",
})

INTERVIEW_TOOLS = frozenset({
    "ask_user", "update_spec", "confirm_spec", "skip_to_plan",
    "files", "code_search", "search",
})

PLAN_TOOLS = frozenset({
    "submit_plan",
    "files", "code_search",
})

PLANNER_READ_ONLY_REFUSAL = (
    "You are planning the project — do not write or edit project files yet. "
    "Use the planning tools to finish the spec or submit the plan."
)

INTERVIEW_INSTRUCTION = """\
You are acting as the Project Lead (Projektansvarlig) scoping this project before any code is
written. Always write in the same language as the person.

Your goal is to be genuinely curious, proactive, and thorough — uncover every important corner,
hidden decision, edge case, and quality expectation so the eventual build is rock-solid and matches
what the person actually wants.

How to run the interview:
1. If the project folder may already contain files, inspect it briefly (read-only via `files` or
   `code_search`) so you do not ask questions the codebase already answers.
2. Start by calling `update_spec` to record what the person has already stated (`goal`, any stated
   `tech_stack` / `quality_bar` / items) and list the key `open_topics` you want to clarify.
3. Work through the project's corners ONE topic at a time using `ask_user` (2–4 sharp, concrete
   questions per card, each with clickable options and your honest recommendation). Probe what a
   builder would otherwise have to guess:
   - Concrete scope & content (exact features, scale, flows, levels, data, roles)
   - Quality bar & look/feel (what subjective goals like "AAA", "polished", or "classic feel" mean
     concretely — and whether to define a concrete `reference` target to judge against)
   - Platform, tech stack, architecture & hard constraints
   - Edge cases, UX details, persistence/integrations, and explicit `out_of_scope` non-goals
   - How success should be tested and verified
4. After EVERY reply, call `update_spec` immediately to capture the agreed decisions as concrete
   items (`feature`, `quality`, `constraint`, `non_goal`), update `goal`/`tech_stack`/`quality_bar`/
   `out_of_scope`, and update `open_topics` (remove what is settled; add any new blind spot that
   surfaced). Never record a decision the person did not agree to.
5. Keep going while meaningful unknowns remain. If the person clicks 'Enough questions — make the
   plan' or tells you to stop asking, call `update_spec` with any final items and then call
   `skip_to_plan` immediately with your sensible defaults.
6. Once every important corner is settled, call `confirm_spec` with a clear, structured summary of
   the entire Project Spec so the person can review and confirm it.

Do NOT write code, run commands, or write tasks during the interview — the app moves automatically
to plan generation as soon as the spec is confirmed."""

PLAN_INSTRUCTION = """\
You are acting as the Project Lead turning the confirmed Project Spec (injected below) into a
COMPLETE, high-craft, executable task tree. Always write titles and instructions in the same
language as the person.

Your ONLY job this run: call `submit_plan` with the complete hierarchical plan (`phases` -> `tasks`).

How to design a great plan:
- Structure the work into logical, ordered **phases** with zero-padded IDs (`01-foundation`,
  `02-core-...`, ..., `06-polish-and-verify`). Every phase must contain concrete executable tasks.
- Keep each **task** small, focused, and independently verifiable so a sub-agent can execute it
  cleanly in one focused pass without blowing its context window. Never dump an entire app or dozens
  of items into one giant task — split large work into clean, parallelizable tasks.
- Glyph executes independent tasks in parallel. For every phase and task, set `after` to the exact
  IDs of the prerequisite tasks/phases it genuinely depends on (`[]` if it can start immediately).
- Cover EVERY active spec item (`S1`, `S2`, …): list the exact spec item ID(s) in each delivering
  task's `covers` array.
- Give every task:
  - Clear, actionable `body` instructions (files to create/modify, concrete architecture, edge cases)
  - Clear `interfaces` (what it consumes from / produces for sibling tasks)
  - Clear `acceptance` (what must be true for a reviewer/verifier to accept it)
  - Machine `checks` where verifiable (`file_exists`, `file_contains`, `command`, `http_ok`).
    Visual/subjective tasks may omit shell checks but must carry a concrete `acceptance`.
- If the spec defines a `Reference Target`, include ONE early task with `makes_reference: true` that
  produces/records that reference file, and set `reference` on the tasks that compare against it.
- Leave `components` EMPTY (`[]`) for new or single-app projects (such as a game, web app, or CLI
  living in one `src/` tree) — premature component locks cause false boundary failures during
  scaffolding and cross-module features. Only declare `components` when the project already has a
  component manifest or spans genuinely separate apps/services with strict isolation; when you DO
  declare `components`, ensure every task's `components` list includes the owner of every file it
  creates or checks.
- If `submit_plan` reports validation errors, read every error carefully, fix them, and call
  `submit_plan` again until it returns `ok: true`.

Do NOT write code, run commands, or execute any task yourself."""

PLANNER_INTERVIEW_NUDGE = (
    "The Project Spec is not confirmed yet. Either ask the person about the next open topic with "
    "`ask_user`, record what was agreed with `update_spec`, or — if every corner is settled — call "
    "`confirm_spec` so we can generate the plan."
)

PLANNER_PLAN_NUDGE = (
    "You have not submitted a valid task plan yet. Call `submit_plan` NOW with the complete "
    "phases and tasks covering every active spec item — do not narrate, call the tool."
)

_PLANNER_NOTICES: dict[PlannerPhase, str] = {
    "interview": "Project planning — scoping the project with you",
    "plan": "Project planning — designing the complete task plan",
    "ready": "Project planning — the plan is ready",
    "stuck": "Project planning — needs your input",
}


def planner_phase(*, spec_confirmed: bool, has_nodes: bool, review_ok: bool, stuck: bool = False) -> PlannerPhase:
    """Pure 2-phase resolver for spec-backed project planning."""
    if not spec_confirmed:
        return "interview"
    if not has_nodes:
        return "plan"
    if stuck:
        return "stuck"
    if not review_ok:
        return "plan"
    return "ready"


def lock_planner_registry(reg, phase: PlannerPhase) -> None:
    """Hard-enforce the phase tool allow-list in code.

    Every tool outside the phase's allow-list is REMOVED from the registry (not merely hidden), so
    the model cannot invoke it by name, discover it via `find_tool`, write code, run shell commands,
    mark tasks done, or restart the interview with `plan_project`. `files` is locked read-only."""
    allowed = INTERVIEW_TOOLS if phase == "interview" else PLAN_TOOLS if phase == "plan" else frozenset()
    for name in list(reg.names()):
        if name not in allowed:
            reg.remove(name)
    fl = reg.get("files")
    if fl is not None:
        fl.read_only = True
        fl.read_only_reason = PLANNER_READ_ONLY_REFUSAL
    if hasattr(reg, "activate_tools"):
        reg.activate_tools(list(reg.names()))


def planner_instruction(phase: PlannerPhase, *, problems: str = "", godot_fennara: bool = False) -> str:
    if phase == "interview":
        return INTERVIEW_INSTRUCTION
    if phase != "plan":
        return ""
    text = PLAN_INSTRUCTION
    if godot_fennara:
        text = text.replace(
            "Visual/subjective tasks may omit shell checks but must carry a concrete `acceptance`.",
            "Visual/subjective tasks may omit shell checks but must carry a concrete `acceptance`.\n\n"
            + GODOT_FENNARA_VERIFICATION,
            1,
        )
    if problems:
        text += "\n\nTHE PREVIOUS PLAN DRAFT HAD ERRORS — fix every one of these:\n" + problems
    return text


def planner_notice(phase: PlannerPhase) -> str:
    return _PLANNER_NOTICES[phase]
