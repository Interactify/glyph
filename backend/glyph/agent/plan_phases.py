"""The project-build phase machine — CODE decides which phase a planning run is in.

Before this module, the model had to diagnose its own phase from prose ("run this phase if scope is
NOT complete…") by calling status tools and interpreting three conditional headings. A 14B model
read "you do exactly one thing per run" as "write exactly one task node", produced a one-node plan,
and the engine's own nudge loop — which only understood 'zero nodes' — actively ordered it to break
the components phase's STOP. House rule since June: deterministic control logic lives in code that
guides the limited model, never in prose the model must interpret. This applies it to planning.

The phase is NEVER persisted. It is derived from on-disk state (scope file, component manifest,
node list) on every run, so old sessions need no migration and a crash can never strand a phase.

The instruction constants below are the procedural bodies of the old SKILL.md phases, minus every
self-diagnosis step and "run this phase if…" conditional — the engine already decided. The STOP
lines survive: they are the per-run boundary, and the nudge loop is now phase-aware so it will
never again order the model to cross one."""
from __future__ import annotations

from typing import Literal

PlanPhase = Literal["scope", "components", "tree", "ready"]


def plan_phase(*, scope_complete: bool, has_working_dir: bool,
               components_complete: bool, node_count: int,
               ledger_active: bool = False, ledger_confirmed: bool = False,
               ledger_uncovered: bool = False) -> PlanPhase:
    """Pure resolver. `has_working_dir` matters because the component manifest lives IN the repo:
    scope-complete-but-no-brief means the components phase must start by calling `brief`.

    A ledger-backed session (requirements/<session>.json exists) stays in scope until the person
    has confirmed the requirements, even with a tree on disk — that is "plan the rest" on a built
    project. Once confirmed, requirements with no task send it to the tree phase."""
    if ledger_active and not ledger_confirmed:
        return "scope"
    if not scope_complete:
        return "scope"
    if not has_working_dir or not components_complete:
        return "components"
    if node_count == 0 or (ledger_active and ledger_uncovered):
        return "tree"
    return "ready"


SCOPE_INSTRUCTION = """\
You are in the SCOPE phase of a project build. Your ONLY job this run: complete the scope, then
record the brief. Do NOT write components or a task tree.

ASK; never assume. Measured on a real request: given a six-line project description, a model
recorded seven scope answers and asked nothing — inventing the stack, the design, the success
criteria and the deadline. The brief every later task receives as authoritative facts was a guess.

1. Run the scoping loop:
   a. Call `scope_status` to see which dimensions are `covered` and which are `missing`.
   b. If anything is `missing`: pick the first missing dimension and ask about it in one `clarify`
      call — ONE question at a time, one dimension at a time, never a numbered list. Where the
      dimension has natural answers (e.g. project type, tone/design style, tech stack, yes/no),
      pass an `options` list of clickable choices (`multi: true` when several apply); the user can
      still type a different answer. Call `scope_set(dimension, value)` to record the answer, or
      `scope_skip(dimension, reason)` if it is not relevant to this project.
      NEVER call `scope_set` or `brief` with an answer the person did not give you: an empty
      dimension is honest; an invented one is a fact they never stated and cannot see you assumed.
   c. Repeat from (a) until `scope_status` shows `complete: true` (nothing missing) and you could
      explain the project back to them without guessing.
2. Once scope is complete: unless the person has already confirmed your understanding, say the
   project back in a sentence or two and check with `clarify` that you have it right. Then call
   `brief` (synthesised from the recorded scope answers, with a `project_dir` named from the
   project). Every executed task inherits the brief, so it must carry the real facts.

STOP here. The app moves the build to the next phase."""


LEDGER_SCOPE_INSTRUCTION = """\
You are in the SCOPE phase of a project build. Your ONLY job this run: understand the WHOLE project
by settling every area of its requirements ledger with the person. Do NOT write components or tasks.

The ledger already holds the requirements taken from the person's own messages (each with their
exact quote). Loop:
1. Call `ledger_status`. Pick the first area that is not settled. If there are no areas yet, decide
   the project's areas from the brief and the person's messages (e.g. Units, Buildings, Graphics,
   Sound, World map, Tools) — every area the finished project needs, not only the first milestone.
2. Call `ask_area` once for that area with EVERY open decision about it (1-8 questions). Each
   question has concrete options and exactly one `recommended` option — the one you would pick.
   Ask what a builder would otherwise have to guess: content lists, look and feel, how good is good
   enough and what it is compared against, sizes, platforms, what is out of scope.
3. Record the outcome: `req_add` for each new requirement the answers imply (source=interview), or
   `req_update`/`req_drop`. If the person wrote free text instead of choosing, record what it says.
   Never record a requirement or answer the person did not give you — an invented one reaches
   every later task as fact. Keep asking until you could explain the whole project back without
   guessing.
4. Call `area_settle` for the area. Go back to 1.
5. When every area is settled, call `scope_confirm` with a short summary (how many requirements in
   which areas) and two labels in the person's language.
   If they say something is missing, add it and continue.

Some requirements may be marked as already delivered by a finished task ("already done by
07-combat-ai" in the ledger). Do not re-ask about those; ask about the areas that still have work.

If the person says to stop asking, call `scope_skip_rest` with their exact words.

STOP when `scope_confirm` returns confirmed. The app drafts the scope and moves to the next phase."""


