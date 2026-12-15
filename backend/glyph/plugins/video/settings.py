"""Video generation's one setting: on or off. Where video is served is discovered from the model
servers' own /v1/models (discovery.py), never configured. The request body that carries it stays
`server.SettingsBody` — the frontend's contract."""
from __future__ import annotations

from glyph.plugins.packages import SettingsSection

DEFAULTS = {"video_gen_enabled": False}


def load(saved, settings: dict) -> None:
    if "llm_video_gen_enabled" in saved:
        settings["video_gen_enabled"] = saved["llm_video_gen_enabled"] == "1"


def apply(body, settings: dict) -> None:
    # None = a client that does not know the field (a frontend or CLI older than video): keep what
    # is stored. `image_gen_enabled: bool = False` resets on omit; this one must not.
    if getattr(body, "video_gen_enabled", None) is not None:
        settings["video_gen_enabled"] = bool(body.video_gen_enabled)


async def persist(db, body, settings: dict, memo) -> None:
    if getattr(body, "video_gen_enabled", None) is not None:
        await db.set_setting("llm_video_gen_enabled", "1" if body.video_gen_enabled else "0")


async def after_save(db, body, settings: dict, memo) -> None:
    # The switch or the model servers may have changed with this save: start or stop the watcher
    # with the switch, or read the servers again now, not at the next minute, so the gate's verdict
    # and the tool's registration follow at once.
    from glyph.media import lifecycle
    await lifecycle.follow()


SECTION = SettingsSection(defaults=DEFAULTS, load=load, apply=apply, persist=persist,
                          after_save=after_save)
