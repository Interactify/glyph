"""Planning-completeness guard: a project-build run that scoped a project but wrote no task tree
must not silently finish. Pure decision; the engine runs the nudge loop."""
from __future__ import annotations

PLAN_NUDGE = (
    "The scope is complete, but you have NOT yet written the task tree. Use `task_write` NOW to "
    "lay out the phases (01-architecture, 02-setup, 03-implementation, …) — don't narrate, call the tool. "
    "Do not stop until the tree is in place."
)

COMPONENTS_NUDGE = (
    "The component boundaries were NOT written. Use `component_write` NOW — one call per "
    "component, each with its purpose, owned paths and dependencies (call `brief` first if no "
    "working directory exists yet). Don't narrate, call the tool. Do not write the task tree; "
    "the app moves the build to that phase afterwards."
)

SCOPE_NUDGE = (
    "Scoping is not finished — dimensions are still missing. Use `scope_set` (or `scope_skip` "
    "if a dimension is not relevant) to cover ALL 8 dimensions. Do not stop until `scope_status` "
    "shows complete."
)


def needs_plan_nudge(scope_complete: bool, node_count: int) -> bool:
    """True when a planning run scoped everything but produced no task tree."""
    return bool(scope_complete) and node_count == 0


def needs_scope_nudge(scope_started: bool, scope_complete: bool) -> bool:
    """True when scoping has begun but isn't complete — finish the missing dimensions before stopping."""
    return bool(scope_started) and not scope_complete


ENGINE_LANGUAGE_NUDGE = (
    "This is an Unreal Engine project. Before planning, you MUST record whether it will use "
    "Blueprint, C++, or both — call `scope_set` for the `technology` dimension with that choice. "
    "The user's answer governs whether C++ is allowed; do not stop until it is recorded."
)


def needs_engine_language_nudge(engine: str, technology_value: str) -> bool:
    """True when an Unreal project has not yet recorded its Blueprint/C++/both scripting choice."""
    from glyph.agent.engine_detect import records_scripting_choice
    return engine == "unreal" and not records_scripting_choice(technology_value)


# A machine `command` check that shells out to Godot directly runs OUTSIDE the `godot` tool —
# it bypasses the tool's cwd confinement and timeout, and (when the project's backend is Fennara)
# bypasses Fennara entirely, since a training-data-shaped `godot --headless ...` invocation is not
# a Fennara MCP call. `godot-game/SKILL.md` already tells the model to leave `checks` empty and
# write `acceptance` instead — the verifier runs the real tools itself and judges the result. This
# is that instruction made deterministic, so it cannot be persuaded away by training-data weight.
GODOT_SHELL_CHECK_REFUSAL_MSG = (
    "This machine check shells out to Godot directly, bypassing both the `godot` tool and "
    "Fennara — leave `checks` empty and write a clear `acceptance` instead, because the "
    "verifier runs the Fennara tools itself and judges the result."
)


def godot_shell_check_refusal(cmd: str) -> str:
    """Return a one-sentence refusal when `cmd` INVOKES the Godot binary — the shape a task's
    machine `checks` must never carry for a Godot project (see the module docstring above
    `GODOT_SHELL_CHECK_REFUSAL_MSG`). Returns "" when `cmd` is fine.

    The DETECTION — command-position matching (an invocation, not a mere mention: `ls
    /x/godot/foo`, `test -d /Users/alice/web/godot` and `pytest -q --path=tests/godot` are all left
    alone), skipping a leading shell assignment prefix (`FOO=bar godot ...`), and the
    exclusive/paired-flag fallback that still catches a resolved variable like `"$GODOT"
    --check-only ...` — lives in `glyph.agent.engine_detect.invokes_godot_binary`, in full with
    the walkthrough of exactly why each case lands where it does. It is shared with `ShellTool`'s
    own Fennara guard (`glyph.tools.shell`), which needs the identical judgment for the identical
    reason: a shell command that shells out to Godot directly bypasses Fennara just as completely
    as a `checks` entry does. Only the MESSAGE is caller-specific — a task check and a live shell
    command warrant different advice — so that stays here and in `shell.py` respectively, while
    "does this command invoke Godot" is decided in exactly one place.
    """
    from glyph.agent.engine_detect import invokes_godot_binary
    if not (cmd or "").strip():
        return ""
    return GODOT_SHELL_CHECK_REFUSAL_MSG if invokes_godot_binary(cmd) else ""