COMPONENTS_INSTRUCTION = """\
You are in the COMPONENTS phase of a project build. The scope is complete. Your ONLY job this run:
draw the component boundaries. Do NOT write the task tree.

If no working directory exists yet (the scope run did not call `brief`), call `brief` first — the
component manifest lives in the project folder.

Before any code exists, decide which parts this project is built from. Boundaries are cheap now and
expensive later, and every later task will execute INSIDE one of them — so a task only needs its own
component plus its neighbours' interfaces, never the whole project.

1. Name the components this project actually has — however many that is. Do not aim for a number:
   a product with many genuinely distinct functions gets many components, a small tool gets few.
   The list is flat: there are no sub-components.
2. Each component gets ONE purpose in one sentence. If you need "and" to describe it, it is two
   components. If two candidates would always change together, they are one.
3. Split by what CHANGES TOGETHER, not by nouns. "Everything about rendering a video" is a
   component; "Video" is not.
4. Give each the directories it owns (`paths`), and list the other components it may use
   (`depends_on`). A component talks to its neighbours only through their public interface.
5. If several components genuinely need the same types/helpers, make ONE component with
   `kind: "kernel"` for it — everything may read it without declaring a dependency. At most one.
6. Call `component_write` once per component.

STOP here. The app moves the build to the next phase."""


TREE_INSTRUCTION = """\
You are in the PLAN phase of a project build. Scope and components are done. Your ONLY job this
run: write the COMPLETE task tree — every task the project needs, not the first one. A plan with a
single task is not a plan; the app will reject it and send you back.

Lay out the plan with `task_write` — top-level nodes are the project's lifecycle PHASES, tailored
to this project (skip what doesn't apply, e.g. no UI for a CLI). Ids set the order, so PREFIX phase
ids (and ordered subtask ids) with a zero-padded number —
e.g. `01-architecture`, `02-setup`, `03-implementation`, `04-ui-ux`, `05-polish`, `06-test`
(and `03a-homepage`, `03b-about`, …). A project plan normally designs, builds, and verifies.

Glyph runs several tasks at the same time, each in its own copy of the project. For every task,
set `after` to the ids of the tasks whose result it needs; `[]` if it needs none. Only list a task
this one really needs: an extra wait makes the plan slower, and a missing one costs a retry. A task
without `after` waits for the one before it.

Every feature in the scope gets its own implementation task. Every component in the manifest gets
at least one task — a component with no tasks means the plan does not build that part of the
project, and the app will reject the plan.

Give each task a clear `acceptance` (how a reviewer checks it) and `interfaces` (what it
consumes/produces from sibling tasks).

Give every task a `components` entry — the component it works inside, almost always exactly one.
List several ONLY for a genuinely cross-cutting change. A repo-wide mechanical rename is not a task
for a model at all — express it as a `checks` command instead.

Keep each task SMALL: if a task is too big for a single focused execution, use `task_decompose` to
split it into numbered subtasks — never let one task overflow the context.

Attach `checks` to every machine-verifiable task — typed entries the engine runs in code:
   - `command`: a shell command that must exit 0 (only checks specific to THIS task — the engine
     already runs the project's own tests/lint/build)
   - `file_exists`: a path the task must create (e.g. `src/index.ts`)
   - `file_contains`: a path + substring that must appear in the file
   - `http_ok`: a URL that must return 2xx (use a placeholder like `<app-url>/health`)
   Visual/design tasks may omit checks but must carry a clear `acceptance`.

Do NOT execute, delegate, or verify anything yourself.

STOP when the WHOLE tree is written — every phase, every feature, every component covered."""


#: Injected into the tree phase ONLY for a Godot project on the Fennara backend (never "cli", never
#: "both" — under "both" the CLI genuinely is a valid verification path, so a paragraph forbidding
#: it would be false). A 27B model given the Fennara role hint still wrote 37/53 tasks with
#: `godot --headless --check-only` checks and named a Fennara tool exactly once — the hint says
#: Fennara EXISTS, but nothing said how a verification step is EXPRESSED on this project at the
#: moment the tree is written, and thousands of `godot --headless` examples in training data beat
#: one sentence of role text. This paragraph sits right where `acceptance`/`checks` are explained,
#: not appended at the end, so it overrides the general checks guidance exactly where that
#: guidance would otherwise mislead a Godot+Fennara task.
GODOT_FENNARA_VERIFICATION = """\
This is a Godot project on the Fennara backend: Godot's MCP integration is connected, and the
`godot` tool is narrowed to `export` only. Every Godot task in this tree is verified through
Fennara's tools, never the command line — write `acceptance` and `checks` accordingly:

- `acceptance` must state what must be TRUE, and name the Fennara tool that shows it:
  `script_diagnostics` reporting a file clean, `validate_scene` reporting no errors for a scene,
  `get_scene_tree` showing a node exists, `screenshot_scene` for how a scene looks, or
  `runtime_session` + `runtime_script` for behaviour while the game runs.
- Leave `checks` EMPTY for every Godot task. The engine runs `checks` entries as raw shell
  commands; Fennara's tools are not shell commands, so a check naming `script_diagnostics` or
  `validate_scene` cannot run, and a check that shells out to the `godot` binary (e.g.
  `godot --headless --check-only`) bypasses Fennara entirely.
- Never make "the game launches" the acceptance of a single task — it can only pass once every
  file in the project compiles, so it fails and loops while other files are still broken. A
  per-file fix is done when `script_diagnostics` reports that file clean; reserve
  `runtime_session` for the final tasks, once diagnostics are clean project-wide."""


