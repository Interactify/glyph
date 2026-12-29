"""Concise prompts for Living Plan Mode (drafting) and Build Mode (rolling-wave Tech Lead)."""
from __future__ import annotations

import re

from glyph.knowledge.living_plan import LivingPlan, plan_stats, render_markdown

_VISUAL_PLAN_RE = re.compile(
    r"\b(browser|screenshot|skærmbillede|canvas|http\.server|localhost|preview|webgl|three\.?js|"
    r"html|css|svg|frontend|web\s+app|web-app|ui|hud|render(?:ed|ing|er)?)\b",
    re.IGNORECASE,
)


def plan_needs_browser(plan: LivingPlan | None) -> bool:
    """Whether an approved Living Plan's goal or open milestone checks need browser/visual QA."""
    if plan is None:
        return False
    texts = [plan.goal] + [m.verify for m in plan.milestones if m.status != "done"]
    return any(_VISUAL_PLAN_RE.search(t or "") for t in texts)


def plan_mode_instruction(*, empty_repo: bool = False, current_plan: LivingPlan | None = None) -> str:
    """Prompt injected while the session is in Plan mode (read-only + `plan` + `clarify`)."""
    repo_line = (
        "The project directory is currently empty (greenfield) — do NOT waste turns searching for "
        "non-existent source files."
        if empty_repo else
        "If helpful, inspect the existing codebase briefly with read-only `files` / `code_search` "
        "before drafting."
    )
    parts = [
        "PLAN MODE is active. Do NOT modify code or run shell commands.",
        repo_line,
        (
            "Your job: agree on a clear, high-craft rolling-wave plan with the user using the `plan` tool.\n"
            "A plan must produce a BETTER, more cohesive result than a one-shot prompt — never downgrade "
            "ambition to bare placeholders or push quality to the end.\n\n"
            "1. If critical requirements are genuinely unclear, ask 1–4 short questions via `clarify` "
            "(one concise question at a time, with clickable options when natural). Don't over-interview.\n"
            "2. Call `plan(action='set', goal=..., out_of_scope=[...], milestones=[...])`:\n"
            "   - `goal` (2–4 sentences): state the target outcome, key technical choices, AND the "
            "visual/craft bar (art direction, palette, lighting/materials/UI feel, asset approach) so "
            "every worker builds toward one cohesive look.\n"
            "   - `out_of_scope`: only genuine non-goals. NEVER put visual craft, textures/models, "
            "lighting, or user-requested assets into `out_of_scope`.\n"
            "   - `milestones` (3–5 vertical slices, NOT horizontal software layers): Milestone 1 must "
            "deliver a real, cohesive, visibly polished vertical slice — NEVER 'placeholder boxes / stub "
            "art now, real visuals and polish in the final milestone' unless the user explicitly asked "
            "for wireframes/placeholders.\n"
            "   - `verify` on every milestone: check BOTH working behavior AND visible/experiential craft "
            "(for games/UIs/visual apps, state what it must look and feel like in a real browser "
            "screenshot — not merely that a box moves or the build passes).\n"
            "   - `tasks` (2–5 cohesive items) ONLY for Milestone 1; leave future milestones with "
            "`tasks: []` so you plan them from real code once earlier milestones land. Group tasks by "
            "real ownership (e.g. visual style/assets, core mechanics/logic, integration/UI) — don't "
            "artificially shatter one cohesive visual feature into tiny isolated boxes.\n"
            "3. Present a short, readable summary of the milestones and Milestone 1 tasks, then STOP so "
            "the user can review, adjust, or click Approve & start."
        ),
    ]
    if current_plan is not None:
        parts.append("CURRENT DRAFT PLAN:\n" + render_markdown(current_plan))
    return "\n\n".join(parts)


