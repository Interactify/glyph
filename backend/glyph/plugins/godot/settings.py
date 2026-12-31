"""The Godot settings: how Godot work is driven, and whether Glyph may restart the editor.

Moved from server.py (its settings literal, the saved-settings load and `put_settings`). The request
body that carries them stays `server.SettingsBody` — the frontend's contract.
"""
from __future__ import annotations

from glyph.plugins.packages import SettingsSection


from glyph.plugins.packages import host as _host   # the server that is RUNNING — never import it


DEFAULTS = {
    "godot_backend": "both",  # "both" | "fennara" | "cli" — how Godot work is driven
    # ON, by the owner's decision, after being shown the cost. Fennara's daemon can die while the
    # editor stays up, which ends a run; Glyph restarts the editor to recover it. The risk is real
    # and cannot be measured from outside: a Godot editor may hold unsaved scene edits and nothing
    # can tell. Note what this is NOT gated on — `plan.py` says "A Godot project's dev environment
    # IS its editor", so "Glyph started it" is true precisely when a person may be working in that
    # window, and is no safety test at all. What stands in front of a kill instead: the failing
    # server must be one THIS project could have produced, `fennara_status` must say in its own
    # words that the DAEMON is gone (never another call's error text), the cooldown is claimed
    # synchronously and outlasts the editor's 180s readiness budget, and `stop_service` refuses a
    # stop it could not witness — so an editor Glyph did not open is never killed, it simply
    # reports. Turn it off here and the run stops and asks instead, which is the old behaviour.
    "godot_editor_autorestart": True,
}


def load(saved, settings: dict) -> None:
    if "llm_godot_backend" in saved:
        settings["godot_backend"] = saved["llm_godot_backend"]
    if "llm_godot_editor_autorestart" in saved:
        settings["godot_editor_autorestart"] = saved["llm_godot_editor_autorestart"] in (
            True, 1, "1", "true", "True")


def apply(body, settings: dict):
    # Captured BEFORE the update below so we can tell, after it, whether the backend actually
    # changed — switching to/from "cli"/"fennara" must drop or (re)provision the Fennara MCP
    # server immediately, not silently wait for an unrelated MCP-settings save or a restart.
    previous = settings.get("godot_backend")
    # None = a client that does not know the field: keep what is stored.
    if getattr(body, "godot_backend", None) is not None:
        settings["godot_backend"] = body.godot_backend
    if getattr(body, "godot_editor_autorestart", None) is not None:
        settings["godot_editor_autorestart"] = body.godot_editor_autorestart
    return previous


async def persist(db, body, settings: dict, previous) -> None:
    if getattr(body, "godot_backend", None) is not None:
        await db.set_setting("llm_godot_backend", body.godot_backend)
    if getattr(body, "godot_editor_autorestart", None) is not None:
        await db.set_setting("llm_godot_editor_autorestart",
                             "1" if body.godot_editor_autorestart else "")


async def after_save(db, body, settings: dict, previous) -> None:
    # After the image keys, the context pin and the workspace are written, as it was in server.py:
    # a reload that raises must not cost them.
    if getattr(body, "godot_backend", None) is not None and body.godot_backend != previous:
        # A full manager rebuild+reconnect on every settings save would be far heavier than the
        # problem this solves, so it only runs when the backend choice actually moved — e.g. a
        # server connected under "fennara"/"both" must not stay live once the user picks "cli".
        await _host()._reload_mcp()


SECTION = SettingsSection(defaults=DEFAULTS, load=load, apply=apply, persist=persist,
                          after_save=after_save)
