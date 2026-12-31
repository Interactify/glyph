"""Image generation's one setting: on or off. Where images are made is discovered from the model
servers' own /v1/models (glyph/media/discovery.py), never configured — as for video. The request body
that carries it stays `server.SettingsBody` — the frontend's contract."""
from __future__ import annotations

from glyph.plugins.packages import SettingsSection

DEFAULTS = {"image_gen_enabled": False}


def load(saved, settings: dict) -> None:
    if "llm_image_gen_enabled" in saved:
        settings["image_gen_enabled"] = saved["llm_image_gen_enabled"] == "1"


def apply(body, settings: dict) -> None:
    # None = a client that does not know the field: keep what is stored.
    if getattr(body, "image_gen_enabled", None) is not None:
        settings["image_gen_enabled"] = bool(body.image_gen_enabled)


async def persist(db, body, settings: dict, memo) -> None:
    if getattr(body, "image_gen_enabled", None) is not None:
        await db.set_setting("llm_image_gen_enabled", "1" if body.image_gen_enabled else "0")


async def after_save(db, body, settings: dict, memo) -> None:
    # The switch may have changed: start or stop the media watcher with it, or read the servers now.
    from glyph.media import lifecycle
    await lifecycle.follow()


SECTION = SettingsSection(defaults=DEFAULTS, load=load, apply=apply, persist=persist,
                          after_save=after_save)