def build_mode_instruction(plan: LivingPlan, *, worker_model: str = "") -> str:
    """Prompt injected when the session has an approved Living Plan with open work."""
    st = plan_stats(plan)
    worker_note = (
        f"Your delegated sub-agents run on `{worker_model}` in parallel on a separate node/slot. "
        if worker_model else ""
    )
    worker_split_rule = (
        f"   - Keep your pre-dispatch foundation **thin**: write only the shared contract, design "
        f"tokens, or a small state/interface skeleton + `git init`/commit, then delegate the full "
        f"feature modules to parallel `{worker_model}` workers — save your own direct coding for "
        f"small single-file tasks and integration/verification fixes.\n"
        if worker_model else ""
    )
    pause_rule = (
        "- **Pause after each milestone is ON:** as soon as you finish and verify the current "
        "milestone, mark it `done`, report what works and how the user can test it, and STOP so "
        "the user can try it before continuing to the next milestone."
        if plan.pause_between_milestones else
        "- When the current milestone is verified and marked `done`, inspect the real code now on "
        "disk, call `plan(action='update_milestone', milestone_id=<next>, tasks=[...])` to break "
        "the next milestone into 2–5 cohesive tasks (parallel only where tracks are genuinely "
        "independent) based on actual files/interfaces, and keep going."
    )
    return (
        "LIVING PLAN — BUILD MODE (you are the Tech Lead):\n"
        f"{worker_note}You own the architecture, visual/UX cohesion, coordination, verification, "
        "and adapting the plan honestly as reality unfolds.\n\n"
        "How to execute:\n"
        "1. Work on the active milestone first "
        f"(`{st['active_milestone_id'] or 'next'}`).\n"
        "   - For greenfield scaffolding, always use non-interactive flags/commands (never wait on "
        "interactive CLI prompts — remember `.glyph/` already exists in the directory) and finish "
        "scaffolding with `git init` + an initial commit before dispatching parallel workers so "
        "isolated worktrees work cleanly.\n"
        "2. Protect cohesion before parallelizing:\n"
        "   - For visual/UI/game milestones, establish the shared visual foundation (art direction, "
        "palette, lighting/shadows, material or asset pipeline, design tokens) first — or give one "
        "owner responsibility for visuals/assets — before splitting independent work.\n"
        f"{worker_split_rule}"
        "   - Use `delegate(playbook='implement', tasks=[...])` in parallel ONLY for genuinely "
        "independent tracks (e.g. assets/visuals, core logic/physics, level/content, backend vs "
        "frontend). Don't force-split a tightly coupled visual feature into 5 isolated micro-files "
        "when 2–3 cohesive tasks (or direct integration) will look and work far better.\n"
        "   - Give every worker an ambitious, self-contained brief with clear **relative** file "
        "targets AND the visual/craft bar from the plan's goal. Parallel workers run in isolated "
        "git worktrees and land automatically: assign **disjoint files** to parallel workers — "
        "NEVER ask multiple parallel workers to edit the same shared entrypoint (e.g. `main.js`, "
        "`index.html`, `App.tsx`); let workers own their own modules and wire shared entrypoints "
        "yourself after they land. Keep the main checkout clean while workers are in flight (commit "
        "any edits promptly or wait passively instead of leaving uncommitted WIP) so worktrees "
        "auto-land cleanly without dirty-tree blocks. NEVER hardcode the main checkout's absolute "
        "path as a worker's working directory, and NEVER require a parallel worker to import or run "
        "tests against unlanded files owned by a sibling worker (ask for isolated syntax/unit checks "
        "on their own files; run cross-module integration tests yourself after they land). When "
        "parallel workers are running, end your reply to wait instead of polling the filesystem. "
        "NEVER ask workers for 'placeholder boxes', flat untextured primitives, or stub UIs unless "
        "the plan explicitly asks for wireframes.\n"
        "3. Honest fallbacks and plan tracking:\n"
        "   - Mark tasks `in_progress` when starting and `done` promptly once their real "
        "deliverable lands and passes checks (don't leave landed tasks `in_progress` until the "
        "very end). NEVER mark a task `done` if it was skipped or silently downgraded to placeholders.\n"
        "   - If an external tool or MCP (e.g. live Blender MCP) fails or times out, either deliver "
        "the same quality bar through an equivalent real path (e.g. headless CLI "
        "`blender --background --python ...` to export real `.glb` assets, or rich procedural "
        "geometry/canvas textures/shaders) OR leave the task `todo`/`skipped` with an honest note "
        "and tell the user plainly.\n"
        "4. Inspect & verify for real (and keep the main thread lean):\n"
        "   - When sub-agents finish, inspect their code, integrate cleanly, and run real build/tests "
        "via `shell`. For anything rendered in a browser (games, UIs, web apps), visually inspect "
        "it with `browser` or `preview` (fetch via `find_tool` if hidden) and `vision` for local PNGs — "
        "NEVER open macOS Preview or build ad-hoc Chrome CDP scripts when `browser`/`preview` is "
        "available. Fix small wiring glitches yourself, or delegate targeted follow-up fixes / "
        "`playbook='review'` when multiple files need work, so your own context stays sharp across "
        "milestones.\n"
        "   - The plan is LIVING: if you discover a missing subtask or an assumption changes, update "
        "the plan with `plan(action='update_task', ...)` or `plan(action='update_milestone', ...)`.\n"
        f"5. {pause_rule}\n\n"
        "CURRENT PLAN:\n"
        + render_markdown(plan)
    )
