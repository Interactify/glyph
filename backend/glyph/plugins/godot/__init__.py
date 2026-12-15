"""Godot and Fennara, as one plugin package (glyph/plugins/packages.py).

The declaration and its two helpers moved here verbatim from plugins/builtin.py; the capability's
own code sits beside it: the Godot CLI tool (`tool`), Fennara's MCP provisioning (`provision`), the
daemon's status reader (`fennara`) and its journal (`fennara_journal`), and the `godot-game` skill.

What deliberately stays in the kernel (the loop, the engine and the dev environment call it inline):
the shell-intent guards in agent/engine_detect.py and agent/plan_guard.py,
plan_phases.GODOT_FENNARA_VERIFICATION, project_dirs.godot_project_dirs and
devenv.runner.godot_editor_running.
"""
from __future__ import annotations

from glyph.agent.engine_detect import engine_role_hint
from glyph.plugins.contract import Plugin, RunFacts
from glyph.plugins.godot import provision
from glyph.plugins.godot.provision import godot_tool_names


def _godot_names(reg, f: RunFacts) -> list[str]:
    return godot_tool_names(reg, f.project_id)


def _godot_words(f: RunFacts) -> list[tuple[str, str]]:
    out = [("engine_hint", engine_role_hint("godot", f.engine_backend, f.work_dir,
                                            fennara_installed=f.fennara_installed))]
    # I5: the preflight runs under "both" too, not just "fennara" — on a default install with no
    # Fennara present the model was told nothing about why the Fennara tools it might reach for
    # don't exist. `mode` gives `preflight_message` the two different sentences that situation needs:
    # "both" still has the CLI, "fennara" does not.
    if f.engine_backend in ("fennara", "both"):
        out.append(("fennara_preflight",
                    provision.preflight_message(
                        f.work_dir, launcher=provision.fennara_launcher() if f.fennara_installed else None,
                        mode=f.engine_backend)))
    return out


PLUGIN = Plugin(
    name="godot",
    purpose="Build and check Godot games: the Godot CLI tool and this project's own Fennara "
            "editor tools, with the hint that maps an intent to the right one.",
    avoid_when="The project is not a Godot project — its tools and hint would send the model to "
               "an engine that is not there (engine gating already removes them).",
    needs=(("no Godot project detected", lambda f: f.engine == "godot"),),
    tools=_godot_names,
    contributors=_godot_words,
    # A judge of Godot work looks at the scene through the project's own Fennara tools.
    verifier_tools=_godot_names,
    slot="after_role",
)