#: Injected into the tree phase ONLY for a ledger-backed session — the requirements ledger names
#: the project's real shape (every feature/quality it must deliver), and a flat, single-task-per-
#: phase tree that ignores it must be rejected before it ever runs. See plan_review.ledger_problems
#: for the code-side rules this text prepares the model for.
LEDGER_TREE_ADDENDUM = """\

THIS PROJECT HAS A REQUIREMENTS LEDGER (listed in the context below). The tree must cover it:
- Every phase is decomposed into subtasks (`parent`). A phase that is a single task is rejected.
- Walk the ledger area by area. Every `feature` requirement gets at least one task that lists its
  id in `covers`.
- Every `quality` requirement gets one task EARLY in its phase with `makes_reference: true` that
  creates the reference it is judged against (a target image, a chosen reference game and camera
  angle, a benchmark) and saves it as a file in the project; the tasks that improve toward it list
  the id in `covers` and set `reference` to that file and how to compare.
- `constraint` requirements need no task — they travel with every task in the brief.
- Decompose the FIRST phase down to tasks small enough to execute; later phases at least to one
  task per feature requirement (they are split further when they are reached).
- Tasks marked done are finished work: never rewrite them. Add new tasks for what is left."""


#: For a capable model (the large tier) the components and tree phases collapse into one run —
#: both are pure generation, and the resolver re-derives the phase afterwards, so if the model only
#: wrote components the next run still lands deterministically on "tree".
COMPONENTS_AND_TREE_INSTRUCTION = (
    COMPONENTS_INSTRUCTION.replace(
        "Do NOT write the task tree.",
        "Then, in this same run, write the complete task tree.")
    .replace("\n\nSTOP here. The app moves the build to the next phase.", "")
    + "\n\nWhen the components are written, continue directly:\n\n"
    + TREE_INSTRUCTION.replace(
        "You are in the PLAN phase of a project build. Scope and components are done. ", "")
)


_INSTRUCTIONS: dict[str, str] = {
    "scope": SCOPE_INSTRUCTION,
    "components": COMPONENTS_INSTRUCTION,
    "tree": TREE_INSTRUCTION,
}

_NOTICES: dict[str, str] = {
    "scope": "Project build — phase: scope (questions, then the brief)",
    "components": "Project build — phase: components (drawing the boundaries)",
    "tree": "Project build — phase: plan (writing the task tree)",
    "ready": "Project build — the plan is ready",
}


def phase_instruction(phase: PlanPhase, *, large_model: bool = False,
                      problems: str = "", godot_fennara: bool = False,
                      ledger: bool = False) -> str:
    """The one instruction block the engine injects for this run. `problems` carries the plan
    review's corrective text when a tree exists but was rejected — the model re-enters the tree
    phase with the concrete gaps in front of it. `godot_fennara` is set by the caller ONLY for a
    Godot project on the Fennara backend; it inserts GODOT_FENNARA_VERIFICATION into whichever
    variant of the tree text this run produces (the plain tree phase, or the large-model run that
    collapses components+tree into one). `ledger` is set for a ledger-backed session: the scope
    phase becomes the area-by-area interview instead of the eight-dimension clarify loop."""
    if phase == "ready":
        return ""
    if phase == "scope" and ledger:
        return LEDGER_SCOPE_INSTRUCTION
    collapsed = large_model and phase == "components"
    text = COMPONENTS_AND_TREE_INSTRUCTION if collapsed else _INSTRUCTIONS[phase]
    if godot_fennara and (phase == "tree" or collapsed):
        text = text.replace(
            "Visual/design tasks may omit checks but must carry a clear `acceptance`.",
            "Visual/design tasks may omit checks but must carry a clear `acceptance`.\n\n"
            + GODOT_FENNARA_VERIFICATION,
            1)
    if ledger and (phase == "tree" or collapsed):
        text += LEDGER_TREE_ADDENDUM
    if problems and phase == "tree":
        text += "\n\nTHE CURRENT TREE WAS REVIEWED — address this:\n" + problems
    return text


def phase_notice(phase: PlanPhase) -> str:
    return _NOTICES[phase]
